"""ONNX Runtime CNN crop classifier adapter (no PyTorch dependency at serving time)."""

import json
from collections.abc import Sequence
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort

from backend.vision import Crop, Observation, Space, check_visibility

CNN_MODEL_ID = "cnn-mobilenetv3-v1"
IMAGENET_MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32).reshape(1, 3, 1, 1)
IMAGENET_STD = np.array([0.229, 0.224, 0.225], dtype=np.float32).reshape(1, 3, 1, 1)


def extract_bay_patch(frame: np.ndarray, crop: Crop, input_size: int = 128) -> np.ndarray:
    """Extract a bay crop, softly attenuating pixels outside the polygon, resized to RGB CHW."""
    patch = frame[crop.region].copy()
    outside = ~crop.mask
    if outside.any():
        patch[outside] = np.rint(patch[outside].astype(np.float32) * 0.25 + 114.0 * 0.75).astype(np.uint8)
    resized = cv2.resize(patch, (input_size, input_size), interpolation=cv2.INTER_LINEAR)
    rgb = cv2.cvtColor(resized, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    return np.transpose(rgb, (2, 0, 1))


def softmax_probs(logits: np.ndarray) -> np.ndarray:
    shifted = logits - np.max(logits, axis=1, keepdims=True)
    exp = np.exp(shifted)
    return exp / np.sum(exp, axis=1, keepdims=True)


class CnnCropAdapter:
    """Batched ONNX Runtime crop classifier for parking bay occupancy."""

    def __init__(
        self,
        onnx_path: Path,
        *,
        model_id: str = CNN_MODEL_ID,
        input_size: int = 128,
        abstain_margin: float = 0.08,
    ):
        self.model_id = model_id
        self.input_size = input_size
        self.abstain_margin = abstain_margin
        meta_path = onnx_path.with_suffix(".json")
        if meta_path.is_file():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            self.input_size = int(meta.get("inputSize", input_size))
            self.abstain_margin = float(meta.get("abstainMargin", abstain_margin))
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = 2
        opts.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(onnx_path), sess_options=opts, providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name
        self._crop_cache: dict[tuple[int, int, str], Crop] = {}

    def _crop(self, space: Space, width: int, height: int) -> Crop:
        key = (width, height, f"{space.spaceId}:{space.polygon}")
        cached = self._crop_cache.get(key)
        if cached is None:
            cached = Crop(space, width, height)
            if len(self._crop_cache) > 512:
                self._crop_cache.clear()
            self._crop_cache[key] = cached
        return cached

    def observe_frame(
        self, frame: np.ndarray, spaces: Sequence[Space], *, reference: np.ndarray | None = None
    ) -> dict[str, Observation]:
        del reference
        height, width = int(frame.shape[0]), int(frame.shape[1])
        observations: dict[str, Observation] = {}
        visible_ids: list[str] = []
        patches: list[np.ndarray] = []

        for space in spaces:
            crop = self._crop(space, width, height)
            gray = cv2.cvtColor(frame[crop.region], cv2.COLOR_BGR2GRAY)[crop.mask]
            if not check_visibility(gray, dark_threshold=14):
                observations[space.spaceId] = Observation("UNKNOWN", None, "poor_visibility")
                continue
            visible_ids.append(space.spaceId)
            patches.append(extract_bay_patch(frame, crop, self.input_size))

        if not patches:
            return observations

        batch = (np.stack(patches, axis=0) - IMAGENET_MEAN) / IMAGENET_STD
        logits = self.session.run(None, {self.input_name: batch.astype(np.float32)})[0]
        probs = softmax_probs(np.asarray(logits, dtype=np.float32))
        # Class index 0 = FREE, 1 = OCCUPIED.
        for bay_id, prob_pair in zip(visible_ids, probs):
            p_free, p_occ = float(prob_pair[0]), float(prob_pair[1])
            if abs(p_occ - p_free) < self.abstain_margin:
                observations[bay_id] = Observation("UNKNOWN", None, "ambiguous_class")
            elif p_occ >= p_free:
                observations[bay_id] = Observation("OCCUPIED", round(p_occ, 3), "cnn_classifier")
            else:
                observations[bay_id] = Observation("FREE", round(p_free, 3), "cnn_classifier")
        return observations
