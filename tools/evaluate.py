"""Evaluate the frozen model pair on the held-out synthetic scenes."""

import ctypes
import json
import platform
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter, process_time

import cv2
import numpy as np

from backend.analysis import MODELS, replay, score
from backend.fixture import EVALUATION, ROOT, build_clip, load_clip
from backend.vision import STATES, Space


def evaluate(output: Path) -> dict:
    cv2.setNumThreads(1)
    start_wall, start_cpu = perf_counter(), process_time()
    reports = {}
    for model in MODELS:
        all_ms = []
        by_condition = {}
        examples = []
        cold_ms = None
        for scene in EVALUATION:
            clip = build_clip(scene, output)
            source_hash, frames = load_clip(output / f"{scene.id}.pkv", clip["sha256"])
            spaces = [Space.model_validate(space) for space in clip["spaces"]]
            started = perf_counter()
            result = replay(scene, spaces, frames, model)
            evidence = score(scene, spaces, result)
            if cold_ms is None:
                cold_ms = round((perf_counter() - started) * 1000, 2)
            all_ms.extend(result.frame_ms[1:])  # Exclude first frame from each warm sample.
            by_condition.setdefault(scene.condition, []).append((scene.id, source_hash, evidence))
            issues = evidence["failures"]
            example = next((issue for issue in issues if issue["frame"] >= 15), None)
            if example is not None:
                examples.append({"clip": scene.id, **example})
        reports[model] = {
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
        "schemaVersion": 1,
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
    if platform.system() != "Windows":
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
    process = ctypes.c_void_p(-1)  # Current-process pseudo-handle.
    ok = ctypes.windll.psapi.GetProcessMemoryInfo(process, ctypes.byref(counters), counters.size)
    return round(counters.peak_working_set / 1048576, 1) if ok else None


def aggregate(clips: list[tuple]) -> dict:
    scores = [evidence for _, _, evidence in clips]
    matrix = {a: {b: sum(s["confusion"][a][b] for s in scores) for b in STATES} for a in STATES}
    result = {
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
    path = directory / "evaluation.json"
    path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for model, results in report["models"].items():
        print(model, "p50/p95", results["p50Ms"], results["p95Ms"], "ms")
        for name, data in results["conditions"].items():
            print(name, data["falseVacancy"], data["unknownCoverage"], data["smoothedDelay"])
    print(report["resources"])
    print(path.relative_to(ROOT))
