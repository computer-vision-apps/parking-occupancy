"""Local API for Parking Occupancy estimation."""

import json
import math
import os
import re
import sqlite3
import sys
from contextlib import asynccontextmanager, contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from threading import BoundedSemaphore, Event, Thread
from typing import Annotated, Literal

import cv2
import numpy as np
from fastapi import FastAPI, File, Query, Request, UploadFile
from fastapi import Path as RoutePath
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from backend.analysis import CpuBudgetExceeded, replay
from backend.benchmarks import load_benchmark_bundle, resolve_failure_image
from backend.boundary import LocalBoundary
from backend.demo_guard import (
    SlidingWindowRateLimiter,
    cleanup_upload_files,
    demo_cpu_cap_seconds,
    demo_heavy_rpm,
    demo_max_uploads,
    demo_ttl_seconds,
    demo_uploads_per_visitor,
    expires_at_iso,
    is_demo_mode,
    remove_upload_folder,
)
from backend.layouts import LayoutError, export_json_layout, parse_json_layout, parse_pklot_xml
from backend.media import (
    DEFAULT_BOUNDS,
    MediaError,
    decode_frame_from_media,
    decode_image_bytes,
    decode_timelapse_bytes,
    decode_video_file,
    read_bounded_bytes,
    sha256_file,
)
from backend.models import ModelRegistry, ModelStatus
from backend.storage import ROOT, ParkingError, SourceSpec, Store, utc_now
from backend.uploads import ingest_uploaded_files
from backend.vision import BASELINE, Space, State
from backend.visitors import VisitorScope

DATA = ROOT / ".parking"
UPLOADS = DATA / "uploads"
WEB = ROOT / "dist"
PREFIX = "/api/v1/lots/{lot_id}"
RUN = PREFIX + "/runs/{run_id}"
RunId = Annotated[str, RoutePath(pattern=r"^[0-9a-f]{64}$")]
UploadId = Annotated[str, RoutePath(pattern=r"^upload-[0-9a-f]{12}$")]
FRAME = Annotated[int, Query(ge=0, lt=DEFAULT_BOUNDS.max_frames)]
SOURCE = Annotated[str, Query(max_length=64)]
SourceField = Annotated[str, Field(min_length=1, max_length=64)]
Version = Annotated[int, Field(ge=0, le=256)]


class LocalBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SpaceWrite(LocalBody):
    sourceId: SourceField
    expectedVersion: Version
    spaces: list[Space] = Field(min_length=1, max_length=256)


class RunWrite(LocalBody):
    sourceId: SourceField
    configVersion: Version
    modelVersion: str = Field(min_length=1, max_length=64)


class ReviewWrite(LocalBody):
    spaceId: str = Field(pattern=r"^[A-Z0-9][A-Z0-9_-]{0,15}$")
    frame: int = Field(ge=0, lt=DEFAULT_BOUNDS.max_frames)
    label: State


class LayoutImportWrite(LocalBody):
    sourceId: SourceField
    format: Literal["pklot_xml", "json"]
    content: str = Field(min_length=1, max_length=950_000)


def runtime_data_dir() -> Path:
    if configured := os.getenv("PARKING_DATA_DIR"):
        return Path(configured)
    return DATA


def uploads_dir() -> Path:
    default_uploads = ROOT / ".parking" / "uploads"
    if UPLOADS != default_uploads:
        return UPLOADS
    return runtime_data_dir() / "uploads"


def models_dir() -> Path:
    if configured := os.getenv("PARKING_MODELS_DIR"):
        return Path(configured)
    return DATA / "models"


def local_database() -> Path:
    profile = "demo" if is_demo_mode() else os.getenv("CV04_PROFILE", "local")
    if not re.fullmatch(r"(?:local|demo|test-[a-z0-9-]{1,48})", profile):
        raise RuntimeError("invalid_local_profile")
    base = runtime_data_dir()
    base.mkdir(parents=True, exist_ok=True)
    path = base / f"{profile}.sqlite3"
    if path.resolve() != path or base.resolve() != base:
        raise RuntimeError("invalid_local_database_path")
    return path


def load_all_catalog_sources() -> dict[str, SourceSpec]:
    if configured := os.getenv("PARKING_CATALOG"):
        return load_catalog_sources(Path(configured))
    sources: dict[str, SourceSpec] = {}
    fixtures = DATA / "fixtures" / "catalog.json"
    if fixtures.is_file():
        sources.update(load_catalog_sources(fixtures))
    samples = ROOT / "assets" / "samples" / "catalog.json"
    for sid, spec in load_catalog_sources(samples).items():
        sources.setdefault(sid, spec)
    return sources


def load_catalog_sources(path: Path) -> dict[str, SourceSpec]:
    if not path.is_file():
        return {}
    base = path.parent.resolve()
    payload = json.loads(path.read_text(encoding="utf-8"))
    sources: dict[str, SourceSpec] = {}
    for entry in payload.get("sources", []):
        media_path = (base / entry["mediaPath"]).resolve()
        if not media_path.is_relative_to(base):
            continue
        ref_rel = entry.get("referencePath")
        ref_path = (base / ref_rel).resolve() if ref_rel else None
        if ref_path is not None and not ref_path.is_relative_to(base):
            ref_path = None
        annotations = entry.get("annotations")
        sources[entry["sourceId"]] = SourceSpec(
            id=entry["sourceId"],
            camera=entry.get("camera", entry["sourceId"]),
            kind=entry.get("kind", "video"),
            width=int(entry["width"]),
            height=int(entry["height"]),
            fps=float(entry.get("fps", 1.0)),
            frame_count=int(entry.get("frames", 1)),
            media_path=media_path,
            source_hash=entry["mediaSha256"],
            condition=entry.get("condition", "custom"),
            split=entry.get("split", "custom"),
            suggested_spaces=tuple(entry.get("suggestedSpaces", [])),
            annotations=tuple(tuple(row) for row in annotations) if annotations else None,
            reference_path=ref_path,
            attribution=entry.get("attribution"),
        )
    return sources


def purge_demo_if_needed(server: FastAPI) -> None:
    if not getattr(server.state, "demo", False):
        return
    ttl = getattr(server.state, "demo_ttl", 900)
    up_dir = getattr(server.state, "uploads_dir", uploads_dir())
    removed = server.state.store.purge_expired(max_age_seconds=ttl)
    cleanup_upload_files(up_dir, removed, ttl)


@asynccontextmanager
async def lifespan(server: FastAPI):
    cv2.setNumThreads(1)
    demo = is_demo_mode()
    up_dir = uploads_dir()
    up_dir.mkdir(parents=True, exist_ok=True)
    server.state.demo = demo
    server.state.demo_ttl = demo_ttl_seconds()
    server.state.demo_cpu_cap = demo_cpu_cap_seconds()
    server.state.uploads_dir = up_dir
    server.state.rate_limiter = SlidingWindowRateLimiter(heavy_limit=demo_heavy_rpm())
    server.state.demo_semaphore = BoundedSemaphore(int(os.getenv("PARKING_DEMO_CONCURRENCY", "2")))
    server.state.store = Store(local_database())
    server.state.sources = load_all_catalog_sources()
    server.state.models = ModelRegistry.from_manifest(
        ROOT / "models" / "manifest.json",
        models_dir(),
        strict=os.getenv("PARKING_STRICT_MODELS") == "1",
    )
    purge_demo_if_needed(server)
    stop_event = Event()
    cleaner: Thread | None = None
    if demo:
        interval = max(10.0, min(60.0, float(server.state.demo_ttl) / 2.0))

        def _sweep():
            while not stop_event.wait(interval):
                purge_demo_if_needed(server)

        cleaner = Thread(target=_sweep, daemon=True, name="demo-ttl-purge")
        cleaner.start()
    try:
        yield
    finally:
        stop_event.set()
        if cleaner is not None:
            cleaner.join(timeout=1.0)


app = FastAPI(
    title="Parking Occupancy Vision", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
)
app.add_middleware(VisitorScope)
app.add_middleware(LocalBoundary)
processing = BoundedSemaphore(1)


def store(request: Request) -> Store:
    return request.app.state.store


def owner(request: Request) -> str:
    """The visitor that owns this request's uploads, calibrations and runs."""
    return request.scope["parking_owner"]


def registry(request: Request) -> ModelRegistry:
    return request.app.state.models


@contextmanager
def admission(request: Request | None = None):
    if request is not None and getattr(request.app.state, "demo", False):
        yield
        return
    if not processing.acquire(blocking=False):
        raise ParkingError("processing_busy", 429)
    try:
        yield
    finally:
        processing.release()


def all_sources(request: Request) -> list[SourceSpec]:
    up_dir = getattr(request.app.state, "uploads_dir", UPLOADS)
    uploaded = store(request).list_uploaded_sources(owner(request), up_dir)
    catalog_items = list(request.app.state.sources.values())
    return [*uploaded, *catalog_items]


def get_source(request: Request, lot_id: str, source_id: str | None = None) -> SourceSpec:
    if lot_id != "demo":
        raise ParkingError("lot_not_found", 404)
    up_dir = getattr(request.app.state, "uploads_dir", UPLOADS)
    catalog_sources: dict[str, SourceSpec] = request.app.state.sources
    if source_id is None:
        if catalog_sources:
            return next(iter(catalog_sources.values()))
        uploaded = store(request).list_uploaded_sources(owner(request), up_dir)
        if not uploaded:
            raise ParkingError("source_not_found", 404)
        return uploaded[0]
    if spec := catalog_sources.get(source_id):
        return spec
    if up_spec := store(request).get_uploaded_source(owner(request), source_id, up_dir):
        return up_spec
    raise ParkingError("source_not_found", 404)


def decode_source_media(spec: SourceSpec, *, include_reference: bool = True) -> tuple[str, list[np.ndarray], np.ndarray | None]:
    try:
        if spec.kind == "video":
            if spec.media_path.resolve() != spec.media_path or not spec.media_path.is_file():
                raise ParkingError("clip_unavailable", 503)
            decoded = decode_video_file(spec.media_path, DEFAULT_BOUNDS)
            frames, digest = decoded.frames, decoded.source_hash
        elif spec.kind == "image":
            if spec.media_path.resolve() != spec.media_path or not spec.media_path.is_file():
                raise ParkingError("clip_unavailable", 503)
            raw = read_bounded_bytes(spec.media_path, DEFAULT_BOUNDS.max_image_bytes)
            img, _, _, _ = decode_image_bytes(raw, DEFAULT_BOUNDS)
            frames, digest = [img], sha256_file(spec.media_path)
        elif spec.kind == "timelapse":
            if not spec.frame_paths:
                raise ParkingError("clip_unavailable", 503)
            items: list[bytes] = []
            for p in spec.frame_paths:
                if not p.is_file():
                    raise ParkingError("clip_unavailable", 503)
                items.append(read_bounded_bytes(p, DEFAULT_BOUNDS.max_image_bytes))
            tl = decode_timelapse_bytes(items, DEFAULT_BOUNDS)
            frames, digest = tl.frames, tl.source_hash
        else:
            raise ParkingError("invalid_clip", 422)
    except MediaError as exc:
        status = 422 if exc.status in (415, 422) else exc.status
        raise ParkingError("invalid_clip" if exc.status in (415, 422) else exc.code, status) from exc
    if spec.source_hash and digest != spec.source_hash:
        raise ParkingError("invalid_clip", 422)
    reference = None
    if include_reference and spec.reference_path is not None:
        if not spec.reference_path.is_file():
            raise ParkingError("clip_unavailable", 503)
        try:
            raw_ref = read_bounded_bytes(spec.reference_path, DEFAULT_BOUNDS.max_image_bytes)
            reference, _, _, _ = decode_image_bytes(raw_ref, DEFAULT_BOUNDS)
        except OSError as exc:
            raise ParkingError("clip_unavailable", 503) from exc
        except MediaError as exc:
            raise ParkingError("reference_required", 422) from exc
        if reference.shape != frames[0].shape:
            raise ParkingError("reference_required", 422)
    return digest, frames, reference


def _source_summary(item: SourceSpec) -> dict:
    return {
        "id": item.id,
        "kind": item.kind,
        "width": item.width,
        "height": item.height,
        "frames": item.frame_count,
        "fps": item.fps,
        "condition": item.condition,
        "split": item.split,
        "attribution": item.attribution,
        "isUpload": item.is_upload,
        "suggestedSpaces": list(item.suggested_spaces),
        "hasReference": item.reference_path is not None and item.reference_path.is_file(),
        "sampleHash": None if item.is_upload else item.source_hash,
    }


def _status_summary(item: ModelStatus) -> dict:
    return {
        "modelId": item.model_id,
        "state": item.state,
        "method": item.method,
        "acquire": list(item.acquire),
        "detail": item.detail,
    }


@app.exception_handler(ParkingError)
def parking_error(_request: Request, exc: ParkingError):
    headers = {"Retry-After": "1"} if exc.status == 429 else None
    return JSONResponse({"code": exc.code}, status_code=exc.status, headers=headers)


@app.exception_handler(MediaError)
def media_error(_request: Request, exc: MediaError):
    return JSONResponse({"code": exc.code}, status_code=exc.status)


@app.exception_handler(LayoutError)
def layout_error(_request: Request, exc: LayoutError):
    return JSONResponse({"code": str(exc)}, status_code=422)


@app.exception_handler(RequestValidationError)
def invalid_request(_request: Request, exc: RequestValidationError):
    return JSONResponse(
        {
            "code": "invalid_request",
            "fields": [{"path": list(error["loc"]), "type": error["type"]} for error in exc.errors()[:12]],
        },
        status_code=422,
    )


@app.exception_handler(ValueError)
def invalid_value(_request: Request, exc: ValueError):
    codes = {"duplicate_space", "overlapping_spaces", "invalid_polygon"}
    return JSONResponse({"code": str(exc) if str(exc) in codes else "invalid_request"}, status_code=422)


@app.exception_handler(CpuBudgetExceeded)
def cpu_budget_exceeded(_request: Request, _exc: CpuBudgetExceeded):
    return JSONResponse({"code": "job_cpu_limit"}, status_code=422)


@app.exception_handler(sqlite3.OperationalError)
def database_unavailable(_request: Request, _exc: sqlite3.OperationalError):
    print("parking_database_operation_failed", file=sys.stderr)
    return JSONResponse({"code": "database_unavailable"}, status_code=503)


@app.get("/health/live")
def liveness() -> dict[str, str]:
    return {"status": "ok"}


@app.get(PREFIX + "/catalog")
def catalog(lot_id: str, request: Request):
    if lot_id != "demo":
        raise ParkingError("lot_not_found", 404)
    purge_demo_if_needed(request.app)
    sources = all_sources(request)
    first = sources[0] if sources else None
    demo = bool(getattr(request.app.state, "demo", False))
    ttl_sec = int(getattr(request.app.state, "demo_ttl", 900))
    return {
        "lotId": "demo",
        "tz": "UTC",
        "mode": "demo" if demo else "local",
        "demoTtlMinutes": max(1, math.ceil(ttl_sec / 60)),
        "width": first.width if first else 1280,
        "height": first.height if first else 720,
        "frames": first.frame_count if first else 1,
        "fps": first.fps if first else 1.0,
        "models": registry(request).model_ids(),
        "modelStatus": [_status_summary(item) for item in registry(request).statuses()],
        "sources": [_source_summary(item) for item in sources],
    }


@app.post(PREFIX + "/uploads", status_code=201)
async def upload_media(lot_id: str, request: Request, files: list[UploadFile] = File(...)):
    if lot_id != "demo":
        raise ParkingError("lot_not_found", 404)
    purge_demo_if_needed(request.app)
    demo = bool(getattr(request.app.state, "demo", False))
    ttl_sec = int(getattr(request.app.state, "demo_ttl", 900))
    bounds = (
        replace(DEFAULT_BOUNDS, max_frames=60, max_timelapse_images=16, max_timelapse_total_bytes=16 * 1024 * 1024)
        if demo
        else DEFAULT_BOUNDS
    )
    expires_at = expires_at_iso(ttl_sec) if demo else None
    up_dir = getattr(request.app.state, "uploads_dir", UPLOADS)
    visitor, repository = owner(request), store(request)
    per_visitor = demo_uploads_per_visitor()
    if demo and repository.count_uploads() >= demo_max_uploads():
        if len(repository.list_uploaded_sources(visitor, up_dir)) < per_visitor:
            raise ParkingError("demo_capacity", 429)
    ctx = nullcontext() if demo else admission(request)
    with ctx:
        spec = await ingest_uploaded_files(files, up_dir, bounds=bounds, expires_at=expires_at)
        repository.save_uploaded_source(visitor, spec, up_dir)
        if demo:
            evicted = repository.evict_oldest_uploads(visitor, keep=per_visitor)
            cleanup_upload_files(up_dir, evicted, ttl_sec)
        purge_demo_if_needed(request.app)
        return {"source": _source_summary(spec)}


@app.delete(PREFIX + "/uploads/{source_id}")
def remove_upload(lot_id: str, source_id: UploadId, request: Request):
    """Delete one of the caller's uploads: its files first, so a failed deletion can be retried."""
    if lot_id != "demo":
        raise ParkingError("lot_not_found", 404)
    up_dir = getattr(request.app.state, "uploads_dir", UPLOADS)
    visitor, repository = owner(request), store(request)
    with admission(request):
        if repository.get_uploaded_source(visitor, source_id, up_dir) is None:
            raise ParkingError("source_not_found", 404)
        try:
            remove_upload_folder(up_dir, source_id)
        except OSError as exc:
            raise ParkingError("removal_incomplete", 503) from exc
        repository.delete_upload(visitor, source_id)
    return {"removed": source_id}


@app.post(PREFIX + "/layouts/import")
def import_layout(lot_id: str, body: LayoutImportWrite, request: Request):
    spec = get_source(request, lot_id, body.sourceId)
    raw = body.content.encode("utf-8")
    if body.format == "pklot_xml":
        spaces, _ = parse_pklot_xml(raw, spec.width, spec.height, make_disjoint=True)
    else:
        spaces = parse_json_layout(raw, spec.width, spec.height)
    return {"sourceId": spec.id, "spaces": [space.model_dump() for space in spaces]}


@app.get(PREFIX + "/layouts/export")
def export_layout(lot_id: str, request: Request, sourceId: SOURCE | None = None):
    spec = get_source(request, lot_id, sourceId)
    config = store(request).calibration(owner(request), spec)
    spaces = [Space.model_validate(item) for item in config["spaces"]]
    payload = export_json_layout(spaces, source_id=spec.id)
    safe_name = re.sub(r"[^a-zA-Z0-9_-]", "_", spec.id)[:40]
    return JSONResponse(
        payload,
        headers={"Content-Disposition": f'attachment; filename="parking-layout-{safe_name}.json"'},
    )


@app.get(PREFIX + "/frame")
def frame_image(lot_id: str, frame: FRAME, request: Request, sourceId: SOURCE | None = None):
    spec = get_source(request, lot_id, sourceId)
    if frame >= spec.frame_count:
        raise ParkingError("invalid_frame_index", 422)
    with admission(request):
        if not spec.media_path.is_file():
            raise ParkingError("clip_unavailable", 503)
        if spec.kind != "timelapse" and spec.source_hash and sha256_file(spec.media_path) != spec.source_hash:
            raise ParkingError("invalid_clip", 422)
        img = decode_frame_from_media(
            spec.media_path,
            kind=spec.kind,
            frame_index=frame,
            bounds=DEFAULT_BOUNDS,
            frame_paths=list(spec.frame_paths) if spec.frame_paths else None,
        )
        ok, encoded = cv2.imencode(".png", img)
    if not ok:
        raise ParkingError("preview_unavailable", 503)
    return Response(encoded.tobytes(), media_type="image/png")


@app.get(PREFIX + "/spaces")
def spaces_for(lot_id: str, request: Request, sourceId: SOURCE | None = None):
    return store(request).calibration(owner(request), get_source(request, lot_id, sourceId))


@app.post(PREFIX + "/spaces")
def save_spaces(lot_id: str, body: SpaceWrite, request: Request):
    return store(request).save(
        owner(request), get_source(request, lot_id, body.sourceId), body.expectedVersion, body.spaces
    )


@app.post(PREFIX + "/runs")
def run_clip(lot_id: str, body: RunWrite, request: Request):
    purge_demo_if_needed(request.app)
    spec = get_source(request, lot_id, body.sourceId)
    adapter = registry(request).get(body.modelVersion)
    if adapter is None:
        known = registry(request).status(body.modelVersion).state != "available" and any(
            item.model_id == body.modelVersion for item in registry(request).statuses()
        )
        raise ParkingError("model_unavailable" if known else "invalid_request", 422)
    uses_reference = body.modelVersion == BASELINE
    if uses_reference and spec.reference_path is None:
        raise ParkingError("reference_required", 422)
    repository = store(request)
    with admission(request):
        visitor = owner(request)
        config = repository.calibration(visitor, spec)
        version = config["configVersion"]
        if not version:
            raise ParkingError("calibration_required")
        if body.configVersion != version:
            raise ParkingError("calibration_conflict")
        started_at = utc_now()
        source_hash, frames, reference = decode_source_media(spec, include_reference=uses_reference)
        run_id = repository.run_id(visitor, spec, source_hash, version, body.modelVersion)
        if existing := repository.completed(visitor, run_id):
            return existing
        spaces = [Space.model_validate(item) for item in config["spaces"]]
        cpu_cap = getattr(request.app.state, "demo_cpu_cap", 15.0) if getattr(request.app.state, "demo", False) else None
        result = replay(frames, spaces, adapter, fps=spec.fps, reference=reference, cpu_budget_seconds=cpu_cap)
        return repository.record(
            visitor,
            {
                "runId": run_id,
                "sourceHash": source_hash,
                "configVersion": version,
                "modelVersion": body.modelVersion,
                "startedAtUtc": started_at,
            },
            spec,
            spaces,
            result,
        )


@app.get(PREFIX + "/occupancy")
def occupancy(lot_id: str, request: Request, sourceId: SOURCE | None = None):
    return store(request).occupancy(owner(request), get_source(request, lot_id, sourceId))


@app.get(PREFIX + "/runs")
def history(lot_id: str, request: Request, sourceId: SOURCE | None = None):
    return store(request).history(owner(request), get_source(request, lot_id, sourceId))


@app.get(RUN)
def details(lot_id: str, run_id: RunId, request: Request):
    if lot_id != "demo":
        raise ParkingError("lot_not_found", 404)
    return store(request).details(owner(request), run_id)


@app.get(RUN + "/evaluation")
def evaluation(lot_id: str, run_id: RunId, request: Request):
    if lot_id != "demo":
        raise ParkingError("lot_not_found", 404)
    return store(request).details(owner(request), run_id, evaluate=True)


@app.get(PREFIX + "/evaluation/real")
def benchmark_evaluation(lot_id: str):
    if lot_id != "demo":
        raise ParkingError("lot_not_found", 404)
    return {"lotId": "demo", **load_benchmark_bundle()}


@app.get("/media/failures/{filename}")
def failure_image(filename: str):
    return FileResponse(resolve_failure_image(filename), media_type="image/png")


@app.post(RUN + "/corrections")
def correct(lot_id: str, run_id: RunId, body: ReviewWrite, request: Request):
    if lot_id != "demo":
        raise ParkingError("lot_not_found", 404)
    return store(request).correct(owner(request), run_id, body.frame, body.spaceId, body.label)


@app.get("/favicon.ico", include_in_schema=False)
def empty_icon():
    return Response(status_code=204)


@app.get("/parking-occupancy.model.json")
def content_model():
    return FileResponse(ROOT / "public" / "parking-occupancy.model.json", media_type="application/json")


@app.get("/")
def dashboard():
    index = WEB / "index.html"
    if not index.is_file():
        raise ParkingError("dashboard_not_built", 503)
    return FileResponse(index)


app.mount("/assets", StaticFiles(directory=WEB / "assets", check_dir=False), name="assets")
