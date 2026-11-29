"""CPU nearest-exemplar crop classifier trained only on development scenes."""

from functools import lru_cache

import cv2
import numpy as np

from backend.fixture import DEVELOPMENT, FRAMES, background, calibration, render, truth
from backend.vision import Crop, Observation, Space, State

CLASSIFIER = "crop-exemplars-v1"


def features(image: np.ndarray, mask: np.ndarray) -> np.ndarray:
    # Normalize brightness relative to the crop median before measuring structure.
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


@lru_cache(maxsize=1)
def exemplars() -> tuple[np.ndarray, np.ndarray]:
    buckets: dict[str, list[np.ndarray]] = {"FREE": [], "OCCUPIED": []}
    for scene in DEVELOPMENT:
        reference = background(scene)
        crops = [Crop(Space.model_validate(space), reference) for space in calibration(scene)]
        for index in (0, 13, FRAMES - 1):
            frame = render(scene, index, reference)
            for crop, label in zip(crops, truth(scene, index)):
                buckets[label].append(features(frame[crop.region], crop.mask))
    return np.stack(buckets["FREE"]), np.stack(buckets["OCCUPIED"])


def observe(crop: Crop, frame: np.ndarray) -> Observation:
    image = frame[crop.region]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)[crop.mask]
    if np.std(gray) < 2 or np.mean(gray < 14) > 0.95 or np.mean(gray > 238) > 0.85:
        return Observation("UNKNOWN", None, "poor_visibility")
    vector = features(image, crop.mask)
    free, occupied = (float(np.linalg.norm(samples - vector, axis=1).min()) for samples in exemplars())
    closest = min(free, occupied)
    margin = abs(free - occupied)
    if closest > 0.27 or margin < 0.018:
        return Observation("UNKNOWN", None, "ambiguous_class")
    state: State = "FREE" if free < occupied else "OCCUPIED"
    confidence = min(1.0, 0.5 + margin / (2 * (free + occupied)))
    return Observation(state, round(confidence, 3), "crop_features")
