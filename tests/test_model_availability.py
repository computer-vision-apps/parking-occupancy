"""A clean clone runs its default sample, and every model that is not installed says how to get it."""

import json
import os
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.storage import ROOT

API = "/api/v1/lots/demo"
MANIFEST = json.loads((ROOT / "models" / "manifest.json").read_text(encoding="utf-8"))


@pytest.fixture
def clean_clone(tmp_path: Path) -> Iterator[TestClient]:
    """The application as a fresh checkout sees it: no downloaded or trained model files."""
    env = {"PARKING_DATA_DIR": str(tmp_path), "CV04_PROFILE": "test-availability", "PARKING_MODE": "local"}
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
    assert body["occupied"] + body["free"] > 0


def test_real_photo_samples_say_they_have_no_reference_image(clean_clone: TestClient):
    sources = {item["id"]: item for item in clean_clone.get(API + "/catalog").json()["sources"]}
    assert sources["pklot-ufpr04-sunny"]["hasReference"] is False
    assert sources["three-bay"]["hasReference"] is True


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
