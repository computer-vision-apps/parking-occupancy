"""Model artifacts are authenticated before they are initialised, and the verified bytes are what loads."""

import hashlib
import json
import shutil
from pathlib import Path
from unittest.mock import patch

import numpy as np
import onnxruntime as ort
import pytest

from backend.models import ModelRegistry, ModelVerificationError
from backend.vision import Space

FIXTURES = Path(__file__).parent / "fixtures" / "models"
BAY = Space.model_validate({"spaceId": "A", "polygon": [[0.05, 0.05], [0.95, 0.05], [0.95, 0.95], [0.05, 0.95]]})


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def write_manifest(folder: Path, filename: str, sha256: str, **extra: object) -> Path:
    entry = {"modelId": "cnn-mobilenetv3-v1", "kind": "cnn", "filename": filename, "sha256": sha256, **extra}
    path = folder / "manifest.json"
    path.write_text(json.dumps({"schemaVersion": 1, "models": [entry]}), encoding="utf-8")
    return path


def frame(level: int) -> np.ndarray:
    noise = np.random.default_rng(3).integers(-12, 12, (128, 128, 3))
    return np.clip(level + noise, 0, 255).astype(np.uint8)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    for item in FIXTURES.glob("tiny-cnn*"):
        shutil.copy(item, tmp_path / item.name)
    return tmp_path


def refuse_session(*_args, **_kwargs):
    raise AssertionError("the model was initialised before its artifacts were verified")


def test_cold_load_serves_predictions_from_a_single_verified_file(folder: Path):
    manifest = write_manifest(folder, "tiny-cnn.onnx", digest(folder / "tiny-cnn.onnx"))
    adapter = ModelRegistry.from_manifest(manifest, folder, strict=True).get("cnn-mobilenetv3-v1")
    assert adapter is not None
    assert adapter.observe_frame(frame(200), [BAY])["A"].state == "OCCUPIED"
    assert adapter.observe_frame(frame(60), [BAY])["A"].state == "FREE"


def test_session_is_built_from_the_verified_bytes_not_the_path(folder: Path):
    manifest = write_manifest(folder, "tiny-cnn.onnx", digest(folder / "tiny-cnn.onnx"))
    sources: list[object] = []
    real_session = ort.InferenceSession

    def recording(source, *args, **kwargs):
        sources.append(source)
        return real_session(source, *args, **kwargs)

    with patch("backend.cnn.ort.InferenceSession", recording):
        ModelRegistry.from_manifest(manifest, folder, strict=True)
    assert sources and all(isinstance(source, bytes) for source in sources)


def test_changed_digest_is_refused_before_initialisation(folder: Path):
    manifest = write_manifest(folder, "tiny-cnn.onnx", "0" * 64)
    with patch("backend.cnn.ort.InferenceSession", refuse_session):
        with pytest.raises(ModelVerificationError, match="unverified_artifact"):
            ModelRegistry.from_manifest(manifest, folder, strict=True)


def test_tampered_weights_are_refused_before_initialisation(folder: Path):
    manifest = write_manifest(folder, "tiny-cnn.onnx", digest(folder / "tiny-cnn.onnx"))
    raw = bytearray((folder / "tiny-cnn.onnx").read_bytes())
    raw[-3] ^= 0xFF
    (folder / "tiny-cnn.onnx").write_bytes(bytes(raw))
    with patch("backend.cnn.ort.InferenceSession", refuse_session):
        with pytest.raises(ModelVerificationError, match="unverified_artifact"):
            ModelRegistry.from_manifest(manifest, folder, strict=True)


def test_graph_that_needs_a_missing_sidecar_is_refused(folder: Path):
    manifest = write_manifest(folder, "tiny-cnn-external.onnx", digest(folder / "tiny-cnn-external.onnx"))
    (folder / "tiny-cnn-external.onnx.data").unlink()
    with pytest.raises(ModelVerificationError, match="unsupported_external_data"):
        ModelRegistry.from_manifest(manifest, folder, strict=True)


def test_graph_with_an_unlisted_sidecar_is_refused_even_when_the_sidecar_exists(folder: Path):
    manifest = write_manifest(folder, "tiny-cnn-external.onnx", digest(folder / "tiny-cnn-external.onnx"))
    with pytest.raises(ModelVerificationError, match="unsupported_external_data"):
        ModelRegistry.from_manifest(manifest, folder, strict=True)


def test_lenient_mode_skips_a_refused_artifact_and_reports_why(folder: Path):
    manifest = write_manifest(folder, "tiny-cnn.onnx", "0" * 64)
    registry = ModelRegistry.from_manifest(manifest, folder, strict=False)
    assert registry.get("cnn-mobilenetv3-v1") is None
    assert registry.status("cnn-mobilenetv3-v1").state == "refused"


def test_unreadable_sidecar_json_cannot_change_model_settings(folder: Path):
    manifest = write_manifest(
        folder, "tiny-cnn.onnx", digest(folder / "tiny-cnn.onnx"), config={"abstainMargin": 0.25}
    )
    (folder / "tiny-cnn.json").write_text(json.dumps({"abstainMargin": 0.0, "inputSize": 64}), encoding="utf-8")
    adapter = ModelRegistry.from_manifest(manifest, folder, strict=True).get("cnn-mobilenetv3-v1")
    assert adapter is not None
    assert (adapter.abstain_margin, adapter.input_size) == (0.25, 128)  # type: ignore[attr-defined]
