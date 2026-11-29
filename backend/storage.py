"""Versioned calibration and atomic replay results for the local parking lot."""

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

from backend.analysis import Replay, score
from backend.fixture import ACCEPTANCE, COVERED, FPS, FRAMES, ROOT, Scene
from backend.vision import STATES, Space, validate_spaces

FRESH_SECONDS = 30


class ParkingError(Exception):
    def __init__(self, code: str, status: int = 409):
        self.code, self.status = code, status
        super().__init__(code)


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def camera(scene: Scene) -> str:
    return "demo-camera" if scene in (ACCEPTANCE, COVERED) else scene.id


def totals(spaces: list[dict]) -> dict:
    return {state.lower(): sum(space["state"] == state for space in spaces) for state in STATES}


class Store:
    def __init__(self, path: Path):
        self.path = path
        with self.connection() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.executescript((ROOT / "migrations" / "001.sql").read_text(encoding="utf-8"))
            elif version != 1:
                raise RuntimeError("unsupported_database_version")

    @contextmanager
    def connection(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=2, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def current(db: sqlite3.Connection, scene: Scene) -> dict:
        row = db.execute(
            "SELECT version, spaces FROM calibrations WHERE camera = ? ORDER BY version DESC LIMIT 1",
            (camera(scene),),
        ).fetchone()
        return {
            "sourceId": scene.id,
            "configVersion": row["version"] if row else 0,
            "spaces": json.loads(row["spaces"]) if row else [],
        }

    def calibration(self, scene: Scene) -> dict:
        with self.connection() as db:
            return self.current(db, scene)

    def save(self, scene: Scene, expected: int, spaces: list[Space]) -> dict:
        validate_spaces(spaces)
        with self.connection(write=True) as db:
            current = self.current(db, scene)
            if expected != current["configVersion"]:
                raise ParkingError("calibration_conflict")
            payload = [space.model_dump() for space in sorted(spaces, key=lambda item: item.spaceId)]
            if payload == current["spaces"]:
                return current
            if expected >= 256:
                raise ParkingError("calibration_limit")
            db.execute(
                "INSERT INTO calibrations VALUES (?, ?, ?, ?)",
                (camera(scene), expected + 1, json.dumps(payload), utc_now()),
            )
            return self.current(db, scene)

    @staticmethod
    def run_id(scene: Scene, source_hash: str, version: int, model: str) -> str:
        identity = json.dumps([scene.id, source_hash, version, model])
        return hashlib.sha256(identity.encode()).hexdigest()

    def completed(self, run_id: str) -> dict | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            return self.run_view(row) if row else None

    def record(self, spec: dict, scene: Scene, spaces: list[Space], result: Replay) -> dict:
        completed_at = datetime.now(UTC)
        latest = next(
            (
                i
                for i in reversed(range(FRAMES))
                if any(reading.state != "UNKNOWN" for reading in result.raw[i].values())
            ),
            None,
        )
        as_of = None if latest is None else completed_at - timedelta(seconds=(FRAMES - 1 - latest) / FPS)
        final = [
            {"spaceId": bay, "state": reading.state, "confidence": reading.confidence, "reason": reading.reason}
            for bay, reading in result.smooth[-1].items()
        ]
        report = score(scene, spaces, result)
        perf = {
            key: round(float(np.percentile(result.frame_ms, n)), 3) for key, n in (("p50Ms", 50), ("p95Ms", 95))
        }
        with self.connection(write=True) as db:
            current = self.current(db, scene)
            if current["configVersion"] != spec["configVersion"]:
                raise ParkingError("calibration_conflict")
            existing = db.execute("SELECT * FROM runs WHERE run_id = ?", (spec["runId"],)).fetchone()
            if existing:
                return self.run_view(existing)
            if db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] >= 512:
                raise ParkingError("run_limit")
            db.execute(
                "INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    spec["runId"],
                    camera(scene),
                    spec["configVersion"],
                    scene.id,
                    spec["sourceHash"],
                    spec["modelVersion"],
                    spec["startedAtUtc"],
                    completed_at.isoformat(timespec="milliseconds"),
                    as_of.isoformat(timespec="milliseconds") if as_of else None,
                    json.dumps(final),
                    json.dumps(report),
                    json.dumps(perf),
                ),
            )
            db.executemany(
                "INSERT INTO state_events VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        spec["runId"],
                        event["frame"],
                        event["spaceId"],
                        event["state"],
                        event["confidence"],
                        event["reason"],
                    )
                    for event in result.events()
                ],
            )
            return self.run_view(db.execute("SELECT * FROM runs WHERE run_id = ?", (spec["runId"],)).fetchone())

    @staticmethod
    def run_view(row: sqlite3.Row) -> dict:
        spaces = json.loads(row["final_spaces"])
        return {
            "runId": row["run_id"],
            "sourceId": row["source"],
            "sourceHash": row["source_hash"],
            "modelVersion": row["model"],
            "configVersion": row["version"],
            "startedAtUtc": row["started_at"],
            "completedAtUtc": row["completed_at"],
            "asOf": row["as_of"],
            "spaces": spaces,
            "total": len(spaces),
            **totals(spaces),
            "performance": json.loads(row["performance"]),
        }

    def occupancy(self, scene: Scene) -> dict:
        with self.connection() as db:
            cfg = self.current(db, scene)
            row = db.execute(
                "SELECT * FROM runs WHERE source = ? AND version = ? "
                "ORDER BY completed_at DESC, run_id DESC LIMIT 1",
                (scene.id, cfg["configVersion"]),
            ).fetchone()
        run = self.run_view(row) if row else None
        as_of = run["asOf"] if run else None
        expired = (
            as_of is None or (datetime.now(UTC) - datetime.fromisoformat(as_of)).total_seconds() >= FRESH_SECONDS
        )
        lost = bool(
            run
            and run["unknown"] == run["total"]
            and all(space["reason"] == "poor_visibility" for space in run["spaces"])
        )
        inferred = "uncalibrated" if not cfg["spaces"] else "awaiting_run"
        reason = ("observation_lost" if lost else "expired" if expired else "recent_replay") if run else inferred
        stale = expired or lost
        spaces = (
            [
                {"spaceId": space["spaceId"], "state": "UNKNOWN", "confidence": None, "reason": reason}
                for space in cfg["spaces"]
            ]
            if stale or not run
            else run["spaces"]
        )
        return {
            "sourceId": scene.id,
            "configVersion": cfg["configVersion"],
            "asOf": as_of,
            "stale": stale,
            "reason": reason,
            "runId": run["runId"] if run else None,
            "spaces": spaces,
            "total": len(spaces),
            **totals(spaces),
        }

    def history(self, scene: Scene) -> list[dict]:
        with self.connection() as db:
            rows = db.execute(
                "SELECT * FROM runs WHERE source = ? ORDER BY completed_at DESC, run_id DESC LIMIT 30", (scene.id,)
            )
            return [self.run_view(row) for row in rows]

    def details(self, run_id: str, *, evaluate: bool = False) -> dict:
        with self.connection() as db:
            row = db.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            if row is None:
                raise ParkingError("run_not_found", 404)
            if evaluate:
                return {
                    "runId": run_id,
                    "sourceHash": row["source_hash"],
                    "modelVersion": row["model"],
                    "configVersion": row["version"],
                    **json.loads(row["evaluation"]),
                }
            spaces = db.execute(
                "SELECT spaces FROM calibrations WHERE camera = ? AND version = ?", (row["camera"], row["version"])
            ).fetchone()
            events = [
                event_view(event, row)
                for event in db.execute(
                    "SELECT * FROM state_events WHERE run_id = ? ORDER BY frame, space_id", (run_id,)
                )
            ]
            corrections = [
                dict(correction)
                for correction in db.execute(
                    "SELECT frame, space_id AS spaceId, label, at_utc AS atUtc FROM corrections "
                    "WHERE run_id = ? ORDER BY at_utc, frame, space_id, label",
                    (run_id,),
                )
            ]
            return {
                **self.run_view(row),
                "calibration": json.loads(spaces["spaces"]),
                "events": events,
                "corrections": corrections,
            }

    def correct(self, run_id: str, frame: int, space_id: str, label: str) -> dict:
        with self.connection(write=True) as db:
            if not db.execute(
                "SELECT 1 FROM state_events WHERE run_id = ? AND space_id = ? LIMIT 1", (run_id, space_id)
            ).fetchone():
                raise ParkingError("space_not_found", 404)
            db.execute(
                "INSERT INTO corrections VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                (run_id, frame, space_id, label, utc_now()),
            )
            row = db.execute(
                "SELECT at_utc FROM corrections WHERE run_id=? AND frame=? AND space_id=? AND label=?",
                (run_id, frame, space_id, label),
            ).fetchone()
            return {"frame": frame, "spaceId": space_id, "label": label, "atUtc": row["at_utc"]}


def event_view(event: sqlite3.Row, run: sqlite3.Row) -> dict:
    frame, bay = event["frame"], event["space_id"]
    at = datetime.fromisoformat(run["completed_at"]) - timedelta(seconds=(FRAMES - 1 - frame) / FPS)
    return {
        "eventId": f"{run['run_id']}:{frame}:{bay}",
        "frame": frame,
        "seconds": frame / FPS,
        "spaceId": bay,
        "state": event["state"],
        "confidence": event["confidence"],
        "reason": event["reason"],
        "atUtc": at.isoformat(timespec="milliseconds"),
    }
