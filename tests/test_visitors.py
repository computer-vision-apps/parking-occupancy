"""Public demo: each visitor sees only their own uploads, calibrations, runs and corrections."""

import io
import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.app import app
from backend.demo_guard import cleanup_upload_files
from backend.storage import ROOT, Store
from tools.evaluate import synthetic_classical_adapter

API = "/api/v1/lots/demo"
HOST = "https://demo.example.com"
SAMPLE = "three-bay"


def png(seed: int = 0) -> bytes:
    image = np.random.default_rng(seed).integers(40, 200, (90, 120, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".png", image)
    assert ok
    return bytes(buf)


class Demo:
    def __init__(self, tmp: Path, **env: str):
        self.tmp = tmp
        self.env = {
            "PARKING_MODE": "demo",
            "PARKING_DATA_DIR": str(tmp),
            "PARKING_DEMO_TTL_SECONDS": "600",
            "PARKING_DEMO_RPM": "100",
            **env,
        }

    def visitor(self, octet: int) -> TestClient:
        return TestClient(app, base_url=HOST, client=(f"203.0.113.{octet}", 40000 + octet))


@pytest.fixture
def demo(tmp_path: Path) -> Iterator[Demo]:
    config = Demo(tmp_path)
    with (
        patch.dict(os.environ, config.env),
        patch("backend.app.DATA", tmp_path),
        patch("backend.app.UPLOADS", tmp_path / "uploads"),
        TestClient(app, base_url=HOST),  # runs the application lifespan for the test
    ):
        with TestClient(app, base_url=HOST) as _:
            yield config


def upload(client: TestClient, seed: int = 0) -> str:
    response = client.post(API + "/uploads", files=[("files", ("lot.png", io.BytesIO(png(seed)), "image/png"))])
    assert response.status_code == 201, response.text
    return response.json()["source"]["id"]


def sample_spaces(client: TestClient) -> list[dict]:
    catalog = client.get(API + "/catalog").json()
    return next(item for item in catalog["sources"] if item["id"] == SAMPLE)["suggestedSpaces"]


def calibrate(client: TestClient, source_id: str, spaces: list[dict], version: int = 0) -> dict:
    response = client.post(
        API + "/spaces", json={"sourceId": source_id, "expectedVersion": version, "spaces": spaces}
    )
    assert response.status_code == 200, response.text
    return response.json()


def run(client: TestClient, source_id: str, version: int, model: str = "reference-v1") -> dict:
    response = client.post(
        API + "/runs", json={"sourceId": source_id, "configVersion": version, "modelVersion": model}
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_a_visitor_never_sees_or_touches_another_visitors_upload(demo: Demo):
    alice, bob = demo.visitor(1), demo.visitor(2)
    source_id = upload(alice)
    assert source_id in [item["id"] for item in alice.get(API + "/catalog").json()["sources"]]
    assert source_id not in [item["id"] for item in bob.get(API + "/catalog").json()["sources"]]
    query = f"?sourceId={source_id}"
    for path in ("/frame" + query + "&frame=0", "/spaces" + query, "/occupancy" + query, "/runs" + query,
                 "/layouts/export" + query):
        response = bob.get(API + path)
        assert (response.status_code, response.json()["code"]) == (404, "source_not_found"), path
    write = bob.post(API + "/spaces", json={"sourceId": source_id, "expectedVersion": 0, "spaces": sample_spaces(bob)})
    assert write.status_code == 404
    started = bob.post(API + "/runs", json={"sourceId": source_id, "configVersion": 1, "modelVersion": "reference-v1"})
    assert started.status_code == 404
    imported = bob.post(API + "/layouts/import", json={"sourceId": source_id, "format": "json", "content": "{}"})
    assert imported.status_code == 404
    assert alice.get(API + "/frame" + query + "&frame=0").status_code == 200


def test_public_sample_calibrations_and_runs_are_private_to_each_visitor(demo: Demo):
    alice, bob = demo.visitor(1), demo.visitor(2)
    spaces = sample_spaces(alice)
    saved = calibrate(alice, SAMPLE, spaces)
    assert saved["configVersion"] == 1
    assert bob.get(API + "/spaces?sourceId=" + SAMPLE).json()["configVersion"] == 0
    assert bob.get(API + "/spaces?sourceId=" + SAMPLE).json()["spaces"] == []
    first = run(alice, SAMPLE, 1)
    assert alice.get(API + "/runs?sourceId=" + SAMPLE).json()[0]["runId"] == first["runId"]
    assert bob.get(API + "/runs?sourceId=" + SAMPLE).json() == []
    assert bob.get(API + "/occupancy?sourceId=" + SAMPLE).json()["runId"] is None
    # Bob starts from revision 0 without a conflict and gets a different run identity.
    calibrate(bob, SAMPLE, spaces)
    assert run(bob, SAMPLE, 1)["runId"] != first["runId"]


def test_run_details_evaluation_and_corrections_belong_to_the_run_owner(demo: Demo):
    alice, bob = demo.visitor(1), demo.visitor(2)
    calibrate(alice, SAMPLE, sample_spaces(alice))
    run_id = run(alice, SAMPLE, 1)["runId"]
    assert alice.get(f"{API}/runs/{run_id}").status_code == 200
    assert alice.get(f"{API}/runs/{run_id}/evaluation").status_code == 200
    for path in (f"{API}/runs/{run_id}", f"{API}/runs/{run_id}/evaluation"):
        assert (bob.get(path).status_code, bob.get(path).json()["code"]) == (404, "run_not_found")
    correction = {"spaceId": "A", "frame": 0, "label": "FREE"}
    assert bob.post(f"{API}/runs/{run_id}/corrections", json=correction).status_code == 404
    assert alice.get(f"{API}/runs/{run_id}").json()["corrections"] == []


def test_identity_cookie_is_opaque_http_only_and_stable(demo: Demo):
    alice = demo.visitor(1)
    first = alice.get(API + "/catalog")
    cookie = first.headers["set-cookie"]
    assert "parking_visitor=" in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie.replace("Lax", "lax")
    assert "Secure" in cookie and "Max-Age=600" in cookie
    assert "set-cookie" not in alice.get(API + "/catalog").headers  # same browser keeps its identity
    source_id = upload(alice)
    assert source_id in [item["id"] for item in alice.get(API + "/catalog").json()["sources"]]


def test_duplicate_or_malformed_identity_cookies_are_rejected_or_replaced(demo: Demo):
    visitor = demo.visitor(1)
    token = "a" * 43
    duplicate = visitor.get(API + "/catalog", headers={"Cookie": f"parking_visitor={token}; parking_visitor={'b' * 43}"})
    assert (duplicate.status_code, duplicate.json()["code"]) == (400, "invalid_visitor")
    malformed = visitor.get(API + "/catalog", headers={"Cookie": "parking_visitor=../../etc"})
    assert malformed.status_code == 200
    assert "parking_visitor=" in malformed.headers["set-cookie"]


def test_a_visitor_over_their_own_upload_cap_loses_only_their_oldest_upload(tmp_path: Path):
    config = Demo(tmp_path, PARKING_DEMO_UPLOADS_PER_VISITOR="2", PARKING_DEMO_MAX_UPLOADS="10")
    with (
        patch.dict(os.environ, config.env),
        patch("backend.app.DATA", tmp_path),
        patch("backend.app.UPLOADS", tmp_path / "uploads"),
        TestClient(app, base_url=HOST),
    ):
        with TestClient(app, base_url=HOST):
            alice, bob = config.visitor(1), config.visitor(2)
            bobs = upload(bob, 9)
            mine = [upload(alice, seed) for seed in range(3)]
            listed = [item["id"] for item in alice.get(API + "/catalog").json()["sources"]]
            assert mine[0] not in listed and mine[1] in listed and mine[2] in listed
            assert not (tmp_path / "uploads" / mine[0]).exists()
            assert bobs in [item["id"] for item in bob.get(API + "/catalog").json()["sources"]]


def test_a_full_demo_refuses_new_uploads_instead_of_evicting_other_visitors(tmp_path: Path):
    config = Demo(tmp_path, PARKING_DEMO_UPLOADS_PER_VISITOR="5", PARKING_DEMO_MAX_UPLOADS="2")
    with (
        patch.dict(os.environ, config.env),
        patch("backend.app.DATA", tmp_path),
        patch("backend.app.UPLOADS", tmp_path / "uploads"),
        TestClient(app, base_url=HOST),
    ):
        with TestClient(app, base_url=HOST):
            alice, bob, carol = config.visitor(1), config.visitor(2), config.visitor(3)
            kept = [upload(alice, 1), upload(bob, 2)]
            refused = carol.post(API + "/uploads", files=[("files", ("a.png", io.BytesIO(png(3)), "image/png"))])
            assert (refused.status_code, refused.json()["code"]) == (429, "demo_capacity")
            assert int(refused.headers["retry-after"]) >= 1
            assert kept[0] in [item["id"] for item in alice.get(API + "/catalog").json()["sources"]]
            assert kept[1] in [item["id"] for item in bob.get(API + "/catalog").json()["sources"]]


def test_expiry_removes_an_uploads_files_calibration_runs_and_rows(demo: Demo):
    alice = demo.visitor(1)
    source_id = upload(alice)
    frame_shape = alice.get(API + "/catalog").json()["sources"][0]
    assert frame_shape
    box = [[0.1, 0.1], [0.4, 0.1], [0.4, 0.8], [0.1, 0.8]]
    calibrate(alice, source_id, [{"spaceId": "A", "polygon": box}])
    adapter = synthetic_classical_adapter()
    app.state.models.register(adapter)
    run(alice, source_id, 1, adapter.model_id)
    folder = demo.tmp / "uploads" / source_id
    assert folder.is_dir()
    store: Store = app.state.store
    removed = store.purge_expired(max_age_seconds=600, now=datetime.now(UTC) + timedelta(minutes=11))
    cleanup_upload_files(demo.tmp / "uploads", removed, 600)
    assert source_id in removed and not folder.exists()
    with closing(sqlite3.connect(store.path)) as db:
        for table in ("sources", "calibrations", "runs"):
            assert db.execute(f"SELECT COUNT(*) FROM {table} WHERE camera = ? OR source_id = ?"
                              if table == "sources" else f"SELECT COUNT(*) FROM {table} WHERE camera = ?",
                              (source_id, source_id) if table == "sources" else (source_id,)).fetchone()[0] == 0


def test_only_the_owner_can_remove_an_upload_with_its_files_bays_and_runs(demo: Demo):
    alice, bob = demo.visitor(1), demo.visitor(2)
    source_id = upload(alice)
    calibrate(alice, source_id, [{"spaceId": "A", "polygon": [[0.1, 0.1], [0.4, 0.1], [0.4, 0.8], [0.1, 0.8]]}])
    adapter = synthetic_classical_adapter()
    app.state.models.register(adapter)
    run_id = run(alice, source_id, 1, adapter.model_id)["runId"]
    folder = demo.tmp / "uploads" / source_id
    refused = bob.delete(API + "/uploads/" + source_id)
    assert (refused.status_code, refused.json()["code"]) == (404, "source_not_found")
    foreign = alice.delete(API + "/uploads/" + source_id, headers={"Origin": "https://evil.example.com"})
    assert (foreign.status_code, foreign.json()["code"]) == (403, "invalid_origin")
    assert folder.is_dir()
    removed = alice.delete(API + "/uploads/" + source_id)
    assert (removed.status_code, removed.json()) == (200, {"removed": source_id})
    assert not folder.exists()
    assert source_id not in [item["id"] for item in alice.get(API + "/catalog").json()["sources"]]
    assert alice.get(f"{API}/runs/{run_id}").status_code == 404
    with closing(sqlite3.connect(app.state.store.path)) as db:
        assert db.execute("SELECT COUNT(*) FROM sources WHERE source_id = ?", (source_id,)).fetchone()[0] == 0
        for table in ("calibrations", "runs"):
            assert db.execute(f"SELECT COUNT(*) FROM {table} WHERE camera = ?", (source_id,)).fetchone()[0] == 0
    again = alice.delete(API + "/uploads/" + source_id)
    assert (again.status_code, again.json()["code"]) == (404, "source_not_found")


def test_bundled_samples_and_unknown_lots_cannot_be_removed(demo: Demo):
    alice = demo.visitor(1)
    sample = alice.delete(API + "/uploads/" + SAMPLE)
    assert (sample.status_code, sample.json()["code"]) == (422, "invalid_request")
    other_lot = alice.delete("/api/v1/lots/other/uploads/upload-0123456789ab")
    assert (other_lot.status_code, other_lot.json()["code"]) == (404, "lot_not_found")
    assert SAMPLE in [item["id"] for item in alice.get(API + "/catalog").json()["sources"]]


def test_a_removal_that_cannot_delete_the_files_keeps_the_upload_to_retry(demo: Demo):
    alice = demo.visitor(1)
    source_id = upload(alice)
    with patch("backend.demo_guard.shutil.rmtree", side_effect=PermissionError("in use")):
        failed = alice.delete(API + "/uploads/" + source_id)
    assert (failed.status_code, failed.json()["code"]) == (503, "removal_incomplete")
    assert source_id in [item["id"] for item in alice.get(API + "/catalog").json()["sources"]]
    assert alice.delete(API + "/uploads/" + source_id).status_code == 200


def test_the_stated_retention_minutes_never_understate_the_configured_time(tmp_path: Path):
    config = Demo(tmp_path, PARKING_DEMO_TTL_SECONDS="89")
    with (
        patch.dict(os.environ, config.env),
        patch("backend.app.DATA", tmp_path),
        patch("backend.app.UPLOADS", tmp_path / "uploads"),
        TestClient(app, base_url=HOST),
    ):
        assert config.visitor(1).get(API + "/catalog").json()["demoTtlMinutes"] == 2


def test_local_mode_keeps_uploads_until_they_are_removed(tmp_path: Path):
    env = {"PARKING_DATA_DIR": str(tmp_path), "CV04_PROFILE": "test-retention", "PARKING_MODE": "local"}
    local = {"base_url": "http://127.0.0.1:8040", "client": ("127.0.0.1", 50003)}
    with (
        patch.dict(os.environ, env),
        patch("backend.app.DATA", tmp_path),
        patch("backend.app.UPLOADS", tmp_path / "uploads"),
    ):
        with TestClient(app, **local) as client:
            source_id = upload(client)
            with closing(sqlite3.connect(app.state.store.path)) as db:
                expiry = db.execute("SELECT expires_at FROM sources WHERE source_id = ?", (source_id,)).fetchone()
            assert expiry == (None,)
        with TestClient(app, **local) as restarted:
            assert source_id in [item["id"] for item in restarted.get(API + "/catalog").json()["sources"]]
            assert restarted.delete(API + "/uploads/" + source_id).status_code == 200
        with TestClient(app, **local) as restarted:
            assert source_id not in [item["id"] for item in restarted.get(API + "/catalog").json()["sources"]]
        assert not (tmp_path / "uploads" / source_id).exists()


def test_local_mode_is_a_single_user_profile_without_cookies(tmp_path: Path):
    env = {"PARKING_DATA_DIR": str(tmp_path), "CV04_PROFILE": "test-visitors"}
    with (
        patch.dict(os.environ, env, clear=False),
        patch.dict(os.environ, {"PARKING_MODE": "local"}),
        patch("backend.app.DATA", tmp_path),
        patch("backend.app.UPLOADS", tmp_path / "uploads"),
        TestClient(app, base_url="http://127.0.0.1:8040", client=("127.0.0.1", 50001)) as first,
    ):
        source_id = upload(first)
        assert "set-cookie" not in first.get(API + "/catalog").headers
        second = TestClient(app, base_url="http://127.0.0.1:8040", client=("127.0.0.1", 50002))
        assert source_id in [item["id"] for item in second.get(API + "/catalog").json()["sources"]]


def test_upgrade_from_the_previous_schema_keeps_existing_rows_for_the_local_profile(tmp_path: Path):
    path = tmp_path / "old.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.executescript((ROOT / "migrations" / "001.sql").read_text(encoding="utf-8"))
        db.executescript((ROOT / "migrations" / "002.sql").read_text(encoding="utf-8"))
        db.execute("INSERT INTO calibrations VALUES ('cam', 1, '[]', '2026-01-01T00:00:00.000+00:00')")
        db.execute(
            "INSERT INTO runs (run_id, camera, version, source, source_hash, model, started_at, completed_at, "
            "final_spaces, evaluation, performance) VALUES ('r1', 'cam', 1, 's', 'h', 'm', 't', 't', '[]', '{}', '{}')"
        )
        db.execute("INSERT INTO state_events VALUES ('r1', 0, 'A', 'FREE', 0.9, 'x')")
        db.execute("INSERT INTO corrections VALUES ('r1', 0, 'A', 'FREE', 't')")
    store = Store(path)
    with store.connection() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT owner FROM runs WHERE run_id = 'r1'").fetchone()[0] == "local"
        assert db.execute("SELECT COUNT(*) FROM state_events").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM corrections").fetchone()[0] == 1
        assert db.execute("SELECT owner FROM calibrations").fetchone()[0] == "local"


def test_the_same_sample_can_be_calibrated_by_two_owners_in_the_database(tmp_path: Path):
    store = Store(tmp_path / "fresh.sqlite3")
    with store.connection() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 3
        columns = {row[1] for row in db.execute("PRAGMA table_info(runs)")}
    assert "owner" in columns
