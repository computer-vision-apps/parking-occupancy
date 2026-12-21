"""A clean clone runs its default sample, and every model that is not installed says how to get it."""

import json
import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.analysis import replay
from backend.app import app
from backend.models import ModelRegistry, sha256_file
from backend.storage import ROOT

API = "/api/v1/lots/demo"
MANIFEST = json.loads((ROOT / "models" / "manifest.json").read_text(encoding="utf-8"))


@pytest.fixture
def clean_clone(tmp_path: Path) -> Iterator[TestClient]:
    """The application as a fresh checkout sees it: no downloaded or trained model files."""
    env = {"PARKING_DATA_DIR": str(tmp_path), "PARKING_MODELS_DIR": str(tmp_path / "no-models"),
           "CV04_PROFILE": "test-availability", "PARKING_MODE": "local"}
    with (
        patch.dict(os.environ, env),
        patch("backend.app.DATA", tmp_path),
        patch("backend.app.UPLOADS", tmp_path / "uploads"),
        TestClient(app, base_url="http://127.0.0.1:8040", client=("127.0.0.1", 50010)) as client,
    ):
        yield client


def test_default_sample_completes_with_the_built_in_baseline_only(clean_clone: TestClient):
    catalog = clean_clone.get(API + "/catalog").json()
    assert catalog["models"] == ["reference-v1"]
    default = catalog["sources"][0]
    assert default["hasReference"] is True
    saved = clean_clone.post(
        API + "/spaces",
        json={"sourceId": default["id"], "expectedVersion": 0, "spaces": default["suggestedSpaces"]},
    ).json()
    run = clean_clone.post(
        API + "/runs",
        json={"sourceId": default["id"], "configVersion": saved["configVersion"], "modelVersion": "reference-v1"},
    )
    assert run.status_code == 200
    body = run.json()
    assert body["total"] == len(default["suggestedSpaces"]) > 0
    assert (body["occupied"], body["free"], body["unknown"]) == (1, 1, 1)


def test_real_photo_samples_say_they_have_no_reference_image(clean_clone: TestClient):
    sources = {item["id"]: item for item in clean_clone.get(API + "/catalog").json()["sources"]}
    assert sources["pklot-ufpr04-sunny"]["hasReference"] is False
    assert sources["three-bay"]["hasReference"] is True


def test_recorded_sample_is_bound_to_the_distributed_photo_and_model(clean_clone: TestClient):
    folder = ROOT / "assets/samples"
    record = json.loads((folder / "pklot-ufpr04-sunny-recorded.json").read_text(encoding="utf-8"))
    source = next(item for item in clean_clone.get(API + "/catalog").json()["sources"]
                  if item["id"] == record["sourceId"])
    model = next(item for item in MANIFEST["models"] if item["modelId"] == record["modelId"])
    assert record["photoSha256"] == source["sampleHash"] == sha256_file(folder / "pklot-ufpr04-sunny.jpg")
    assert (record["modelSha256"], record["modelConfig"]) == (model["sha256"], model["config"])
    assert set(record["bays"]) == {bay["spaceId"] for bay in source["suggestedSpaces"]}


def prepare_real_photo(client: TestClient) -> dict:
    sources = client.get(API + "/catalog").json()["sources"]
    sample = next(item for item in sources if item["id"] == "pklot-ufpr04-sunny")
    saved = client.post(API + "/spaces", json={
        "sourceId": sample["id"], "expectedVersion": 0, "spaces": sample["suggestedSpaces"],
    })
    assert saved.status_code == 200
    return {"sourceId": sample["id"], "configVersion": saved.json()["configVersion"]}


def test_reference_only_photo_rejects_run_without_creating_history(clean_clone: TestClient):
    spec = prepare_real_photo(clean_clone)
    query = {"sourceId": spec["sourceId"]}
    response = clean_clone.post(API + "/runs", json={**spec, "modelVersion": "reference-v1"})
    assert (response.status_code, response.json().get("code")) == (422, "reference_required")
    assert clean_clone.get(API + "/runs", params=query).json() == []
    waiting = clean_clone.get(API + "/occupancy", params=query).json()
    assert (waiting["asOf"], waiting["reason"], waiting["unknown"]) == (None, "awaiting_run", 28)


def test_run_without_any_usable_observation_has_no_expiry(clean_clone: TestClient):
    default = clean_clone.get(API + "/catalog").json()["sources"][0]
    saved = clean_clone.post(API + "/spaces", json={
        "sourceId": default["id"], "expectedVersion": 0, "spaces": default["suggestedSpaces"],
    }).json()

    def legacy_replay(frames, spaces, adapter, **kwargs):
        return replay(frames, spaces, adapter, **{**kwargs, "reference": None})

    with patch("backend.app.replay", legacy_replay):
        run = clean_clone.post(API + "/runs", json={
            "sourceId": default["id"], "configVersion": saved["configVersion"], "modelVersion": "reference-v1",
        })
    assert run.status_code == 200
    assert run.json()["asOf"] is None
    occupancy = clean_clone.get(API + "/occupancy").json()
    assert (occupancy["asOf"], occupancy["reason"], occupancy["unknown"]) == (None, "no_observation", 3)


def test_removed_model_between_catalog_and_submit_preserves_previous_run(clean_clone: TestClient, tmp_path: Path):
    artifact = tmp_path / "tiny-cnn.onnx"
    shutil.copyfile(ROOT / "tests/fixtures/models/tiny-cnn.onnx", artifact)
    model = "cnn-mobilenetv3-v1"
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"models": [{
        "modelId": model, "kind": "cnn", "filename": artifact.name, "sha256": sha256_file(artifact),
    }]}), encoding="utf-8")
    app.state.models = ModelRegistry.from_manifest(manifest, tmp_path, strict=True)
    spec = prepare_real_photo(clean_clone)
    query = {"sourceId": spec["sourceId"]}
    assert model in clean_clone.get(API + "/catalog").json()["models"]
    first = clean_clone.post(API + "/runs", json={**spec, "modelVersion": model})
    assert first.status_code == 200
    before = clean_clone.get(API + "/occupancy", params=query).json()
    artifact.unlink()
    response = clean_clone.post(API + "/runs", json={**spec, "modelVersion": model})
    assert (response.status_code, response.json().get("code")) == (422, "model_unavailable")
    assert model not in clean_clone.get(API + "/catalog").json()["models"]
    assert clean_clone.get(API + "/runs", params=query).json() == [first.json()]
    assert clean_clone.get(API + "/occupancy", params=query).json() == before


def test_every_uninstalled_model_reports_how_to_get_it(clean_clone: TestClient):
    status = {item["modelId"]: item for item in clean_clone.get(API + "/catalog").json()["modelStatus"]}
    assert status["reference-v1"]["state"] == "available"
    for entry in MANIFEST["models"]:
        item = status[entry["modelId"]]
        assert item["state"] == "missing", entry["modelId"]
        assert item["acquire"], f"{entry['modelId']} needs acquisition steps"
        assert item["method"] in {"download", "train"}


def test_running_an_uninstalled_model_gives_a_specific_error(clean_clone: TestClient):
    default = clean_clone.get(API + "/catalog").json()["sources"][0]
    clean_clone.post(
        API + "/spaces",
        json={"sourceId": default["id"], "expectedVersion": 0, "spaces": default["suggestedSpaces"]},
    )
    response = clean_clone.post(
        API + "/runs", json={"sourceId": default["id"], "configVersion": 1, "modelVersion": "cnn-mobilenetv3-v1"}
    )
    assert (response.status_code, response.json()["code"]) == (422, "model_unavailable")


@pytest.mark.parametrize("entry", MANIFEST["models"], ids=lambda entry: entry["modelId"])
def test_documented_acquisition_commands_name_real_tools(entry: dict):
    acquire = entry["acquire"]
    assert acquire["method"] in {"download", "train"}
    commands = acquire["commands"]
    assert commands
    for command in commands:
        parts = command.split()
        assert parts[:2] == ["python", "-m"], command
        assert (ROOT / (parts[2].replace(".", "/") + ".py")).is_file(), command


def test_a_models_folder_override_replaces_the_project_cache(tmp_path: Path):
    """The model-free browser profile relies on this to ignore weights cached on the computer."""
    override = tmp_path / "elsewhere"
    override.mkdir()
    (override / "yolox_s.onnx").write_bytes(b"not the pinned model")
    env = {"PARKING_DATA_DIR": str(tmp_path), "CV04_PROFILE": "test-override", "PARKING_MODE": "local",
           "PARKING_MODELS_DIR": str(override)}
    with (
        patch.dict(os.environ, env),
        patch("backend.app.DATA", tmp_path),
        patch("backend.app.UPLOADS", tmp_path / "uploads"),
        TestClient(app, base_url="http://127.0.0.1:8040", client=("127.0.0.1", 50011)) as client,
    ):
        catalog = client.get(API + "/catalog").json()
    states = {item["modelId"]: item["state"] for item in catalog["modelStatus"]}
    assert states["detector-yolox-v1"] == "refused"
    assert states["cnn-mobilenetv3-v1"] == "missing"
    assert catalog["models"] == ["reference-v1"]
