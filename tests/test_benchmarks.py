"""Tests for real PKLot evaluation bundle, failure gallery routes, and error handling."""

import os
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.benchmarks import load_benchmark_bundle, resolve_failure_image
from backend.storage import ParkingError


def test_real_evaluation_endpoint_and_failure_gallery_images(tmp_path: Path):
    profile = "test-bench-" + uuid4().hex[:12]
    with (
        patch.dict(os.environ, {"CV04_PROFILE": profile}),
        patch("backend.app.DATA", tmp_path),
        patch("backend.app.UPLOADS", tmp_path / "uploads"),
        TestClient(app, base_url="http://127.0.0.1:8040", client=("127.0.0.1", 50000)) as client,
    ):
        missing_lot = client.get("/api/v1/lots/other/evaluation/real")
        assert missing_lot.status_code == 404

        res = client.get("/api/v1/lots/demo/evaluation/real")
        assert res.status_code == 200
        body = res.json()
        assert body["real"]["dataset"] == "PKLot (CC BY 4.0)"
        assert set(body["real"]["models"]) >= {"classical-crop-v1", "cnn-mobilenetv3-v1", "detector-yolox-v1"}
        gallery = body["real"]["failureGallery"]
        assert 3 <= len(gallery) <= 5
        assert body["synthetic"]["dataset"].startswith("Synthetic")
        cnn = body["real"]["models"]["cnn-mobilenetv3-v1"]
        assert body["real"]["schemaVersion"] == 2
        assert cnn["crossLot"]["days"] == 36 and cnn["crossLot"]["falseVacancyCount"] <= cnn["crossLot"]["trueOccupiedCount"]
        low, high = cnn["crossLot"]["intervals"]["f1"]
        assert low <= cnn["crossLot"]["f1"] <= high
        assert "detector-yolox-v1-untuned" in body["real"]["models"]
        assert body["latency"]["models"]["cnn-mobilenetv3-v1"]["all"]["images"] > 0

        img_res = client.get(f"/media/failures/{gallery[0]['filename']}")
        assert img_res.status_code == 200
        assert img_res.headers["content-type"] == "image/png"
        assert img_res.content[:4] == b"\x89PNG"

        bad_name = client.get("/media/failures/../README.md")
        assert bad_name.status_code == 404
        missing_img = client.get("/media/failures/does-not-exist.png")
        assert missing_img.status_code == 404


def test_benchmark_loader_errors_and_path_checks(tmp_path: Path):
    with pytest.raises(ParkingError) as exc_info:
        load_benchmark_bundle(tmp_path)
    assert exc_info.value.status == 503

    (tmp_path / "evaluation-real.json").write_text("{bad json", encoding="utf-8")
    with pytest.raises(ParkingError) as exc_bad:
        load_benchmark_bundle(tmp_path)
    assert exc_bad.value.status == 503

    with pytest.raises(ParkingError) as exc_img:
        resolve_failure_image("../secret.png", tmp_path)
    assert exc_img.value.status == 404
