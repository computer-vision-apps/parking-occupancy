"""Measure per-image CPU latency of each model on a fixed, stated workload (run on an otherwise idle machine)."""

import argparse
import json
import os
import platform
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np
import onnxruntime as ort

from backend.layouts import parse_pklot_xml
from backend.models import ModelRegistry
from tools.evaluate_real import DATASETS_DIR, MANIFEST_PATH, MODELS_DIR, ROOT

OUT_PATH = ROOT / "assets" / "latency.json"
LOTS = ("UFPR04", "PUCPR")


def latency_summary(samples: list[tuple[float, int]]) -> dict:
    """`samples` holds (milliseconds, bays) per image."""
    ms = np.array([m for m, _ in samples])
    bays = np.array([b for _, b in samples])
    return {
        "images": len(samples),
        "p50Ms": round(float(np.percentile(ms, 50)), 1),
        "p95Ms": round(float(np.percentile(ms, 95)), 1),
        "medianBays": int(np.median(bays)),
        "msPerBay": round(float(ms.sum() / bays.sum()), 2),
    }


def pick_images(splits: dict, per_lot: int) -> list[dict]:
    pool = splits["splits"]["test_in_domain"] + splits["splits"]["test_cross_lot"]
    chosen: list[dict] = []
    for lot in LOTS:
        ordered = sorted((i for i in pool if i["lot"] == lot), key=lambda i: i["image"])
        picks = np.linspace(0, len(ordered) - 1, per_lot, dtype=int)
        chosen.extend(ordered[i] for i in picks)
    return chosen


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--splits", type=Path, default=DATASETS_DIR / "pklot_splits.json")
    parser.add_argument("--models-dir", type=Path, default=MODELS_DIR)
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    parser.add_argument("--per-lot", type=int, default=30)
    parser.add_argument("--hardware", default=platform.processor() or platform.machine())
    args = parser.parse_args(argv)
    cv2.setNumThreads(1)
    splits = json.loads(args.splits.read_text(encoding="utf-8"))
    root = Path(splits["lotRoot"])
    registry = ModelRegistry.from_manifest(MANIFEST_PATH, args.models_dir, strict=False)
    loaded = []
    for entry in pick_images(splits, args.per_lot):
        image = cv2.imread(str(root / entry["image"]), cv2.IMREAD_COLOR)
        if image is None:
            raise SystemExit(f"cannot read {entry['image']}")
        spaces, labels = parse_pklot_xml((root / entry["xml"]).read_bytes(), image.shape[1], image.shape[0],
                                         require_labels=True)
        loaded.append((entry["lot"], image, [s for s, lbl in zip(spaces, labels) if lbl in ("FREE", "OCCUPIED")]))
    results: dict[str, dict] = {}
    for model_id in (m for m in registry.model_ids() if m != "reference-v1"):
        adapter = registry.get(model_id)
        assert adapter is not None
        for _, image, spaces in loaded[:3]:  # warm-up, not timed
            adapter.observe_frame(image, spaces)
        samples: dict[str, list[tuple[float, int]]] = {lot: [] for lot in LOTS}
        for lot, image, spaces in loaded:
            start = perf_counter()
            adapter.observe_frame(image, spaces)
            samples[lot].append(((perf_counter() - start) * 1000.0, len(spaces)))
        results[model_id] = {
            "all": latency_summary([s for rows in samples.values() for s in rows]),
            "byLot": {lot: latency_summary(rows) for lot, rows in samples.items()},
        }
        print(model_id, results[model_id]["all"])
    revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    payload = {
        "schemaVersion": 1,
        "generatedAtUtc": datetime.now(UTC).isoformat(timespec="seconds"),
        "revision": revision,
        "hardware": args.hardware,
        "python": platform.python_version(),
        "onnxruntime": ort.__version__,
        "workload": (
            f"{args.per_lot} PKLot test images from each of {' and '.join(LOTS)} (1280x720), one image at a time, "
            "one process, OpenCV on 1 thread, ONNX Runtime 2 intra-op threads, 3 untimed warm-up images, "
            "nothing else running. Each image is timed once; time covers all bays of the image."
        ),
        "logicalCpus": os.cpu_count(),
        "command": "python -m tools.measure_latency " + " ".join(argv if argv is not None else sys.argv[1:]),
        "models": results,
    }
    args.out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
