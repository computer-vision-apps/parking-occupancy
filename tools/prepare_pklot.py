"""Download, verify, safely extract, split without leakage, and prepare PKLot data."""

import argparse
import hashlib
import json
import tarfile
import urllib.request
from pathlib import Path
from tempfile import NamedTemporaryFile

import cv2
import numpy as np

from backend.classifier import features
from backend.layouts import parse_pklot_xml
from backend.vision import Crop, Space

ROOT = Path(__file__).resolve().parents[1]
DATASETS_DIR = ROOT / ".parking" / "datasets"
PKLOT_URL = "https://www.inf.ufpr.br/vri/databases/PKLot.tar.gz"
PKLOT_EXPECTED_BYTES = 4898276304
PKLOT_SHA256: str | None = None  # Pinned once verified; overridden by --sha256 or manifest.
PIN_FILE = Path(__file__).with_name("pklot_pins.json")
MAX_MEMBER_BYTES = 20 * 1024 * 1024
MAX_TOTAL_EXTRACT_BYTES = 10 * 1024 * 1024 * 1024


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def expected_archive_sha() -> str | None:
    if PIN_FILE.is_file():
        data = json.loads(PIN_FILE.read_text(encoding="utf-8"))
        return data.get("PKLot.tar.gz")
    return PKLOT_SHA256


def download_pklot(dest_dir: Path, expected_sha: str | None = None) -> tuple[Path, str]:
    dest_dir.mkdir(parents=True, exist_ok=True)
    archive = dest_dir / "PKLot.tar.gz"
    pin = expected_sha or expected_archive_sha()
    if archive.is_file():
        actual = sha256_file(archive)
        if pin and actual != pin:
            raise RuntimeError(f"PKLot.tar.gz SHA-256 mismatch: {actual} != {pin}")
        if archive.stat().st_size != PKLOT_EXPECTED_BYTES:
            raise RuntimeError(f"PKLot.tar.gz size mismatch: {archive.stat().st_size}")
        print(f"Verified PKLot.tar.gz ({archive.stat().st_size} bytes): {actual}")
        return archive, actual

    req = urllib.request.Request(PKLOT_URL, headers={"User-Agent": "parking-occupancy/2.0"})
    digest = hashlib.sha256()
    total = 0
    with urllib.request.urlopen(req, timeout=60) as resp, NamedTemporaryFile(dir=dest_dir, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            while chunk := resp.read(1024 * 1024):
                total += len(chunk)
                if total > PKLOT_EXPECTED_BYTES + 1024:
                    raise RuntimeError("PKLot download exceeded expected archive size")
                tmp.write(chunk)
                digest.update(chunk)
            tmp.close()
            actual = digest.hexdigest()
            if pin and actual != pin:
                raise RuntimeError(f"Downloaded PKLot.tar.gz SHA-256 mismatch: {actual} != {pin}")
            tmp_path.replace(archive)
            return archive, actual
        finally:
            tmp.close()
            tmp_path.unlink(missing_ok=True)


def safe_extract_pklot(archive: Path, out_dir: Path) -> Path:
    marker = out_dir / "PKLot" / ".extracted.ok"
    if marker.is_file():
        return out_dir / "PKLot"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_root = out_dir.resolve()
    extracted_bytes = 0
    count = 0
    with tarfile.open(archive, mode="r:gz") as tf:
        for member in tf:
            name = member.name.replace("\\", "/")
            parts = [p for p in name.split("/") if p and p != "."]
            if not parts or any(p == ".." for p in parts) or name.startswith("/"):
                raise RuntimeError(f"Unsafe tar member path: {member.name}")
            if not member.isfile():
                if member.isdir():
                    continue
                raise RuntimeError(f"Unsupported non-regular tar member: {member.name}")
            lower = parts[-1].lower()
            if "PKLotSegmented" in parts:
                continue
            if not (lower.endswith(".jpg") or lower.endswith(".xml")):
                continue
            if member.size < 0 or member.size > MAX_MEMBER_BYTES:
                raise RuntimeError(f"Archive member exceeds size cap: {member.name}")
            extracted_bytes += member.size
            if extracted_bytes > MAX_TOTAL_EXTRACT_BYTES:
                raise RuntimeError("Archive extraction exceeded total byte cap")
            target = (out_root / Path(*parts)).resolve()
            if not target.is_relative_to(out_root):
                raise RuntimeError(f"Path escape rejected: {member.name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_file() and target.stat().st_size == member.size:
                count += 1
                continue
            src = tf.extractfile(member)
            if src is None:
                continue
            with src, target.open("wb") as dst:
                dst.write(src.read(member.size))
            count += 1
            if count % 2500 == 0:
                print(f"Extracted {count} files...", flush=True)
    marker.write_text(f"{count}\n", encoding="utf-8")
    print(f"Safely extracted {count} JPG/XML files ({extracted_bytes / (1024**3):.2f} GiB)", flush=True)
    return out_dir / "PKLot"


def _locate_lot_root(extracted: Path) -> Path:
    if (extracted / "PUCPR").is_dir():
        return extracted
    sub = extracted / "PKLot"
    if (sub / "PUCPR").is_dir():
        return sub
    for child in extracted.iterdir():
        if child.is_dir() and (child / "PUCPR").is_dir():
            return child
    raise RuntimeError(f"Could not locate PUCPR/UFPR04/UFPR05 under {extracted}")


def build_splits(pklot_root: Path, out_path: Path) -> dict:
    lot_root = _locate_lot_root(pklot_root)
    by_lot_date: dict[tuple[str, str], list[dict]] = {}
    for lot in ("PUCPR", "UFPR04", "UFPR05"):
        lot_dir = lot_root / lot
        if not lot_dir.is_dir():
            continue
        for weather in ("Sunny", "Cloudy", "Rainy"):
            w_dir = lot_dir / weather
            if not w_dir.is_dir():
                continue
            for date_dir in sorted(w_dir.iterdir()):
                if not date_dir.is_dir():
                    continue
                date_str = date_dir.name
                for jpg in sorted(date_dir.glob("*.jpg")):
                    xml = jpg.with_suffix(".xml")
                    if xml.is_file():
                        by_lot_date.setdefault((lot, date_str), []).append(
                            {
                                "lot": lot,
                                "weather": weather,
                                "date": date_str,
                                "image": jpg.relative_to(lot_root).as_posix(),
                                "xml": xml.relative_to(lot_root).as_posix(),
                            }
                        )

    splits: dict[str, list[dict]] = {
        "train": [],
        "val": [],
        "test_in_domain": [],
        "test_cross_lot": [],
    }
    split_days: dict[str, dict[str, list[str]]] = {k: {} for k in splits}

    # Cross-lot test holdout: PUCPR is completely unseen during training & validation.
    for (lot, date_str), items in sorted(by_lot_date.items()):
        if lot == "PUCPR":
            splits["test_cross_lot"].extend(items)
            split_days["test_cross_lot"].setdefault(lot, []).append(date_str)

    # Split UFPR04 and UFPR05 strictly by whole calendar days (no date shared across splits).
    for lot in ("UFPR04", "UFPR05"):
        dates = sorted(d for (l_name, d) in by_lot_date if l_name == lot)
        if not dates:
            continue
        n = len(dates)
        if n == 1:
            day_map = {dates[0]: "train"}
        elif n == 2:
            day_map = {dates[0]: "train", dates[1]: "test_in_domain"}
        else:
            n_val = max(1, round(n * 0.15))
            n_test = max(1, round(n * 0.15))
            if n_val + n_test >= n:
                n_val, n_test = 1, 1
            n_train = n - n_val - n_test
            train_days = list(dates[:n_train])
            val_days = list(dates[n_train : n_train + n_val])
            test_days = list(dates[n_train + n_val :])
            # Ensure val covers all weather conditions present on the lot if possible without breaking day isolation.
            for needed in ("Rainy", "Cloudy", "Sunny"):
                val_weathers = {item["weather"] for d in val_days for item in by_lot_date[(lot, d)]}
                if needed not in val_weathers:
                    cand = next(
                        (d for d in reversed(train_days) if any(i["weather"] == needed for i in by_lot_date[(lot, d)])),
                        None,
                    )
                    if cand is not None and len(train_days) > 1:
                        train_days.remove(cand)
                        val_days.append(cand)
            day_map = {d: "train" for d in train_days}
            day_map.update({d: "val" for d in val_days})
            day_map.update({d: "test_in_domain" for d in test_days})
        for d, sp_name in sorted(day_map.items()):
            splits[sp_name].extend(by_lot_date[(lot, d)])
            split_days[sp_name].setdefault(lot, []).append(d)

    # Leakage verification across all splits.
    for a, b in [("train", "val"), ("train", "test_in_domain"), ("val", "test_in_domain")]:
        days_a = {(x["lot"], x["date"]) for x in splits[a]}
        days_b = {(x["lot"], x["date"]) for x in splits[b]}
        assert not (days_a & days_b), f"Date leakage between {a} and {b}: {days_a & days_b}"
    assert all(x["lot"] == "PUCPR" for x in splits["test_cross_lot"])
    assert all(x["lot"] != "PUCPR" for sp in ("train", "val", "test_in_domain") for x in splits[sp])

    manifest = {
        "schemaVersion": 1,
        "lotRoot": str(lot_root),
        "counts": {k: len(v) for k, v in splits.items()},
        "days": split_days,
        "splits": splits,
    }
    out_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    digest = sha256_file(out_path)
    print("Split counts:", manifest["counts"], "manifest sha256:", digest, flush=True)
    return manifest


def extract_crop_cache(
    manifest: dict,
    out_dir: Path,
    *,
    train_images_cap: int = 900,
    val_images_cap: int = 240,
    patch_size: int = 128,
    seed: int = 42,
) -> None:
    """Extract deterministic stratified bay patches and classical feature vectors for train/val."""
    from backend.cnn import extract_bay_patch

    rng = np.random.default_rng(seed)
    lot_root = Path(manifest["lotRoot"])
    out_dir.mkdir(parents=True, exist_ok=True)
    for split_name, cap in (("train", train_images_cap), ("val", val_images_cap)):
        items = list(manifest["splits"][split_name])
        # Stratify evenly across (lot, weather).
        buckets: dict[tuple[str, str], list[dict]] = {}
        for item in items:
            buckets.setdefault((item["lot"], item["weather"]), []).append(item)
        per_bucket = max(1, cap // max(1, len(buckets)))
        chosen: list[dict] = []
        for _, bucket_items in sorted(buckets.items()):
            step = max(1, len(bucket_items) // per_bucket)
            chosen.extend(bucket_items[::step][:per_bucket])
        rng.shuffle(chosen)

        patches: list[np.ndarray] = []
        feat_vecs: list[np.ndarray] = []
        labels: list[int] = []
        weathers: list[str] = []
        for entry in chosen:
            img_path = lot_root / entry["image"]
            xml_path = lot_root / entry["xml"]
            img = cv2.imread(str(img_path), cv2.IMREAD_COLOR)
            if img is None:
                continue
            h, w = int(img.shape[0]), int(img.shape[1])
            try:
                spaces, bay_labels = parse_pklot_xml(xml_path.read_bytes(), w, h, require_labels=True)
            except ValueError:
                continue
            for space, label in zip(spaces, bay_labels):
                if label not in ("FREE", "OCCUPIED"):
                    continue
                crop = Crop(Space.model_validate(space), w, h)
                if not crop.mask.any():
                    continue
                patch_chw = extract_bay_patch(img, crop, input_size=patch_size)
                patch_hwc = np.rint(np.transpose(patch_chw, (1, 2, 0)) * 255.0).clip(0, 255).astype(np.uint8)
                patches.append(patch_hwc)
                feat_vecs.append(features(img[crop.region], crop.mask))
                labels.append(1 if label == "OCCUPIED" else 0)
                weathers.append(entry["weather"])

        np.savez(
            out_dir / f"{split_name}_crops.npz",
            patches=np.stack(patches, axis=0),
            features=np.stack(feat_vecs, axis=0),
            labels=np.asarray(labels, dtype=np.int64),
            weathers=np.asarray(weathers),
        )
        print(
            f"Saved {split_name}_crops.npz: {len(labels)} crops "
            f"({sum(labels)} OCCUPIED, {len(labels) - sum(labels)} FREE) from {len(chosen)} images",
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-dir", type=Path, default=DATASETS_DIR)
    parser.add_argument("--sha256", type=str, default=None)
    parser.add_argument("--skip-extract-crops", action="store_true")
    args = parser.parse_args()

    archive_path, actual_sha = download_pklot(args.data_dir, args.sha256)
    extracted = safe_extract_pklot(archive_path, args.data_dir / "extracted")
    splits_path = args.data_dir / "pklot_splits.json"
    manifest = build_splits(extracted, splits_path)
    if not args.skip_extract_crops:
        extract_crop_cache(manifest, args.data_dir / "crops")
