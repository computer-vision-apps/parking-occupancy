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
        with self.connection() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                db.executescript((ROOT / "migrations" / "001.sql").read_text(encoding="utf-8"))
                db.executescript((ROOT / "migrations" / "002.sql").read_text(encoding="utf-8"))
            elif version == 1:
                db.executescript((ROOT / "migrations" / "002.sql").read_text(encoding="utf-8"))
            elif version != 2:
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

    def get_uploaded_source(self, source_id: str, upload_root: Path) -> SourceSpec | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM sources WHERE source_id = ? AND is_upload = 1", (source_id,)).fetchone()
        return self._row_to_source(row, upload_root) if row else None

    def list_uploaded_sources(self, upload_root: Path) -> list[SourceSpec]:
        with self.connection() as db:
            rows = db.execute("SELECT * FROM sources WHERE is_upload = 1 ORDER BY created_at DESC").fetchall()
        out: list[SourceSpec] = []
        for row in rows:
            if spec := self._row_to_source(row, upload_root):
                out.append(spec)
        return out

    def purge_expired(
        self,
        *,
        max_age_seconds: int,
        max_uploads: int | None = None,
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

            if max_uploads is not None and max_uploads >= 0:
                keep_rows = db.execute(
                    "SELECT source_id, camera FROM sources WHERE is_upload = 1 ORDER BY created_at DESC"
                ).fetchall()
                seen = set(removed_ids)
                remaining = [r for r in keep_rows if r["source_id"] not in seen]
                for extra in remaining[max_uploads:]:
                    removed_ids.append(extra["source_id"])
                    removed_cams.add(extra["camera"])

            if removed_ids:
                marks = ",".join("?" for _ in removed_ids)
                db.execute(f"DELETE FROM runs WHERE source IN ({marks})", removed_ids)
                db.execute(f"DELETE FROM sources WHERE source_id IN ({marks})", removed_ids)

            db.execute("DELETE FROM runs WHERE completed_at <= ?", (cutoff_iso,))
            if removed_cams:
                cam_marks = ",".join("?" for _ in removed_cams)
                db.execute(
                    f"DELETE FROM calibrations WHERE camera IN ({cam_marks}) "
                    "AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.camera = calibrations.camera "
                    "AND r.version = calibrations.version)",
                    list(removed_cams),
                )
            db.execute(
                "DELETE FROM calibrations WHERE created_at <= ? "
                "AND NOT EXISTS (SELECT 1 FROM runs r WHERE r.camera = calibrations.camera "
                "AND r.version = calibrations.version)",
                (cutoff_iso,),
            )
        return removed_ids

    def save_uploaded_source(self, spec: SourceSpec, upload_root: Path) -> None:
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
                "source_hash, attribution, is_upload, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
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
    def current(db: sqlite3.Connection, source: SourceSpec) -> dict:
        row = db.execute(
            "SELECT version, spaces FROM calibrations WHERE camera = ? ORDER BY version DESC LIMIT 1",
            (source.camera,),
        ).fetchone()
        return {
            "sourceId": source.id,
            "configVersion": row["version"] if row else 0,
            "spaces": json.loads(row["spaces"]) if row else [],
        }

    def calibration(self, source: SourceSpec) -> dict:
        with self.connection() as db:
            return self.current(db, source)

    def save(self, source: SourceSpec, expected: int, spaces: list[Space]) -> dict:
        validate_spaces(spaces, source.width, source.height)
        with self.connection(write=True) as db:
            current = self.current(db, source)
            if expected != current["configVersion"]:
                raise ParkingError("calibration_conflict")
            payload = [space.model_dump() for space in sorted(spaces, key=lambda item: item.spaceId)]
            if payload == current["spaces"]:
                return current
            if expected >= 256:
                raise ParkingError("calibration_limit")
            db.execute(
                "INSERT INTO calibrations VALUES (?, ?, ?, ?)",
                (source.camera, expected + 1, json.dumps(payload), utc_now()),
            )
            return self.current(db, source)

    @staticmethod
    def run_id(source: SourceSpec, source_hash: str, version: int, model: str) -> str:
        identity = json.dumps([source.id, source_hash, version, model])
        return hashlib.sha256(identity.encode()).hexdigest()

    def completed(self, run_id: str) -> dict | None:
        with self.connection() as db:
            row = db.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
            return self.run_view(row) if row else None

    def record(self, spec: dict, source: SourceSpec, spaces: list[Space], result: Replay) -> dict:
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
            current = self.current(db, source)
            if current["configVersion"] != spec["configVersion"]:
                raise ParkingError("calibration_conflict")
            existing = db.execute("SELECT * FROM runs WHERE run_id = ?", (spec["runId"],)).fetchone()
            if existing:
                return self.run_view(existing)
            if db.execute("SELECT COUNT(*) FROM runs").fetchone()[0] >= 512:
                raise ParkingError("run_limit")
            db.execute(
                "INSERT INTO runs (run_id, camera, version, source, source_hash, model, "
                "started_at, completed_at, as_of, final_spaces, evaluation, performance, "
                "frame_count, fps, width, height) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    spec["runId"],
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

    def occupancy(self, source: SourceSpec) -> dict:
        with self.connection() as db:
            cfg = self.current(db, source)
            row = db.execute(
                "SELECT * FROM runs WHERE source = ? AND version = ? "
                "ORDER BY completed_at DESC, run_id DESC LIMIT 1",
                (source.id, cfg["configVersion"]),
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
            "sourceId": source.id,
            "configVersion": cfg["configVersion"],
            "asOf": as_of,
            "stale": stale,
            "reason": reason,
            "runId": run["runId"] if run else None,
            "spaces": spaces,
            "total": len(spaces),
            **totals(spaces),
        }

    def history(self, source: SourceSpec) -> list[dict]:
        with self.connection() as db:
            rows = db.execute(
                "SELECT * FROM runs WHERE source = ? ORDER BY completed_at DESC, run_id DESC LIMIT 30", (source.id,)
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
