"""Tests for M6 public demo mode: host binding, rate limits, concurrency, TTL cleanup, CPU cap, and sample catalog."""

import io
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.analysis import CpuBudgetExceeded, replay
from backend.app import app
from backend.demo_guard import (
    MAX_DEMO_TTL_SECONDS,
    SlidingWindowRateLimiter,
    allowed_hosts_set,
    cleanup_upload_files,
    demo_cpu_cap_seconds,
    demo_heavy_rpm,
    demo_ttl_seconds,
    is_demo_mode,
    validate_bind_host,
)
from backend.serve import main as serve_main
from backend.storage import Store
from backend.vision import ReferenceAdapter, Space


def _png_bytes() -> bytes:
    img = np.full((90, 120, 3), 120, dtype=np.uint8)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return bytes(buf)


def test_bind_host_and_ttl_clamping():
    assert not is_demo_mode({})
    assert is_demo_mode({"PARKING_MODE": "demo"})
    assert is_demo_mode({"CV04_PROFILE": "DEMO"})
    assert validate_bind_host("127.0.0.1", demo=False) == "127.0.0.1"
    with pytest.raises(ValueError, match="Only demo mode"):
        validate_bind_host("0.0.0.0", demo=False)
    assert validate_bind_host("0.0.0.0", demo=True) == "0.0.0.0"

    assert demo_ttl_seconds({"PARKING_DEMO_TTL_SECONDS": "99999"}) == MAX_DEMO_TTL_SECONDS
    assert demo_ttl_seconds({"PARKING_DEMO_TTL_SECONDS": "5"}) == 30
    assert demo_ttl_seconds({"PARKING_DEMO_TTL_SECONDS": "bad"}) == 900
    assert demo_cpu_cap_seconds({"PARKING_DEMO_CPU_SECONDS": "bad"}) == 15.0
    assert demo_cpu_cap_seconds({"PARKING_DEMO_CPU_SECONDS": "99"}) == 30.0
    assert demo_heavy_rpm({"PARKING_DEMO_RPM": "bad"}) == 12
    assert demo_heavy_rpm({"PARKING_DEMO_RPM": "5"}) == 5
    assert allowed_hosts_set({"PARKING_ALLOWED_HOSTS": " a.example, b.example "}) == {"a.example", "b.example"}
    assert allowed_hosts_set({"PARKING_ALLOWED_HOSTS": ""}) is None
    with pytest.raises(ValueError, match="empty_bind_host"):
        validate_bind_host(" ", demo=True)

    with patch.dict(os.environ, {"PARKING_MODE": "local", "CV04_PROFILE": "local"}):
        assert serve_main(["--host", "0.0.0.0"]) == 2


def test_rate_limiter_and_demo_http_boundary(tmp_path: Path):
    limiter = SlidingWindowRateLimiter(heavy_limit=2, general_limit=5)
    assert limiter.check("1.2.3.4", heavy=True, now=10.0) is None
    assert limiter.check("1.2.3.4", heavy=True, now=11.0) is None
    wait = limiter.check("1.2.3.4", heavy=True, now=12.0)
    assert isinstance(wait, int) and wait >= 1
    assert limiter.check("1.2.3.4", heavy=True, now=75.0) is None

    png = _png_bytes()
    env = {
        "PARKING_MODE": "demo",
        "PARKING_DATA_DIR": str(tmp_path),
        "PARKING_DEMO_RPM": "3",
        "PARKING_DEMO_CONCURRENCY": "1",
        "PARKING_ALLOWED_HOSTS": "demo.example.com",
    }
    with (
        patch.dict(os.environ, env),
        patch("backend.app.DATA", tmp_path),
        patch("backend.app.UPLOADS", tmp_path / "uploads"),
        TestClient(app, base_url="https://demo.example.com", client=("203.0.113.9", 44321)) as client,
    ):
        cat = client.get("/api/v1/lots/demo/catalog")
        assert cat.status_code == 200
        body = cat.json()
        assert body["mode"] == "demo"
        source_ids = [s["id"] for s in body["sources"]]
        assert "pklot-ufpr04-sunny" in source_ids
        assert "three-bay" in source_ids

        # Origin mismatch rejected in demo mode
        bad_origin = client.get("/api/v1/lots/demo/catalog", headers={"Origin": "https://evil.example"})
        assert bad_origin.status_code == 403

        # Wrong host rejected in demo mode
        bad_host = client.get("/api/v1/lots/demo/catalog", headers={"Host": "other.example.com"})
        assert bad_host.status_code == 400

        # Global concurrency check before decode returns 429 + Retry-After
        assert app.state.demo_semaphore.acquire(blocking=False)
        try:
            busy = client.post(
                "/api/v1/lots/demo/uploads",
                files=[("files", ("lot.png", io.BytesIO(png), "image/png"))],
                headers={"Origin": "https://demo.example.com"},
            )
            assert busy.status_code == 429
            assert busy.headers["retry-after"] == "2"
        finally:
            app.state.demo_semaphore.release()

        # Busy probe counted 1 heavy request; next 2 succeed, 4th triggers rate limit (RPM=3)
        for i in range(2):
            ok_up = client.post(
                "/api/v1/lots/demo/uploads",
                files=[("files", (f"lot-{i}.png", io.BytesIO(png), "image/png"))],
                headers={"Origin": "https://demo.example.com"},
            )
            assert ok_up.status_code == 201
        throttled = client.post(
            "/api/v1/lots/demo/uploads",
            files=[("files", ("lot-2.png", io.BytesIO(png), "image/png"))],
            headers={"Origin": "https://demo.example.com"},
        )
        assert throttled.status_code == 429
        assert int(throttled.headers["retry-after"]) >= 1
        assert throttled.json()["code"] == "rate_limited"


def test_demo_ttl_cleanup_and_cpu_budget(tmp_path: Path):
    png = _png_bytes()
    env = {"PARKING_MODE": "demo", "PARKING_DATA_DIR": str(tmp_path), "PARKING_DEMO_TTL_SECONDS": "60"}
    with (
        patch.dict(os.environ, env),
        patch("backend.app.DATA", tmp_path),
        patch("backend.app.UPLOADS", tmp_path / "uploads"),
        TestClient(app, base_url="http://127.0.0.1:8040", client=("127.0.0.1", 50000)) as client,
    ):
        up = client.post(
            "/api/v1/lots/demo/uploads",
            files=[("files", ("temp.png", io.BytesIO(png), "image/png"))],
        )
        assert up.status_code == 201
        sid = up.json()["source"]["id"]
        up_folder = tmp_path / "uploads" / sid
        assert up_folder.is_dir()

        future = datetime.now(UTC) + timedelta(minutes=2)
        store: Store = app.state.store
        removed = store.purge_expired(max_age_seconds=60, now=future)
        assert sid in removed
        cleanup_upload_files(tmp_path / "uploads", removed, 60)
        assert not up_folder.exists()
        assert store.get_uploaded_source(sid, tmp_path / "uploads") is None

    # CPU budget enforcement during replay
    frames = [np.zeros((120, 160, 3), dtype=np.uint8) for _ in range(10)]
    spaces = [Space(spaceId="A", polygon=[[0.1, 0.1], [0.4, 0.1], [0.4, 0.8], [0.1, 0.8]])]
    with pytest.raises(CpuBudgetExceeded):
        replay(frames, spaces, ReferenceAdapter(), cpu_budget_seconds=-1.0)
