"""Build the real-data failure gallery PNGs and attach metadata to assets/evaluation-real.json."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np

from backend.layouts import parse_pklot_xml

ROOT = Path(__file__).resolve().parents[1]
DATASETS_DIR = ROOT / ".parking" / "datasets"
SPLITS_PATH = DATASETS_DIR / "pklot_splits.json"
DISAGREEMENTS_PATH = DATASETS_DIR / "disagreements.json"
EVAL_REAL_PATH = ROOT / "assets" / "evaluation-real.json"
GALLERY_DIR = ROOT / "docs" / "failures"

TARGETS = [
    {
        "id": "shadow-adjacent-spill-yolox",
        "modelId": "detector-yolox-v1",
        "image": "UFPR04/Cloudy/2013-01-22/2013-01-22_12_35_08.jpg",
        "spaceId": "S003",
        "category": "Neighbor box spillover",
        "summary": (
            "Vehicles parked directly above and below empty bay S003 cause an axis-aligned YOLOX-s "
            "bounding box to spill inside the empty polygon."
        ),
    },
    {
        "id": "rain-distant-scale-yolox",
        "modelId": "detector-yolox-v1",
        "image": "PUCPR/Rainy/2012-09-21/2012-09-21_09_55_20.jpg",
        "spaceId": "S001",
        "category": "Rain & small distant target",
        "summary": (
            "On high wide-angle camera PUCPR under rain glare, resizing 1280x720 to 640x360 "
            "shrinks the parked hatchback below YOLOX-s's reliable detection threshold."
        ),
    },
    {
        "id": "rain-dark-car-cnn",
        "modelId": "cnn-mobilenetv3-v1",
        "image": "PUCPR/Rainy/2012-09-21/2012-09-21_09_55_20.jpg",
        "spaceId": "S011",
        "category": "Rain & low-contrast dark vehicle",
        "summary": (
            "Matte dark SUV paint blends into wet overcast asphalt inside bay S011 on unseen lot "
            "PUCPR, causing MobileNetV3-Small to emit a false-vacancy prediction."
        ),
    },
    {
        "id": "sunny-shadow-cnn",
        "modelId": "cnn-mobilenetv3-v1",
        "image": "PUCPR/Sunny/2012-09-11/2012-09-11_15_16_58.jpg",
        "spaceId": "S002",
        "category": "Afternoon shadow & neighbor overlap",
        "summary": (
            "A sharp afternoon shadow and neighboring car bumper cross empty bay S002 on unseen "
            "lot PUCPR, causing MobileNetV3-Small to predict OCCUPIED."
        ),
    },
    {
        "id": "sunny-shadow-classical",
        "modelId": "classical-crop-v1",
        "image": "UFPR04/Sunny/2013-01-21/2013-01-21_10_35_06.jpg",
        "spaceId": "S013",
        "category": "Sun glare & cast shadow",
        "summary": (
            "Overexposed white car paint beside dark shadow inside sloped bay S013 confuses the "
            "hand-engineered HSV and edge threshold classifier."
        ),
    },
]


def _blur_lower_bumper_bands(img: np.ndarray, spaces: list) -> np.ndarray:
    """Apply a protective privacy blur to lower front/rear bumper zones of every polygon."""
    out = img.copy()
    h, w = out.shape[:2]
    for space in spaces:
        pts = np.asarray(space.polygon, dtype=np.float64)
        xs = np.clip((pts[:, 0] * w).astype(int), 0, w - 1)
        ys = np.clip((pts[:, 1] * h).astype(int), 0, h - 1)
        x0, x1 = int(xs.min()), int(xs.max())
        y0, y1 = int(ys.min()), int(ys.max())
        bw, bh = x1 - x0, y1 - y0
        if bw < 8 or bh < 8:
            continue
        # Blur top 28% and bottom 28% strips where plates sit in oblique top-down lots.
        strip = max(8, int(bh * 0.28))
        for sy0, sy1 in ((y0, min(h, y0 + strip)), (max(0, y1 - strip), y1)):
            sx0, sx1 = max(0, x0), min(w, x1)
            if sx1 - sx0 >= 4 and sy1 - sy0 >= 4:
                roi = out[sy0:sy1, sx0:sx1]
                k = max(5, ((min(roi.shape[0], roi.shape[1]) // 2) | 1))
                out[sy0:sy1, sx0:sx1] = cv2.GaussianBlur(roi, (k, k), 0)
    return out


def _render_card(
    img_bgr: np.ndarray,
    spaces: list,
    target_space,
    meta: dict,
    record: dict,
) -> np.ndarray:
    h, w = img_bgr.shape[:2]
    masked = _blur_lower_bumper_bands(img_bgr, spaces)

    pts = np.asarray(target_space.polygon, dtype=np.float64)
    cx = float(pts[:, 0].mean() * w)
    cy = float(pts[:, 1].mean() * h)
    half_w, half_h = 200, 145
    x0 = max(0, min(w - 2 * half_w, int(cx - half_w)))
    y0 = max(0, min(h - 2 * half_h, int(cy - half_h)))
    x1 = min(w, x0 + 2 * half_w)
    y1 = min(h, y0 + 2 * half_h)

    crop = masked[y0:y1, x0:x1].copy()
    scale_x = 640.0 / max(1, crop.shape[1])
    scale_y = 400.0 / max(1, crop.shape[0])
    canvas = cv2.resize(crop, (640, 400), interpolation=cv2.INTER_AREA)

    for space in spaces:
        poly_px = np.array(
            [[(px * w - x0) * scale_x, (py * h - y0) * scale_y] for px, py in space.polygon],
            dtype=np.int32,
        )
        if poly_px[:, 0].max() < 0 or poly_px[:, 0].min() > 640:
            continue
        if poly_px[:, 1].max() < 0 or poly_px[:, 1].min() > 400:
            continue
        is_target = space.spaceId == target_space.spaceId
        color = (70, 188, 255) if is_target else (175, 200, 195)
        thickness = 3 if is_target else 1
        cv2.polylines(canvas, [poly_px], isClosed=True, color=color, thickness=thickness, lineType=cv2.LINE_AA)

    banner = np.full((64, 640, 3), (24, 34, 42), dtype=np.uint8)
    title = (
        f"{meta['modelId']} | {record['lot']} {record['weather']} | Bay {record['spaceId']} "
        f"truth={record['expected']} pred={record['predicted']}"
    )
    cv2.putText(banner, title[:78], (12, 26), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (235, 242, 245), 1, cv2.LINE_AA)
    cv2.putText(
        banner,
        f"{meta['category']} (PKLot CC BY 4.0; plate regions blurred)",
        (12, 50),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.44,
        (170, 210, 200),
        1,
        cv2.LINE_AA,
    )
    return np.vstack([banner, canvas])


def build() -> list[dict]:
    splits = json.loads(SPLITS_PATH.read_text(encoding="utf-8"))
    lot_root = Path(splits["lotRoot"])
    disagreements = json.loads(DISAGREEMENTS_PATH.read_text(encoding="utf-8"))
    GALLERY_DIR.mkdir(parents=True, exist_ok=True)
    for stale in GALLERY_DIR.glob("*.png"):
        stale.unlink()

    items: list[dict] = []
    for target in TARGETS:
        matches = [
            row
            for row in disagreements.get(target["modelId"], [])
            if row["image"] == target["image"] and row["spaceId"] == target["spaceId"]
        ]
        if not matches:
            raise ValueError(f"Disagreement entry not found for {target}")
        rec = matches[0]
        img_path = lot_root / rec["image"]
        xml_path = lot_root / rec["xml"]
        img = cv2.imread(str(img_path), cv2.IMREAD_COLOR)
        if img is None:
            raise ValueError(f"Cannot read {img_path}")
        h, w = img.shape[:2]
        spaces, _ = parse_pklot_xml(xml_path.read_bytes(), w, h)
        target_space = next(s for s in spaces if s.spaceId == rec["spaceId"])
        card = _render_card(img, spaces, target_space, target, rec)
        filename = f"{target['id']}.png"
        out_file = GALLERY_DIR / filename
        cv2.imwrite(str(out_file), card)
        items.append(
            {
                "id": target["id"],
                "filename": filename,
                "modelId": rec["modelId"],
                "lot": rec["lot"],
                "weather": rec["weather"],
                "spaceId": rec["spaceId"],
                "expected": rec["expected"],
                "predicted": rec["predicted"],
                "confidence": round(rec["confidence"], 3) if rec["confidence"] is not None else None,
                "reason": rec["reason"],
                "category": target["category"],
                "summary": target["summary"],
                "attribution": "PKLot (Almeida et al., 2015, CC BY 4.0); bumper regions blurred",
            }
        )

    eval_data = json.loads(EVAL_REAL_PATH.read_text(encoding="utf-8"))
    eval_data["failureGallery"] = items
    EVAL_REAL_PATH.write_text(json.dumps(eval_data, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(items)} gallery PNGs to {GALLERY_DIR} and updated {EVAL_REAL_PATH}")
    return items


if __name__ == "__main__":
    build()
