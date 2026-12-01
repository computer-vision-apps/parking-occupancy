"""Evaluate classical, CNN ONNX, and YOLOX-s ONNX models on frozen PKLot test splits."""

import argparse
import json
import platform
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter

import cv2
import numpy as np

from backend.layouts import parse_pklot_xml
from backend.models import ModelRegistry
from backend.vision import STATES, OccupancyAdapter

ROOT = Path(__file__).resolve().parents[1]
DATASETS_DIR = ROOT / ".parking" / "datasets"
MODELS_DIR = ROOT / ".parking" / "models"
MANIFEST_PATH = ROOT / "models" / "manifest.json"
OUT_PATH = ROOT / "assets" / "evaluation-real.json"


def select_eval_images(
    items: list[dict],
    *,
    per_bucket: int = 25,
) -> list[dict]:
    """Deterministically sample evenly across (lot, weather) from a frozen test split."""
    buckets: dict[tuple[str, str], list[dict]] = {}
    for item in items:
        buckets.setdefault((item["lot"], item["weather"]), []).append(item)
    chosen: list[dict] = []
    for _, group in sorted(buckets.items()):
        ordered = sorted(group, key=lambda x: x["image"])
        if len(ordered) <= per_bucket:
            chosen.extend(ordered)
        else:
            indices = np.linspace(0, len(ordered) - 1, per_bucket, dtype=int)
            chosen.extend(ordered[i] for i in indices)
    return chosen


def summarize_records(records: list[dict]) -> dict:
    matrix = {actual: {pred: 0 for pred in STATES} for actual in STATES}
    latencies: list[float] = []
    bay_counts: list[int] = []
    for item in records:
        latencies.append(item["ms"])
        bay_counts.append(item["bays"])
        for a, p in zip(item["truth"], item["pred"]):
            matrix[a][p] += 1
    tp = matrix["OCCUPIED"]["OCCUPIED"]
    fp = matrix["FREE"]["OCCUPIED"] + matrix["UNKNOWN"]["OCCUPIED"]
    fn_free = matrix["OCCUPIED"]["FREE"]
    true_occ = sum(matrix["OCCUPIED"].values())
    total = sum(sum(row.values()) for row in matrix.values())
    unk_count = sum(row["UNKNOWN"] for row in matrix.values())
    prec = tp / max(1, tp + fp)
    recall = tp / max(1, true_occ)
    f1 = 2 * prec * recall / max(1e-9, prec + recall) if tp > 0 else 0.0
    return {
        "images": len(records),
        "baysTotal": total,
        "medianBaysPerImage": int(np.median(bay_counts)) if bay_counts else 0,
        "precision": round(prec, 4),
        "recall": round(recall, 4),
        "f1": round(f1, 4),
        "falseVacancyRate": round(fn_free / max(1, true_occ), 4),
        "falseVacancyCount": fn_free,
        "trueOccupiedCount": true_occ,
        "unknownRate": round(unk_count / max(1, total), 4),
        "unknownCount": unk_count,
        "confusion": matrix,
        "p50Ms": round(float(np.percentile(latencies, 50)), 2) if latencies else 0.0,
        "p95Ms": round(float(np.percentile(latencies, 95)), 2) if latencies else 0.0,
    }


def run_split_eval(
    adapter: OccupancyAdapter,
    lot_root: Path,
    items: list[dict],
) -> tuple[list[dict], list[dict]]:
    records: list[dict] = []
    disagreements: list[dict] = []
    for entry in items:
        img_path = lot_root / entry["image"]
        xml_path = lot_root / entry["xml"]
        img = cv2.imread(str(img_path), cv2.IMREAD_COLOR)
        if img is None:
            continue
        h, w = int(img.shape[0]), int(img.shape[1])
        try:
            spaces, labels = parse_pklot_xml(xml_path.read_bytes(), w, h, require_labels=True)
        except ValueError:
            continue
        valid_pairs = [(s, lbl) for s, lbl in zip(spaces, labels) if lbl in ("FREE", "OCCUPIED")]
        if not valid_pairs:
            continue
        valid_spaces = [s for s, _ in valid_pairs]
        truth_labels = [lbl for _, lbl in valid_pairs if lbl is not None]
        t0 = perf_counter()
        obs = adapter.observe_frame(img, valid_spaces)
        ms = (perf_counter() - t0) * 1000.0
        preds = [obs[s.spaceId].state for s in valid_spaces]
        records.append(
            {
                "lot": entry["lot"],
                "weather": entry["weather"],
                "date": entry["date"],
                "image": entry["image"],
                "bays": len(valid_spaces),
                "ms": ms,
                "truth": truth_labels,
                "pred": preds,
            }
        )
        for s, t_lbl in valid_pairs:
            r = obs[s.spaceId]
            if r.state != t_lbl:
                disagreements.append(
                    {
                        "modelId": adapter.model_id,
                        "lot": entry["lot"],
                        "weather": entry["weather"],
                        "image": entry["image"],
                        "xml": entry["xml"],
                        "spaceId": s.spaceId,
                        "polygon": s.polygon,
                        "expected": t_lbl,
                        "predicted": r.state,
                        "confidence": r.confidence,
                        "reason": r.reason,
                    }
                )
    return records, disagreements


def evaluate_all(
    splits_path: Path,
    models_dir: Path,
    out_path: Path,
    *,
    per_bucket: int = 25,
) -> dict:
    cv2.setNumThreads(1)
    manifest = json.loads(splits_path.read_text(encoding="utf-8"))
    lot_root = Path(manifest["lotRoot"])
    in_domain = select_eval_images(manifest["splits"]["test_in_domain"], per_bucket=per_bucket)
    cross_lot = select_eval_images(manifest["splits"]["test_cross_lot"], per_bucket=per_bucket)

    reg = ModelRegistry.from_manifest(MANIFEST_PATH, models_dir, strict=False)
    model_manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8")) if MANIFEST_PATH.is_file() else {}
    sha_by_model = {m["modelId"]: m["sha256"] for m in model_manifest.get("models", [])}

    eval_models = [m for m in reg.model_ids() if m != "reference-v1"]
    results: dict[str, dict] = {}
    all_disagreements: dict[str, list[dict]] = {}

    for model_id in eval_models:
        adapter = reg.get(model_id)
        if adapter is None:
            continue
        # Warmup one image so cold ONNX session init does not skew p50/p95.
        if in_domain:
            first = cv2.imread(str(lot_root / in_domain[0]["image"]), cv2.IMREAD_COLOR)
            if first is not None:
                sp, _ = parse_pklot_xml(
                    (lot_root / in_domain[0]["xml"]).read_bytes(), first.shape[1], first.shape[0]
                )
                adapter.observe_frame(first, sp[:5])

        in_recs, in_dis = run_split_eval(adapter, lot_root, in_domain)
        cross_recs, cross_dis = run_split_eval(adapter, lot_root, cross_lot)
        combined = in_recs + cross_recs
        by_weather = {
            w: summarize_records([r for r in combined if r["weather"] == w])
            for w in ("Sunny", "Cloudy", "Rainy")
        }
        by_lot = {
            lot: summarize_records([r for r in combined if r["lot"] == lot])
            for lot in ("UFPR04", "UFPR05", "PUCPR")
        }
        results[model_id] = {
            "sha256": sha_by_model.get(model_id, ""),
            "overall": summarize_records(combined),
            "inDomain": summarize_records(in_recs),
            "crossLot": summarize_records(cross_recs),
            "byWeather": by_weather,
            "byLot": by_lot,
        }
        all_disagreements[model_id] = in_dis + cross_dis
        print(
            f"{model_id}: overall F1={results[model_id]['overall']['f1']:.4f} "
            f"FV={results[model_id]['overall']['falseVacancyRate']:.4f} | "
            f"inDomain F1={results[model_id]['inDomain']['f1']:.4f} | "
            f"crossLot F1={results[model_id]['crossLot']['f1']:.4f} "
            f"p50={results[model_id]['overall']['p50Ms']}ms p95={results[model_id]['overall']['p95Ms']}ms"
        )

    payload = {
        "schemaVersion": 1,
        "generatedAtUtc": datetime.now(UTC).isoformat(timespec="seconds"),
        "dataset": "PKLot (CC BY 4.0)",
        "hardware": platform.processor() or platform.machine(),
        "python": platform.python_version(),
        "splits": {
            "trainLots": ["UFPR04", "UFPR05"],
            "crossLotHoldout": "PUCPR",
            "inDomainImagesEvaluated": len(in_domain),
            "crossLotImagesEvaluated": len(cross_lot),
        },
        "models": results,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    (DATASETS_DIR / "disagreements.json").write_text(
        json.dumps(all_disagreements, indent=2) + "\n", encoding="utf-8"
    )
    print(f"Wrote {out_path}")
    return payload


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--splits", type=Path, default=DATASETS_DIR / "pklot_splits.json")
    parser.add_argument("--models-dir", type=Path, default=MODELS_DIR)
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    parser.add_argument("--per-bucket", type=int, default=25)
    args = parser.parse_args()
    evaluate_all(args.splits, args.models_dir, args.out, per_bucket=args.per_bucket)
