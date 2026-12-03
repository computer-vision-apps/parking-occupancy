"""Fold an ONNX model's external tensor file into the model file so one SHA-256 covers every weight."""

import argparse
from pathlib import Path

import numpy as np
import onnx
import onnxruntime as ort


def _session(source: str | bytes) -> ort.InferenceSession:
    return ort.InferenceSession(source, providers=["CPUExecutionProvider"])


def embed(source: Path, target: Path, *, probe_shape: tuple[int, ...] = (8, 3, 128, 128)) -> str:
    """Write `target` with all weights inline, check it answers exactly like `source`, return its SHA-256."""
    import hashlib

    model = onnx.load(str(source), load_external_data=True)
    onnx.save_model(model, str(target), save_as_external_data=False)
    data = target.read_bytes()

    probe = np.random.default_rng(0).normal(size=probe_shape).astype(np.float32)
    reference = _session(str(source))
    candidate = _session(data)  # bytes cannot reach any sidecar file
    name = reference.get_inputs()[0].name
    expected = reference.run(None, {name: probe})[0]
    actual = candidate.run(None, {name: probe})[0]
    if not np.array_equal(expected, actual):
        raise RuntimeError(f"embedded model differs from source: max diff {float(np.max(np.abs(expected - actual)))}")
    return hashlib.sha256(data).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    print(embed(args.source, args.target))
