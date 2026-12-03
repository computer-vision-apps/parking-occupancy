"""Fine-tune MobileNetV3-Small on PKLot crops, export ONNX, and verify numerical parity."""

import argparse
import json
import random
import time
from pathlib import Path

import numpy as np
import onnxruntime as ort
import torch
from torch import nn
from torch.utils.data import DataLoader, TensorDataset
from torchvision.models import MobileNet_V3_Small_Weights, mobilenet_v3_small

from backend.cnn import CNN_MODEL_ID, IMAGENET_MEAN, IMAGENET_STD
from tools.download_models import sha256_file, update_manifest
from tools.embed_onnx import embed

ROOT = Path(__file__).resolve().parents[1]
CROPS_DIR = ROOT / ".parking" / "datasets" / "crops"
MODELS_DIR = ROOT / ".parking" / "models"
MANIFEST_PATH = ROOT / "models" / "manifest.json"


def set_seed(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)


def to_normalized_tensor(patches_uint8: np.ndarray) -> torch.Tensor:
    chw = np.transpose(patches_uint8, (0, 3, 1, 2)).astype(np.float32) / 255.0
    norm = (chw - IMAGENET_MEAN) / IMAGENET_STD
    return torch.from_numpy(norm.astype(np.float32))


def augment_batch(batch: torch.Tensor) -> torch.Tensor:
    if torch.rand(1).item() < 0.5:
        batch = torch.flip(batch, dims=[3])
    # Mild brightness/contrast scaling in normalized space.
    scale = 0.88 + 0.24 * torch.rand((batch.shape[0], 1, 1, 1), device=batch.device)
    shift = -0.10 + 0.20 * torch.rand((batch.shape[0], 1, 1, 1), device=batch.device)
    return batch * scale + shift


def evaluate_val(model: nn.Module, loader: DataLoader, device: torch.device) -> tuple[float, float, np.ndarray]:
    model.eval()
    probs_all: list[np.ndarray] = []
    targets_all: list[np.ndarray] = []
    with torch.no_grad():
        for xb, yb in loader:
            xb = xb.to(device)
            logits = model(xb)
            probs = torch.softmax(logits, dim=1).cpu().numpy()
            probs_all.append(probs)
            targets_all.append(yb.numpy())
    probs_np = np.concatenate(probs_all, axis=0)
    targets_np = np.concatenate(targets_all, axis=0)
    preds = probs_np.argmax(axis=1)
    tp = int(((preds == 1) & (targets_np == 1)).sum())
    fp = int(((preds == 1) & (targets_np == 0)).sum())
    fn = int(((preds == 0) & (targets_np == 1)).sum())
    prec = tp / max(1, tp + fp)
    rec = tp / max(1, tp + fn)
    f1 = 2 * prec * rec / max(1e-9, prec + rec)
    false_vac = fn / max(1, tp + fn)
    return f1, false_vac, probs_np


def tune_abstain_margin(probs: np.ndarray, targets: np.ndarray) -> float:
    best_margin = 0.08
    best_obj = -1.0
    for margin in (0.04, 0.08, 0.12, 0.18, 0.25):
        diff = np.abs(probs[:, 1] - probs[:, 0])
        abstain = diff < margin
        unk_rate = float(abstain.mean())
        if unk_rate > 0.08:
            continue
        preds = probs.argmax(axis=1)
        tp = int((~abstain & (preds == 1) & (targets == 1)).sum())
        fp = int((~abstain & (preds == 1) & (targets == 0)).sum())
        fn = int((~abstain & (preds == 0) & (targets == 1)).sum())
        prec = tp / max(1, tp + fp)
        rec = tp / max(1, tp + fn)
        f1 = 2 * prec * rec / max(1e-9, prec + rec)
        fv = fn / max(1, int((targets == 1).sum()))
        obj = f1 - 0.5 * fv - 0.1 * unk_rate
        if obj > best_obj:
            best_obj = obj
            best_margin = margin
    return best_margin


def train_and_export(
    crops_dir: Path,
    out_onnx: Path,
    *,
    epochs: int = 5,
    batch_size: int = 128,
    lr: float = 4e-4,
    seed: int = 42,
    device_name: str = "auto",
) -> dict:
    set_seed(seed)
    device = torch.device("cuda" if device_name == "auto" and torch.cuda.is_available() else "cpu" if device_name == "auto" else device_name)
    train_npz = crops_dir / "train_crops.npz"
    val_npz = crops_dir / "val_crops.npz"
    train_data = np.load(train_npz)
    val_data = np.load(val_npz)

    x_train = to_normalized_tensor(train_data["patches"])
    y_train = torch.from_numpy(train_data["labels"].astype(np.int64))
    x_val = to_normalized_tensor(val_data["patches"])
    y_val = torch.from_numpy(val_data["labels"].astype(np.int64))

    train_loader = DataLoader(TensorDataset(x_train, y_train), batch_size=batch_size, shuffle=True)
    val_loader = DataLoader(TensorDataset(x_val, y_val), batch_size=batch_size, shuffle=False)

    model = mobilenet_v3_small(weights=MobileNet_V3_Small_Weights.IMAGENET1K_V1)
    in_features = model.classifier[3].in_features
    assert isinstance(in_features, int)
    model.classifier[3] = nn.Linear(in_features, 2)
    model.to(device)

    pos_count = max(1, int((y_train == 1).sum()))
    neg_count = max(1, int((y_train == 0).sum()))
    weights = torch.tensor([len(y_train) / (2.0 * neg_count), len(y_train) / (2.0 * pos_count)], device=device)
    criterion = nn.CrossEntropyLoss(weight=weights)
    optimizer = torch.optim.AdamW(model.parameters(), lr=lr, weight_decay=1e-4)
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, T_max=epochs)

    best_f1 = -1.0
    best_state = None
    best_probs = None
    t0 = time.monotonic()
    for epoch in range(1, epochs + 1):
        model.train()
        total_loss = 0.0
        for xb, yb in train_loader:
            xb = augment_batch(xb.to(device))
            yb = yb.to(device)
            optimizer.zero_grad()
            loss = criterion(model(xb), yb)
            loss.backward()
            optimizer.step()
            total_loss += float(loss.item()) * len(yb)
        scheduler.step()
        f1, fv, probs_np = evaluate_val(model, val_loader, device)
        print(
            f"Epoch {epoch}/{epochs} loss={total_loss / len(y_train):.4f} "
            f"val_f1={f1:.4f} val_false_vacancy={fv:.4f} elapsed={time.monotonic() - t0:.1f}s"
        )
        if f1 > best_f1:
            best_f1 = f1
            best_state = {k: v.detach().cpu().clone() for k, v in model.state_dict().items()}
            best_probs = probs_np

    assert best_state is not None and best_probs is not None
    model.cpu()
    model.load_state_dict(best_state)
    model.eval()

    abstain_margin = tune_abstain_margin(best_probs, y_val.numpy())

    out_onnx.parent.mkdir(parents=True, exist_ok=True)
    golden = x_val[:16]
    with torch.no_grad():
        pt_logits = model(golden).numpy()

    batch_dim = torch.export.Dim("batch", min=1, max=512)
    torch.onnx.export(
        model,
        (golden,),
        str(out_onnx),
        input_names=["input"],
        output_names=["logits"],
        dynamic_shapes={"x": {0: batch_dim}},
        dynamo=True,
    )
    sess = ort.InferenceSession(str(out_onnx), providers=["CPUExecutionProvider"])
    ort_logits = np.asarray(sess.run(None, {"input": golden.numpy()})[0], dtype=np.float32)
    max_abs_diff = float(np.max(np.abs(pt_logits - ort_logits)))
    # Also check batch=1 dynamic batching parity.
    with torch.no_grad():
        pt_one = model(golden[:1]).numpy()
    ort_one = np.asarray(sess.run(None, {"input": golden[:1].numpy()})[0], dtype=np.float32)
    max_abs_diff = max(max_abs_diff, float(np.max(np.abs(pt_one - ort_one))))
    if max_abs_diff >= 1e-4:
        raise RuntimeError(f"ONNX export parity check failed: max_abs_diff={max_abs_diff}")
    # One file, one SHA-256: fold any external tensor file into the model so the manifest covers every weight.
    embedded = out_onnx.with_name(out_onnx.stem + ".embedded.onnx")
    embed(out_onnx, embedded)
    embedded.replace(out_onnx)
    out_onnx.with_name(out_onnx.name + ".data").unlink(missing_ok=True)

    meta = {
        "schemaVersion": 1,
        "modelId": CNN_MODEL_ID,
        "backbone": "mobilenet_v3_small",
        "pretrainedWeights": "MobileNet_V3_Small_Weights.IMAGENET1K_V1",
        "weightsLicense": "BSD-3-Clause",
        "inputSize": int(x_train.shape[2]),
        "abstainMargin": abstain_margin,
        "seed": seed,
        "epochs": epochs,
        "learningRate": lr,
        "batchSize": batch_size,
        "trainSamples": int(len(y_train)),
        "valSamples": int(len(y_val)),
        "trainDatasetSha256": sha256_file(train_npz),
        "valDatasetSha256": sha256_file(val_npz),
        "bestValF1": round(best_f1, 4),
        "onnxParityMaxAbsDiff": round(max_abs_diff, 8),
        "onnxSha256": sha256_file(out_onnx),
    }
    out_onnx.with_suffix(".json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    update_manifest(
        {
            "modelId": CNN_MODEL_ID,
            "kind": "cnn",
            "filename": out_onnx.name,
            "sha256": meta["onnxSha256"],
            "license": "BSD-3-Clause",
            "sourceUrl": "local-training-mobilenet_v3_small",
            "config": {"abstainMargin": abstain_margin, "inputSize": meta["inputSize"]},
        }
    )
    print(
        f"Exported {out_onnx} (sha256={meta['onnxSha256']}, max_abs_diff={max_abs_diff:.2e}, "
        f"best_val_f1={best_f1:.4f}, abstain_margin={abstain_margin})"
    )
    return meta


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--crops-dir", type=Path, default=CROPS_DIR)
    parser.add_argument("--out", type=Path, default=MODELS_DIR / f"{CNN_MODEL_ID}.onnx")
    parser.add_argument("--epochs", type=int, default=5)
    parser.add_argument("--batch-size", type=int, default=128)
    parser.add_argument("--lr", type=float, default=4e-4)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--device", type=str, default="auto")
    args = parser.parse_args()
    train_and_export(
        args.crops_dir,
        args.out,
        epochs=args.epochs,
        batch_size=args.batch_size,
        lr=args.lr,
        seed=args.seed,
        device_name=args.device,
    )
