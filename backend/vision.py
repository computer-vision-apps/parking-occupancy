"""Fixed-camera geometry, CPU pixel evidence and temporal state."""

from dataclasses import dataclass
from itertools import combinations, pairwise
from typing import Literal

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, model_validator

from backend.fixture import HEIGHT, WIDTH

State = Literal["OCCUPIED", "FREE", "UNKNOWN"]
STATES: tuple[State, ...] = ("OCCUPIED", "FREE", "UNKNOWN")
BASELINE = "reference-v1"
SMOOTH_SAMPLES = 3


class Space(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    spaceId: str = Field(pattern=r"^[A-Z][A-Z0-9-]{0,15}$")
    polygon: list[list[FiniteFloat]] = Field(min_length=3, max_length=8)

    @model_validator(mode="after")
    def validate_polygon(self) -> "Space":
        if any(len(point) != 2 or any(not 0 <= c <= 1 for c in point) for point in self.polygon):
            raise ValueError("invalid_polygon")
        contour = self.pixels()
        hull = cv2.convexHull(contour, returnPoints=False).ravel().tolist()
        size = len(contour)
        # Convexity alone is undefined for self-intersecting contours in OpenCV.
        steps = {(end - start) % size for start, end in pairwise([*hull, hull[0]])}
        if (
            len(hull) != size
            or steps not in ({1}, {size - 1})
            or cv2.contourArea(contour) < 0.005 * WIDTH * HEIGHT
        ):
            raise ValueError("invalid_polygon")
        _, interior = crop_region(contour)
        if not interior.any():
            raise ValueError("invalid_polygon")
        return self

    def pixels(self) -> np.ndarray:
        return (
            np.rint(np.asarray(self.polygon) * [WIDTH, HEIGHT])
            .clip([0, 0], [WIDTH - 1, HEIGHT - 1])
            .astype(np.int32)
        )


def validate_spaces(spaces: list[Space]) -> None:
    if len({space.spaceId for space in spaces}) != len(spaces):
        raise ValueError("duplicate_space")
    for first, second in combinations(spaces, 2):
        a, b = (cv2.convexHull(space.pixels()).astype(np.float32) for space in (first, second))
        area, _ = cv2.intersectConvexConvex(a, b)
        if area > 0:
            raise ValueError("overlapping_spaces")


@dataclass(frozen=True)
class Observation:
    state: State
    confidence: float | None
    reason: str


@dataclass
class Smoother:
    value: Observation = Observation("UNKNOWN", None, "unobserved")
    candidate: State = "UNKNOWN"
    count: int = 0

    def update(self, result: Observation) -> Observation:
        if result.state == "UNKNOWN" or result.state == self.value.state:
            self.value = result
            self.candidate, self.count = "UNKNOWN", 0
            return self.value
        if result.state == self.candidate:
            self.count += 1
        else:
            self.candidate, self.count = result.state, 1
        if self.count == SMOOTH_SAMPLES:
            self.value = result
            self.candidate, self.count = "UNKNOWN", 0
        elif self.value.state == "UNKNOWN":
            self.value = Observation("UNKNOWN", None, "smoothing")
        return self.value


def crop_region(polygon: np.ndarray) -> tuple[tuple[slice, slice], np.ndarray]:
    x, y, w, h = cv2.boundingRect(polygon)
    raster = np.zeros((h, w), np.uint8)
    cv2.fillConvexPoly(raster, polygon - [x, y], 1)
    interior = cv2.erode(raster, np.ones((5, 5), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0).astype(
        bool
    )
    return (slice(y, y + h), slice(x, x + w)), interior


class Crop:
    def __init__(self, space: Space, reference: np.ndarray):
        self.region, self.mask = crop_region(space.pixels())
        self.reference = reference[self.region][self.mask]

    def observe(self, frame: np.ndarray) -> Observation:
        image = frame[self.region]
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)[self.mask]
        if np.std(gray) < 2 or np.mean(gray < 26) > 0.95 or np.mean(gray > 238) > 0.85:
            return Observation("UNKNOWN", None, "poor_visibility")
        difference = np.max(cv2.absdiff(image[self.mask], self.reference), axis=1)
        ratio = float(np.mean(difference > 32))
        if ratio >= 0.22:
            return Observation("OCCUPIED", round(min(1.0, 0.5 + ratio), 3), "foreground")
        if ratio <= 0.10:
            return Observation("FREE", round(1 - ratio, 3), "clear_reference")
        return Observation("UNKNOWN", None, "ambiguous_foreground")
