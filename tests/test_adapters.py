"""Unit tests for CNN crop classifier and YOLOX-s vehicle detector adapters."""

import hashlib
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from backend.cnn import CnnCropAdapter, extract_bay_patch, softmax_probs
from backend.detector import DetectorYoloxAdapter, _decode_outputs, _nms, _preprocess
from backend.models import ModelRegistry, ModelVerificationError
from backend.vision import Crop, Space

SPACES = [
    Space.model_validate({"spaceId": "A", "polygon": [[0.1, 0.2], [0.4, 0.2], [0.4, 0.8], [0.1, 0.8]]}),
    Space.model_validate({"spaceId": "B", "polygon": [[0.6, 0.2], [0.9, 0.2], [0.9, 0.8], [0.6, 0.8]]}),
]


class _FakeInput:
    def __init__(self, name: str):
        self.name = name


class _FakeCnnSession:
    def get_inputs(self):
        return [_FakeInput("input")]

    def run(self, _outputs, feed):
        batch = feed["input"]
        # First item OCCUPIED, second item ambiguous -> UNKNOWN.
        logits = np.array([[0.1, 3.0], [1.0, 1.02]], dtype=np.float32)[: len(batch)]
        return [logits]


class _FakeDetectorSession:
    def get_inputs(self):
        return [_FakeInput("images")]

    def run(self, _outputs, _feed):
        # Build (1, 8400, 85) with one confident car (class 2) over bay A in 640x480 scaled to 640x640.
        out = np.zeros((1, 8400, 85), dtype=np.float32)
        out[0, :, 2:4] = -5.0  # small boxes elsewhere
        # Grid cell (0, 0) at stride 8: center=(160, 240), size=(150, 240)
        # In raw output before exp/stride: cx_off = 160/8 - 0 = 20, cy_off = 240/8 - 0 = 30
        out[0, 0, 0] = 20.0
        out[0, 0, 1] = 30.0
        out[0, 0, 2] = float(np.log(150.0 / 8.0))
        out[0, 0, 3] = float(np.log(240.0 / 8.0))
        out[0, 0, 4] = 0.95  # objectness
        out[0, 0, 5 + 2] = 0.92  # car
        return [out]


class AdapterTest(unittest.TestCase):
    def test_cnn_patch_softmax_and_abstain(self):
        rng = np.random.default_rng(7)
        frame = rng.integers(40, 200, (480, 640, 3), dtype=np.uint8)
        # Make bay B uniform black so visibility check rejects it, OR keep both visible to test ambiguous logits.
        crop = Crop(SPACES[0], 640, 480)
        patch_chw = extract_bay_patch(frame, crop, input_size=128)
        self.assertEqual(patch_chw.shape, (3, 128, 128))
        probs = softmax_probs(np.array([[0.0, 2.0]], dtype=np.float32))
        self.assertGreater(probs[0, 1], 0.85)

        with TemporaryDirectory() as tmp:
            onnx_path = Path(tmp) / "cnn.onnx"
            onnx_path.write_bytes(b"placeholder")
            onnx_path.with_suffix(".json").write_text(
                json.dumps({"inputSize": 128, "abstainMargin": 0.08}), encoding="utf-8"
            )
            with patch("backend.cnn.ort.InferenceSession", return_value=_FakeCnnSession()):
                adapter = CnnCropAdapter(onnx_path)
                res = adapter.observe_frame(frame, SPACES)
                self.assertEqual(res["A"].state, "OCCUPIED")
                self.assertEqual(res["B"].state, "UNKNOWN")
                self.assertEqual(res["B"].reason, "ambiguous_class")
                # Uniform dark frame triggers poor_visibility without invoking ONNX.
                dark = np.zeros((480, 640, 3), dtype=np.uint8)
                res_dark = adapter.observe_frame(dark, SPACES)
                self.assertEqual(res_dark["A"].reason, "poor_visibility")

    def test_detector_preprocess_nms_and_overlap(self):
        rng = np.random.default_rng(11)
        frame = rng.integers(40, 200, (480, 640, 3), dtype=np.uint8)
        tensor, ratio = _preprocess(frame, (640, 640))
        self.assertEqual(tensor.shape, (1, 3, 640, 640))
        self.assertAlmostEqual(ratio, 1.0)
        decoded = _decode_outputs(np.zeros((1, 8400, 85), dtype=np.float32), (640, 640))
        self.assertEqual(decoded.shape, (8400, 85))
        keep = _nms(
            np.array([[10, 10, 50, 50], [12, 12, 52, 52], [200, 200, 250, 250]], dtype=np.float32),
            np.array([0.9, 0.8, 0.7], dtype=np.float32),
            0.45,
        )
        self.assertEqual(keep, [0, 2])

        with TemporaryDirectory() as tmp:
            onnx_path = Path(tmp) / "yolox.onnx"
            onnx_path.write_bytes(b"placeholder")
            with patch("backend.detector.ort.InferenceSession", return_value=_FakeDetectorSession()):
                adapter = DetectorYoloxAdapter(onnx_path)
                res = adapter.observe_frame(frame, SPACES)
                self.assertEqual(res["A"].state, "OCCUPIED")
                self.assertEqual(res["A"].reason, "vehicle_overlap")
                self.assertEqual(res["B"].state, "FREE")
                self.assertEqual(res["B"].reason, "no_vehicle_overlap")
                dark = np.zeros((480, 640, 3), dtype=np.uint8)
                self.assertEqual(adapter.observe_frame(dark, SPACES)["A"].reason, "poor_visibility")

    def test_model_registry_loads_cnn_and_detector_with_sha256_pins(self):
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            cnn_bytes = b"dummy-cnn-onnx"
            det_bytes = b"dummy-det-onnx"
            (folder / "cnn.onnx").write_bytes(cnn_bytes)
            (folder / "det.onnx").write_bytes(det_bytes)
            manifest = folder / "manifest.json"
            manifest.write_text(
                json.dumps(
                    {
                        "models": [
                            {
                                "modelId": "cnn-mobilenetv3-v1",
                                "kind": "cnn",
                                "filename": "cnn.onnx",
                                "sha256": hashlib.sha256(cnn_bytes).hexdigest(),
                            },
                            {
                                "modelId": "detector-yolox-v1",
                                "kind": "detector",
                                "filename": "det.onnx",
                                "sha256": hashlib.sha256(det_bytes).hexdigest(),
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            with (
                patch("backend.cnn.ort.InferenceSession", return_value=_FakeCnnSession()),
                patch("backend.detector.ort.InferenceSession", return_value=_FakeDetectorSession()),
            ):
                reg = ModelRegistry.from_manifest(manifest, folder, strict=True)
                self.assertEqual(
                    set(reg.model_ids()), {"reference-v1", "cnn-mobilenetv3-v1", "detector-yolox-v1"}
                )
            (folder / "cnn.onnx").write_bytes(b"tampered")
            with self.assertRaisesRegex(ModelVerificationError, "unverified_artifact"):
                ModelRegistry.from_manifest(manifest, folder, strict=True)


if __name__ == "__main__":
    unittest.main()
