# Architecture

Parking Occupancy Vision separates image/video validation, normalized bay geometry, occupancy inference adapters, and SQLite state persistence behind a single FastAPI application paired with a React/TypeScript frontend.

## Overview

```mermaid
flowchart TB
  UI["React Dashboard (web/)"] -->|"HTTPS / JSON + Multipart"| Guard["Request Boundary & Demo Guard (boundary.py, demo_guard.py)"]
  Guard --> App["FastAPI Router (app.py)"]
  App -->|"Upload decode"| Uploads["Streaming Upload & Media Checks (uploads.py, media.py)"]
  App -->|"XML / JSON polygons"| Layouts["Layout Parser (layouts.py)"]
  App -->|"Inference + Smoothing"| Replay["Replay & Temporal Smoother (analysis.py, vision.py)"]
  Replay --> Models["Model Registry + SHA-256 Gate (models.py)"]
  Models --> Adapters["classical-crop-v1 | cnn-mobilenetv3-v1 | detector-yolox-v1 | reference-v1"]
  App --> Store["SQLite State Store (storage.py, migrations/)"]
  App --> Bench["Benchmark & Failure Gallery Loader (benchmarks.py, assets/)"]
```

## Components and responsibilities

| Component | Path | Responsibility |
| --- | --- | --- |
| Request boundary | [backend/boundary.py](../backend/boundary.py) | Host/Origin validation, CSP/cache headers, streaming upload temp file caps, pre-decode rate limits & concurrency semaphore in demo mode |
| Demo policy | [backend/demo_guard.py](../backend/demo_guard.py) | Demo activation (`PARKING_MODE=demo`), bind-host guard (`0.0.0.0` allowed only in demo), sliding-window limiter, <=30m TTL clamp, upload file cleanup |
| HTTP service | [backend/app.py](../backend/app.py), [backend/serve.py](../backend/serve.py) | Endpoints, catalog merging, lifespan TTL sweep thread, strict server bind validation |
| Media decoder | [backend/media.py](../backend/media.py), [backend/uploads.py](../backend/uploads.py) | PNG/JPEG header dimension check, PyAV MP4 (`h264`) and WebM (`vp8/vp9/av1`) validation, bounded decoding |
| Geometry & interface | [backend/vision.py](../backend/vision.py) | Normalized convex/overlap polygon validation, raster crop masks, `box_polygon_coverage`, `OccupancyAdapter`, `Smoother`, `ReferenceAdapter` |
| Inference adapters | [backend/classifier.py](../backend/classifier.py), [cnn.py](../backend/cnn.py), [detector.py](../backend/detector.py) | Logistic HSV/edge scorer, batched MobileNetV3-Small ONNX Runtime adapter, YOLOX-s ONNX COCO vehicle detector + polygon overlap |
| Model registry | [backend/models.py](../backend/models.py) | Reads `models/manifest.json`, verifies SHA-256 digests before loading ONNX or JSON artifacts |
| Layouts & benchmarks | [backend/layouts.py](../backend/layouts.py), [backend/benchmarks.py](../backend/benchmarks.py) | Safe `defusedxml` PKLot XML parser, JSON layout import/export, real benchmark bundle + safe failure gallery PNG resolver |
| Persistence & replay | [backend/storage.py](../backend/storage.py), [backend/analysis.py](../backend/analysis.py) | SQLite schema v2 storage, optimistic calibration concurrency, replay scoring, per-job CPU cap, TTL expiration purge |

## Data flow

1. **Calibration:** A client uploads media (`POST /uploads`) or picks a sample source. Normalized bay coordinates (`[0, 1]`) are entered via canvas/XML/JSON (`POST /layouts/import`) and saved (`POST /spaces`) with optimistic `expectedVersion`.
2. **Replay:** `POST /runs` loads the source media under size/frame/codec bounds, runs the selected SHA-256-verified `OccupancyAdapter` per frame, applies 3-sample temporal smoothing (`SMOOTH_SAMPLES = 3` when `len(frames) >= 3`), checks CPU budget in demo mode, and stores immutable events, metrics, and final counts keyed by `(source_id, source_hash, config_version, model_version)`.
3. **Inspection:** The frontend renders symbol + pattern + color overlays (`●`, `◇`, `△`), transition timelines, reviewer corrections, model comparisons, and real PKLot test benchmarks (`GET /evaluation/real`).

## HTTP API reference

All `/api/v1/lots/{lot_id}` routes currently expect `lot_id = "demo"` (other values return HTTP `404`).

| Method & Path | Purpose | Example Request / Response |
| --- | --- | --- |
| `GET /health/live` | Liveness check | `-> 200 {"status": "ok"}` |
| `GET /api/v1/lots/demo/catalog` | Startup metadata, mode, models, and sources | `-> 200 {"lotId": "demo", "mode": "local", "models": [...], "sources": [...]}` |
| `POST /api/v1/lots/demo/uploads` | Multipart upload of PNG/JPEG, MP4/WebM, or time-lapse | Form field `files` -> `201 {"source": {"id": "upload-a1b2c3d4", "kind": "image", "width": 960, "height": 540, "frames": 1, ...}}` |
| `POST /api/v1/lots/demo/layouts/import` | Parse PKLot XML or JSON bay layout into normalized polygons | `{"sourceId": "three-bay", "format": "pklot_xml", "content": "<parking>...</parking>"}` -> `200 {"sourceId": "three-bay", "spaces": [...]}` |
| `GET /api/v1/lots/demo/layouts/export?sourceId=...` | Download current saved bay geometry JSON | `-> 200 {"schemaVersion": 1, "sourceId": "three-bay", "spaces": [...]}` |
| `GET /api/v1/lots/demo/frame?sourceId=...&frame=0` | Render single source frame as PNG | `-> 200 image/png` |
| `GET /api/v1/lots/demo/spaces?sourceId=...` | Read saved calibration version and polygons | `-> 200 {"sourceId": "three-bay", "configVersion": 1, "spaces": [...]}` |
| `POST /api/v1/lots/demo/spaces` | Save disjoint convex polygons (optimistic locking) | `{"sourceId": "three-bay", "expectedVersion": 0, "spaces": [...]}` -> `200` (or `409 calibration_conflict`) |
| `POST /api/v1/lots/demo/runs` | Run model replay against saved calibration | `{"sourceId": "three-bay", "configVersion": 1, "modelVersion": "cnn-mobilenetv3-v1"}` -> `200 {"runId": "...", "occupied": 25, ...}` |
| `GET /api/v1/lots/demo/occupancy?sourceId=...` | Latest lot totals and freshness status | `-> 200 {"occupied": 25, "free": 3, "unknown": 0, "stale": false, "reason": "recent_replay", ...}` |
| `GET /api/v1/lots/demo/runs?sourceId=...` | List recent runs for source | `-> 200 [{"runId": "...", ...}]` |
| `GET /api/v1/lots/demo/runs/{run_id}` | Run detail, saved geometry, transitions, corrections | `-> 200 {"runId": "...", "calibration": [...], "events": [...], "corrections": [...]}` |
| `GET /api/v1/lots/demo/runs/{run_id}/evaluation` | Match run predictions against sample truth | `-> 200 {"available": true, "confusion": {...}, "falseVacancy": {...}}` |
| `POST /api/v1/lots/demo/runs/{run_id}/corrections` | Append human review label | `{"spaceId": "S001", "frame": 0, "label": "OCCUPIED"}` -> `200 {"frame": 0, "spaceId": "S001", ...}` |
| `GET /api/v1/lots/demo/evaluation/real` | Curated real PKLot evaluation + synthetic summary | `-> 200 {"lotId": "demo", "real": {...}, "synthetic": {...}}` |
| `GET /media/failures/{filename}` | Serve plate-blurred real failure gallery PNG | `-> 200 image/png` (`404` on invalid pattern) |

## Data model

SQLite database (`PRAGMA user_version = 2`, [migrations/001.sql](../migrations/001.sql), [migrations/002.sql](../migrations/002.sql)):

- `sources(source_id PK, camera, kind, width, height, fps, frame_count, media_path, source_hash, attribution, is_upload, created_at, expires_at)`
- `calibrations(camera, version, spaces, created_at, PRIMARY KEY(camera, version))`
- `runs(run_id PK, camera, version, source, source_hash, model, started_at, completed_at, as_of, final_spaces, evaluation, performance, frame_count, fps, width, height, UNIQUE(source, source_hash, version, model))`
- `state_events(run_id FK CASCADE, frame >= 0, space_id, state, confidence, reason)`
- `corrections(run_id FK CASCADE, frame >= 0, space_id, label, at_utc)`

## Design decisions

### ADR-1: Normalized bay polygons over raw pixel coordinates
- **Context:** Uploaded photos, PKLot CCTV scenes (`1280×720`), sample assets (`960×540`), and synthetic clips (`480×280`) all have different resolutions.
- **Decision:** Store bay corner vertices normalized to `[0, 1]` and scale them to pixel space at decode time ([backend/vision.py](../backend/vision.py)).
- **Alternatives:** Storing pixel coordinates locked to one width/height, or resizing every input to a fixed size before saving geometry.
- **Consequences:** Calibrations remain portable across preview downscaling and resolution changes without mutating polygon coordinates.

### ADR-2: Adapter interface with ONNX Runtime instead of PyTorch serving
- **Context:** Serving PyTorch in production adds large dependencies (>2 GiB) and cold-start memory overhead, while deployments only run CPU inference.
- **Decision:** Keep PyTorch strictly offline in `requirements-train.lock.txt`, export to ONNX, verify against golden crops, verify artifact SHA-256 sums at startup via [models/manifest.json](../models/manifest.json), and execute only with `onnxruntime` ([backend/cnn.py](../backend/cnn.py), [backend/detector.py](../backend/detector.py)).
- **Alternatives:** Running TorchServe/PyTorch CPU at runtime, or relying on unpinned dynamic weight downloads at startup.
- **Consequences:** Runtime images contain zero training frameworks, reject tampered/missing weights cleanly in strict mode, and keep RSS memory around ~250–400 MiB.

### ADR-3: In-process PyAV + header pre-checks instead of FFmpeg subprocesses
- **Context:** Decoding untrusted user video uploads via external CLI subprocesses increases shell/path surface area and risks decoding multi-gigabyte bombs before frame bounds apply.
- **Decision:** Validate PNG/JPEG byte headers and PyAV container/codec metadata (`h264`, `vp8`, `vp9`, `av1`) before decoding frames under memory/frame caps ([backend/media.py](../backend/media.py)).
- **Alternatives:** Invoking `ffmpeg`/`ffprobe` binaries per upload or decoding entire clips unconstrained into RAM.
- **Consequences:** All container limits execute inside Python/libav without external shell spawning.

### ADR-4: Whole-day cross-lot dataset splits
- **Context:** Adjacent parking lot CCTV frames taken minutes apart contain nearly identical cars and shadows, making random frame splits inflate evaluation F1 artificially.
- **Decision:** Group `UFPR04` and `UFPR05` by whole `(lot, date)` calendar days and hold out 100% of `PUCPR` for unseen cross-lot testing ([tools/prepare_pklot.py](../tools/prepare_pklot.py)).
- **Alternatives:** Random frame splitting or training on all three cameras mixed together.
- **Consequences:** Reported real metrics reflect true domain generalization (`99.5%` unseen `PUCPR` F1 for MobileNetV3 vs `45.8%` for zero-shot YOLOX-s).

### ADR-5: Explicit public demo guardrails and <=30-minute TTL
- **Context:** Exposing a video/image upload endpoint on `0.0.0.0` risks bandwidth abuse, CPU starvation, and privacy exposure from retained photos.
- **Decision:** Require `PARKING_MODE=demo` (or `CV04_PROFILE=demo`) for non-local host binding, gate requests with pre-decode sliding-window rate limits + bounded concurrency (`429 + Retry-After`), enforce per-job CPU caps, and sweep uploaded data within `<= 30 minutes` ([backend/demo_guard.py](../backend/demo_guard.py)).
- **Alternatives:** Persistent multi-user accounts or unbounded asynchronous queues.
- **Consequences:** Demo deployments stay stateless and privacy-safe without complex queue infrastructure.

## Model card & dataset register

- **Models evaluated (seed `42`, dataset hash `30b48948...`):**
  - `cnn-mobilenetv3-v1`: MobileNetV3-Small (`torchvision`, BSD-3-Clause) fine-tuned 5 epochs on `29,395` PKLot crops (`abstain_margin = 0.25`, `max_abs_diff = 4.10e-05` PyTorch vs ORT). Overall `F1 = 0.9966`, unseen `PUCPR` `F1 = 0.9949`, `57.28 ms` median CPU latency (40 bays).
  - `classical-crop-v1`: Logistic regression on 8 crop HSV/edge/brightness statistics (MIT). Overall `F1 = 0.9300`, false-vacancy `9.6%`, `24.92 ms` median CPU latency.
  - `detector-yolox-v1`: COCO-pretrained `YOLOX-s` (Apache-2.0, `scoreThreshold = 0.1`, `coverageThreshold = 0.1`). Strong in-domain (`0.9283` F1), weak on tiny high-angle `PUCPR` stalls (`0.4584` F1, `68.6%` false vacancy) due to `640×360` input downscale; retained as a zero-shot detector comparator without AGPL dependencies.
- **Datasets & attribution:** Full license, citation, and privacy record in [docs/dataset-register.md](dataset-register.md).

## Security, privacy, testing, and deployment

- **Security:** Default startup enforces local-only IP (`127.0.0.1`), strict `Host`/`Origin` matching, `Sec-Fetch-Site`, CSP (`default-src 'none'; script-src 'self'; img-src 'self'`), `no-store`, and `defusedxml`. Client paths are never stored or trusted (`uuid4` directories + `is_relative_to` boundary checks).
- **Privacy:** License-plate recognition, vehicle tracking, and enforcement workflows are explicitly excluded; published sample and failure gallery imagery avoids readable plates and applies Gaussian bumper blur.
- **Testing & Deployment:** CI workflow in `.github/workflows/ci.yml` uses SHA-pinned actions with `contents: read`. See [docs/deploy.md](deploy.md) for container setup and [docs/evidence/latest-checks.md](evidence/latest-checks.md) for verified test outputs.

## Appendix: Feature traceability

| Feature | Done when | Code | Status | How it was checked | Risk |
| --- | --- | --- | --- | --- | --- |
| Bounded media decode & upload | Rejects oversized, invalid codec, or mismatched images before decode | [media.py](../backend/media.py), [uploads.py](../backend/uploads.py), [boundary.py](../backend/boundary.py) | Verified | `tests/test_uploads.py`, `tests/test_parking.py` | Extremely corrupt containers still rely on PyAV bounds |
| Normalized bay geometry & PKLot XML import | Enforces convexity, zero overlap, min area across resolutions | [vision.py](../backend/vision.py), [layouts.py](../backend/layouts.py) | Verified | `tests/test_layouts.py`, Playwright test 4 | Automated PKLot shrink factor alters borderline edge pixels by ~1% |
| Multi-model adapters & SHA-256 verification | All 3 real models load only when hashes match `models/manifest.json` | [models.py](../backend/models.py), [cnn.py](../backend/cnn.py), [detector.py](../backend/detector.py), [classifier.py](../backend/classifier.py) | Verified | `tests/test_adapters.py`, `evaluate_real.py` | Detector drops recall on small high-angle targets |
| Interactive canvas & WCAG 2.2 AA UI | Mouse draw, drag, duplicate, arrow keys, 320px reflow pass | [web/Camera.tsx](../web/Camera.tsx), [Calibration.tsx](../web/Calibration.tsx), [Benchmark.tsx](../web/Benchmark.tsx) | Verified | Playwright tests 1–5 + `axe-core` (0 violations) | Dense 100-bay views require zoom/scroll on tiny touchscreens |
| Public demo guardrails & container | `PARKING_MODE=demo` gates bind host, 429 rate/concurrency, CPU cap, <=30m TTL | [demo_guard.py](../backend/demo_guard.py), [serve.py](../backend/serve.py), [Dockerfile](../Dockerfile) | Partial (Docker local run unverified) | `tests/test_demo.py`, Playwright test 5 | `docker compose up` not executed (Docker Engine absent on Windows host) |
