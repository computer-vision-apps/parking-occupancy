"""Bounded image and video validation and decoding (PNG, JPEG, MP4, WebM)."""

import hashlib
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import av
import cv2
import numpy as np

MediaKind = Literal["image", "video", "timelapse"]
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
EBML_MAGIC = b"\x1a\x45\xdf\xa3"
JPEG_SOF_MARKERS = {
    0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
    0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
}


class MediaError(Exception):
    def __init__(self, code: str, status: int = 422):
        self.code = code
        self.status = status
        super().__init__(code)


@dataclass(frozen=True)
class MediaBounds:
    max_image_bytes: int = 15 * 1024 * 1024
    max_video_bytes: int = 50 * 1024 * 1024
    max_timelapse_images: int = 60
    max_timelapse_total_bytes: int = 64 * 1024 * 1024
    min_dimension: int = 64
    max_width: int = 3840
    max_height: int = 2160
    max_aspect_ratio: float = 10.0
    max_frames: int = 300
    max_duration_seconds: float = 30.0
    max_decoded_bytes: int = 512 * 1024 * 1024


DEFAULT_BOUNDS = MediaBounds()


@dataclass(frozen=True)
class VideoInfo:
    container_format: str
    codec: str
    width: int
    height: int
    fps: float
    duration_seconds: float
    declared_frames: int


@dataclass(frozen=True)
class DecodedMedia:
    kind: MediaKind
    width: int
    height: int
    fps: float
    frames: list[np.ndarray]
    source_hash: str
    codec: str
    duration_seconds: float


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def validate_dimensions(width: int, height: int, bounds: MediaBounds = DEFAULT_BOUNDS) -> None:
    if width < bounds.min_dimension or height < bounds.min_dimension:
        raise MediaError("invalid_dimensions", 422)
    if width > bounds.max_width or height > bounds.max_height:
        raise MediaError("dimensions_too_large", 422)
    ratio = max(width / height, height / width)
    if ratio > bounds.max_aspect_ratio:
        raise MediaError("invalid_aspect_ratio", 422)


def _jpeg_dimensions(data: bytes) -> tuple[int, int]:
    pos = 2
    size = len(data)
    while pos < size:
        while pos < size and data[pos] == 0xFF:
            pos += 1
        if pos >= size:
            break
        marker = data[pos]
        pos += 1
        if marker in (0x00, 0x01, 0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            if marker == 0xD9:
                break
            continue
        if pos + 2 > size:
            break
        seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
        if seg_len < 2 or pos + seg_len > size:
            raise MediaError("invalid_image", 422)
        if marker in JPEG_SOF_MARKERS:
            if seg_len < 7 or pos + 7 > size:
                raise MediaError("invalid_image", 422)
            height, width = struct.unpack(">HH", data[pos + 3 : pos + 7])
            return width, height
        pos += seg_len
    raise MediaError("invalid_image", 422)


def inspect_image_header(data: bytes) -> tuple[str, int, int]:
    if data.startswith(PNG_MAGIC):
        if len(data) < 24 or data[12:16] != b"IHDR":
            raise MediaError("invalid_image", 422)
        chunk_len = struct.unpack(">I", data[8:12])[0]
        if chunk_len < 13:
            raise MediaError("invalid_image", 422)
        width, height = struct.unpack(">II", data[16:24])
        return "png", width, height
    if data.startswith(b"\xff\xd8\xff"):
        width, height = _jpeg_dimensions(data)
        return "jpeg", width, height
    raise MediaError("unsupported_media_type", 415)


def decode_image_bytes(data: bytes, bounds: MediaBounds = DEFAULT_BOUNDS) -> tuple[np.ndarray, int, int, str]:
    if len(data) > bounds.max_image_bytes:
        raise MediaError("media_too_large", 413)
    if not data:
        raise MediaError("invalid_image", 422)
    fmt, hdr_w, hdr_h = inspect_image_header(data)
    validate_dimensions(hdr_w, hdr_h, bounds)
    if hdr_w * hdr_h * 3 > bounds.max_decoded_bytes:
        raise MediaError("dimensions_too_large", 422)
    image = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None or image.ndim != 3 or image.shape[2] != 3:
        raise MediaError("invalid_image", 422)
    height, width = int(image.shape[0]), int(image.shape[1])
    validate_dimensions(width, height, bounds)
    return image, width, height, fmt


def read_bounded_bytes(path: Path, max_bytes: int) -> bytes:
    if not path.is_file():
        raise MediaError("media_unavailable", 503)
    size = path.stat().st_size
    if size > max_bytes:
        raise MediaError("media_too_large", 413)
    with path.open("rb") as handle:
        data = handle.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise MediaError("media_too_large", 413)
    return data


def _video_magic_kind(path: Path) -> str:
    with path.open("rb") as handle:
        head = handle.read(16)
    if len(head) >= 8 and head[4:8] == b"ftyp":
        return "mp4"
    if head.startswith(EBML_MAGIC):
        return "webm"
    raise MediaError("unsupported_media_type", 415)


def probe_video_file(path: Path, bounds: MediaBounds = DEFAULT_BOUNDS) -> VideoInfo:
    if not path.is_file():
        raise MediaError("media_unavailable", 503)
    if path.stat().st_size > bounds.max_video_bytes:
        raise MediaError("media_too_large", 413)
    expected_kind = _video_magic_kind(path)
    try:
        with av.open(str(path), mode="r") as container:
            fmt_names = set((container.format.name or "").split(","))
            if expected_kind == "mp4" and "mp4" not in fmt_names:
                raise MediaError("invalid_video", 422)
            if expected_kind == "webm" and "webm" not in fmt_names:
                raise MediaError("invalid_video", 422)
            if not container.streams.video:
                raise MediaError("invalid_video", 422)
            stream = container.streams.video[0]
            codec = stream.codec_context.name or ""
            allowed = {"h264"} if expected_kind == "mp4" else {"vp8", "vp9", "av1"}
            if codec not in allowed:
                raise MediaError("unsupported_codec", 422)
            width = int(stream.codec_context.width or stream.width or 0)
            height = int(stream.codec_context.height or stream.height or 0)
            validate_dimensions(width, height, bounds)
            rate = float(stream.average_rate or stream.guessed_rate or 0.0)
            fps = rate if 0.1 <= rate <= 120.0 else 5.0
            duration = 0.0
            if stream.duration and stream.time_base:
                duration = float(stream.duration * stream.time_base)
            elif container.duration:
                duration = float(container.duration / av.time_base)
            if duration > bounds.max_duration_seconds + 0.5:
                raise MediaError("video_too_long", 422)
            declared = int(stream.frames or 0)
            if declared > bounds.max_frames:
                raise MediaError("too_many_frames", 422)
            est_frames = declared if declared > 0 else max(1, int(round(duration * fps)))
            if est_frames * width * height * 3 > bounds.max_decoded_bytes:
                raise MediaError("video_memory_limit", 422)
            return VideoInfo(expected_kind, codec, width, height, fps, duration, declared)
    except MediaError:
        raise
    except (av.FFmpegError, av.OSError, ValueError) as exc:
        raise MediaError("invalid_video", 422) from exc


def decode_video_file(path: Path, bounds: MediaBounds = DEFAULT_BOUNDS) -> DecodedMedia:
    info = probe_video_file(path, bounds)
    source_hash = sha256_file(path)
    frames: list[np.ndarray] = []
    decoded_bytes = 0
    try:
        with av.open(str(path), mode="r") as container:
            stream = container.streams.video[0]
            time_base = float(stream.time_base) if stream.time_base else 0.0
            for frame in container.decode(video=0):
                if len(frames) >= bounds.max_frames:
                    raise MediaError("too_many_frames", 422)
                if frame.pts is not None and time_base > 0:
                    if frame.pts * time_base > bounds.max_duration_seconds + 0.5:
                        raise MediaError("video_too_long", 422)
                bgr = frame.to_ndarray(format="bgr24")
                if bgr.shape[0] != info.height or bgr.shape[1] != info.width:
                    raise MediaError("invalid_video", 422)
                decoded_bytes += int(bgr.nbytes)
                if decoded_bytes > bounds.max_decoded_bytes:
                    raise MediaError("video_memory_limit", 422)
                frames.append(bgr)
    except MediaError:
        raise
    except (av.FFmpegError, av.OSError, ValueError) as exc:
        raise MediaError("invalid_video", 422) from exc
    if not frames:
        raise MediaError("invalid_video", 422)
    duration = info.duration_seconds if info.duration_seconds > 0 else len(frames) / info.fps
    return DecodedMedia(
        kind="video",
        width=info.width,
        height=info.height,
        fps=info.fps,
        frames=frames,
        source_hash=source_hash,
        codec=info.codec,
        duration_seconds=duration,
    )


def decode_timelapse_bytes(items: list[bytes], bounds: MediaBounds = DEFAULT_BOUNDS) -> DecodedMedia:
    if not items:
        raise MediaError("invalid_image", 422)
    if len(items) > bounds.max_timelapse_images or len(items) > bounds.max_frames:
        raise MediaError("too_many_frames", 422)
    total_bytes = sum(len(item) for item in items)
    if total_bytes > bounds.max_timelapse_total_bytes:
        raise MediaError("media_too_large", 413)
    frames: list[np.ndarray] = []
    digest = hashlib.sha256()
    width = height = 0
    decoded_bytes = 0
    for idx, data in enumerate(items):
        digest.update(struct.pack(">Q", len(data)))
        digest.update(data)
        img, w, h, _ = decode_image_bytes(data, bounds)
        if idx == 0:
            width, height = w, h
        elif (w, h) != (width, height):
            raise MediaError("mismatched_dimensions", 422)
        decoded_bytes += int(img.nbytes)
        if decoded_bytes > bounds.max_decoded_bytes:
            raise MediaError("video_memory_limit", 422)
        frames.append(img)
    return DecodedMedia(
        kind="timelapse",
        width=width,
        height=height,
        fps=1.0,
        frames=frames,
        source_hash=digest.hexdigest(),
        codec="image-sequence",
        duration_seconds=float(len(frames)),
    )


def decode_frame_from_media(
    path: Path,
    *,
    kind: MediaKind,
    frame_index: int,
    bounds: MediaBounds = DEFAULT_BOUNDS,
    frame_paths: list[Path] | None = None,
) -> np.ndarray:
    if frame_index < 0 or frame_index >= bounds.max_frames:
        raise MediaError("invalid_frame_index", 422)
    if kind == "image":
        if frame_index != 0:
            raise MediaError("invalid_frame_index", 422)
        img, _, _, _ = decode_image_bytes(read_bounded_bytes(path, bounds.max_image_bytes), bounds)
        return img
    if kind == "timelapse":
        if not frame_paths or frame_index >= len(frame_paths):
            raise MediaError("invalid_frame_index", 422)
        img, _, _, _ = decode_image_bytes(
            read_bounded_bytes(frame_paths[frame_index], bounds.max_image_bytes), bounds
        )
        return img
    info = probe_video_file(path, bounds)
    try:
        with av.open(str(path), mode="r") as container:
            for idx, frame in enumerate(container.decode(video=0)):
                if idx >= bounds.max_frames:
                    break
                if idx == frame_index:
                    bgr = frame.to_ndarray(format="bgr24")
                    if bgr.shape[0] != info.height or bgr.shape[1] != info.width:
                        raise MediaError("invalid_video", 422)
                    return bgr
    except MediaError:
        raise
    except (av.FFmpegError, av.OSError, ValueError) as exc:
        raise MediaError("invalid_video", 422) from exc
    raise MediaError("invalid_frame_index", 422)
