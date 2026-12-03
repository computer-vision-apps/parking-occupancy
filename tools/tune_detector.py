"""Tune YOLOX-s detection score and polygon coverage thresholds strictly on PKLot val split."""

import argparse
import json
from pathlib import Path

import cv2

from backend.detector import DETECTOR_MODEL_ID, DetectorYoloxAdapter
from backend.layouts import parse_pklot_xml
from tools.download_models import sha256_file, update_manifest
from tools.evaluate_real import select_eval_images

ROOT = Path(__file__).resolve().parents[1]
DATASETS_DIR = ROOT / ".parking" / "datasets"
MODELS_DIR = ROOT / ".parking" / "models"


def tune_detector(
    splits_path: Path,
    onnx_path: Path,
    *,
    per_bucket: int = 12,
) -> dict:
    manifest = json.loads(splits_path.read_text(encoding="utf-8"))
    lot_root = Path(manifest["lotRoot"])
    val_items = select_eval_images(manifest["splits"]["val"], per_bucket=per_bucket)
    adapter = DetectorYoloxAdapter(onnx_path, score_threshold=0.10, coverage_threshold=0.15)

    # Run inference once on val images and cache detected boxes to evaluate threshold grid cleanly.
    cached = []
    for entry in val_items:
        img = cv2.imread(str(lot_root / entry["image"]), cv2.IMREAD_COLOR)
        if img is None:
            continue
        h, w = int(img.shape[0]), int(img.shape[1])
        spaces, labels = parse_pklot_xml((lot_root / entry["xml"]).read_bytes(), w, h, require_labels=True)
        dets = adapter.detect_vehicles(img)
        cached.append((spaces, labels, w, h, dets))

    from backend.vision import box_polygon_coverage

    best_obj = -1.0
    best_cfg = (0.20, 0.20)
    best_metrics = {}
    for score_thr in (0.10, 0.12, 0.15, 0.20, 0.25):
        for cov_thr in (0.10, 0.15, 0.20, 0.25, 0.30):
            tp = fp = fn = tn = 0
            for spaces, labels, w, h, dets in cached:
                filt = [d for d in dets if d.score >= score_thr]
                for sp, lbl in zip(spaces, labels):
                    if lbl not in ("FREE", "OCCUPIED"):
                        continue
                    px = sp.pixels(w, h)
                    cov = max((box_polygon_coverage(d.box_xyxy, px) for d in filt), default=0.0)
                    pred_occ = cov >= cov_thr
                    if pred_occ and lbl == "OCCUPIED":
                        tp += 1
                    elif pred_occ and lbl == "FREE":
                        fp += 1
                    elif not pred_occ and lbl == "OCCUPIED":
                        fn += 1
                    else:
                        tn += 1
            prec = tp / max(1, tp + fp)
            rec = tp / max(1, tp + fn)
            f1 = 2 * prec * rec / max(1e-9, prec + rec) if tp > 0 else 0.0
            fv = fn / max(1, tp + fn)
            obj = f1 - 0.35 * fv
            if obj > best_obj:
                best_obj = obj
                best_cfg = (score_thr, cov_thr)
                best_metrics = {
                    "valF1": round(f1, 4),
                    "valPrecision": round(prec, 4),
                    "valRecall": round(rec, 4),
                    "valFalseVacancy": round(fv, 4),
                    "valImages": len(cached),
                }

    meta = {
        "schemaVersion": 1,
        "modelId": DETECTOR_MODEL_ID,
        "onnxSha256": sha256_file(onnx_path),
        "scoreThreshold": best_cfg[0],
        "nmsThreshold": 0.45,
        "coverageThreshold": best_cfg[1],
        "license": "Apache-2.0",
        "sourceUrl": "https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_s.onnx",
        **best_metrics,
    }
    onnx_path.with_suffix(".json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    update_manifest(
        {
            "modelId": DETECTOR_MODEL_ID,
            "kind": "detector",
            "filename": onnx_path.name,
            "sha256": meta["onnxSha256"],
            "license": "Apache-2.0",
            "sourceUrl": meta["sourceUrl"],
            "config": {"scoreThreshold": meta["scoreThreshold"], "coverageThreshold": meta["coverageThreshold"]},
        }
    )
    print(f"Tuned {DETECTOR_MODEL_ID}: score={best_cfg[0]}, cov={best_cfg[1]}, metrics={best_metrics}")
    return meta


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--splits", type=Path, default=DATASETS_DIR / "pklot_splits.json")
    parser.add_argument("--onnx", type=Path, default=MODELS_DIR / "yolox_s.onnx")
    parser.add_argument("--per-bucket", type=int, default=12)
    args = parser.parse_args()
    tune_detector(args.splits, args.onnx, per_bucket=args.per_bucket)
