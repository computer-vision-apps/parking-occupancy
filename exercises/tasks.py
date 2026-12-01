"""Practice stubs for parking geometry, temporal smoothing, and evaluation metrics.

Implement each function or class method cleanly using pure Python and/or NumPy.
Run the exercise test suite with: pytest -m exercise
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence


def point_in_polygon(
    point: tuple[float, float],
    polygon: Sequence[tuple[float, float]],
) -> bool:
    """Return True if point (x, y) lies inside or on the boundary of a simple polygon."""
    raise NotImplementedError("Implement ray-casting or winding-number check")


def is_convex_non_self_intersecting(
    polygon: Sequence[tuple[float, float]],
) -> bool:
    """Return True if polygon has >= 3 vertices, non-zero area, strict/non-reflex convexity, and no crossing edges."""
    raise NotImplementedError("Implement convexity and edge-intersection verification")


def box_polygon_coverage(
    box_xyxy: tuple[float, float, float, float],
    polygon_px: Sequence[tuple[float, float]],
) -> float:
    """Return fraction in [0, 1] of polygon area covered by bounding box (x1, y1, x2, y2)."""
    raise NotImplementedError("Implement area(box ∩ polygon) / area(polygon)")


class StateSmoother:
    """Emit stabilized bay states only after n consecutive identical non-UNKNOWN observations."""

    def __init__(self, required_samples: int = 3) -> None:
        self.required_samples = required_samples

    def update(self, raw_state: str) -> str:
        """Accept 'OCCUPIED', 'FREE', or 'UNKNOWN' and return the stabilized state."""
        raise NotImplementedError("Implement N-sample consecutive-reading temporal smoother")


def false_vacancy_rate(confusion: Mapping[str, Mapping[str, int]]) -> float:
    """Compute false-vacancy rate = pred(FREE | truth=OCCUPIED) / total true OCCUPIED."""
    raise NotImplementedError("Compute false-vacancy ratio safely (returning 0.0 when denominator is 0)")
