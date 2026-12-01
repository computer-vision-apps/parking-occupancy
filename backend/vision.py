"""Resolution-independent parking geometry, occupancy adapter interface, and smoothing."""

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations, pairwise
from typing import Literal, Protocol

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, ValidationInfo, model_validator

State = Literal["OCCUPIED", "FREE", "UNKNOWN"]
STATES: tuple[State, ...] = ("OCCUPIED", "FREE", "UNKNOWN")
BASELINE = "reference-v1"
SMOOTH_SAMPLES = 3
MIN_POLYGON_AREA = 0.0002
NORMALIZED_GRID = 10_000


def polygon_area(polygon: Sequence[Sequence[float]]) -> float:
    """Compute polygon area via the shoelace formula."""
    if len(polygon) < 3:
        return 0.0
    total = 0.0
    for (x1, y1), (x2, y2) in pairwise([*polygon, polygon[0]]):
        total += x1 * y2 - x2 * y1
    return abs(total) * 0.5


def point_in_polygon(point: tuple[float, float], polygon: Sequence[Sequence[float]]) -> bool:
    """Ray-casting point-in-polygon check (inclusive on edges via vertex/segment check)."""
    px, py = point
    if len(polygon) < 3:
        return False
    inside = False
    for (x1, y1), (x2, y2) in pairwise([*polygon, polygon[0]]):
        if min(x1, x2) <= px <= max(x1, x2) and min(y1, y2) <= py <= max(y1, y2):
            cross = (px - x1) * (y2 - y1) - (py - y1) * (x2 - x1)
            if abs(cross) <= 1e-9:
                return True
        if (y1 > py) != (y2 > py):
            x_intersect = (x2 - x1) * (py - y1) / (y2 - y1) + x1
            if px < x_intersect:
                inside = not inside
    return inside


def is_convex_simple_polygon(polygon: Sequence[Sequence[float]]) -> bool:
    """Verify 3..8 distinct vertices form a strict simple convex polygon with area >= MIN_POLYGON_AREA."""
    if len(polygon) < 3 or len(polygon) > 8:
        return False
    grid = np.rint(np.asarray(polygon, dtype=np.float64) * NORMALIZED_GRID).astype(np.int32)
    hull = cv2.convexHull(grid, returnPoints=False).ravel().tolist()
    size = len(grid)
    steps = {(end - start) % size for start, end in pairwise([*hull, hull[0]])}
    return len(hull) == size and steps in ({1}, {size - 1}) and polygon_area(polygon) >= MIN_POLYGON_AREA


def box_polygon_coverage(box_xyxy: Sequence[float], polygon_pixels: np.ndarray) -> float:
    """Return fraction of the convex bay polygon covered by box [x1, y1, x2, y2]."""
    x1, y1, x2, y2 = (float(v) for v in box_xyxy[:4])
    if x2 <= x1 or y2 <= y1:
        return 0.0
    poly_f32 = cv2.convexHull(polygon_pixels.astype(np.float32))
    poly_area = float(cv2.contourArea(poly_f32))
    if poly_area <= 0.0:
        return 0.0
    rect = np.array([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], dtype=np.float32)
    inter_area, _ = cv2.intersectConvexConvex(poly_f32, rect)
    return float(max(0.0, min(1.0, inter_area / poly_area)))


class Space(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    spaceId: str = Field(pattern=r"^[A-Z0-9][A-Z0-9_-]{0,15}$")
    polygon: list[list[FiniteFloat]] = Field(min_length=3, max_length=8)

    @model_validator(mode="after")
    def validate_polygon(self, info: ValidationInfo) -> "Space":
        if any(len(point) != 2 or any(not 0 <= c <= 1 for c in point) for point in self.polygon):
            raise ValueError("invalid_polygon")
        if not is_convex_simple_polygon(self.polygon):
            raise ValueError("invalid_polygon")
        ctx = info.context or {}
        if "width" in ctx and "height" in ctx:
            _, interior = crop_region(self.pixels(int(ctx["width"]), int(ctx["height"])))
            if not interior.any():
                raise ValueError("invalid_polygon")
        return self

    def pixels(self, width: int, height: int) -> np.ndarray:
        return (
            np.rint(np.asarray(self.polygon, dtype=np.float64) * [width, height])
            .clip([0, 0], [width - 1, height - 1])
            .astype(np.int32)
        )


def validate_spaces(spaces: list[Space], width: int, height: int) -> None:
    if len({space.spaceId for space in spaces}) != len(spaces):
        raise ValueError("duplicate_space")
    contours: list[np.ndarray] = []
    for space in spaces:
        contour = space.pixels(width, height)
        _, interior = crop_region(contour)
        if cv2.contourArea(contour) < MIN_POLYGON_AREA * width * height or not interior.any():
            raise ValueError("invalid_polygon")
        contours.append(cv2.convexHull(contour).astype(np.float32))
    for first, second in combinations(contours, 2):
        area, _ = cv2.intersectConvexConvex(first, second)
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


def check_visibility(gray_pixels: np.ndarray, *, dark_threshold: int = 26) -> bool:
    if gray_pixels.size == 0:
        return False
    return not (
        float(np.std(gray_pixels)) < 2.0
        or float(np.mean(gray_pixels < dark_threshold)) > 0.95
        or float(np.mean(gray_pixels > 238)) > 0.85
    )


class Crop:
    def __init__(self, space: Space, width: int, height: int, reference: np.ndarray | None = None):
        self.polygon_pixels = space.pixels(width, height)
        self.region, self.mask = crop_region(self.polygon_pixels)
        self.reference = None if reference is None else reference[self.region][self.mask]

    def observe(self, frame: np.ndarray) -> Observation:
        if self.reference is None:
            return Observation("UNKNOWN", None, "reference_required")
        image = frame[self.region]
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)[self.mask]
        if not check_visibility(gray, dark_threshold=26):
            return Observation("UNKNOWN", None, "poor_visibility")
        difference = np.max(cv2.absdiff(image[self.mask], self.reference), axis=1)
        ratio = float(np.mean(difference > 32))
        if ratio >= 0.22:
            return Observation("OCCUPIED", round(min(1.0, 0.5 + ratio), 3), "foreground")
        if ratio <= 0.10:
            return Observation("FREE", round(1 - ratio, 3), "clear_reference")
        return Observation("UNKNOWN", None, "ambiguous_foreground")


class OccupancyAdapter(Protocol):
    model_id: str

    def observe_frame(
        self, frame: np.ndarray, spaces: Sequence[Space], *, reference: np.ndarray | None = None
    ) -> dict[str, Observation]: ...


class ReferenceAdapter:
    """Empty-lot reference subtraction baseline (requires an explicit reference frame)."""

    model_id = BASELINE

    def __init__(self) -> None:
        self._mask_cache: dict[tuple[int, int, str], tuple[tuple[slice, slice], np.ndarray]] = {}

    def _mask_for(self, space: Space, width: int, height: int) -> tuple[tuple[slice, slice], np.ndarray]:
        key = (width, height, f"{space.spaceId}:{space.polygon}")
        cached = self._mask_cache.get(key)
        if cached is None:
            cached = crop_region(space.pixels(width, height))
            if len(self._mask_cache) > 512:
                self._mask_cache.clear()
            self._mask_cache[key] = cached
        return cached

    def observe_frame(
        self, frame: np.ndarray, spaces: Sequence[Space], *, reference: np.ndarray | None = None
    ) -> dict[str, Observation]:
        if reference is None:
            return {space.spaceId: Observation("UNKNOWN", None, "reference_required") for space in spaces}
        height, width = int(frame.shape[0]), int(frame.shape[1])
        out: dict[str, Observation] = {}
        for space in spaces:
            region, mask = self._mask_for(space, width, height)
            image = frame[region]
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)[mask]
            if not check_visibility(gray, dark_threshold=26):
                out[space.spaceId] = Observation("UNKNOWN", None, "poor_visibility")
                continue
            ref_pixels = reference[region][mask]
            difference = np.max(cv2.absdiff(image[mask], ref_pixels), axis=1)
            ratio = float(np.mean(difference > 32))
            if ratio >= 0.22:
                out[space.spaceId] = Observation("OCCUPIED", round(min(1.0, 0.5 + ratio), 3), "foreground")
            elif ratio <= 0.10:
                out[space.spaceId] = Observation("FREE", round(1 - ratio, 3), "clear_reference")
            else:
                out[space.spaceId] = Observation("UNKNOWN", None, "ambiguous_foreground")
        return out
