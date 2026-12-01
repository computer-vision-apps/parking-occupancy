"""Test suite for self-guided exercises (excluded from default pytest & CI runs)."""

import pytest

from exercises.tasks import (
    StateSmoother,
    box_polygon_coverage,
    false_vacancy_rate,
    is_convex_non_self_intersecting,
    point_in_polygon,
)

pytestmark = pytest.mark.exercise


def test_point_in_polygon():
    square = [(0.1, 0.1), (0.5, 0.1), (0.5, 0.5), (0.1, 0.5)]
    assert point_in_polygon((0.3, 0.3), square) is True
    assert point_in_polygon((0.8, 0.8), square) is False
    assert point_in_polygon((0.1, 0.3), square) is True


def test_is_convex_non_self_intersecting():
    convex_quad = [(0.1, 0.1), (0.4, 0.12), (0.45, 0.5), (0.08, 0.45)]
    concave_arrow = [(0.0, 0.0), (1.0, 0.0), (0.4, 0.4), (0.0, 1.0)]
    bowtie = [(0.0, 0.0), (1.0, 1.0), (1.0, 0.0), (0.0, 1.0)]
    degenerate = [(0.0, 0.0), (0.5, 0.0), (1.0, 0.0)]

    assert is_convex_non_self_intersecting(convex_quad) is True
    assert is_convex_non_self_intersecting(concave_arrow) is False
    assert is_convex_non_self_intersecting(bowtie) is False
    assert is_convex_non_self_intersecting(degenerate) is False


def test_box_polygon_coverage():
    bay = [(100.0, 100.0), (200.0, 100.0), (200.0, 200.0), (100.0, 200.0)]
    assert box_polygon_coverage((100.0, 100.0, 200.0, 200.0), bay) == pytest.approx(1.0, abs=0.02)
    assert box_polygon_coverage((150.0, 100.0, 250.0, 200.0), bay) == pytest.approx(0.5, abs=0.03)
    assert box_polygon_coverage((300.0, 300.0, 400.0, 400.0), bay) == pytest.approx(0.0, abs=0.01)


def test_state_smoother():
    smoother = StateSmoother(required_samples=3)
    assert smoother.update("FREE") == "UNKNOWN"
    assert smoother.update("FREE") == "UNKNOWN"
    assert smoother.update("FREE") == "FREE"
    # Single glitch does not flip stabilized state
    assert smoother.update("OCCUPIED") == "FREE"
    assert smoother.update("FREE") == "FREE"
    # Three consecutive readings stabilize transition
    assert smoother.update("OCCUPIED") == "FREE"
    assert smoother.update("OCCUPIED") == "FREE"
    assert smoother.update("OCCUPIED") == "OCCUPIED"
    # Direct unknown reading propagates after streak or resets appropriately
    assert smoother.update("UNKNOWN") in ("OCCUPIED", "UNKNOWN")


def test_false_vacancy_rate():
    cm = {
        "OCCUPIED": {"OCCUPIED": 90, "FREE": 7, "UNKNOWN": 3},
        "FREE": {"OCCUPIED": 2, "FREE": 98, "UNKNOWN": 0},
        "UNKNOWN": {"OCCUPIED": 0, "FREE": 0, "UNKNOWN": 0},
    }
    assert false_vacancy_rate(cm) == pytest.approx(0.07)
    empty = {s: {k: 0 for k in ("OCCUPIED", "FREE", "UNKNOWN")} for s in ("OCCUPIED", "FREE", "UNKNOWN")}
    assert false_vacancy_rate(empty) == 0.0
