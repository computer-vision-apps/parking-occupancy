"""Model artifact registry with strict SHA-256 startup verification."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from backend.classifier import ClassicalArtifact, ClassicalCropAdapter
from backend.cnn import CnnCropAdapter
from backend.detector import DetectorYoloxAdapter
from backend.vision import OccupancyAdapter, ReferenceAdapter


class ModelVerificationError(RuntimeError):
    """Raised when a model artifact fails SHA-256 verification or is missing in strict mode."""


@dataclass(frozen=True)
class ArtifactMeta:
    model_id: str
    kind: str
    filename: str
    sha256: str
    license_name: str
    source_url: str


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def verify_artifact(path: Path, expected_sha256: str) -> None:
    if not path.is_file():
        raise ModelVerificationError(f"missing_artifact:{path.name}")
    actual = sha256_file(path)
    if actual != expected_sha256.lower():
        raise ModelVerificationError(f"unverified_artifact:{path.name}")


class ModelRegistry:
    """Holds verified occupancy model adapters available for inference."""

    def __init__(self, adapters: dict[str, OccupancyAdapter] | None = None):
        self._adapters: dict[str, OccupancyAdapter] = {"reference-v1": ReferenceAdapter()}
        if adapters:
            self._adapters.update(adapters)

    def register(self, adapter: OccupancyAdapter) -> None:
        self._adapters[adapter.model_id] = adapter

    def get(self, model_id: str) -> OccupancyAdapter | None:
        return self._adapters.get(model_id)

    def model_ids(self) -> list[str]:
        return list(self._adapters.keys())

    @classmethod
    def from_manifest(
        cls,
        manifest_path: Path,
        artifacts_dir: Path,
        *,
        strict: bool = False,
    ) -> "ModelRegistry":
        registry = cls()
        if not manifest_path.is_file():
            if strict:
                raise ModelVerificationError("missing_model_manifest")
            return registry
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for entry in manifest.get("models", []):
            meta = ArtifactMeta(
                model_id=entry["modelId"],
                kind=entry["kind"],
                filename=entry["filename"],
                sha256=entry["sha256"],
                license_name=entry.get("license", ""),
                source_url=entry.get("sourceUrl", ""),
            )
            artifact_path = artifacts_dir / meta.filename
            if not artifact_path.is_file():
                if strict:
                    raise ModelVerificationError(f"missing_artifact:{meta.filename}")
                continue
            verify_artifact(artifact_path, meta.sha256)
            cfg = entry.get("config") or {}
            if meta.kind == "classical":
                registry.register(ClassicalCropAdapter(ClassicalArtifact.from_path(artifact_path)))
            elif meta.kind == "cnn":
                registry.register(
                    CnnCropAdapter(
                        artifact_path,
                        model_id=meta.model_id,
                        abstain_margin=float(cfg.get("abstainMargin", 0.08)),
                    )
                )
            elif meta.kind == "detector":
                registry.register(
                    DetectorYoloxAdapter(
                        artifact_path,
                        model_id=meta.model_id,
                        score_threshold=float(cfg.get("scoreThreshold", 0.25)),
                        coverage_threshold=float(cfg.get("coverageThreshold", 0.25)),
                    )
                )
        return registry
