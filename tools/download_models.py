"""Download and SHA-256 verify pretrained inference model artifacts (YOLOX-s Apache-2.0)."""

import argparse
import hashlib
import json
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DIR = ROOT / ".parking" / "models"
MANIFEST_PATH = ROOT / "models" / "manifest.json"


@dataclass(frozen=True)
class ModelDownloadSpec:
    url: str
    sha256: str
    license: str
    max_bytes: int


PRETRAINED_MODELS: dict[str, ModelDownloadSpec] = {
    "yolox_s.onnx": ModelDownloadSpec(
        url="https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_s.onnx",
        sha256="c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063",
        license="Apache-2.0",
        max_bytes=60 * 1024 * 1024,
    )
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def download_verified(name: str, dest_dir: Path) -> Path:
    spec = PRETRAINED_MODELS[name]
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / name
    if target.is_file():
        actual = sha256_file(target)
        if actual == spec.sha256:
            print(f"Verified existing {name}: {actual}")
            return target
        raise RuntimeError(f"Checksum mismatch on existing {target}: {actual} != {spec.sha256}")

    req = urllib.request.Request(spec.url, headers={"User-Agent": "parking-occupancy/2.0"})
    digest = hashlib.sha256()
    total = 0
    max_bytes = spec.max_bytes
    with urllib.request.urlopen(req, timeout=60) as resp, NamedTemporaryFile(dir=dest_dir, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            while chunk := resp.read(256 * 1024):
                total += len(chunk)
                if total > max_bytes:
                    raise RuntimeError(f"Download exceeded max_bytes ({max_bytes}) for {name}")
                tmp.write(chunk)
                digest.update(chunk)
            tmp.close()
            if digest.hexdigest() != spec.sha256:
                raise RuntimeError(f"Downloaded {name} SHA-256 mismatch: {digest.hexdigest()}")
            tmp_path.replace(target)
        finally:
            tmp.close()
            tmp_path.unlink(missing_ok=True)
    print(f"Downloaded and verified {name} ({total} bytes): {spec.sha256}")
    return target


def update_manifest(entry: dict, manifest_path: Path = MANIFEST_PATH) -> None:
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    if manifest_path.is_file():
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    else:
        data = {"schemaVersion": 1, "models": []}
    models = [m for m in data.get("models", []) if m.get("modelId") != entry["modelId"]]
    models.append(entry)
    data["models"] = sorted(models, key=lambda m: m["modelId"])
    manifest_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def verify_manifest(artifacts_dir: Path, manifest_path: Path = MANIFEST_PATH) -> None:
    if not manifest_path.is_file():
        print(f"No manifest yet at {manifest_path}")
        return
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for entry in manifest.get("models", []):
        path = artifacts_dir / entry["filename"]
        if not path.is_file():
            print(f"MISSING {entry['modelId']}: {path}")
            continue
        actual = sha256_file(path)
        if actual != entry["sha256"]:
            raise RuntimeError(f"SHA-256 mismatch for {path}: {actual} != {entry['sha256']}")
        print(f"OK {entry['modelId']} ({entry['filename']}): {actual}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--models-dir", type=Path, default=DEFAULT_DIR)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    if not args.verify_only:
        for model_name in PRETRAINED_MODELS:
            download_verified(model_name, args.models_dir)
    verify_manifest(args.models_dir)
