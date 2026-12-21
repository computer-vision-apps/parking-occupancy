"""Model registry: every artifact is hashed before use and the verified bytes are what get loaded."""

import hashlib
import json
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal

from backend.classifier import ClassicalArtifact, ClassicalCropAdapter
from backend.cnn import CnnCropAdapter
from backend.detector import DetectorYoloxAdapter
from backend.vision import BASELINE, OccupancyAdapter, ReferenceAdapter

MAX_ARTIFACT_BYTES = 128 * 1024 * 1024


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


@dataclass(frozen=True)
class ModelStatus:
    """Whether a model can be used right now and, if not, how to get it."""

    model_id: str
    state: Literal["available", "missing", "refused"]
    detail: str | None = None
    acquire: tuple[str, ...] = field(default_factory=tuple)
    method: str | None = None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def read_verified(path: Path, expected_sha256: str) -> bytes:
    """Read an artifact once and return its bytes only if they match the pinned digest."""
    if not path.is_file():
        raise ModelVerificationError(f"missing_artifact:{path.name}")
    if path.stat().st_size > MAX_ARTIFACT_BYTES:
        raise ModelVerificationError(f"unverified_artifact:{path.name}")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha256.lower():
        raise ModelVerificationError(f"unverified_artifact:{path.name}")
    return data


def verify_artifact(path: Path, expected_sha256: str) -> None:
    read_verified(path, expected_sha256)


def _load_onnx(factory, meta: ArtifactMeta, data: bytes, **settings) -> OccupancyAdapter:
    """Build an ONNX adapter from verified bytes; a graph that points at external files cannot load."""
    try:
        return factory(Path(meta.filename), model_bytes=data, model_id=meta.model_id, **settings)
    except Exception as exc:  # onnxruntime raises its own error types
        code = "unsupported_external_data" if "external data" in str(exc).lower() else "unloadable_artifact"
        raise ModelVerificationError(f"{code}:{meta.filename}") from exc


def _build_adapter(meta: ArtifactMeta, data: bytes, cfg: dict) -> OccupancyAdapter | None:
    if meta.kind == "classical":
        return ClassicalCropAdapter(ClassicalArtifact.from_dict(json.loads(data.decode("utf-8"))))
    if meta.kind == "cnn":
        return _load_onnx(
            CnnCropAdapter,
            meta,
            data,
            input_size=int(cfg.get("inputSize", 128)),
            abstain_margin=float(cfg.get("abstainMargin", 0.08)),
        )
    if meta.kind == "detector":
        return _load_onnx(
            DetectorYoloxAdapter,
            meta,
            data,
            score_threshold=float(cfg.get("scoreThreshold", 0.25)),
            coverage_threshold=float(cfg.get("coverageThreshold", 0.25)),
        )
    return None


class ModelRegistry:
    """Holds verified occupancy model adapters available for inference."""

    def __init__(self, adapters: dict[str, OccupancyAdapter] | None = None):
        self._adapters: dict[str, OccupancyAdapter] = {BASELINE: ReferenceAdapter()}
        self._status: dict[str, ModelStatus] = {BASELINE: ModelStatus(BASELINE, "available")}
        self._paths: dict[str, Path] = {}
        if adapters:
            for adapter in adapters.values():
                self.register(adapter)

    def register(self, adapter: OccupancyAdapter) -> None:
        self._adapters[adapter.model_id] = adapter
        self._status[adapter.model_id] = ModelStatus(adapter.model_id, "available")

    def get(self, model_id: str) -> OccupancyAdapter | None:
        return self._adapters.get(model_id) if self.status(model_id).state == "available" else None

    def model_ids(self) -> list[str]:
        return [model_id for model_id in self._adapters if self.get(model_id) is not None]

    def status(self, model_id: str) -> ModelStatus:
        status = self._status.get(model_id) or ModelStatus(model_id, "missing")
        path = self._paths.get(model_id)
        if path is not None and not path.is_file():
            return replace(status, state="missing", detail=f"missing_artifact:{path.name}")
        return status

    def statuses(self) -> list[ModelStatus]:
        return [self.status(model_id) for model_id in self._status]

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
            acquisition = entry.get("acquire") or {}
            acquire = tuple(acquisition.get("commands", []))
            method = acquisition.get("method")
            path = artifacts_dir / meta.filename
            try:
                data = read_verified(path, meta.sha256)
                adapter = _build_adapter(meta, data, entry.get("config") or {})
            except ModelVerificationError as exc:
                if strict:
                    raise
                missing = str(exc).startswith("missing_artifact")
                state: Literal["missing", "refused"] = "missing" if missing else "refused"
                registry._status[meta.model_id] = ModelStatus(meta.model_id, state, str(exc), acquire, method)
                if not missing:
                    print(f"model_refused {meta.model_id}: {exc}", file=sys.stderr)
                continue
            if adapter is not None:
                registry.register(adapter)
                registry._paths[meta.model_id] = path
                registry._status[meta.model_id] = ModelStatus(meta.model_id, "available", None, acquire, method)
        return registry
