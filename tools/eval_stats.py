"""Summaries and uncertainty for per-image evaluation records.

A record holds one image's 3x3 confusion counts (rows: true state, columns: estimate, in STATES order).
Bays in one image, and images from one camera on one day, are strongly correlated: cars stay parked between
frames. Intervals therefore resample whole lot-days, not images or bays.
"""

from collections.abc import Iterable, Sequence

import numpy as np

from backend.vision import STATES

OCC, FREE, UNK = (STATES.index(name) for name in ("OCCUPIED", "FREE", "UNKNOWN"))
METRICS = ("precision", "recall", "f1", "falseVacancyRate", "unknownRate")
INTERVAL_METHOD = "bootstrap over lot-days, 95% percentile interval"


def _cluster(record: dict) -> tuple[str, str]:
    return (record["lot"], record["date"])


def _metrics(matrix: np.ndarray) -> dict[str, np.ndarray]:
    """Metrics for confusion matrices of shape (..., 3, 3); every division guards an empty denominator."""
    tp = matrix[..., OCC, OCC]
    fp = matrix[..., FREE, OCC] + matrix[..., UNK, OCC]
    true_occupied = matrix[..., OCC, :].sum(axis=-1)
    total = matrix.sum(axis=(-2, -1))
    precision = np.where(tp + fp > 0, tp / np.maximum(tp + fp, 1), 0.0)
    recall = np.where(true_occupied > 0, tp / np.maximum(true_occupied, 1), 0.0)
    f1 = np.where(precision + recall > 0, 2 * precision * recall / np.maximum(precision + recall, 1e-12), 0.0)
    return {
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "falseVacancyRate": np.where(true_occupied > 0, matrix[..., OCC, FREE] / np.maximum(true_occupied, 1), 0.0),
        "unknownRate": np.where(total > 0, matrix[..., :, UNK].sum(axis=-1) / np.maximum(total, 1), 0.0),
    }


def _intervals(records: Sequence[dict], resamples: int, seed: int) -> dict[str, list[float]]:
    groups: dict[tuple[str, str], np.ndarray] = {}
    for item in records:
        groups[_cluster(item)] = groups.get(_cluster(item), 0) + np.array(item["confusion"], dtype=np.int64)
    per_cluster = np.stack(list(groups.values()))
    picks = np.random.default_rng(seed).integers(0, len(per_cluster), size=(resamples, len(per_cluster)))
    drawn = _metrics(per_cluster[picks].sum(axis=1))
    return {
        name: [round(float(np.percentile(values, 2.5)), 4), round(float(np.percentile(values, 97.5)), 4)]
        for name, values in drawn.items()
    }


def summarize(records: Sequence[dict], *, resamples: int = 2000, seed: int = 20261203) -> dict:
    if not records:
        raise ValueError("no_records")
    matrix = np.asarray([item["confusion"] for item in records], dtype=np.int64).sum(axis=0)
    point = {name: float(value) for name, value in _metrics(matrix).items()}
    latencies = [item["ms"] for item in records]
    clusters = {_cluster(item) for item in records}
    true_occupied = int(matrix[OCC].sum())
    return {
        "images": len(records),
        "days": len(clusters),
        "clusters": len(clusters),
        "baysTotal": int(matrix.sum()),
        "medianBaysPerImage": int(np.median([item["bays"] for item in records])),
        "precision": round(point["precision"], 4),
        "recall": round(point["recall"], 4),
        "f1": round(point["f1"], 4),
        "falseVacancyRate": round(point["falseVacancyRate"], 4),
        "falseVacancyCount": int(matrix[OCC, FREE]),
        "trueOccupiedCount": true_occupied,
        "unknownRate": round(point["unknownRate"], 4),
        "unknownCount": int(matrix[:, UNK].sum()),
        "confusion": {a: {p: int(matrix[i, j]) for j, p in enumerate(STATES)} for i, a in enumerate(STATES)},
        "p50Ms": round(float(np.percentile(latencies, 50)), 2),
        "p95Ms": round(float(np.percentile(latencies, 95)), 2),
        "intervals": _intervals(records, resamples, seed),
        "intervalMethod": f"{INTERVAL_METHOD}, {resamples} resamples, seed {seed}",
    }


def _only(records: Iterable[dict], **match: str) -> list[dict]:
    return [r for r in records if all(r[key] == value for key, value in match.items())]


def views(records: Sequence[dict], *, train_lots: Sequence[str], resamples: int = 2000) -> dict:
    """The pooled score, the held-out-lot score and the breakdowns that explain them."""
    held_out = [r for r in records if r["lot"] not in train_lots]
    in_domain = [r for r in records if r["lot"] in train_lots]
    lots = sorted({r["lot"] for r in records})
    weathers = ("Sunny", "Cloudy", "Rainy")

    def summary(rows: list[dict]) -> dict | None:
        return summarize(rows, resamples=resamples) if rows else None

    return {
        "overall": summarize(records, resamples=resamples),
        "inDomain": summary(in_domain),
        "crossLot": summary(held_out),
        "byLot": {lot: summary(_only(records, lot=lot)) for lot in lots},
        "byWeather": {w: summary(_only(records, weather=w)) for w in weathers if _only(records, weather=w)},
        "heldOutByWeather": {w: summary(_only(held_out, weather=w)) for w in weathers if _only(held_out, weather=w)},
    }
