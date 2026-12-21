"""Public demo mode configuration, host validation, rate limiting, and TTL cleanup."""

from __future__ import annotations

import math
import os
import shutil
import time
from collections import deque
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock

MAX_DEMO_TTL_SECONDS = 30 * 60
DEFAULT_DEMO_TTL_SECONDS = 15 * 60
DEFAULT_DEMO_CPU_SECONDS = 15.0
DEFAULT_DEMO_HEAVY_RPM = 12
DEFAULT_DEMO_GENERAL_RPM = 90
DEFAULT_DEMO_MAX_UPLOADS = 12
DEFAULT_DEMO_UPLOADS_PER_VISITOR = 3
LOCAL_BIND_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def is_demo_mode(environ: Mapping[str, str] | None = None) -> bool:
    """Return True only when explicit demo mode flags are enabled."""
    env = os.environ if environ is None else environ
    return env.get("PARKING_MODE", "").strip().lower() == "demo" or (
        env.get("CV04_PROFILE", "").strip().lower() == "demo"
    )


def validate_bind_host(host: str, *, demo: bool) -> str:
    """Refuse binding non-local addresses unless running in demo mode."""
    normalized = host.strip()
    if not normalized:
        raise ValueError("empty_bind_host")
    if not demo and normalized.lower() not in LOCAL_BIND_HOSTS:
        raise ValueError("Only demo mode (PARKING_MODE=demo or CV04_PROFILE=demo) may bind a non-local host.")
    return normalized


def demo_ttl_seconds(environ: Mapping[str, str] | None = None) -> int:
    """Return upload/session retention TTL clamped strictly to <= 30 minutes."""
    env = os.environ if environ is None else environ
    raw = env.get("PARKING_DEMO_TTL_SECONDS", str(DEFAULT_DEMO_TTL_SECONDS)).strip()
    try:
        parsed = int(raw)
    except ValueError:
        parsed = DEFAULT_DEMO_TTL_SECONDS
    return max(30, min(MAX_DEMO_TTL_SECONDS, parsed))


def demo_cpu_cap_seconds(environ: Mapping[str, str] | None = None) -> float:
    """Return per-job CPU time cap in seconds for demo replays."""
    env = os.environ if environ is None else environ
    raw = env.get("PARKING_DEMO_CPU_SECONDS", str(DEFAULT_DEMO_CPU_SECONDS)).strip()
    try:
        parsed = float(raw)
    except ValueError:
        parsed = DEFAULT_DEMO_CPU_SECONDS
    return max(0.5, min(30.0, parsed))


def demo_heavy_rpm(environ: Mapping[str, str] | None = None) -> int:
    env = os.environ if environ is None else environ
    raw = env.get("PARKING_DEMO_RPM", str(DEFAULT_DEMO_HEAVY_RPM)).strip()
    try:
        parsed = int(raw)
    except ValueError:
        parsed = DEFAULT_DEMO_HEAVY_RPM
    return max(1, min(300, parsed))


def _bounded_int(name: str, default: int, low: int, high: int, environ: Mapping[str, str] | None) -> int:
    env = os.environ if environ is None else environ
    try:
        parsed = int(env.get(name, str(default)).strip())
    except ValueError:
        parsed = default
    return max(low, min(high, parsed))


def demo_max_uploads(environ: Mapping[str, str] | None = None) -> int:
    """Total uploads the whole demo holds at once; a full demo refuses new uploads rather than evict visitors."""
    return _bounded_int("PARKING_DEMO_MAX_UPLOADS", DEFAULT_DEMO_MAX_UPLOADS, 1, 64, environ)


def demo_uploads_per_visitor(environ: Mapping[str, str] | None = None) -> int:
    """Uploads one visitor keeps; a further upload replaces that visitor's oldest."""
    return _bounded_int("PARKING_DEMO_UPLOADS_PER_VISITOR", DEFAULT_DEMO_UPLOADS_PER_VISITOR, 1, 12, environ)


def allowed_hosts_set(environ: Mapping[str, str] | None = None) -> set[str] | None:
    env = os.environ if environ is None else environ
    raw = env.get("PARKING_ALLOWED_HOSTS", "").strip()
    if not raw:
        return None
    items = {item.strip().lower() for item in raw.split(",") if item.strip()}
    return items or None


def expires_at_iso(ttl_seconds: int, now: datetime | None = None) -> str:
    ref = datetime.now(UTC) if now is None else now
    return (ref + timedelta(seconds=ttl_seconds)).isoformat(timespec="milliseconds")


class SlidingWindowRateLimiter:
    """Thread-safe per-client sliding-window rate limiter checked before heavy work."""

    def __init__(self, *, heavy_limit: int = DEFAULT_DEMO_HEAVY_RPM, general_limit: int = DEFAULT_DEMO_GENERAL_RPM):
        self.heavy_limit = max(1, heavy_limit)
        self.general_limit = max(1, general_limit)
        self.window_seconds = 60.0
        self._lock = Lock()
        self._heavy_hits: dict[str, deque[float]] = {}
        self._general_hits: dict[str, deque[float]] = {}

    def check(self, client_key: str, *, heavy: bool, now: float | None = None) -> int | None:
        """Return None if allowed, else retry_after seconds (>= 1)."""
        ts = time.monotonic() if now is None else now
        bucket_map = self._heavy_hits if heavy else self._general_hits
        limit = self.heavy_limit if heavy else self.general_limit
        cutoff = ts - self.window_seconds
        with self._lock:
            hits = bucket_map.setdefault(client_key, deque())
            while hits and hits[0] <= cutoff:
                hits.popleft()
            if len(hits) >= limit:
                wait = max(1, math.ceil(self.window_seconds - (ts - hits[0])))
                return wait
            hits.append(ts)
            if len(bucket_map) > 2048:
                stale = [k for k, q in bucket_map.items() if not q or q[-1] <= cutoff]
                for k in stale:
                    del bucket_map[k]
            return None


def remove_upload_folder(upload_root: Path, source_id: str) -> None:
    """Delete one upload's folder, raising OSError if any file stays behind."""
    root = upload_root.resolve()
    target = (root / source_id).resolve()
    if target.parent == root and target.is_dir():
        shutil.rmtree(target)


def cleanup_upload_files(upload_root: Path, removed_ids: list[str], ttl_seconds: int) -> None:
    """Remove upload directories matching removed source IDs or exceeding TTL age."""
    if not upload_root.is_dir():
        return
    root = upload_root.resolve()
    now_wall = time.time()
    for sid in removed_ids:
        target = (root / sid).resolve()
        if target.parent == root and target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
    for child in root.iterdir():
        try:
            age = now_wall - child.stat().st_mtime
        except OSError:
            continue
        if age > ttl_seconds:
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
