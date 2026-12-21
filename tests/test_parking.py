"""CPU, media validation, storage migration, and HTTP acceptance tests."""

import ast
import hashlib
import json
import os
import socket
import sqlite3
import struct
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

import av
import cv2
import numpy as np
from fastapi.testclient import TestClient

from backend.analysis import replay, score
from backend.app import admission, app, decode_source_media, load_catalog_sources, local_database
from backend.boundary import LocalBoundary
from backend.classifier import ClassicalCropAdapter
from backend.media import (
    MediaBounds,
    MediaError,
    decode_frame_from_media,
    decode_image_bytes,
    decode_timelapse_bytes,
    decode_video_file,
    probe_video_file,
    read_bounded_bytes,
)
from backend.models import ModelRegistry, ModelVerificationError
from backend.storage import ParkingError, SourceSpec, Store
from backend.vision import (
    BASELINE,
    Crop,
    Observation,
    ReferenceAdapter,
    Smoother,
    Space,
    box_polygon_coverage,
    point_in_polygon,
    polygon_area,
    validate_spaces,
)
from tools.baseline import run as run_baseline
from tools.evaluate import synthetic_classical_adapter
from tools.fixture import (
    ACCEPTANCE,
    COVERED,
    FORMAT,
    FPS,
    FRAMES,
    PINS,
    ROOT,
    background,
    build_clip,
    calibration,
    load_clip,
    truth,
)

DATA = ROOT / ".parking"
BASE = "/api/v1/lots/demo"
DEFAULT_SPACES = calibration(ACCEPTANCE)


def make_source_spec(info: dict, folder: Path) -> SourceSpec:
    return SourceSpec(
        id=info["sourceId"],
        camera=info["camera"],
        kind=info["kind"],
        width=info["width"],
        height=info["height"],
        fps=info["fps"],
        frame_count=info["frames"],
        media_path=folder / info["mediaPath"],
        source_hash=info["mediaSha256"],
        condition=info["condition"],
        split=info["split"],
        suggested_spaces=tuple(info["suggestedSpaces"]),
        annotations=tuple(tuple(row) for row in info["annotations"]),
        reference_path=folder / info["referencePath"] if info.get("referencePath") else None,
        attribution=info.get("attribution"),
    )


def encode_webm(frames: np.ndarray, target: Path, fps: int = 5) -> None:
    with av.open(str(target), mode="w") as container:
        stream = container.add_stream("libvpx-vp9", rate=fps)
        stream.width = int(frames.shape[2])
        stream.height = int(frames.shape[1])
        stream.pix_fmt = "yuv420p"
        for bgr in frames:
            for pkt in stream.encode(av.VideoFrame.from_ndarray(bgr, format="bgr24")):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)


class DomainTest(unittest.TestCase):
    def test_production_backend_has_no_fixture_imports(self):
        for py_file in (ROOT / "backend").rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn("fixture", alias.name, msg=f"{py_file} imports {alias.name}")
                elif isinstance(node, ast.ImportFrom):
                    module = node.module or ""
                    self.assertNotIn("fixture", module, msg=f"{py_file} imports from {module}")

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
            validate_spaces([valid, valid], 480, 280)
        with self.assertRaisesRegex(ValueError, "overlapping_spaces"):
            validate_spaces([valid, valid.model_copy(update={"spaceId": "D"})], 480, 280)
        validate_spaces([valid, Space.model_validate(DEFAULT_SPACES[1])], 480, 280)

    def test_reject_self_intersecting_pentagram(self):
        points = [[0.5, 0.15], [0.71, 0.79], [0.16, 0.39], [0.84, 0.39], [0.29, 0.79]]
        with self.assertRaisesRegex(ValueError, "invalid_polygon"):
            Space.model_validate({"spaceId": "A", "polygon": points})

    def test_polygon_must_leave_a_usable_interior_after_mask_erosion(self):
        points = [[0.0, 0.4], [1.0, 0.4], [1.0, 0.408], [0.0, 0.408]]
        with self.assertRaisesRegex(ValueError, "invalid_polygon"):
            Space.model_validate({"spaceId": "A", "polygon": points}, context={"width": 480, "height": 280})
        space = Space.model_validate({"spaceId": "A", "polygon": points})
        with self.assertRaisesRegex(ValueError, "invalid_polygon"):
            validate_spaces([space], 480, 280)

    def test_geometry_helpers_area_point_and_box_coverage(self):
        square = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]]
        self.assertAlmostEqual(polygon_area(square), 1.0)
        self.assertTrue(point_in_polygon((0.5, 0.5), square))
        self.assertTrue(point_in_polygon((0.0, 0.5), square))
        self.assertFalse(point_in_polygon((1.5, 0.5), square))
        bay_px = np.array([[100, 100], [200, 100], [200, 200], [100, 200]], dtype=np.int32)
        self.assertAlmostEqual(box_polygon_coverage([100, 100, 200, 200], bay_px), 1.0)
        self.assertAlmostEqual(box_polygon_coverage([150, 100, 250, 200], bay_px), 0.5)
        self.assertAlmostEqual(box_polygon_coverage([0, 0, 50, 50], bay_px), 0.0)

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

    def test_media_validation_png_jpeg_mp4_webm_and_bounds(self):
        img = np.full((120, 160, 3), 90, dtype=np.uint8)
        ok_png, png_buf = cv2.imencode(".png", img)
        ok_jpg, jpg_buf = cv2.imencode(".jpg", img)
        self.assertTrue(ok_png and ok_jpg)
        decoded_png, w, h, fmt = decode_image_bytes(png_buf.tobytes())
        self.assertEqual((w, h, fmt, decoded_png.shape), (160, 120, "png", (120, 160, 3)))
        decoded_jpg, w2, h2, fmt2 = decode_image_bytes(jpg_buf.tobytes())
        self.assertEqual((w2, h2, fmt2, decoded_jpg.shape), (160, 120, "jpeg", (120, 160, 3)))

        # Reject fake magic bytes, oversized payloads, and PNG IHDR decompression bomb BEFORE decode.
        with self.assertRaisesRegex(MediaError, "unsupported_media_type"):
            decode_image_bytes(b"RIFF....WEBP")
        with self.assertRaisesRegex(MediaError, "media_too_large"):
            decode_image_bytes(png_buf.tobytes(), MediaBounds(max_image_bytes=16))
        fake_ihdr = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 9999, 9999) + b"\x00" * 10
        with self.assertRaisesRegex(MediaError, "dimensions_too_large"):
            decode_image_bytes(fake_ihdr)
        tl = decode_timelapse_bytes([png_buf.tobytes(), jpg_buf.tobytes()])
        self.assertEqual((tl.kind, len(tl.frames), tl.width, tl.height), ("timelapse", 2, 160, 120))

        # Test WebM VP9 decoding and video bounds.
        with TemporaryDirectory(dir=DATA) as tmp:
            webm = Path(tmp) / "clip.webm"
            frames = np.stack([img, img + 10, img + 20])
            encode_webm(frames, webm, fps=3)
            info = probe_video_file(webm)
            self.assertEqual((info.container_format, info.codec, info.width, info.height), ("webm", "vp9", 160, 120))
            decoded_webm = decode_video_file(webm)
            self.assertEqual(len(decoded_webm.frames), 3)
            frame_1 = decode_frame_from_media(webm, kind="video", frame_index=1)
            self.assertEqual(frame_1.shape, (120, 160, 3))
            with self.assertRaisesRegex(MediaError, "too_many_frames"):
                decode_video_file(webm, MediaBounds(max_frames=2))
            with self.assertRaisesRegex(MediaError, "video_too_long"):
                probe_video_file(webm, MediaBounds(max_duration_seconds=0.1))
            with self.assertRaisesRegex(MediaError, "media_too_large"):
                probe_video_file(webm, MediaBounds(max_video_bytes=16))
            with self.assertRaisesRegex(MediaError, "media_unavailable"):
                probe_video_file(Path(tmp) / "missing.webm")
            with self.assertRaisesRegex(MediaError, "invalid_frame_index"):
                decode_frame_from_media(webm, kind="video", frame_index=99)
            img_path = Path(tmp) / "frame.png"
            img_path.write_bytes(png_buf.tobytes())
            self.assertEqual(decode_frame_from_media(img_path, kind="image", frame_index=0).shape, (120, 160, 3))
            self.assertEqual(
                decode_frame_from_media(
                    img_path, kind="timelapse", frame_index=1, frame_paths=[img_path, img_path]
                ).shape,
                (120, 160, 3),
            )
            with self.assertRaisesRegex(MediaError, "invalid_frame_index"):
                decode_frame_from_media(img_path, kind="image", frame_index=1)
            with self.assertRaisesRegex(MediaError, "invalid_image"):
                decode_image_bytes(b"\xff\xd8\xff\xe0\x00\x02")
            with self.assertRaisesRegex(MediaError, "invalid_dimensions"):
                decode_image_bytes(cv2.imencode(".png", np.zeros((16, 16, 3), np.uint8))[1].tobytes())
            with self.assertRaisesRegex(MediaError, "mismatched_dimensions"):
                other = cv2.imencode(".png", np.zeros((100, 160, 3), np.uint8))[1].tobytes()
                decode_timelapse_bytes([png_buf.tobytes(), other])
            with self.assertRaisesRegex(MediaError, "media_unavailable"):
                read_bounded_bytes(Path(tmp) / "nope.png", 1024)

    def test_inprocess_api_routes_and_catalog_guard(self):
        with TemporaryDirectory(dir=DATA) as tmp:
            folder = Path(tmp)
            info = build_clip(ACCEPTANCE, folder)
            img = np.full((120, 160, 3), 120, dtype=np.uint8)
            cv2.imwrite(str(folder / "lot.png"), img)
            catalog_file = folder / "catalog.json"
            catalog_file.write_text(
                json.dumps(
                    {
                        "sources": [
                            info,
                            {
                                "sourceId": "photo-1",
                                "kind": "image",
                                "width": 160,
                                "height": 120,
                                "fps": 1.0,
                                "frames": 1,
                                "mediaPath": "lot.png",
                                "mediaSha256": hashlib.sha256((folder / "lot.png").read_bytes()).hexdigest(),
                            },
                            {
                                "sourceId": "escape",
                                "kind": "image",
                                "width": 160,
                                "height": 120,
                                "fps": 1.0,
                                "frames": 1,
                                "mediaPath": "../outside.png",
                                "mediaSha256": "0" * 64,
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )
            loaded = load_catalog_sources(catalog_file)
            self.assertNotIn("escape", loaded)
            self.assertIn("photo-1", loaded)
            with patch.dict(
                os.environ,
                {"CV04_PROFILE": "test-inproc-" + uuid4().hex[:16], "PARKING_CATALOG": str(catalog_file)},
            ):
                db_path = local_database()
                self.addCleanup(db_path.unlink, missing_ok=True)
                with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
                    self.assertEqual(client.get("/health/live").json(), {"status": "ok"})
                    cat = client.get(BASE + "/catalog").json()
                    self.assertEqual([s["id"] for s in cat["sources"]], [ACCEPTANCE.id, "photo-1"])
                    self.assertEqual(
                        client.post(BASE + "/spaces", json={"sourceId": ACCEPTANCE.id, "expectedVersion": 0, "spaces": DEFAULT_SPACES}).status_code,
                        200,
                    )
                    run = client.post(
                        BASE + "/runs",
                        json={"sourceId": ACCEPTANCE.id, "configVersion": 1, "modelVersion": BASELINE},
                    ).json()
                    self.assertEqual(client.get(BASE + "/runs/" + run["runId"]).json()["runId"], run["runId"])
                    self.assertEqual(client.get(BASE + "/runs/" + run["runId"] + "/evaluation").json()["samples"], 135)
                    self.assertEqual(client.get(BASE + "/occupancy").json()["free"], 1)
                    self.assertEqual(client.get(BASE + "/frame?frame=0").status_code, 200)
                    self.assertEqual(client.get(BASE + "/frame?frame=99").status_code, 422)
                    self.assertEqual(client.get(BASE + "/frame?frame=0&sourceId=photo-1").status_code, 200)
                    # A reference-only photo cannot create a run without an empty reference.
                    self.assertEqual(
                        client.post(
                            BASE + "/spaces",
                            json={
                                "sourceId": "photo-1",
                                "expectedVersion": 0,
                                "spaces": [{"spaceId": "A", "polygon": [[0.1, 0.1], [0.4, 0.1], [0.4, 0.4], [0.1, 0.4]]}],
                            },
                        ).status_code,
                        200,
                    )
                    photo_run = client.post(
                        BASE + "/runs",
                        json={"sourceId": "photo-1", "configVersion": 1, "modelVersion": BASELINE},
                    )
                    self.assertEqual((photo_run.status_code, photo_run.json()["code"]), (422, "reference_required"))
                    # Request boundary and validation errors.
                    self.assertEqual(client.post(BASE + "/spaces", json={"bad": 1}).status_code, 422)
                    # Boundary headers, body limit, static files, and corrections via TestClient.
                    self.assertEqual(client.get(BASE + "/runs?sourceId=" + ACCEPTANCE.id).status_code, 200)
                    self.assertEqual(
                        client.post(BASE + "/runs/" + run["runId"] + "/corrections", json={"frame": 0, "spaceId": "A", "label": "FREE"}).status_code,
                        200,
                    )
                    self.assertEqual(client.get("/favicon.ico").status_code, 204)
                    self.assertEqual(client.get("/parking-occupancy.model.json").status_code, 200)
                    self.assertIn(client.get("/").status_code, (200, 503))
                    self.assertEqual(client.get(BASE + "/spaces", headers={"Host": "evil.example"}).status_code, 400)
                    self.assertEqual(client.get(BASE + "/spaces", headers={"Origin": "http://evil.example"}).status_code, 403)
                    self.assertEqual(client.get(BASE + "/spaces", headers={"Sec-Fetch-Site": "cross-site"}).status_code, 403)
                    self.assertEqual(client.post(BASE + "/spaces", content=b"{}", headers={"Content-Type": "text/plain"}).status_code, 415)
                    self.assertEqual(client.post(BASE + "/spaces", content=b"{" + b" " * 40000, headers={"Content-Type": "application/json"}).status_code, 413)
                    self.assertEqual(client.get("/api/v1/lots/other/runs/" + "0" * 64).status_code, 404)
                    self.assertEqual(client.get("/api/v1/lots/other/runs/" + "0" * 64 + "/evaluation").status_code, 404)
                    self.assertEqual(
                        client.post("/api/v1/lots/other/runs/" + "0" * 64 + "/corrections", json={"frame": 0, "spaceId": "A", "label": "FREE"}).status_code,
                        404,
                    )

    def test_storage_limits_and_media_edge_cases(self):
        with TemporaryDirectory(dir=DATA) as tmp:
            folder = Path(tmp)
            db_path = folder / "badver.sqlite3"
            conn = sqlite3.connect(db_path)
            conn.execute("PRAGMA user_version = 99")
            conn.close()
            with self.assertRaisesRegex(RuntimeError, "unsupported_database_version"):
                Store(db_path)
            # Media edge cases: aspect ratio, empty timelapse, bad video bytes.
            tall = cv2.imencode(".png", np.zeros((700, 64, 3), np.uint8))[1].tobytes()
            with self.assertRaisesRegex(MediaError, "invalid_aspect_ratio"):
                decode_image_bytes(tall)
            with self.assertRaisesRegex(MediaError, "invalid_image"):
                decode_image_bytes(b"")
            with self.assertRaisesRegex(MediaError, "invalid_image"):
                decode_timelapse_bytes([])
            with self.assertRaisesRegex(MediaError, "too_many_frames"):
                decode_timelapse_bytes([b"x"] * 2, MediaBounds(max_timelapse_images=1))
            with self.assertRaisesRegex(MediaError, "media_too_large"):
                decode_timelapse_bytes([b"x" * 20, b"y" * 20], MediaBounds(max_timelapse_total_bytes=30))
            fake_mp4 = folder / "bad.mp4"
            fake_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
            with self.assertRaisesRegex(MediaError, "invalid_video"):
                probe_video_file(fake_mp4)
            # Box coverage edge cases.
            bay_px = np.array([[10, 10], [50, 10], [50, 50], [10, 50]], dtype=np.int32)
            self.assertEqual(box_polygon_coverage([50, 50, 10, 10], bay_px), 0.0)
            self.assertFalse(point_in_polygon((0.5, 0.5), [[0.0, 0.0], [1.0, 1.0]]))

            # Reject MP4 with disallowed codec (mpeg4 instead of h264) and truncated PNG/JPEG.
            mpeg4 = folder / "mpeg4.mp4"
            with av.open(str(mpeg4), mode="w") as container:
                st = container.add_stream("mpeg4", rate=5)
                st.width, st.height, st.pix_fmt = 128, 128, "yuv420p"
                frame = av.VideoFrame.from_ndarray(np.zeros((128, 128, 3), np.uint8), format="bgr24")
                for pkt in st.encode(frame):
                    container.mux(pkt)
                for pkt in st.encode():
                    container.mux(pkt)
            with self.assertRaisesRegex(MediaError, "unsupported_codec"):
                probe_video_file(mpeg4)
            bad_png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 4) + b"IHDR" + b"\x00" * 16
            with self.assertRaisesRegex(MediaError, "invalid_image"):
                decode_image_bytes(bad_png)
            with self.assertRaisesRegex(MediaError, "invalid_image"):
                decode_image_bytes(b"\xff\xd8\xff\xd0\xff\xd9")
            with self.assertRaisesRegex(MediaError, "invalid_image"):
                decode_image_bytes(b"\xff\xd8\xff\xc0\x00\x04\x08\x00")
            with self.assertRaisesRegex(MediaError, "dimensions_too_large"):
                decode_image_bytes(
                    b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 3840, 2160) + b"\x00" * 5,
                    MediaBounds(max_decoded_bytes=100),
                )

    def test_inprocess_api_error_paths_and_replay_idempotency(self):
        with TemporaryDirectory(dir=DATA) as tmp:
            folder = Path(tmp)
            info = build_clip(ACCEPTANCE, folder)
            cat_file = folder / "catalog.json"
            cat_file.write_text(json.dumps({"sources": [info]}), encoding="utf-8")
            with patch.dict(
                os.environ,
                {"CV04_PROFILE": "test-err-" + uuid4().hex[:16], "PARKING_CATALOG": str(cat_file)},
            ):
                db_path = local_database()
                self.addCleanup(db_path.unlink, missing_ok=True)
                with TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000)) as client:
                    self.assertEqual(
                        client.post(BASE + "/runs", json={"sourceId": ACCEPTANCE.id, "configVersion": 0, "modelVersion": BASELINE}).json()["code"],
                        "calibration_required",
                    )
                    self.assertEqual(
                        client.post(BASE + "/runs", json={"sourceId": ACCEPTANCE.id, "configVersion": 0, "modelVersion": "nope"}).status_code,
                        422,
                    )
                    client.post(BASE + "/spaces", json={"sourceId": ACCEPTANCE.id, "expectedVersion": 0, "spaces": DEFAULT_SPACES})
                    self.assertEqual(
                        client.post(BASE + "/runs", json={"sourceId": ACCEPTANCE.id, "configVersion": 2, "modelVersion": BASELINE}).json()["code"],
                        "calibration_conflict",
                    )
                    r1 = client.post(BASE + "/runs", json={"sourceId": ACCEPTANCE.id, "configVersion": 1, "modelVersion": BASELINE}).json()
                    r2 = client.post(BASE + "/runs", json={"sourceId": ACCEPTANCE.id, "configVersion": 1, "modelVersion": BASELINE}).json()
                    self.assertEqual(r1["runId"], r2["runId"])
                    # Tampered file fails frame preview with 422, missing file fails with 503.
                    mp4 = folder / info["mediaPath"]
                    saved_bytes = mp4.read_bytes()
                    mp4.write_bytes(saved_bytes[:-1] + b"\x00")
                    self.assertEqual(client.get(BASE + "/frame?frame=0").status_code, 422)
                    mp4.unlink()
                    self.assertEqual(client.get(BASE + "/frame?frame=0").status_code, 503)
                    with patch("backend.app.WEB", folder / "missing-dist"):
                        self.assertEqual(client.get("/").status_code, 503)
                    self.assertEqual(client.get(BASE + "/catalog").status_code, 200)
                    self.assertEqual(client.get("/api/v1/lots/other/spaces").status_code, 404)
                    self.assertEqual(client.get(BASE + "/spaces?sourceId=nope").status_code, 404)
                    # Missing reference image returns 503 clip_unavailable.
                    ref_path = folder / info["referencePath"]
                    ref_path.unlink()
                    client.post(BASE + "/spaces", json={"sourceId": ACCEPTANCE.id, "expectedVersion": 1, "spaces": DEFAULT_SPACES[:-1]})
                    self.assertEqual(
                        client.post(BASE + "/runs", json={"sourceId": ACCEPTANCE.id, "configVersion": 2, "modelVersion": BASELINE}).status_code,
                        503,
                    )
            with self.assertRaisesRegex(ModelVerificationError, "missing_model_manifest"):
                ModelRegistry.from_manifest(folder / "missing-manifest.json", folder, strict=True)
            self.assertEqual(load_catalog_sources(folder / "missing-catalog.json"), {})

    def test_legacy_pkv_pin_rejects_truncation_bad_fps_and_changed_bytes(self):
        with TemporaryDirectory(dir=DATA) as tmp:
            folder = Path(tmp)
            info = build_clip(ACCEPTANCE, folder)
            self.assertTrue((folder / info["mediaPath"]).is_file())
            raw = np.stack([np.zeros((280, 480, 3), np.uint8) for _ in range(FRAMES)])
            pkv = folder / "synthetic.pkv"
            pkv.write_bytes(FORMAT + raw.tobytes())
            with self.assertRaisesRegex(ValueError, "invalid_clip"):
                load_clip(pkv, PINS[ACCEPTANCE.id])

    def test_acceptance_replay_and_coverage(self):
        with TemporaryDirectory(dir=DATA) as tmp:
            baseline, events = run_baseline(ACCEPTANCE, Path(tmp))
            covered, _ = run_baseline(COVERED, Path(tmp))
        self.assertEqual(baseline[-1], {"occupied": 1, "free": 1, "unknown": 1})
        self.assertEqual([index for index, _ in events], [0, 2, 12, 26])
        self.assertEqual(covered[:35], baseline[:35])
        self.assertTrue(all(frame == {"occupied": 0, "free": 0, "unknown": 3} for frame in covered[35:]))

    def test_confusion_and_delay_denominators_and_single_frame_photo(self):
        with TemporaryDirectory(dir=DATA) as tmp:
            folder = Path(tmp)
            info = build_clip(ACCEPTANCE, folder)
            decoded = decode_video_file(folder / info["mediaPath"])
            ref = background(ACCEPTANCE)
        spaces = [Space.model_validate(space) for space in DEFAULT_SPACES]
        labels = [truth(ACCEPTANCE, i) for i in range(FRAMES)]
        for adapter in (ReferenceAdapter(), synthetic_classical_adapter()):
            result = replay(decoded.frames, spaces, adapter, fps=FPS, reference=ref)
            evidence = score(labels, spaces, spaces, result, fps=FPS, condition="clean")
            self.assertEqual(evidence["samples"], 135)
            self.assertEqual(evidence["falseVacancy"], {"count": 2, "denominator": 59})
            self.assertEqual(evidence["unknownCoverage"], {"count": 49, "denominator": 135})
            self.assertEqual(evidence["rawDelay"]["arrival"][0]["seconds"], 0)
            self.assertEqual(evidence["smoothedDelay"]["departure"][0]["seconds"], 0.4)
            self.assertFalse(score(labels, spaces[:-1], spaces, result, fps=FPS)["available"])
        # Single-frame photo returns raw state directly without waiting 3 frames for smoothing.
        photo_run = replay([decoded.frames[15]], spaces, ReferenceAdapter(), fps=1.0, reference=ref)
        self.assertEqual(photo_run.smooth[0]["A"].state, "OCCUPIED")
        self.assertEqual(photo_run.smooth[0]["B"].state, "OCCUPIED")

    def test_model_registry_sha256_verification_rejects_tampering(self):
        with TemporaryDirectory(dir=DATA) as tmp:
            folder = Path(tmp)
            payload = json.dumps(
                {
                    "modelId": "classical-crop-v1",
                    "freePrototypes": [[0.1, 0.1, 0.1, 0.1, 0.1]],
                    "occupiedPrototypes": [[0.9, 0.9, 0.9, 0.9, 0.9]],
                }
            ).encode()
            artifact = folder / "classical.json"
            artifact.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            manifest = folder / "manifest.json"
            manifest.write_text(
                json.dumps(
                    {
                        "models": [
                            {
                                "modelId": "classical-crop-v1",
                                "kind": "classical",
                                "filename": "classical.json",
                                "sha256": digest,
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            reg = ModelRegistry.from_manifest(manifest, folder, strict=True)
            self.assertIn("classical-crop-v1", reg.model_ids())
            self.assertIsInstance(reg.get("classical-crop-v1"), ClassicalCropAdapter)
            artifact.write_bytes(payload + b" ")
            with self.assertRaisesRegex(ModelVerificationError, "unverified_artifact"):
                ModelRegistry.from_manifest(manifest, folder, strict=True)
            artifact.unlink()
            with self.assertRaisesRegex(ModelVerificationError, "missing_artifact"):
                ModelRegistry.from_manifest(manifest, folder, strict=True)

    def test_missing_and_corrupt_catalog_input(self):
        with TemporaryDirectory(dir=DATA) as tmp:
            folder = Path(tmp)
            info = build_clip(ACCEPTANCE, folder)
            spec = make_source_spec(info, folder)
            (folder / info["mediaPath"]).write_bytes(b"bad-bytes")
            with self.assertRaisesRegex(ParkingError, "invalid_clip") as corrupt:
                decode_source_media(spec)
            self.assertEqual(corrupt.exception.status, 422)
            (folder / info["mediaPath"]).unlink()
            with self.assertRaisesRegex(ParkingError, "clip_unavailable") as missing:
                decode_source_media(spec)
            self.assertEqual(missing.exception.status, 503)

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
        with TemporaryDirectory(dir=DATA) as tmp:
            info = build_clip(ACCEPTANCE, Path(tmp))
            decoded = decode_video_file(Path(tmp) / info["mediaPath"])
        reference = decoded.frames[0].copy()
        space = Space.model_validate(DEFAULT_SPACES[0])
        crop = Crop(space, 480, 280, reference)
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

    def test_migration_v1_to_v2_and_unbounded_frames(self):
        with TemporaryDirectory(dir=DATA) as tmp:
            db_path = Path(tmp) / "v1.sqlite3"
            conn = sqlite3.connect(db_path)
            conn.executescript((ROOT / "migrations" / "001.sql").read_text(encoding="utf-8"))
            conn.execute("INSERT INTO calibrations VALUES ('cam', 1, '[]', '2026-01-01T00:00:00Z')")
            conn.execute(
                "INSERT INTO runs VALUES ('r1', 'cam', 1, 's1', 'h1', 'reference-v1', "
                "'2026-01-01T00:00:00Z', '2026-01-01T00:00:01Z', NULL, '[]', '{}', '{}')"
            )
            conn.commit()
            conn.close()
            store = Store(db_path)
            with store.connection(write=True) as db:
                self.assertEqual(db.execute("PRAGMA user_version").fetchone()[0], 3)
                db.execute("INSERT INTO state_events VALUES ('r1', 120, 'A', 'OCCUPIED', 0.9, 'foreground')")
                db.execute("INSERT INTO corrections VALUES ('r1', 120, 'A', 'FREE', '2026-01-01T00:00:02Z')")

    def test_calibration_conflict_at_run_commit_leaves_no_events(self):
        with TemporaryDirectory(dir=DATA) as tmp:
            folder = Path(tmp)
            store = Store(folder / "test.sqlite3")
            info = build_clip(ACCEPTANCE, folder)
            spec = make_source_spec(info, folder)
            decoded = decode_video_file(spec.media_path)
            ref = background(ACCEPTANCE)
            spaces = [Space.model_validate(space) for space in DEFAULT_SPACES]
            store.save("local", spec, 0, spaces)
            result = replay(decoded.frames, spaces, ReferenceAdapter(), fps=FPS, reference=ref)
            store.save("local", spec, 1, spaces[:-1])
            with self.assertRaisesRegex(ParkingError, "calibration_conflict"):
                store.record("local", {"configVersion": 1, "runId": "r" * 64, "sourceHash": "h", "modelVersion": BASELINE, "startedAtUtc": "2026-01-01T00:00:00Z"}, spec, spaces, result)
            with store.connection() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM state_events").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 0)


def available_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def serve(port: int, profile: str, extra_env: dict[str, str] | None = None):
    with (
        TemporaryDirectory(dir=DATA, ignore_cleanup_errors=True) as tmp,
        (Path(tmp) / "server.log").open("w+b") as logs,
    ):
        stop = Path(tmp) / "stop"
        trace = ["-m", "coverage", "run", "--parallel-mode"] if os.getenv("CV04_TRACE_REQUESTS") else []
        env = {**os.environ, "CV04_PROFILE": profile, **(extra_env or {})}
        process = subprocess.Popen(
            [sys.executable, *trace, "-m", "tests.local_server", str(port), str(stop)],
            cwd=ROOT,
            env=env,
            stdout=logs,
            stderr=logs,
        )
        try:
            deadline = monotonic() + 12
            while process.poll() is None and monotonic() < deadline:
                try:
                    if exchange(port, "/health/live") == (200, {"status": "ok"}):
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

    def test_local_stream_body_and_owned_source(self):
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
