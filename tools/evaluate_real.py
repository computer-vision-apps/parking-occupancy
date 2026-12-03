"""Score the occupancy models on the frozen PKLot test splits.

Writes per-image records (assets/evaluation-real-records.json.gz) and the summaries the Evaluation screen reads
(assets/evaluation-real.json). `--from-records` rebuilds the summaries from the saved records without PKLot.
"""

import argparse
import gzip
import json
import platform
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np

from backend.detector import DetectorYoloxAdapter
from backend.layouts import parse_pklot_xml
from backend.models import ModelRegistry
from backend.vision import STATES, OccupancyAdapter
from tools.eval_stats import views

ROOT = Path(__file__).resolve().parents[1]
DATASETS_DIR = ROOT / ".parking" / "datasets"
MODELS_DIR = ROOT / ".parking" / "models"
MANIFEST_PATH = ROOT / "models" / "manifest.json"
OUT_PATH = ROOT / "assets" / "evaluation-real.json"
RECORDS_PATH = ROOT / "assets" / "evaluation-real-records.json.gz"
TRAIN_LOTS = ("UFPR04", "UFPR05")
UNTUNED_ID = "detector-yolox-v1-untuned"
UNTUNED_SCORE = UNTUNED_COVERAGE = 0.25
LABELS = {
    "truth": "PKLot per-bay occupied/free labels written by the dataset's authors, not by this project.",
    "bayShapes": "PKLot polygons from the dataset's own XML files, converted to normalized coordinates by program.",
    "programDerived": "Synthetic regression clips are labelled by the generator that draws them.",
    "absent": "Uploaded photos have no labels; the app shows estimates only and never scores them.",
}


def select_eval_images(items: list[dict], *, per_bucket: int | None = 25) -> list[dict]:
    """Deterministically sample evenly across (lot, weather); `per_bucket=None` keeps every image."""
    buckets: dict[tuple[str, str], list[dict]] = {}
    for item in items:
        buckets.setdefault((item["lot"], item["weather"]), []).append(item)
    chosen: list[dict] = []
    for _, group in sorted(buckets.items()):
        ordered = sorted(group, key=lambda x: x["image"])
        if per_bucket is None or len(ordered) <= per_bucket:
            chosen.extend(ordered)
        else:
            indices = np.linspace(0, len(ordered) - 1, per_bucket, dtype=int)
            chosen.extend(ordered[i] for i in indices)
    return chosen


def confusion(truth: list[str], predicted: list[str]) -> list[list[int]]:
    matrix = [[0] * len(STATES) for _ in STATES]
    for actual, guess in zip(truth, predicted):
        matrix[STATES.index(actual)][STATES.index(guess)] += 1
    return matrix


def _record(entry: dict, truth: list[str], predicted: list[str], ms: float) -> dict:
    return {
        "lot": entry["lot"], "weather": entry["weather"], "date": entry["date"], "image": entry["image"],
        "bays": len(truth), "ms": round(ms, 2), "confusion": confusion(truth, predicted),
    }


def _timed(call):
    start = perf_counter()
    result = call()
    return result, (perf_counter() - start) * 1000.0


def collect(items: list[dict], lot_root: Path, adapters: dict[str, OccupancyAdapter]) -> dict[str, list[dict]]:
    """Read each image once and score it with every adapter; the tuned and untuned detector share one pass."""
    records: dict[str, list[dict]] = {name: [] for name in adapters}
    detector = adapters.get("detector-yolox-v1")
    if isinstance(detector, DetectorYoloxAdapter):
        records[UNTUNED_ID] = []
    for number, entry in enumerate(items, 1):
        image = cv2.imread(str(lot_root / entry["image"]), cv2.IMREAD_COLOR)
        if image is None:
            continue
        spaces, labels = parse_pklot_xml(
            (lot_root / entry["xml"]).read_bytes(), image.shape[1], image.shape[0], require_labels=True
        )
        pairs = [(s, lbl) for s, lbl in zip(spaces, labels) if lbl in ("FREE", "OCCUPIED")]
        if not pairs:
            continue
        valid = [s for s, _ in pairs]
        truth = [str(lbl) for _, lbl in pairs]
        for name, adapter in adapters.items():
            if adapter is detector and isinstance(detector, DetectorYoloxAdapter):
                found, ms = _timed(lambda: detector.detect_vehicles(image))
                tuned, extra = _timed(lambda: detector.observe_detections(image, valid, found))
                untuned = detector.observe_detections(
                    image, valid, found, min_score=UNTUNED_SCORE, coverage_threshold=UNTUNED_COVERAGE
                )
                records[name].append(_record(entry, truth, [tuned[s.spaceId].state for s in valid], ms + extra))
                records[UNTUNED_ID].append(_record(entry, truth, [untuned[s.spaceId].state for s in valid], ms + extra))
                continue
            seen, ms = _timed(lambda: adapter.observe_frame(image, valid))
            records[name].append(_record(entry, truth, [seen[s.spaceId].state for s in valid], ms))
        if number % 250 == 0:
            print(f"{number}/{len(items)} images", file=sys.stderr, flush=True)
    return records


def save_records(records: dict[str, list[dict]], path: Path) -> None:
    keys = ("lot", "weather", "date", "image", "bays", "ms")
    packed = {
        name: [[r[k] for k in keys] + [n for row in r["confusion"] for n in row] for r in rows]
        for name, rows in records.items()
    }
    payload = {"schemaVersion": 1, "stateOrder": list(STATES), "fields": list(keys) + ["confusion(row-major)"],
               "models": packed}
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=9) as handle:
        json.dump(payload, handle, separators=(",", ":"))


def load_records(path: Path) -> dict[str, list[dict]]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        payload = json.load(handle)
    out: dict[str, list[dict]] = {}
    for name, rows in payload["models"].items():
        out[name] = [
            {"lot": r[0], "weather": r[1], "date": r[2], "image": r[3], "bays": r[4], "ms": r[5],
             "confusion": [r[6:9], r[9:12], r[12:15]]}
            for r in rows
        ]
    return out


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False).stdout.strip()


def _revision() -> str:
    dirty = bool(_git("status", "--porcelain", "--untracked-files=no"))
    return _git("rev-parse", "HEAD") + ("+uncommitted" if dirty else "")


def _model_info() -> dict[str, dict]:
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8")) if MANIFEST_PATH.is_file() else {}
    info = {m["modelId"]: {"sha256": m["sha256"], "config": m.get("config", {})} for m in manifest.get("models", [])}
    info[UNTUNED_ID] = {"sha256": info.get("detector-yolox-v1", {}).get("sha256", ""),
                        "config": {"scoreThreshold": UNTUNED_SCORE, "coverageThreshold": UNTUNED_COVERAGE}}
    return info


def _split_facts(records: list[dict]) -> dict:
    lots: dict[str, dict] = {}
    for r in records:
        lot = lots.setdefault(r["lot"], {"images": 0, "bays": 0, "days": set(), "weather": {}})
        lot["images"] += 1
        lot["bays"] += r["bays"]
        lot["days"].add(r["date"])
        w = lot["weather"].setdefault(r["weather"], {"images": 0, "days": set()})
        w["images"] += 1
        w["days"].add(r["date"])
    return {
        name: {"images": v["images"], "bays": v["bays"], "days": len(v["days"]),
               "weather": {k: {"images": w["images"], "days": len(w["days"])} for k, w in sorted(v["weather"].items())}}
        for name, v in sorted(lots.items())
    }


def build_report(
    records: dict[str, list[dict]], *, sample_images: set[str], command: str, hardware: str, resamples: int,
) -> dict:
    info = _model_info()
    models: dict[str, dict] = {}
    for name, rows in records.items():
        report = views(rows, train_lots=TRAIN_LOTS, resamples=resamples)
        sample = [r for r in rows if r["image"] in sample_images]
        models[name] = {**info.get(name, {"sha256": "", "config": {}}), **report,
                        "originalSample": views(sample, train_lots=TRAIN_LOTS, resamples=resamples)["overall"]
                        if sample else None}
    facts = _split_facts(next(iter(records.values())))
    held_out = [lot for lot in facts if lot not in TRAIN_LOTS]
    previous = json.loads(OUT_PATH.read_text(encoding="utf-8")) if OUT_PATH.is_file() else {}
    return {
        "schemaVersion": 2,
        "generatedAtUtc": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset": "PKLot (CC BY 4.0)",
        "hardware": hardware,
        "python": platform.python_version(),
        "revision": _revision(),
        "command": command,
        "labels": LABELS,
        "splits": {
            "trainLots": list(TRAIN_LOTS),
            "crossLotHoldout": ", ".join(held_out),
            "scope": "every image in the frozen test_in_domain and test_cross_lot splits",
            "lots": facts,
            "inDomainImagesEvaluated": sum(facts[lot]["images"] for lot in facts if lot in TRAIN_LOTS),
            "crossLotImagesEvaluated": sum(facts[lot]["images"] for lot in held_out),
        },
        "models": models,
        "failureGallery": previous.get("failureGallery", []),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--splits", type=Path, default=DATASETS_DIR / "pklot_splits.json")
    parser.add_argument("--models-dir", type=Path, default=MODELS_DIR)
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    parser.add_argument("--records", type=Path, default=RECORDS_PATH)
    parser.add_argument("--from-records", action="store_true", help="rebuild summaries from saved records")
    parser.add_argument("--per-bucket", type=int, default=None, help="sample N images per lot and weather")
    parser.add_argument("--hardware", default=platform.processor() or platform.machine())
    parser.add_argument("--resamples", type=int, default=2000)
    args = parser.parse_args(argv)
    command = "python -m tools.evaluate_real " + " ".join((argv if argv is not None else sys.argv[1:]))
    cv2.setNumThreads(1)

    splits = json.loads(args.splits.read_text(encoding="utf-8")) if args.splits.is_file() else None
    sample_source = (splits["splits"]["test_in_domain"] + splits["splits"]["test_cross_lot"]) if splits else []
    sample_images = {i["image"] for i in select_eval_images(sample_source, per_bucket=25)}
    if args.from_records:
        records = load_records(args.records)
    else:
        assert splits is not None, "the frozen splits file is required"
        items = select_eval_images(sample_source, per_bucket=args.per_bucket)
        registry = ModelRegistry.from_manifest(MANIFEST_PATH, args.models_dir, strict=False)
        adapters = {m: a for m in registry.model_ids() if m != "reference-v1" and (a := registry.get(m)) is not None}
        records = collect(items, Path(splits["lotRoot"]), adapters)
        save_records(records, args.records)
    report = build_report(
        records, sample_images=sample_images, command=command.strip(), hardware=args.hardware, resamples=args.resamples
    )
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for name, data in report["models"].items():
        o, c = data["overall"], data["crossLot"]
        print(f"{name}: pooled F1={o['f1']} {o['intervals']['f1']} | held-out F1={c['f1']} {c['intervals']['f1']}")


if __name__ == "__main__":
    main()
