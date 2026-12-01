"""Pure replay over decoded frames and evaluation scoring against labeled truth."""

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from time import perf_counter_ns, process_time

import numpy as np

from backend.vision import SMOOTH_SAMPLES, STATES, Observation, OccupancyAdapter, Smoother, Space, State


class CpuBudgetExceeded(Exception):
    """Raised when a single replay job exceeds its configured CPU budget."""


@dataclass
class Replay:
    raw: list[dict[str, Observation]]
    smooth: list[dict[str, Observation]]
    frame_ms: list[float]
    fps: float = 1.0

    def events(self) -> list[dict]:
        events = []
        last: dict[str, State] = {}
        for index, row in enumerate(self.smooth):
            for bay, reading in row.items():
                if last.get(bay) != reading.state:
                    events.append(
                        {
                            "frame": index,
                            "seconds": index / self.fps if self.fps > 0 else 0.0,
                            "spaceId": bay,
                            **asdict(reading),
                        }
                    )
                    last[bay] = reading.state
        return events


def replay(
    frames: Sequence[np.ndarray] | np.ndarray,
    spaces: Sequence[Space],
    adapter: OccupancyAdapter,
    *,
    fps: float = 1.0,
    reference: np.ndarray | None = None,
    cpu_budget_seconds: float | None = None,
) -> Replay:
    if len(frames) == 0:
        raise ValueError("empty_frames")
    use_smoother = len(frames) >= SMOOTH_SAMPLES
    smoothers = {space.spaceId: Smoother() for space in spaces}
    result = Replay([], [], [], fps=fps)
    cpu_start = process_time()
    for frame in frames:
        if cpu_budget_seconds is not None and (process_time() - cpu_start) > cpu_budget_seconds:
            raise CpuBudgetExceeded("job_cpu_limit")
        start = perf_counter_ns()
        raw = adapter.observe_frame(frame, spaces, reference=reference)
        smoothed = (
            {bay: smoothers[bay].update(reading) for bay, reading in raw.items()}
            if use_smoother
            else dict(raw)
        )
        result.frame_ms.append((perf_counter_ns() - start) / 1e6)
        result.raw.append(raw)
        result.smooth.append(smoothed)
    return result


def delays(
    labels: Sequence[Sequence[str]],
    predicted: Sequence[dict[str, Observation]],
    space_ids: Sequence[str],
    fps: float,
) -> dict[str, list[dict]]:
    result: dict[str, list[dict]] = {"arrival": [], "departure": []}
    if len(labels) < 2 or fps <= 0:
        return result
    for col, bay in enumerate(space_ids):
        values = [row[col] for row in labels]
        changes = [i for i in range(1, len(values)) if values[i - 1] != values[i]]
        for start, end in zip(changes, changes[1:] + [len(values)]):
            if {"FREE", "OCCUPIED"} != {values[start - 1], values[start]}:
                continue
            target = values[start]
            match = next(
                (
                    i
                    for i in range(start, end)
                    if predicted[i][bay].state == target and predicted[i - 1][bay].state != target
                ),
                None,
            )
            result["arrival" if target == "OCCUPIED" else "departure"].append(
                {"spaceId": bay, "frame": start, "seconds": None if match is None else (match - start) / fps}
            )
    return result


def score(
    labels: Sequence[Sequence[str]] | None,
    spaces: Sequence[Space],
    expected_spaces: Sequence[Space],
    run: Replay,
    *,
    fps: float = 1.0,
    condition: str = "custom",
) -> dict:
    if not labels or not expected_spaces:
        return {"available": False, "reason": "no_ground_truth"}
    if {s.spaceId: s.polygon for s in spaces} != {s.spaceId: s.polygon for s in expected_spaces}:
        return {"available": False, "reason": "calibration_differs"}
    if len(labels) != len(run.smooth):
        return {"available": False, "reason": "frame_count_mismatch"}
    space_ids = [s.spaceId for s in expected_spaces]
    matrix: dict[str, dict[str, int]] = {actual: dict.fromkeys(STATES, 0) for actual in STATES}
    failures = []
    for i, row in enumerate(run.smooth):
        for expected, bay in zip(labels[i], space_ids):
            reading = row[bay]
            matrix[expected][reading.state] += 1
            if expected != reading.state:
                failures.append({"frame": i, "spaceId": bay, "expected": expected, **asdict(reading)})
    total = len(labels) * len(space_ids)
    true_occupied = sum(matrix["OCCUPIED"].values())
    predicted_occupied = sum(matrix[actual]["OCCUPIED"] for actual in STATES)
    tp = matrix["OCCUPIED"]["OCCUPIED"]
    return {
        "available": True,
        "condition": condition,
        "samples": total,
        "confusion": matrix,
        "falseVacancy": {"count": matrix["OCCUPIED"]["FREE"], "denominator": true_occupied},
        "unknownCoverage": {"count": sum(row["UNKNOWN"] for row in matrix.values()), "denominator": total},
        "occupiedPrecision": {"count": tp, "denominator": predicted_occupied},
        "occupiedRecall": {"count": tp, "denominator": true_occupied},
        "rawDelay": delays(labels, run.raw, space_ids, fps),
        "smoothedDelay": delays(labels, run.smooth, space_ids, fps),
        "failures": failures,
    }
