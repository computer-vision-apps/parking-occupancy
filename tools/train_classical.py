"""Fit the classical 5-feature crop baseline on PKLot training crops and write a versioned JSON artifact."""

import argparse
import json
from pathlib import Path

import numpy as np
from sklearn.cluster import KMeans

from backend.classifier import CLASSIFIER, ClassicalArtifact, ClassicalCropAdapter
from tools.download_models import sha256_file, update_manifest

ROOT = Path(__file__).resolve().parents[1]
CROPS_DIR = ROOT / ".parking" / "datasets" / "crops"
MODELS_DIR = ROOT / ".parking" / "models"
MANIFEST_PATH = ROOT / "models" / "manifest.json"


def fit_classical(
    train_npz: Path,
    val_npz: Path,
    out_path: Path,
    *,
    n_prototypes: int = 24,
    seed: int = 42,
) -> dict:
    train_data = np.load(train_npz)
    val_data = np.load(val_npz)
    x_train = train_data["features"].astype(np.float32)
    y_train = train_data["labels"].astype(np.int64)
    x_val = val_data["features"].astype(np.float32)
    y_val = val_data["labels"].astype(np.int64)

    mean = x_train.mean(axis=0)
    scale = np.where(x_train.std(axis=0) < 1e-6, 1.0, x_train.std(axis=0))
    z_train = (x_train - mean) / scale
    z_val = (x_val - mean) / scale

    free_pts = z_train[y_train == 0]
    occ_pts = z_train[y_train == 1]
    k_free = min(n_prototypes, len(free_pts))
    k_occ = min(n_prototypes, len(occ_pts))
    free_centers = KMeans(n_clusters=k_free, random_state=seed, n_init=10).fit(free_pts).cluster_centers_
    occ_centers = KMeans(n_clusters=k_occ, random_state=seed, n_init=10).fit(occ_pts).cluster_centers_

    # Tune abstention distance and margin strictly on validation features.
    d_free = np.linalg.norm(z_val[:, None, :] - free_centers[None, :, :], axis=2).min(axis=1)
    d_occ = np.linalg.norm(z_val[:, None, :] - occ_centers[None, :, :], axis=2).min(axis=1)
    closest = np.minimum(d_free, d_occ)
    margins = np.abs(d_free - d_occ)
    p99_dist = float(np.percentile(closest, 99.0))

    best_score = -1.0
    best_max_dist = round(max(1.5, p99_dist), 4)
    best_min_margin = 0.05
    for dist_mult in (1.0, 1.25, 1.6, 2.5):
        cand_dist = round(max(1.5, p99_dist * dist_mult), 4)
        for cand_margin in (0.01, 0.03, 0.06, 0.10):
            abstain = (closest > cand_dist) | (margins < cand_margin)
            pred_occ = (~abstain) & (d_occ < d_free)
            pred_free = (~abstain) & (d_free <= d_occ)
            tp = int((pred_occ & (y_val == 1)).sum())
            fp = int((pred_occ & (y_val == 0)).sum())
            fn_free = int((pred_free & (y_val == 1)).sum())
            unk = int(abstain.sum())
            prec = tp / max(1, tp + fp)
            rec = tp / max(1, int((y_val == 1).sum()))
            f1 = 2 * prec * rec / max(1e-9, prec + rec)
            false_vac = fn_free / max(1, int((y_val == 1).sum()))
            unk_rate = unk / len(y_val)
            if unk_rate > 0.15:
                continue
            objective = f1 - 0.5 * false_vac - 0.1 * unk_rate
            if objective > best_score:
                best_score = objective
                best_max_dist = cand_dist
                best_min_margin = cand_margin

    artifact_dict = {
        "schemaVersion": 1,
        "modelId": CLASSIFIER,
        "seed": seed,
        "trainDatasetSha256": sha256_file(train_npz),
        "valDatasetSha256": sha256_file(val_npz),
        "trainSamples": int(len(y_train)),
        "valSamples": int(len(y_val)),
        "featureMean": [round(float(v), 6) for v in mean],
        "featureScale": [round(float(v), 6) for v in scale],
        "freePrototypes": [[round(float(c), 6) for c in row] for row in free_centers],
        "occupiedPrototypes": [[round(float(c), 6) for c in row] for row in occ_centers],
        "maxDistance": best_max_dist,
        "minMargin": best_min_margin,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(artifact_dict, indent=2) + "\n", encoding="utf-8")
    # Sanity check through the runtime adapter.
    adapter = ClassicalCropAdapter(ClassicalArtifact.from_path(out_path))
    assert adapter.model_id == CLASSIFIER
    digest = sha256_file(out_path)
    update_manifest(
        {
            "modelId": CLASSIFIER,
            "kind": "classical",
            "filename": out_path.name,
            "sha256": digest,
            "license": "MIT",
            "sourceUrl": "local-training",
        }
    )
    print(
        f"Saved {out_path} (sha256={digest}, maxDistance={best_max_dist}, "
        f"minMargin={best_min_margin}, valScore={best_score:.4f})"
    )
    return artifact_dict


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--crops-dir", type=Path, default=CROPS_DIR)
    parser.add_argument("--out", type=Path, default=MODELS_DIR / f"{CLASSIFIER}.json")
    parser.add_argument("--prototypes", type=int, default=24)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    fit_classical(
        args.crops_dir / "train_crops.npz",
        args.crops_dir / "val_crops.npz",
        args.out,
        n_prototypes=args.prototypes,
        seed=args.seed,
    )
