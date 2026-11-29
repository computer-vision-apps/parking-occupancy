"""Local API for Vehicle & Parking Occupancy Vision."""

import os
import re
import sqlite3
import sys
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from threading import BoundedSemaphore
from typing import Annotated, Literal

import cv2
from fastapi import FastAPI, Query, Request
from fastapi import Path as RoutePath
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from backend.analysis import MODELS, replay
from backend.boundary import LocalBoundary
from backend.fixture import (
    ACCEPTANCE,
    CATALOG,
    FPS,
    FRAMES,
    HEIGHT,
    PINS,
    ROOT,
    WIDTH,
    Scene,
    calibration,
    load_clip,
)
from backend.storage import ParkingError, Store, utc_now
from backend.vision import Space, State

DATA = ROOT / ".parking"
WEB = ROOT / "dist"
PREFIX = "/api/v1/lots/{lot_id}"
RUN = PREFIX + "/runs/{run_id}"
RunId = Annotated[str, RoutePath(pattern=r"^[0-9a-f]{64}$")]
FRAME = Annotated[int, Query(ge=0, lt=FRAMES)]
SOURCE = Annotated[str, Query(max_length=40)]
SourceField = Annotated[str, Field(min_length=1, max_length=40)]
Version = Annotated[int, Field(ge=0, le=256)]


class LocalBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class SpaceWrite(LocalBody):
    sourceId: SourceField
    expectedVersion: Version
    spaces: list[Space] = Field(min_length=1, max_length=16)


class RunWrite(LocalBody):
    sourceId: SourceField
    configVersion: Version
    modelVersion: Literal["reference-v1", "crop-exemplars-v1"]


class ReviewWrite(LocalBody):
    spaceId: str = Field(pattern=r"^[A-Z][A-Z0-9-]{0,15}$")
    frame: int = Field(ge=0, lt=FRAMES)
    label: State


def local_database() -> Path:
    profile = os.getenv("CV04_PROFILE", "local")
    if not re.fullmatch(r"(?:local|test-[a-z0-9-]{1,48})", profile):
        raise RuntimeError("invalid_local_profile")
    DATA.mkdir(exist_ok=True)
    path = DATA / f"{profile}.sqlite3"
    if path.resolve() != path or DATA.resolve() != DATA:
        raise RuntimeError("invalid_local_database_path")
    return path


@asynccontextmanager
async def lifespan(server: FastAPI):
    cv2.setNumThreads(1)
    server.state.store = Store(local_database())
    yield


app = FastAPI(
    title="Vehicle & Parking Occupancy Vision", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
)
app.add_middleware(LocalBoundary)
processing = BoundedSemaphore(1)


def store(request: Request) -> Store:
    return request.app.state.store


@contextmanager
def admission():
    if not processing.acquire(blocking=False):
        raise ParkingError("processing_busy", 429)
    try:
        yield
    finally:
        processing.release()


def source(lot_id: str, source_id: str = ACCEPTANCE.id) -> Scene:
    if lot_id != "demo":
        raise ParkingError("lot_not_found", 404)
    if not (scene := CATALOG.get(source_id)):
        raise ParkingError("source_not_found", 404)
    return scene


def clip(scene: Scene):
    path = DATA / "fixtures" / f"{scene.id}.pkv"
    try:
        if path.resolve() != path or not path.is_file():
            raise OSError
        return load_clip(path, PINS[scene.id])
    except OSError as exc:
        raise ParkingError("clip_unavailable", 503) from exc
    except ValueError as exc:
        raise ParkingError("invalid_clip", 422) from exc


@app.exception_handler(ParkingError)
def parking_error(_request: Request, exc: ParkingError):
    headers = {"Retry-After": "1"} if exc.status == 429 else None
    return JSONResponse({"code": exc.code}, status_code=exc.status, headers=headers)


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


@app.exception_handler(sqlite3.OperationalError)
def database_unavailable(_request: Request, _exc: sqlite3.OperationalError):
    print("cv04_database_operation_failed", file=sys.stderr)
    return JSONResponse({"code": "database_unavailable"}, status_code=503)


@app.get("/health/live")
def liveness() -> dict[str, str]:
    return {"project": "CV-04", "status": "ok"}


@app.get(PREFIX + "/catalog")
def catalog(lot_id: str):
    source(lot_id)
    return {
        "lotId": "demo",
        "tz": "UTC",
        "width": WIDTH,
        "height": HEIGHT,
        "frames": FRAMES,
        "fps": FPS,
        "models": MODELS,
        "sources": [
            {
                "id": scene.id,
                "condition": scene.condition,
                "split": scene.split,
                "suggestedSpaces": calibration(scene),
            }
            for scene in CATALOG.values()
        ],
    }


@app.get(PREFIX + "/frame")
def frame_image(lot_id: str, frame: FRAME, sourceId: SOURCE = ACCEPTANCE.id):
    scene = source(lot_id, sourceId)
    # The same checked bytes supply the PNG.
    with admission():
        _, frames = clip(scene)
        ok, image = cv2.imencode(".png", frames[frame])
    if not ok:
        raise ParkingError("preview_unavailable", 503)
    return Response(image.tobytes(), media_type="image/png")


@app.get(PREFIX + "/spaces")
def spaces_for(lot_id: str, request: Request, sourceId: SOURCE = ACCEPTANCE.id):
    return store(request).calibration(source(lot_id, sourceId))


@app.post(PREFIX + "/spaces")
def save_spaces(lot_id: str, body: SpaceWrite, request: Request):
    return store(request).save(source(lot_id, body.sourceId), body.expectedVersion, body.spaces)


@app.post(PREFIX + "/runs")
def run_clip(lot_id: str, body: RunWrite, request: Request):
    scene, repository = source(lot_id, body.sourceId), store(request)
    with admission():
        config = repository.calibration(scene)
        version = config["configVersion"]
        if not version:
            raise ParkingError("calibration_required")
        if body.configVersion != version:
            raise ParkingError("calibration_conflict")
        started_at = utc_now()
        source_hash, frames = clip(scene)
        run_id = repository.run_id(scene, source_hash, version, body.modelVersion)
        if existing := repository.completed(run_id):
            return existing
        spaces = [Space.model_validate(item) for item in config["spaces"]]
        result = replay(scene, spaces, frames, body.modelVersion)
        return repository.record(
            {
                "runId": run_id,
                "sourceHash": source_hash,
                "configVersion": version,
                "modelVersion": body.modelVersion,
                "startedAtUtc": started_at,
            },
            scene,
            spaces,
            result,
        )


@app.get(PREFIX + "/occupancy")
def occupancy(lot_id: str, request: Request, sourceId: SOURCE = ACCEPTANCE.id):
    return store(request).occupancy(source(lot_id, sourceId))


@app.get(PREFIX + "/runs")
def history(lot_id: str, request: Request, sourceId: SOURCE = ACCEPTANCE.id):
    return store(request).history(source(lot_id, sourceId))


@app.get(RUN)
def details(lot_id: str, run_id: RunId, request: Request):
    source(lot_id)
    return store(request).details(run_id)


@app.get(RUN + "/evaluation")
def evaluation(lot_id: str, run_id: RunId, request: Request):
    source(lot_id)
    return store(request).details(run_id, evaluate=True)


@app.post(RUN + "/corrections")
def correct(lot_id: str, run_id: RunId, body: ReviewWrite, request: Request):
    source(lot_id)
    return store(request).correct(run_id, body.frame, body.spaceId, body.label)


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
