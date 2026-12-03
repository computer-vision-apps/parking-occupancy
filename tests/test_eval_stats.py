"""Evaluation statistics: exact denominators and uncertainty that respects correlated images."""

import pytest

from backend.vision import STATES
from tools.eval_stats import summarize, views

OCC, FREE, UNK = (STATES.index(name) for name in ("OCCUPIED", "FREE", "UNKNOWN"))


def record(lot: str, date: str, *, weather: str = "Sunny", tp=0, fp=0, fn_free=0, tn=0, unknown_occ=0, bays=None):
    matrix = [[0] * 3 for _ in range(3)]  # rows actual, columns predicted, in STATES order
    matrix[OCC][OCC], matrix[FREE][OCC], matrix[OCC][FREE], matrix[FREE][FREE], matrix[OCC][UNK] = tp, fp, fn_free, tn, unknown_occ
    total = tp + fp + fn_free + tn + unknown_occ
    return {"lot": lot, "weather": weather, "date": date, "image": f"{lot}/{date}/{tp}{fp}{fn_free}{tn}.jpg",
            "bays": bays or total, "ms": 10.0, "confusion": matrix}


def test_summary_reports_every_denominator_behind_each_rate():
    rows = [record("A", "d1", tp=8, fp=1, fn_free=1, tn=4, unknown_occ=1), record("A", "d2", tp=10, tn=5)]
    s = summarize(rows, resamples=50)
    assert (s["images"], s["days"], s["baysTotal"]) == (2, 2, 30)
    assert (s["trueOccupiedCount"], s["falseVacancyCount"], s["unknownCount"]) == (20, 1, 1)
    assert s["precision"] == pytest.approx(18 / 19, abs=1e-4)
    assert s["recall"] == pytest.approx(18 / 20, abs=1e-4)
    assert s["falseVacancyRate"] == pytest.approx(1 / 20, abs=1e-4)
    assert s["unknownRate"] == pytest.approx(1 / 30, abs=1e-4)


def test_interval_is_reproducible_and_brackets_the_estimate():
    rows = [record("A", f"d{i}", tp=9 + (i % 2), fp=i % 3, fn_free=i % 2, tn=5) for i in range(12)]
    first, second = summarize(rows, resamples=400), summarize(rows, resamples=400)
    assert first["intervals"] == second["intervals"]
    low, high = first["intervals"]["f1"]
    assert low <= first["f1"] <= high and high - low > 0


def test_images_from_one_day_count_as_one_cluster():
    same_day = [record("A", "d1", tp=9, fn_free=i % 2, tn=3) for i in range(40)]
    many_days = [record("A", f"d{i}", tp=9, fn_free=i % 2, tn=3) for i in range(40)]
    one, many = summarize(same_day, resamples=300), summarize(many_days, resamples=300)
    assert (one["clusters"], many["clusters"]) == (1, 40)
    assert one["intervals"]["falseVacancyRate"][0] == one["intervals"]["falseVacancyRate"][1]
    assert many["intervals"]["falseVacancyRate"][0] < many["intervals"]["falseVacancyRate"][1]


def test_identical_clusters_give_a_degenerate_interval():
    rows = [record("A", f"d{i}", tp=9, fp=1, fn_free=1, tn=4) for i in range(6)]
    low, high = summarize(rows, resamples=100)["intervals"]["f1"]
    assert low == high


def test_held_out_lot_view_is_separate_from_the_pooled_view():
    rows = [record("TRAIN1", "d1", tp=10, tn=5), record("TRAIN1", "d2", tp=10, tn=5),
            record("HELD", "d3", tp=2, fn_free=8, tn=5), record("HELD", "d4", tp=3, fn_free=7, tn=5)]
    result = views(rows, train_lots=["TRAIN1"], resamples=50)
    assert result["overall"]["images"] == 4
    assert result["inDomain"]["images"] == 2 and result["inDomain"]["falseVacancyCount"] == 0
    assert result["crossLot"]["images"] == 2 and result["crossLot"]["falseVacancyCount"] == 15
    assert set(result["byLot"]) == {"TRAIN1", "HELD"}
    assert result["overall"]["falseVacancyRate"] < result["crossLot"]["falseVacancyRate"]
    assert result["crossLot"]["days"] == 2


def test_latency_summary_reports_percentiles_and_cost_per_bay():
    from tools.measure_latency import latency_summary

    summary = latency_summary([(10.0, 5), (20.0, 5), (30.0, 10)])
    assert summary == {"images": 3, "p50Ms": 20.0, "p95Ms": 29.0, "medianBays": 5, "msPerBay": 3.0}
