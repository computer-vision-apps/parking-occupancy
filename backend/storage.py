"""Versioned calibration, source catalog metadata, and atomic replay storage."""

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np

from backend.analysis import Replay, score
from backend.media import MediaKind
from backend.vision import STATES, Space, validate_spaces

ROOT = Path(__file__).resolve().parents[1]
FRESH_SECONDS = 30
LOCAL_OWNER = "local"
OWNER_RUN_LIMIT = 512
GLOBAL_RUN_LIMIT = 2048
SCHEMA_VERSION = 3


class ParkingError(Exception):
    def __init__(self, code: str, status: int = 409):
        self.code, self.status = code, status
        super().__init__(code)


@dataclass(frozen=True)
class SourceSpec:
    id: str
    camera: str
    kind: MediaKind
    width: int
    height: int
    fps: float
    frame_count: int
    media_path: Path
    source_hash: str
    condition: str = "custom"
    split: str = "custom"
    suggested_spaces: tuple[dict, ...] = ()
    annotations: tuple[tuple[str, ...], ...] | None = None
    reference_path: Path | None = None
    attribution: str | None = None
    is_upload: bool = False
    expires_at: str | None = None
    frame_paths: tuple[Path, ...] | None = None


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def totals(spaces: list[dict]) -> dict[str, int]:
    return {state.lower(): sum(space["state"] == state for space in spaces) for state in STATES}


class Store:
    def __init__(self, path: Path):
        self.path = path
        self._migrate()

    def _migrate(self) -> None:
        """Apply pending numbered migrations. Tables are rebuilt, so foreign keys are off on this connection."""
        db = sqlite3.connect(self.path, timeout=2, isolation_level=None)
        try:
            db.execute("PRAGMA foreign_keys = OFF")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > SCHEMA_VERSION:
                raise RuntimeError("unsupported_database_version")
            for number in range(version + 1, SCHEMA_VERSION + 1):
                db.executescript((ROOT / "migrations" / f"{number:03d}.sql").read_text(encoding="utf-8"))
            if db.execute("PRAGMA foreign_key_check").fetchall():
                raise RuntimeError("database_integrity_check_failed")
        finally:
            db.close()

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

    def get_uploaded_source(self, owner: str, source_id: str, upload_root: Path) -> SourceSpec | None:
        with self.connection() as db:
            row = db.execute(
                "SELECT * FROM sources WHERE source_id = ? AND is_upload = 1 AND owner = ?", (source_id, owner)
            ).fetchone()
        return self._row_to_source(row, upload_root) if row else None

    def list_uploaded_sources(self, owner: str, upload_root: Path) -> list[SourceSpec]:
        with self.connection() as db:
            rows = db.execute(
                "SELECT * FROM sources WHERE is_upload = 1 AND owner = ? ORDER BY created_at DESC", (owner,)
            ).fetchall()
        out: list[SourceSpec] = []
        for row in rows:
            if spec := self._row_to_source(row, upload_root):
                out.append(spec)
        return out

    def count_uploads(self) -> int:
        with self.connection() as db:
            return int(db.execute("SELECT COUNT(*) FROM sources WHERE is_upload = 1").fetchone()[0])

    def evict_oldest_uploads(self, owner: str, *, keep: int) -> list[str]:
        """Delete this owner's oldest uploads (with their runs and calibrations) beyond `keep`; others are untouched."""
        with self.connection(write=True) as db:
            rows = db.execute(
                "SELECT source_id, camera FROM sources WHERE is_upload = 1 AND owner = ? "
                "ORDER BY created_at DESC, source_id DESC",
                (owner,),
            ).fetchall()
            doomed = rows[max(0, keep):]
            for row in doomed:
                self._delete_upload_rows(db, owner, row["source_id"], row["camera"])
        return [row["source_id"] for row in doomed]

    def delete_upload(self, owner: str, source_id: str) -> None:
        """Delete this owner's upload with its runs, transitions, corrections and calibrations."""
        with self.connection(write=True) as db:
            row = db.execute(
                "SELECT camera FROM sources WHERE source_id = ? AND is_upload = 1 AND owner = ?", (source_id, owner)
            ).fetchone()
            if row:
                self._delete_upload_rows(db, owner, source_id, row["camera"])

    @staticmethod
    def _delete_upload_rows(db: sqlite3.Connection, owner: str, source_id: str, camera: str) -> None:
        db.execute("DELETE FROM runs WHERE owner = ? AND source = ?", (owner, source_id))
        db.execute("DELETE FROM calibrations WHERE owner = ? AND camera = ?", (owner, camera))
        db.execute("DELETE FROM sources WHERE source_id = ? AND owner = ?", (source_id, owner))

    def purge_expired(
        self,
        *,
        max_age_seconds: int,
        now: datetime | None = None,
    ) -> list[str]:
        """Delete expired upload sources, runs older than TTL, and orphan calibrations."""
        ref = datetime.now(UTC) if now is None else now
        cutoff_iso = (ref - timedelta(seconds=max_age_seconds)).isoformat(timespec="milliseconds")
        now_iso = ref.isoformat(timespec="milliseconds")
        with self.connection(write=True) as db:
            expired = db.execute(
                "SELECT source_id, camera FROM sources WHERE is_upload = 1 "
                "AND ((expires_at IS NOT NULL AND expires_at <= ?) OR created_at <= ?)",
                (now_iso, cutoff_iso),
            ).fetchall()
            removed_ids = [r["source_id"] for r in expired]
            removed_cams = {r["camera"] for r in expired}

            if removed_ids:
                marks = ",".join("?" for _ in removed_ids)
                db.execute(f"DELETE FROM runs WHERE source IN ({marks})", removed_ids)
                db.execute(f"DELETE FROM sources WHERE source_id IN ({marks})", removed_ids)

            db.execute("DELETE FROM runs WHERE completed_at <= ?", (cutoff_iso,))
            if removed_cams:
                cam_marks = ",".join("?" for _ in removed_cams)
                db.execute(
                    f"DELETE FROM calibrations WHERE camera IN ({cam_marks}) "
                    "AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.owner = calibrations.owner "
                    "AND r.camera = calibrations.camera AND r.version = calibrations.version)",
                    list(removed_cams),
                )
            db.execute(
                "DELETE FROM calibrations WHERE created_at <= ? "
                "AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.owner = calibrations.owner "
                "AND r.camera = calibrations.camera AND r.version = calibrations.version)",
                (cutoff_iso,),
            )
        return removed_ids

    def save_uploaded_source(self, owner: str, spec: SourceSpec, upload_root: Path) -> None:
        root = upload_root.resolve()
        if spec.kind == "timelapse" and spec.frame_paths:
            stored_paths = [p.resolve().relative_to(root).as_posix() for p in spec.frame_paths]
            media_payload = json.dumps(stored_paths)
        else:
            media_payload = spec.media_path.resolve().relative_to(root).as_posix()
        with self.connection(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO sources "
                "(source_id, camera, kind, width, height, fps, frame_count, media_path, "
                "source_hash, attribution, is_upload, created_at, expires_at, owner) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)",
                (
                    spec.id,
                    spec.camera,
                    spec.kind,
                    spec.width,
                    spec.height,
                    spec.fps,
                    spec.frame_count,
                    media_payload,
                    spec.source_hash,
                    spec.attribution,
                    utc_now(),
                    spec.expires_at,
                    owner,
                ),
            )

    @staticmethod
    def _row_to_source(row: sqlite3.Row, upload_root: Path) -> SourceSpec | None:
        root = upload_root.resolve()
        kind: MediaKind = row["kind"]
        if kind == "timelapse":
            rel_list = json.loads(row["media_path"])
            paths = tuple((root / rel).resolve() for rel in rel_list)
            if not paths or any(not p.is_relative_to(root) for p in paths):
                return None
            primary = paths[0]
        else:
            primary = (root / row["media_path"]).resolve()
            if not primary.is_relative_to(root):
                return None
            paths = None
        return SourceSpec(
            id=row["source_id"],
            camera=row["camera"],
            kind=kind,
            width=int(row["width"]),
            height=int(row["height"]),
            fps=float(row["fps"]),
            frame_count=int(row["frame_count"]),
            media_path=primary,
            source_hash=row["source_hash"],
            condition="custom",
            split="upload",
            attribution=row["attribution"],
            is_upload=True,
            expires_at=row["expires_at"],
            frame_paths=paths,
        )

    @staticmethod
    def current(db: sqlite3.Connection, owner: str, source: SourceSpec) -> dict:
        row = db.execute(
            "SELECT version, spaces FROM calibrations WHERE owner = ? AND camera = ? ORDER BY version DESC LIMIT 1",
            (owner, source.camera),
        ).fetchone()
        return {
            "sourceId": source.id,
            "configVersion": row["version"] if row else 0,
            "spaces": json.loads(row["spaces"]) if row else [],
        }

    def calibration(self, owner: str, source: SourceSpec) -> dict:
        with self.connection() as db:
            return self.current(db, owner, source)

    def save(self, owner: str, source: SourceSpec, expected: int, spaces: list[Space]) -> dict:
        validate_spaces(spaces, source.width, source.height)
        with self.connection(write=True) as db:
            current = self.current(db, owner, source)
            if expected != current["configVersion"]:
                raise ParkingError("calibration_conflict")
            payload = [space.model_dump() for space in sorted(spaces, key=lambda item: item.spaceId)]
            if payload == current["spaces"]:
                return current
            if expected >= 256:
                raise ParkingError("calibration_limit")
            db.execute(
                "INSERT INTO calibrations (owner, camera, version, spaces, created_at) VALUES (?, ?, ?, ?, ?)",
                (owner, source.camera, expected + 1, json.dumps(payload), utc_now()),
            )
            return self.current(db, owner, source)

    @staticmethod
    def run_id(owner: str, source: SourceSpec, source_hash: str, version: int, model: str) -> str:
        identity = json.dumps([owner, source.id, source_hash, version, model])
        return hashlib.sha256(identity.encode()).hexdigest()

    def completed(self, owner: str, run_id: str) -> dict | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM runs WHERE run_id = ? AND owner = ?", (run_id, owner)).fetchone()
            return self.run_view(row) if row else None

    def record(self, owner: str, spec: dict, source: SourceSpec, spaces: list[Space], result: Replay) -> dict:
        completed_at = datetime.now(UTC)
        total_frames = len(result.raw)
        latest = next(
            (
                i
                for i in reversed(range(total_frames))
                if any(reading.state != "UNKNOWN" for reading in result.raw[i].values())
            ),
            None,
        )
        as_of = (
            None
            if latest is None
            else completed_at - timedelta(seconds=(total_frames - 1 - latest) / max(0.1, source.fps))
        )
        final = [
            {"spaceId": bay, "state": reading.state, "confidence": reading.confidence, "reason": reading.reason}
            for bay, reading in result.smooth[-1].items()
        ]
        expected_spaces = [Space.model_validate(item) for item in source.suggested_spaces]
        report = score(
            source.annotations,
            spaces,
            expected_spaces,
            result,
            fps=source.fps,
            condition=source.condition,
        )
        perf = {
            key: round(float(np.percentile(result.frame_ms, n)), 3) for key, n in (("p50Ms", 50), ("p95Ms", 95))
        }
        with self.connection(write=True) as db:
            current = self.current(db, owner, source)
            if current["configVersion"] != spec["configVersion"]:
                raise ParkingError("calibration_conflict")
            existing = db.execute(
                "SELECT * FROM runs WHERE run_id = ? AND owner = ?", (spec["runId"], owner)
            ).fetchone()
            if existing:
                return self.run_view(existing)
            if db.execute("SELECT COUNT(*) FROM runs WHERE owner = ?", (owner,)).fetchone()[0] >= OWNER_RUN_LIMIT:
                raise ParkingError("run_limit")
            if db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] >= GLOBAL_RUN_LIMIT:
                raise ParkingError("run_limit")
            db.execute(
                "INSERT INTO runs (run_id, owner, camera, version, source, source_hash, model, "
                "started_at, completed_at, as_of, final_spaces, evaluation, performance, "
                "frame_count, fps, width, height) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    spec["runId"],
                    owner,
                    source.camera,
                    spec["configVersion"],
                    source.id,
                    spec["sourceHash"],
                    spec["modelVersion"],
                    spec["startedAtUtc"],
                    completed_at.isoformat(timespec="milliseconds"),
                    as_of.isoformat(timespec="milliseconds") if as_of else None,
                    json.dumps(final),
                    json.dumps(report),
                    json.dumps(perf),
                    total_frames,
                    source.fps,
                    source.width,
                    source.height,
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
            "frameCount": row["frame_count"],
            "fps": row["fps"],
            "width": row["width"],
            "height": row["height"],
        }

    def occupancy(self, owner: str, source: SourceSpec) -> dict:
        with self.connection() as db:
            cfg = self.current(db, owner, source)
            row = db.execute(
                "SELECT * FROM runs WHERE owner = ? AND source = ? AND version = ? "
                "ORDER BY completed_at DESC, run_id DESC LIMIT 1",
                (owner, source.id, cfg["configVersion"]),
            ).fetchone()
            previous = None
            if row is not None and row["as_of"] is None:
                previous = db.execute(
                    "SELECT as_of FROM runs WHERE owner = ? AND source = ? AND version = ? AND as_of IS NOT NULL "
                    "ORDER BY as_of DESC LIMIT 1",
                    (owner, source.id, cfg["configVersion"]),
                ).fetchone()
        run = self.run_view(row) if row else None
        as_of = run["asOf"] if run else None
        expired = (
            as_of is not None and (datetime.now(UTC) - datetime.fromisoformat(as_of)).total_seconds() >= FRESH_SECONDS
        )
        lost = bool(
            run
            and run["unknown"] == run["total"]
            and all(space["reason"] == "poor_visibility" for space in run["spaces"])
        )
        if not run:
            reason = "awaiting_run" if cfg["spaces"] else "uncalibrated"
        elif lost:
            reason = "observation_lost"
        elif as_of is None:
            reason = "no_observation"
        else:
            reason = "expired" if expired else "recent_replay"
        stale = reason != "recent_replay"
        spaces = (
            [
                {"spaceId": space["spaceId"], "state": "UNKNOWN", "confidence": None, "reason": reason}
                for space in cfg["spaces"]
            ]
            if stale or not run
            else run["spaces"]
        )
        return {
            "sourceId": source.id,
            "configVersion": cfg["configVersion"],
            "asOf": previous["as_of"] if previous is not None else as_of,
            "stale": stale,
            "reason": reason,
            "runId": run["runId"] if run else None,
            "spaces": spaces,
            "total": len(spaces),
            **totals(spaces),
        }

    def history(self, owner: str, source: SourceSpec) -> list[dict]:
        with self.connection() as db:
            rows = db.execute(
                "SELECT * FROM runs WHERE owner = ? AND source = ? ORDER BY completed_at DESC, run_id DESC LIMIT 30",
                (owner, source.id),
            )
            return [self.run_view(row) for row in rows]

    def details(self, owner: str, run_id: str, *, evaluate: bool = False) -> dict:
        with self.connection() as db:
            row = db.execute("SELECT * FROM runs WHERE run_id = ? AND owner = ?", (run_id, owner)).fetchone()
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
                "SELECT spaces FROM calibrations WHERE owner = ? AND camera = ? AND version = ?",
                (owner, row["camera"], row["version"]),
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

    def correct(self, owner: str, run_id: str, frame: int, space_id: str, label: str) -> dict:
        with self.connection(write=True) as db:
            if not db.execute("SELECT 1 FROM runs WHERE run_id = ? AND owner = ?", (run_id, owner)).fetchone():
                raise ParkingError("run_not_found", 404)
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
    total_frames = max(1, int(run["frame_count"]))
    fps = float(run["fps"]) if float(run["fps"]) > 0 else 1.0
    at = datetime.fromisoformat(run["completed_at"]) - timedelta(seconds=(total_frames - 1 - frame) / fps)
    return {
        "eventId": f"{run['run_id']}:{frame}:{bay}",
        "frame": frame,
        "seconds": frame / fps,
        "spaceId": bay,
        "state": event["state"],
        "confidence": event["confidence"],
        "reason": event["reason"],
        "atUtc": at.isoformat(timespec="milliseconds"),
    }
