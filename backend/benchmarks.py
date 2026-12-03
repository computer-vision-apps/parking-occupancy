"""Serve versioned real-world PKLot benchmarks, synthetic summaries, and failure gallery media."""

from __future__ import annotations

import json
import re
from pathlib import Path

from backend.storage import ROOT, ParkingError

ASSETS_DIR = ROOT / "assets"
FAILURES_DIR = ROOT / "docs" / "failures"
_SAFE_PNG = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}\.png$")


def load_benchmark_bundle(assets_dir: Path = ASSETS_DIR) -> dict:
    """Load versioned real-world PKLot evaluation metrics and labeled synthetic summaries."""
    real_path = assets_dir / "evaluation-real.json"
    synth_path = assets_dir / "evaluation-synthetic.json"
    if not real_path.is_file():
        raise ParkingError("evaluation_unavailable", 503)
    try:
        real_data = json.loads(real_path.read_text(encoding="utf-8"))
        synth_data = json.loads(synth_path.read_text(encoding="utf-8")) if synth_path.is_file() else None
        latency_path = assets_dir / "latency.json"
        latency_data = json.loads(latency_path.read_text(encoding="utf-8")) if latency_path.is_file() else None
    except (OSError, ValueError) as exc:
        raise ParkingError("evaluation_unavailable", 503) from exc
    return {
        "real": real_data,
        "synthetic": synth_data,
        "latency": latency_data,
    }


def resolve_failure_image(filename: str, failures_dir: Path = FAILURES_DIR) -> Path:
    """Resolve a curated failure-gallery PNG path inside docs/failures safely."""
    if not _SAFE_PNG.fullmatch(filename):
        raise ParkingError("asset_not_found", 404)
    base = failures_dir.resolve()
    candidate = (base / filename).resolve()
    if candidate.parent != base or not candidate.is_file():
        raise ParkingError("asset_not_found", 404)
    return candidate
