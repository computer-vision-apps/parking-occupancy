"""Bounded streaming upload handling for images, short videos, and time-lapses."""

import hashlib
import shutil
import struct
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from fastapi import UploadFile

from backend.media import (
    DEFAULT_BOUNDS,
    MediaBounds,
    MediaError,
    decode_image_bytes,
    decode_timelapse_bytes,
    decode_video_file,
)
from backend.storage import ParkingError, SourceSpec


async def read_upload_bounded(upload: UploadFile, max_bytes: int) -> bytes:
    buf = bytearray()
    while chunk := await upload.read(65536):
        if len(buf) + len(chunk) > max_bytes:
            raise MediaError("media_too_large", 413)
        buf.extend(chunk)
    return bytes(buf)


async def _ingest_single(
    upload: UploadFile, upload_dir: Path, source_id: str, bounds: MediaBounds = DEFAULT_BOUNDS
) -> SourceSpec:
    head = await upload.read(16)
    is_video = (len(head) >= 8 and head[4:8] == b"ftyp") or head.startswith(b"\x1a\x45\xdf\xa3")
    if is_video:
        ext = ".mp4" if len(head) >= 8 and head[4:8] == b"ftyp" else ".webm"
        video_path = upload_dir / f"clip{ext}"
        total = len(head)
        with video_path.open("wb") as dst:
            dst.write(head)
            while chunk := await upload.read(65536):
                total += len(chunk)
                if total > bounds.max_video_bytes:
                    raise MediaError("media_too_large", 413)
                dst.write(chunk)
        decoded = decode_video_file(video_path, bounds)
        return SourceSpec(
            id=source_id,
            camera=source_id,
            kind="video",
            width=decoded.width,
            height=decoded.height,
            fps=round(decoded.fps, 3),
            frame_count=len(decoded.frames),
            media_path=video_path,
            source_hash=decoded.source_hash,
            condition="custom",
            split="upload",
            attribution=f"Uploaded video ({decoded.width}x{decoded.height}, {len(decoded.frames)} frames)",
            is_upload=True,
        )
    rest = await read_upload_bounded(upload, DEFAULT_BOUNDS.max_image_bytes - len(head))
    raw = head + rest
    _, width, height, fmt = decode_image_bytes(raw, DEFAULT_BOUNDS)
    img_path = upload_dir / f"frame_000.{fmt}"
    img_path.write_bytes(raw)
    return SourceSpec(
        id=source_id,
        camera=source_id,
        kind="image",
        width=width,
        height=height,
        fps=1.0,
        frame_count=1,
        media_path=img_path,
        source_hash=hashlib.sha256(raw).hexdigest(),
        condition="custom",
        split="upload",
        attribution=f"Uploaded photo ({width}x{height})",
        is_upload=True,
    )


async def _ingest_timelapse(
    files: list[UploadFile], upload_dir: Path, source_id: str, bounds: MediaBounds = DEFAULT_BOUNDS
) -> SourceSpec:
    raw_items: list[bytes] = []
    total = 0
    for item in files:
        raw = await read_upload_bounded(item, bounds.max_image_bytes)
        total += len(raw)
        if total > bounds.max_timelapse_total_bytes:
            raise MediaError("media_too_large", 413)
        raw_items.append(raw)
    tl = decode_timelapse_bytes(raw_items, bounds)
    frame_paths: list[Path] = []
    digest = hashlib.sha256()
    for idx, raw in enumerate(raw_items):
        _, _, _, fmt = decode_image_bytes(raw, DEFAULT_BOUNDS)
        fp = upload_dir / f"frame_{idx:03d}.{fmt}"
        fp.write_bytes(raw)
        frame_paths.append(fp)
        digest.update(struct.pack(">Q", len(raw)))
        digest.update(raw)
    return SourceSpec(
        id=source_id,
        camera=source_id,
        kind="timelapse",
        width=tl.width,
        height=tl.height,
        fps=1.0,
        frame_count=len(frame_paths),
        media_path=frame_paths[0],
        source_hash=digest.hexdigest(),
        condition="custom",
        split="upload",
        attribution=f"Uploaded time-lapse ({tl.width}x{tl.height}, {len(frame_paths)} frames)",
        is_upload=True,
        frame_paths=tuple(frame_paths),
    )


async def ingest_uploaded_files(
    files: list[UploadFile],
    uploads_root: Path,
    *,
    bounds: MediaBounds = DEFAULT_BOUNDS,
    expires_at: str | None = None,
) -> SourceSpec:
    if not files or len(files) > bounds.max_timelapse_images:
        raise MediaError("too_many_frames" if files else "invalid_image", 422)
    source_id = "upload-" + uuid4().hex[:12]
    upload_dir = (uploads_root / source_id).resolve()
    if not upload_dir.is_relative_to(uploads_root.resolve()):
        raise ParkingError("invalid_request", 400)
    upload_dir.mkdir(parents=True, exist_ok=True)
    try:
        spec = (
            await _ingest_single(files[0], upload_dir, source_id, bounds)
            if len(files) == 1
            else await _ingest_timelapse(files, upload_dir, source_id, bounds)
        )
        return replace(spec, expires_at=expires_at)
    except BaseException:
        shutil.rmtree(upload_dir, ignore_errors=True)
        raise
