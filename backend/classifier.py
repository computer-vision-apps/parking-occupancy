"""CPU classical crop-feature classifier backed by a versioned JSON artifact."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from backend.vision import Crop, Observation, Space, State, check_visibility

CLASSIFIER = "classical-crop-v1"


def features(image: np.ndarray, mask: np.ndarray) -> np.ndarray:
    """Extract 5 brightness-normalized morphology, intensity, and chroma features."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    gray_pixels = gray[mask]
    median = max(14.0, float(np.median(gray_pixels)))
    edge = cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))[mask] / median
    intensity = gray_pixels / median
    value = image.astype(np.int16)
    chroma = (value.max(axis=2) - value.min(axis=2))[mask] / median
    return np.array(
        [
            np.mean(edge > 0.22),
            np.mean(edge > 0.5),
            np.mean(intensity < 0.72),
            np.mean(intensity > 1.3),
            np.mean(chroma > 0.26),
        ],
        dtype=np.float32,
    )


@dataclass(frozen=True)
class ClassicalArtifact:
    model_id: str
    free_prototypes: np.ndarray
    occupied_prototypes: np.ndarray
    feature_mean: np.ndarray
    feature_scale: np.ndarray
    max_distance: float = 0.27
    min_margin: float = 0.018

    @classmethod
    def from_dict(cls, payload: dict) -> "ClassicalArtifact":
        free = np.asarray(payload["freePrototypes"], dtype=np.float32)
        occupied = np.asarray(payload["occupiedPrototypes"], dtype=np.float32)
        if free.ndim != 2 or occupied.ndim != 2 or free.shape[1] != 5 or occupied.shape[1] != 5:
            raise ValueError("invalid_classical_artifact")
        if len(free) == 0 or len(occupied) == 0:
            raise ValueError("invalid_classical_artifact")
        mean = np.asarray(payload.get("featureMean", [0.0] * 5), dtype=np.float32)
        scale = np.asarray(payload.get("featureScale", [1.0] * 5), dtype=np.float32)
        scale = np.where(scale == 0.0, 1.0, scale)
        return cls(
            model_id=str(payload.get("modelId", CLASSIFIER)),
            free_prototypes=free,
            occupied_prototypes=occupied,
            feature_mean=mean,
            feature_scale=scale,
            max_distance=float(payload.get("maxDistance", 0.27)),
            min_margin=float(payload.get("minMargin", 0.018)),
        )

    @classmethod
    def from_path(cls, path: Path) -> "ClassicalArtifact":
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))


class ClassicalCropAdapter:
    """Nearest-prototype crop classifier loaded from a verified artifact."""

    def __init__(self, artifact: ClassicalArtifact):
        self.artifact = artifact
        self.model_id = artifact.model_id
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

    def observe_crop(self, crop: Crop, frame: np.ndarray) -> Observation:
        image = frame[crop.region]
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)[crop.mask]
        if not check_visibility(gray, dark_threshold=14):
            return Observation("UNKNOWN", None, "poor_visibility")
        raw_vec = features(image, crop.mask)
        vector = (raw_vec - self.artifact.feature_mean) / self.artifact.feature_scale
        free = float(np.linalg.norm(self.artifact.free_prototypes - vector, axis=1).min())
        occupied = float(np.linalg.norm(self.artifact.occupied_prototypes - vector, axis=1).min())
        closest = min(free, occupied)
        margin = abs(free - occupied)
        if closest > self.artifact.max_distance or margin < self.artifact.min_margin:
            return Observation("UNKNOWN", None, "ambiguous_class")
        state: State = "FREE" if free < occupied else "OCCUPIED"
        denom = 2.0 * max(1e-6, free + occupied)
        confidence = min(1.0, 0.5 + margin / denom)
        return Observation(state, round(confidence, 3), "crop_features")

    def observe_frame(
        self, frame: np.ndarray, spaces: Sequence[Space], *, reference: np.ndarray | None = None
    ) -> dict[str, Observation]:
        del reference
        height, width = int(frame.shape[0]), int(frame.shape[1])
        return {
            space.spaceId: self.observe_crop(self._crop(space, width, height), frame)
            for space in spaces
        }
