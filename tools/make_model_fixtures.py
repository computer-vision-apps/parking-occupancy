"""Write tiny ONNX classifiers used by the model-loading tests (needs the `onnx` package from the training lock).

`tiny-cnn.onnx` keeps its weights inside the file. `tiny-cnn-external.onnx` stores the same weights in a
`tiny-cnn-external.onnx.data` sidecar, which is the layout the model loader must refuse.
"""

import argparse
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper

OUT = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "models"


def build_model() -> onnx.ModelProto:
    # Class 0 (FREE) scores low mean brightness, class 1 (OCCUPIED) high mean brightness.
    weights = numpy_helper.from_array(np.array([[-8, -8, -8], [8, 8, 8]], dtype=np.float32), "fc_weight")
    bias = numpy_helper.from_array(np.array([4.0, -4.0], dtype=np.float32), "fc_bias")
    nodes = [
        helper.make_node("GlobalAveragePool", ["input"], ["pooled"]),
        helper.make_node("Flatten", ["pooled"], ["flat"], axis=1),
        helper.make_node("Gemm", ["flat", "fc_weight", "fc_bias"], ["logits"], transB=1),
    ]
    graph = helper.make_graph(
        nodes,
        "tiny-cnn",
        [helper.make_tensor_value_info("input", TensorProto.FLOAT, ["batch", 3, 128, 128])],
        [helper.make_tensor_value_info("logits", TensorProto.FLOAT, ["batch", 2])],
        initializer=[weights, bias],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)], producer_name="parking-tests")
    model.ir_version = 9
    onnx.checker.check_model(model)
    return model


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for stale in out.glob("tiny-cnn*"):
        stale.unlink()
    onnx.save_model(build_model(), out / "tiny-cnn.onnx")
    external = build_model()
    onnx.save_model(
        external,
        out / "tiny-cnn-external.onnx",
        save_as_external_data=True,
        all_tensors_to_one_file=True,
        location="tiny-cnn-external.onnx.data",
        size_threshold=0,
    )
    for path in sorted(out.glob("tiny-cnn*")):
        print(path.name, path.stat().st_size)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=OUT)
    main(parser.parse_args().out)
