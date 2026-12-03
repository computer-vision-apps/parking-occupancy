"""Evaluate models on held-out synthetic regression scenes via standard MP4 input."""

import ctypes
import json
import platform
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter, process_time

import cv2
import numpy as np

from backend.analysis import replay, score
from backend.classifier import ClassicalArtifact, ClassicalCropAdapter, features
from backend.media import decode_video_file
from backend.vision import STATES, Crop, OccupancyAdapter, ReferenceAdapter, Space
from tools.fixture import (
    DEVELOPMENT,
    EVALUATION,
    FPS,
    FRAMES,
    ROOT,
    background,
    build_clip,
    calibration,
    render,
    truth,
)


def synthetic_classical_adapter() -> ClassicalCropAdapter:
    buckets: dict[str, list[list[float]]] = {"FREE": [], "OCCUPIED": []}
    for scene in DEVELOPMENT:
        ref = background(scene)
        spaces = [Space.model_validate(s) for s in calibration(scene)]
        crops = [Crop(s, int(ref.shape[1]), int(ref.shape[0])) for s in spaces]
        for index in (0, 13, FRAMES - 1):
            frame = render(scene, index, ref)
            for crop, label in zip(crops, truth(scene, index)):
                buckets[label].append(features(frame[crop.region], crop.mask).tolist())
    artifact = ClassicalArtifact.from_dict(
        {
            "modelId": "crop-exemplars-v1",
            "freePrototypes": buckets["FREE"],
            "occupiedPrototypes": buckets["OCCUPIED"],
        }
    )
    return ClassicalCropAdapter(artifact)


def evaluate(output: Path) -> dict:
    cv2.setNumThreads(1)
    start_wall, start_cpu = perf_counter(), process_time()
    adapters: list[OccupancyAdapter] = [ReferenceAdapter(), synthetic_classical_adapter()]
    reports = {}
    for adapter in adapters:
        all_ms = []
        by_condition: dict[str, list] = {}
        examples = []
        cold_ms = None
        for scene in EVALUATION:
            clip = build_clip(scene, output)
            decoded = decode_video_file(output / clip["mediaPath"])
            reference = background(scene)
            spaces = [Space.model_validate(space) for space in clip["suggestedSpaces"]]
            started = perf_counter()
            result = replay(decoded.frames, spaces, adapter, fps=FPS, reference=reference)
            evidence = score(
                [truth(scene, i) for i in range(FRAMES)],
                spaces,
                spaces,
                result,
                fps=FPS,
                condition=scene.condition,
            )
            if cold_ms is None:
                cold_ms = round((perf_counter() - started) * 1000, 2)
            all_ms.extend(result.frame_ms[1:])
            by_condition.setdefault(scene.condition, []).append((scene.id, decoded.source_hash, evidence))
            issues = evidence["failures"]
            example = next((issue for issue in issues if issue["frame"] >= 15), None)
            if example is not None:
                examples.append({"clip": scene.id, **example})
        reports[adapter.model_id] = {
            "clips": len(EVALUATION),
            "coldReplayMs": cold_ms,
            "warmFrames": len(all_ms),
            "p50Ms": round(float(np.percentile(all_ms, 50)), 3),
            "p95Ms": round(float(np.percentile(all_ms, 95)), 3),
            "computeFps": round(1000 / float(np.mean(all_ms)), 1),
            "conditions": {name: aggregate(clips) for name, clips in by_condition.items()},
            "examples": examples,
        }
    elapsed, cpu = perf_counter() - start_wall, process_time() - start_cpu
    return {
        "schemaVersion": 2,
        "dataset": "synthetic-regression",
        "python": platform.python_version(),
        "opencv": cv2.__version__,
        "numpy": np.__version__,
        "resources": {
            "elapsedSeconds": round(elapsed, 2),
            "cpuSeconds": round(cpu, 2),
            "averageLogicalCorePercent": round(100 * cpu / elapsed, 1),
            "peakWorkingSetMiB": peak_working_set(),
        },
        "models": reports,
    }


def peak_working_set() -> float | None:
    """Peak resident memory of this process in MiB, or None where the platform offers no counter."""
    if sys.platform == "win32":
        return _peak_working_set_windows()
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # Linux reports kibibytes; macOS reports bytes.
    return round(peak / (1048576 if sys.platform == "darwin" else 1024), 1)


def _peak_working_set_windows() -> float | None:
    if sys.platform != "win32":
        return None

    class ProcessMemoryCounters(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("page_faults", ctypes.c_uint32)] + [
            (field, ctypes.c_size_t)
            for field in (
                "peak_working_set",
                "working_set",
                "peak_paged_pool",
                "paged_pool",
                "peak_nonpaged_pool",
                "nonpaged_pool",
                "pagefile",
                "peak_pagefile",
            )
        ]

    counters = ProcessMemoryCounters()
    counters.size = ctypes.sizeof(counters)
    process = ctypes.c_void_p(-1)
    ok = ctypes.windll.psapi.GetProcessMemoryInfo(process, ctypes.byref(counters), counters.size)
    return round(counters.peak_working_set / 1048576, 1) if ok else None


def aggregate(clips: list[tuple]) -> dict:
    scores = [evidence for _, _, evidence in clips]
    matrix = {a: {b: sum(s["confusion"][a][b] for s in scores) for b in STATES} for a in STATES}
    result: dict = {
        "sources": {key: digest for key, digest, _ in clips},
        "confusion": matrix,
        "samples": sum(s["samples"] for s in scores),
    }
    for metric in ("falseVacancy", "unknownCoverage", "occupiedPrecision", "occupiedRecall"):
        result[metric] = {key: sum(s[metric][key] for s in scores) for key in ("count", "denominator")}
    for stage in ("rawDelay", "smoothedDelay"):
        result[stage] = {}
        for kind in ("arrival", "departure"):
            trials = [row["seconds"] for s in scores for row in s[stage][kind]]
            result[stage][kind] = {
                "delaysSeconds": [t for t in trials if t is not None],
                "missed": trials.count(None),
                "denominator": len(trials),
            }
    return result


if __name__ == "__main__":
    directory = ROOT / ".parking"
    directory.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=directory) as temporary:
        report = evaluate(Path(temporary))
    path = directory / "evaluation-synthetic.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for model, results in report["models"].items():
        print(model, "p50/p95", results["p50Ms"], results["p95Ms"], "ms")
        for name, data in results["conditions"].items():
            print(name, data["falseVacancy"], data["unknownCoverage"], data["smoothedDelay"])
    print(report["resources"])
    print(path.relative_to(ROOT))
