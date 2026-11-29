"""CPU, storage and HTTP acceptance tests against isolated loopback servers."""

import json
import os
import socket
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4

import cv2
import numpy as np

from backend.analysis import replay, score
from backend.app import admission, clip, local_database
from backend.boundary import LocalBoundary
from backend.fixture import (
    ACCEPTANCE,
    COVERED,
    FORMAT,
    FRAMES,
    PINS,
    ROOT,
    build_clip,
    calibration,
    load_clip,
)
from backend.storage import ParkingError, Store
from backend.vision import BASELINE, Crop, Observation, Smoother, Space, validate_spaces
from tools.baseline import run as run_baseline

DATA = ROOT / ".parking"
BASE = "/api/v1/lots/demo"
DEFAULT_SPACES = calibration(ACCEPTANCE)


class DomainTest(unittest.TestCase):
    def test_polygons_reject_bounds_winding_repeated_and_overlap(self):
        polygon = DEFAULT_SPACES[0]["polygon"]
        for points in (
            [[0, 0], [2, 0], [1, 1]],
            [polygon[i] for i in (0, 2, 1, 3)],
            [*polygon, polygon[0]],
            [[0, 0], [0.001, 0], [0, 0.001]],
            [[0, 0], [1, 0], [float("nan"), 1]],
            [[0, 0, 1], [1, 0], [1, 1]],
        ):
            with self.subTest(points=points), self.assertRaises(ValueError):
                Space.model_validate({"spaceId": "A", "polygon": points})
        valid = Space.model_validate(DEFAULT_SPACES[0])
        with self.assertRaisesRegex(ValueError, "duplicate_space"):
            validate_spaces([valid, valid])
        with self.assertRaisesRegex(ValueError, "overlapping_spaces"):
            validate_spaces([valid, valid.model_copy(update={"spaceId": "D"})])
        validate_spaces([valid, Space.model_validate(DEFAULT_SPACES[1])])

    def test_reject_self_intersecting_pentagram(self):
        points = [[0.5, 0.15], [0.71, 0.79], [0.16, 0.39], [0.84, 0.39], [0.29, 0.79]]
        with self.assertRaisesRegex(ValueError, "invalid_polygon"):
            Space.model_validate({"spaceId": "A", "polygon": points})

    def test_polygon_must_leave_a_usable_interior_after_mask_erosion(self):
        points = [[0.0, 0.4], [1.0, 0.4], [1.0, 0.408], [0.0, 0.408]]
        with self.assertRaisesRegex(ValueError, "invalid_polygon"):
            Space.model_validate({"spaceId": "A", "polygon": points})

    def test_smoother_immediate_unknown_and_recovers_after_consecutive_evidence(self):
        smoother = Smoother()
        free = Observation("FREE", 0.8, "clear_reference")
        lost = Observation("UNKNOWN", None, "poor_visibility")
        occupied = Observation("OCCUPIED", 0.8, "foreground")
        for reading in (free, free, lost, free, free):
            self.assertEqual(smoother.update(reading).state, "UNKNOWN")
        self.assertEqual(smoother.update(free), free)
        self.assertEqual(smoother.update(occupied), free)
        self.assertEqual(smoother.update(lost), lost)
        for reading in (occupied, occupied):
            self.assertEqual(smoother.update(reading).state, "UNKNOWN")
        self.assertEqual(smoother.update(occupied), occupied)

    def test_pin_rejects_truncation_bad_fps_and_changed_bytes(self):
        with TemporaryDirectory(dir=DATA) as tmp:
            folder = Path(tmp)
            info = build_clip(ACCEPTANCE, folder)
            path = folder / "three-bay.pkv"
            digest, frames = load_clip(path, PINS[ACCEPTANCE.id])
            self.assertEqual(info["sha256"], digest)
            self.assertEqual(frames.shape, (45, 280, 480, 3))
            original = path.read_bytes()
            for payload in (
                b"",
                original[:-1],
                original + b"\x00",
                original[:-1] + bytes([original[-1] ^ 1]),
                FORMAT[:8] + b"\x00\x19" + original[10:],
            ):
                path.write_bytes(payload)
                with self.assertRaisesRegex(ValueError, "invalid_clip"):
                    load_clip(path, digest)

    def test_acceptance_replay_and_coverage(self):
        with TemporaryDirectory(dir=DATA) as tmp:
            baseline, events = run_baseline(ACCEPTANCE, Path(tmp))
            covered, _ = run_baseline(COVERED, Path(tmp))
        self.assertEqual(baseline[-1], {"occupied": 1, "free": 1, "unknown": 1})
        self.assertEqual([index for index, _ in events], [0, 2, 12, 26])
        self.assertEqual(covered[:35], baseline[:35])
        self.assertTrue(all(frame == {"occupied": 0, "free": 0, "unknown": 3} for frame in covered[35:]))

    def test_confusion_and_delay_denominators(self):
        _, frames = load_clip(DATA / "fixtures" / "three-bay.pkv", PINS[ACCEPTANCE.id])
        spaces = [Space.model_validate(space) for space in DEFAULT_SPACES]
        for model in (BASELINE, "crop-exemplars-v1"):
            result = replay(ACCEPTANCE, spaces, frames, model)
            evidence = score(ACCEPTANCE, spaces, result)
            self.assertEqual(evidence["samples"], 135)
            self.assertEqual(evidence["falseVacancy"], {"count": 2, "denominator": 59})
            self.assertEqual(evidence["unknownCoverage"], {"count": 49, "denominator": 135})
            self.assertEqual(evidence["rawDelay"]["arrival"][0]["seconds"], 0)
            self.assertEqual(evidence["smoothedDelay"]["departure"][0]["seconds"], 0.4)
            self.assertFalse(score(ACCEPTANCE, spaces[:-1], result)["available"])
        with self.assertRaisesRegex(ValueError, "unknown_model"):
            replay(ACCEPTANCE, spaces, frames, "bogus")

    def test_missing_and_corrupt_catalog_input(self):
        with TemporaryDirectory(dir=DATA) as tmp, patch("backend.app.DATA", Path(tmp)):
            with self.assertRaisesRegex(ParkingError, "clip_unavailable") as missing:
                clip(ACCEPTANCE)
            self.assertEqual(missing.exception.status, 503)
            fixtures = Path(tmp) / "fixtures"
            fixtures.mkdir()
            (fixtures / "three-bay.pkv").write_bytes(FORMAT)
            with self.assertRaisesRegex(ParkingError, "invalid_clip") as corrupt:
                clip(ACCEPTANCE)
            self.assertEqual(corrupt.exception.status, 422)

    def test_processing_admission_releases_after_failure(self):
        with self.assertRaisesRegex(RuntimeError, "cancelled"):
            with admission():
                with self.assertRaisesRegex(ParkingError, "processing_busy") as busy:
                    with admission():
                        self.fail("A second processing slot was granted")
                self.assertEqual(busy.exception.status, 429)
                raise RuntimeError("cancelled")
        with admission():
            pass

    def test_ambiguous_foreground_is_unknown(self):
        _, frames = load_clip(DATA / "fixtures" / "three-bay.pkv", PINS[ACCEPTANCE.id])
        reference = frames[0].copy()
        space = Space.model_validate(DEFAULT_SPACES[0])
        crop = Crop(space, reference)
        candidate = reference.copy()
        rows, cols = np.nonzero(crop.mask)
        samples = len(rows) * 15 // 100
        candidate[crop.region][rows[:samples], cols[:samples]] = (150, 161, 172)
        reading = crop.observe(candidate)
        self.assertEqual(reading, Observation("UNKNOWN", None, "ambiguous_foreground"))

    def test_local_db_profile_and_actual_peer_boundary(self):
        with patch.dict(os.environ, {"CV04_PROFILE": "production"}):
            with self.assertRaisesRegex(RuntimeError, "invalid_local_profile"):
                local_database()
        self.assertEqual(LocalBoundary.request_error({"client": ("192.0.2.1", 99)}), ("loopback_required", 403))

    def test_calibration_conflict_at_run_commit_leaves_no_events(self):
        with TemporaryDirectory(dir=DATA) as tmp:
            store = Store(Path(tmp) / "test.sqlite3")
            _, frames = load_clip(DATA / "fixtures" / "three-bay.pkv", PINS[ACCEPTANCE.id])
            spaces = [Space.model_validate(space) for space in DEFAULT_SPACES]
            store.save(ACCEPTANCE, 0, spaces)
            result = replay(ACCEPTANCE, spaces, frames, BASELINE)
            store.save(ACCEPTANCE, 1, spaces[:-1])
            with self.assertRaisesRegex(ParkingError, "calibration_conflict"):
                store.record({"configVersion": 1}, ACCEPTANCE, spaces, result)
            with store.connection() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM state_events").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)


def available_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def serve(port: int, profile: str):
    with (
        TemporaryDirectory(dir=DATA, ignore_cleanup_errors=True) as tmp,
        (Path(tmp) / "server.log").open("w+b") as logs,
    ):
        stop = Path(tmp) / "stop"
        trace = ["-m", "coverage", "run", "--parallel-mode"] if os.getenv("CV04_TRACE_REQUESTS") else []
        process = subprocess.Popen(
            [sys.executable, *trace, "-m", "tests.local_server", str(port), str(stop)],
            cwd=ROOT,
            env={**os.environ, "CV04_PROFILE": profile},
            stdout=logs,
            stderr=logs,
        )
        try:
            deadline = monotonic() + 12
            while process.poll() is None and monotonic() < deadline:
                try:
                    if exchange(port, "/health/live") == (200, {"project": "CV-04", "status": "ok"}):
                        break
                except (TimeoutError, URLError):
                    sleep(0.05)
            else:
                logs.seek(0)
                raise RuntimeError(logs.read().decode(errors="replace"))
            yield
        finally:
            stop.touch()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=5)


def exchange(port: int, path: str, body=None, headers=None) -> tuple[int, dict]:
    message = Request(
        f"http://127.0.0.1:{port}{path}",
        data=None if body is None else json.dumps(body).encode(),
        headers=headers or ({} if body is None else {"Content-Type": "application/json"}),
    )
    try:
        with urlopen(message, timeout=2) as response:
            return response.status, json.load(response)
    except HTTPError as error:
        return error.code, json.load(error)


class ApiTest(unittest.TestCase):
    def setUp(self):
        self.port = available_port()
        self.profile = "test-" + uuid4().hex
        self.db = DATA / f"{self.profile}.sqlite3"
        self.addCleanup(self.db.unlink, missing_ok=True)

    def api(self, path: str, body=None, status: int = 200):
        code, value = exchange(self.port, BASE + path, body)
        self.assertEqual(code, status, value)
        return value

    def save(self, version=0, spaces=None, status=200):
        return self.api(
            "/spaces",
            {
                "sourceId": "three-bay",
                "expectedVersion": version,
                "spaces": DEFAULT_SPACES if spaces is None else spaces,
            },
            status,
        )

    def replay(self, version=1, source="three-bay", model=BASELINE, status=200):
        return self.api("/runs", {"sourceId": source, "configVersion": version, "modelVersion": model}, status)

    def test_calibration_to_occupancy_covered_feed_and_process_restart(self):
        with serve(self.port, self.profile):
            self.assertEqual(self.replay(status=409)["code"], "calibration_required")
            self.assertEqual(self.save()["configVersion"], 1)
            self.assertEqual(self.save(1)["configVersion"], 1)
            result = self.replay()
            path = "/runs/" + result["runId"]
            old_events = self.api(path)["events"]
            self.assertEqual(len(old_events), 7)
            self.assertEqual(tuple(result[key] for key in ("occupied", "free", "unknown")), (1, 1, 1))
            current = self.api("/occupancy")
            self.assertFalse(current["stale"])
            self.assertEqual(current["free"], 1)
            covered = self.replay(source="covered-feed")
            self.assertEqual(tuple(covered[key] for key in ("occupied", "free", "unknown")), (0, 0, 3))
            after_loss = self.api("/occupancy?sourceId=covered-feed")
            self.assertTrue(after_loss["stale"])
            self.assertEqual(after_loss["reason"], "observation_lost")
            self.assertIsNotNone(after_loss["asOf"])
            self.assertEqual(after_loss["free"], 0)
            correction = {"frame": 10, "spaceId": "A", "label": "OCCUPIED"}
            self.assertEqual(
                self.api(path + "/corrections", correction), self.api(path + "/corrections", correction)
            )
            self.assertEqual(len(self.api(path)["corrections"]), 1)
            self.assertEqual(
                self.api(path + "/corrections", {**correction, "spaceId": "Z"}, 404)["code"], "space_not_found"
            )
            self.assertEqual(self.api(path + "/evaluation")["samples"], 135)
        with serve(self.port, self.profile):
            self.assertEqual(self.replay(), result)
            self.assertEqual(self.api(path)["events"], old_events)
            self.assertEqual(len(self.api("/runs")), 1)
            self.assertEqual(len(self.api(path)["corrections"]), 1)
            replay2 = self.replay(model="crop-exemplars-v1")
            self.assertNotEqual(replay2["runId"], result["runId"])
            self.assertEqual(len(self.api("/runs")), 2)

    def test_conflicts_invalid_geometry_and_expiration(self):
        with serve(self.port, self.profile):
            self.save()
            run = self.replay()
            changed = [dict(space) for space in DEFAULT_SPACES[:-1]]
            conflict = self.save(0, changed, 409)
            self.assertEqual(conflict["code"], "calibration_conflict")
            overlap = [DEFAULT_SPACES[0], {"spaceId": "X", "polygon": DEFAULT_SPACES[0]["polygon"]}]
            self.assertEqual(self.save(1, overlap, 422)["code"], "overlapping_spaces")
            with Store(self.db).connection(write=True) as db:
                as_of = (datetime.now(UTC) - timedelta(seconds=31)).isoformat()
                db.execute("UPDATE runs SET as_of = ? WHERE run_id = ?", (as_of, run["runId"]))
            expired = self.api("/occupancy")
            self.assertEqual((expired["stale"], expired["free"], expired["unknown"]), (True, 0, 3))
            self.assertEqual(expired["reason"], "expired")
            self.assertEqual(self.save(1, changed)["configVersion"], 2)
            self.assertEqual(self.api("/occupancy")["unknown"], 2)
            self.assertEqual(self.replay(status=409)["code"], "calibration_conflict")
            new = self.replay(version=2)
            self.assertFalse(self.api("/runs/" + new["runId"] + "/evaluation")["available"])
            self.assertEqual(self.api("/runs/" + run["runId"])["total"], 3)

    def test_concurrent_calibration_has_one_winner(self):
        with serve(self.port, self.profile), ThreadPoolExecutor(max_workers=2) as pool:

            def submit(spaces):
                return exchange(
                    self.port, BASE + "/spaces", {"sourceId": "three-bay", "expectedVersion": 0, "spaces": spaces}
                )[0]

            codes = list(pool.map(submit, (DEFAULT_SPACES, DEFAULT_SPACES[:-1])))
            self.assertEqual(sorted(codes), [200, 409])
            self.assertEqual(self.api("/spaces")["configVersion"], 1)

    def test_loopback_stream_body_and_owned_source(self):
        body = {"sourceId": "three-bay", "expectedVersion": 0, "spaces": DEFAULT_SPACES}
        with serve(self.port, self.profile):
            for headers, expect in (
                ({"Host": "invalid.example"}, 400),
                ({"Origin": "http://invalid.example"}, 403),
                ({"Sec-Fetch-Site": "cross-site"}, 403),
            ):
                self.assertEqual(exchange(self.port, BASE + "/spaces", headers=headers)[0], expect)
            self.assertEqual(exchange(self.port, BASE + "/spaces", body, {"Content-Type": "text/plain"})[0], 415)
            self.assertEqual(self.replay(source="../three-bay", status=404)["code"], "source_not_found")
            self.assertEqual(self.replay(model="invalid", status=422)["code"], "invalid_request")
            self.assertEqual(self.api("/runs/" + "0" * 64, status=404)["code"], "run_not_found")
            self.assertEqual(exchange(self.port, "/api/v1/lots/other/catalog")[0], 404)
            with urlopen(f"http://127.0.0.1:{self.port}/favicon.ico", timeout=2) as response:
                self.assertEqual(response.status, 204)
            with urlopen(f"http://127.0.0.1:{self.port}/parking-occupancy.model.json", timeout=2) as response:
                self.assertEqual(json.load(response)["schemaVersion"], 1)
            connection = HTTPConnection("127.0.0.1", self.port, timeout=2)
            try:
                chunks = (b"x" * 6000 for _ in range(7))
                connection.request(
                    "POST", BASE + "/spaces", chunks, {"Content-Type": "application/json"}, encode_chunked=True
                )
                with connection.getresponse() as response:
                    self.assertEqual(response.status, 413)
                    self.assertEqual(json.load(response)["code"], "body_too_large")
            finally:
                connection.close()
            self.assertEqual(self.api("/spaces")["configVersion"], 0)
            with urlopen(f"http://127.0.0.1:{self.port}{BASE}/frame?frame={FRAMES - 1}", timeout=2) as response:
                self.assertEqual(response.headers.get_content_type(), "image/png")
                image = cv2.imdecode(np.frombuffer(response.read(), np.uint8), cv2.IMREAD_COLOR)
                self.assertEqual(image.shape, (280, 480, 3))


if __name__ == "__main__":
    unittest.main()
