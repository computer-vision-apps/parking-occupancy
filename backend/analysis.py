"""Replay the same pixels through either algorithm and evaluate bay decisions."""

from dataclasses import asdict, dataclass
from time import perf_counter_ns

import numpy as np

from backend import classifier
from backend.fixture import BAYS, FPS, FRAMES, Scene, background, calibration, truth
from backend.vision import BASELINE, STATES, Crop, Observation, Smoother, Space, State

MODELS = (BASELINE, classifier.CLASSIFIER)


@dataclass
class Replay:
    raw: list[dict[str, Observation]]
    smooth: list[dict[str, Observation]]
    frame_ms: list[float]

    def events(self) -> list[dict]:
        events = []
        last: dict[str, State] = {}
        for index, row in enumerate(self.smooth):
            for bay, reading in row.items():
                if last.get(bay) != reading.state:
                    events.append({"frame": index, "seconds": index / FPS, "spaceId": bay, **asdict(reading)})
                    last[bay] = reading.state
        return events


def replay(scene: Scene, spaces: list[Space], frames: np.ndarray, model: str) -> Replay:
    if model not in MODELS:
        raise ValueError("unknown_model")
    reference = background(scene)
    crops = {space.spaceId: Crop(space, reference) for space in spaces}
    smoothers = {bay: Smoother() for bay in crops}
    result = Replay([], [], [])
    for frame in frames:
        start = perf_counter_ns()
        raw = {
            bay: crop.observe(frame) if model == BASELINE else classifier.observe(crop, frame)
            for bay, crop in crops.items()
        }
        smoothed = {bay: smoothers[bay].update(reading) for bay, reading in raw.items()}
        result.frame_ms.append((perf_counter_ns() - start) / 1e6)
        result.raw.append(raw)
        result.smooth.append(smoothed)
    return result


def delays(labels: list[tuple[str, ...]], predicted: list[dict[str, Observation]]) -> dict:
    result: dict[str, list] = {"arrival": [], "departure": []}
    for col, bay in enumerate(BAYS):
        values = [row[col] for row in labels]
        changes = [i for i in range(1, len(values)) if values[i - 1] != values[i]]
        for start, end in zip(changes, changes[1:] + [len(values)]):
            if {"FREE", "OCCUPIED"} != {values[start - 1], values[start]}:
                continue
            target = values[start]
            # Attribute a transition only if the model enters the target during that truth phase.
            match = next(
                (
                    i
                    for i in range(start, end)
                    if predicted[i][bay].state == target and predicted[i - 1][bay].state != target
                ),
                None,
            )
            result["arrival" if target == "OCCUPIED" else "departure"].append(
                {"spaceId": bay, "frame": start, "seconds": None if match is None else (match - start) / FPS}
            )
    return result


def score(scene: Scene, spaces: list[Space], run: Replay) -> dict:
    if {s.spaceId: s.polygon for s in spaces} != {s["spaceId"]: s["polygon"] for s in calibration(scene)}:
        return {"available": False, "reason": "calibration_differs"}
    labels = [truth(scene, i) for i in range(FRAMES)]
    matrix = {actual: dict.fromkeys(STATES, 0) for actual in STATES}
    failures = []
    for i, row in enumerate(run.smooth):
        for expected, bay in zip(labels[i], BAYS):
            reading = row[bay]
            matrix[expected][reading.state] += 1
            if expected != reading.state:
                failures.append({"frame": i, "spaceId": bay, "expected": expected, **asdict(reading)})
    total = FRAMES * len(BAYS)
    true_occupied = sum(matrix["OCCUPIED"].values())
    predicted_occupied = sum(matrix[actual]["OCCUPIED"] for actual in STATES)
    tp = matrix["OCCUPIED"]["OCCUPIED"]
    return {
        "available": True,
        "condition": scene.condition,
        "samples": total,
        "confusion": matrix,
        "falseVacancy": {"count": matrix["OCCUPIED"]["FREE"], "denominator": true_occupied},
        "unknownCoverage": {"count": sum(row["UNKNOWN"] for row in matrix.values()), "denominator": total},
        "occupiedPrecision": {"count": tp, "denominator": predicted_occupied},
        "occupiedRecall": {"count": tp, "denominator": true_occupied},
        "rawDelay": delays(labels, run.raw),
        "smoothedDelay": delays(labels, run.smooth),
        "failures": failures,
    }
