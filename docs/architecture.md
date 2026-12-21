# Architecture

This document is for engineers who want to understand, run or change the service. For how to use the app, see the
[user guide](user-guide.md). For measured accuracy, see the [evaluation](evaluation.md).

Contents: [Overview](#overview) · [Components](#components) · [Data flow](#data-flow) · [API](#api-reference) ·
[Data model](#data-model) · [Design decisions](#design-decisions) · [Security and privacy](#security-and-privacy) ·
[Testing](#testing) · [Deployment](#deployment) · [Appendices](#appendix-a-feature-traceability)

## Overview

One FastAPI process serves a React single-page app and a JSON API. Uploaded media is checked before it is decoded,
bay polygons are stored as normalized coordinates, and a model adapter turns each frame into one state per bay.
SQLite holds calibrations, runs and corrections. There are no background workers, queues or external services.

```mermaid
flowchart TB
  UI["React app (web/)"] -->|JSON, multipart| Edge["Request boundary (boundary.py)"]
  Edge --> Visitor["Visitor scope (visitors.py)"]
  Visitor --> App["FastAPI routes (app.py)"]
  App --> Media["Upload and decode checks (uploads.py, media.py)"]
  App --> Layouts["Layout import/export (layouts.py)"]
  App --> Replay["Replay and smoothing (analysis.py, vision.py)"]
  Replay --> Registry["Model registry (models.py)"]
  Registry --> Adapters["reference-v1, classical-crop-v1, cnn-mobilenetv3-v1, detector-yolox-v1"]
  App --> Store["SQLite store (storage.py, migrations/)"]
  App --> Bench["Evaluation results and failure gallery (benchmarks.py, assets/)"]
```

## Components

| Component | Path | Responsibility |
| --- | --- | --- |
| Request boundary | [backend/boundary.py](../backend/boundary.py) | Host, Origin and Fetch Metadata checks; security headers; body size limits while streaming; in demo mode, rate limits and a concurrency gate before any decoding |
| Visitor scope | [backend/visitors.py](../backend/visitors.py) | Demo only: reads or mints the visitor cookie and sets the request's `owner` value. Outside demo mode `owner` is always `local` |
| Demo policy | [backend/demo_guard.py](../backend/demo_guard.py) | Demo switch, bind-host guard, sliding-window limiter, retention, upload caps, upload folder cleanup |
| HTTP service | [backend/app.py](../backend/app.py), [serve.py](../backend/serve.py) | Routes, catalog, startup, retention sweep |
| Media | [backend/media.py](../backend/media.py), [uploads.py](../backend/uploads.py) | Header checks, PyAV decode with frame and byte caps, streaming uploads |
| Geometry | [backend/vision.py](../backend/vision.py) | Polygon validation, crop masks, polygon coverage, `OccupancyAdapter`, temporal smoother, reference baseline |
| Adapters | [classifier.py](../backend/classifier.py), [cnn.py](../backend/cnn.py), [detector.py](../backend/detector.py) | The three trained estimators |
| Model registry | [backend/models.py](../backend/models.py) | Verifies each artifact against `models/manifest.json`, builds adapters from the verified bytes, reports each model's status |
| Layouts, evaluation | [layouts.py](../backend/layouts.py), [benchmarks.py](../backend/benchmarks.py) | PKLot XML and JSON layouts; evaluation results and gallery images |
| Persistence | [storage.py](../backend/storage.py), [analysis.py](../backend/analysis.py) | Owner-scoped SQLite access, optimistic calibration versions, replay scoring |
| Offline tools | [tools/](../tools/) | Dataset preparation, training, evaluation and latency measurement. Not used when serving |

## Data flow

0. **Confirm handling.** The page, the demo banner and the upload controls share one validated catalog
   ([web/catalog.ts](../web/catalog.ts)): mode, demo retention and installed models. A response that is missing,
   failed or malformed leaves it *unverified*: the file picker and **Upload & inspect** are disabled and nothing is sent.
   Submitting re-reads the catalog first; if the mode, demo retention or model availability got worse, the new notice is
   shown and the user has to submit again. A newer request makes older responses ineligible to update the notice or
   authorize a waiting submission. The chosen files stay in the picker to submit under the current notice. An expired
   or removed source is taken off the list, and the remaining sources stay usable.
1. **Calibrate.** The browser uploads media (`POST /uploads`) or picks a sample. Bay polygons are drawn, imported
   (`POST /layouts/import`) and saved (`POST /spaces`) with the revision the client last saw.
2. **Run.** `POST /runs` decodes the source under size, frame and codec limits and runs the chosen adapter on every
   frame. With three or more frames, a three-reading smoother suppresses flicker. The run, its transitions and its
   scores are stored under the visitor's ID.
3. **Inspect.** The app shows the latest counts, a transition timeline, reviewer corrections and the model comparison
   for that revision. The Evaluation screen reads precomputed results from `assets/`.

## API reference

All lot routes use the lot ID `demo`; any other ID returns `404 lot_not_found`. Errors are `{"code": "..."}`.
Every route that touches uploads, calibrations or runs is scoped to the caller (see
[Visitor ownership](#decision-5-visitor-ownership-in-the-public-demo)); another visitor's data returns `404`.

| Method and path | Purpose |
| --- | --- |
| `GET /health/live` | Liveness |
| `GET /api/v1/lots/demo/catalog` | Mode, installed models, model status, and the sources this caller can use |
| `POST /api/v1/lots/demo/uploads` | Multipart upload (`files`): one photo, one clip, or an ordered set of photos |
| `DELETE /api/v1/lots/demo/uploads/{source_id}` | Delete the caller's upload: files, bays, runs and corrections. `503 removal_incomplete` keeps it listed so it can be retried |
| `POST /api/v1/lots/demo/layouts/import` | Parse a PKLot XML or JSON layout into normalized polygons (nothing is saved) |
| `GET /api/v1/lots/demo/layouts/export` | Download the saved layout as JSON |
| `GET /api/v1/lots/demo/frame` | One source frame as PNG |
| `GET`/`POST /api/v1/lots/demo/spaces` | Read or save the calibration (optimistic `expectedVersion`) |
| `POST /api/v1/lots/demo/runs` | Run an available model on a compatible source with a saved calibration |
| `GET /api/v1/lots/demo/occupancy` | Latest totals and freshness |
| `GET /api/v1/lots/demo/runs` | Recent runs for a source |
| `GET /api/v1/lots/demo/runs/{run_id}` | Run detail: geometry, transitions, corrections |
| `GET /api/v1/lots/demo/runs/{run_id}/evaluation` | The run scored against sample labels, when a source has them |
| `POST /api/v1/lots/demo/runs/{run_id}/corrections` | Record a reviewer's label |
| `GET /api/v1/lots/demo/evaluation/real` | Precomputed PKLot results, synthetic timing and the failure gallery |
| `GET /media/failures/{filename}` | A failure gallery image |

Catalog: which models are installed and how to get the others.

```http
GET /api/v1/lots/demo/catalog
200 {"mode": "local", "models": ["reference-v1"],
     "modelStatus": [
       {"modelId": "reference-v1", "state": "available", "method": null, "acquire": [], "detail": null},
       {"modelId": "detector-yolox-v1", "state": "missing", "method": "download",
        "acquire": ["python -m tools.download_models"], "detail": "missing_artifact:yolox_s.onnx"}],
     "sources": [{"id": "three-bay", "kind": "video", "frames": 45, "hasReference": true, "suggestedSpaces": [...]}]}
```

Save a calibration, then run a model on it.

```http
POST /api/v1/lots/demo/spaces
{"sourceId": "three-bay", "expectedVersion": 0, "spaces": [{"spaceId": "A", "polygon": [[0.1,0.1],[0.4,0.1],[0.4,0.8],[0.1,0.8]]}]}
200 {"sourceId": "three-bay", "configVersion": 1, "spaces": [...]}
409 {"code": "calibration_conflict"}          # someone saved a newer revision

POST /api/v1/lots/demo/runs
{"sourceId": "three-bay", "configVersion": 1, "modelVersion": "reference-v1"}
200 {"runId": "9f2c…", "occupied": 1, "free": 1, "unknown": 1, "total": 3, "performance": {"p50Ms": 0.4, "p95Ms": 0.7}}
422 {"code": "model_unavailable"}              # known model that is not installed
422 {"code": "reference_required"}             # reference baseline selected without a compatible empty image
```

The UI filters the catalog's models by source and offers a fresh catalog check plus the synthetic sample when blocked.
The server checks prerequisites on every submission, before returning an existing run or writing a new one. Loaded
models use bytes verified at startup; removing a model file takes it out of the catalog. Newly installed or replaced
artifacts require a restart. Interactive photo runs use model inference on the submitted source and calibration.
With no compatible model, the bundled UFPR04 sunny photo and its original bay layout have an optional
[recorded CNN result](../assets/samples/pklot-ufpr04-sunny-recorded.json). The record includes the PKLot source and
license, the exact distributed JPEG digest, model digest, configuration, capture time and 28 per-bay predictions.
It was generated by saving the sample's suggested calibration and submitting it to the normal `/runs` API in strict
model mode, with an isolated profile. The UI matches the source ID and photo digest and excludes uploads. Expanding
the record never creates a run or changes the occupancy summary, timestamp or history.

An occupancy summary distinguishes waiting for a run, a run with no usable observation (`asOf: null` if none has
ever been recorded for this calibration), an obscured source and a previously usable observation past its freshness
window. An entirely unknown result can retain the prior usable timestamp for that calibration while showing all bays
as unknown. Historical run output stays available during UI service outages and refused submissions.

| Status and code | Meaning |
| --- | --- |
| `404 source_not_found`, `run_not_found` | Missing, expired, or belonging to another visitor |
| `409 calibration_conflict`, `calibration_required` | Stale revision; run before any calibration was saved |
| `413 media_too_large`, `415`, `422 invalid_*` | Upload or layout failed validation |
| `422 job_cpu_limit` | Demo replay exceeded its CPU budget |
| `429 rate_limited`, `processing_busy`, `demo_capacity` | Per-client rate, concurrency, or the demo's total upload cap; `Retry-After` is set |
| `400 invalid_visitor` | The browser sent two visitor cookies |

## Data model

SQLite, `PRAGMA user_version = 3` ([migrations/](../migrations/)). `owner` is `local` outside demo mode and a hash of
the visitor token in demo mode.

| Table | Key | Notes |
| --- | --- | --- |
| `sources` | `source_id` | Uploads only; `owner`, media path, content hash, expiry |
| `calibrations` | `(owner, camera, version)` | Saved polygons per revision, 1–256 |
| `runs` | `run_id`; unique `(owner, source, source_hash, version, model)` | Final states, evaluation and timing. `run_id` is a hash that includes `owner` |
| `state_events` | `(run_id, frame, space_id)` | State transitions; cascades with the run |
| `corrections` | `(run_id, frame, space_id, label)` | Reviewer labels; cascades with the run |

Public samples are not rows: they are files in `assets/samples/` listed in a catalog file whose hashes are checked
on read. Each visitor still gets their own calibrations and runs on a sample.

## Design decisions

### Decision 1: Normalized bay polygons
**Context:** Uploads, PKLot frames (1280×720), samples (960×540) and synthetic clips (480×280) differ in size.
**Decision:** Store vertices in `[0, 1]` and scale to pixels when a frame is decoded.
**Alternatives:** Pixel coordinates tied to one size; resizing every input first.
**Consequences:** A saved layout survives preview scaling and a change of resolution.

### Decision 2: ONNX Runtime serving, one verified file per model
**Context:** PyTorch is large and unnecessary for CPU inference. The CNN export originally kept 6 MB of weights in a
separate `.onnx.data` file that the manifest did not cover, so changed weights would still have loaded.
**Decision:** Training stays offline. Exports embed all weights in one file. The registry reads the file once, checks
that exact buffer against the pinned SHA-256, and gives the same bytes to ONNX Runtime, which cannot open a sidecar.
Model settings come only from the manifest.
**Alternatives:** Hash the sidecar too and keep two files; hash the path and trust the loader to re-read it.
**Consequences:** No check-then-load gap and no unlisted file can supply weights. A graph that expects external
data is refused with `unsupported_external_data`.

### Decision 3: In-process media decoding
**Context:** Uploaded video is untrusted.
**Decision:** Check PNG/JPEG headers and container metadata first, then decode with PyAV under frame and memory caps.
**Alternatives:** Shell out to `ffmpeg`/`ffprobe`.
**Consequences:** No subprocess or path handling for user input.

### Decision 4: Whole-day, held-out-lot evaluation with day-clustered intervals
**Context:** Frames minutes apart look almost the same, so random splits inflate scores, and thousands of bays from
a few days are not thousands of independent samples.
**Decision:** Split by whole `(lot, date)`, hold out the PUCPR lot entirely, score every frozen test image, and
bootstrap by lot-day. Report the pooled and held-out-lot results side by side, with counts and denominators.
**Alternatives:** Random frame splits; a sample of images; per-bay intervals.
**Consequences:** Intervals are wide where few days exist. See [evaluation](evaluation.md).

### Decision 5: Visitor ownership in the public demo
**Context:** The demo had one shared lot: any visitor could list, fetch and score another visitor's uploads, and
calibrations and runs on the public samples were shared.
**Decision:** Each browser gets an unguessable HttpOnly cookie. The server keeps only its SHA-256 as the `owner` of
uploads, calibrations, runs and corrections. Samples stay public and read-only, but calibrations and runs on them are
per owner. One visitor keeps at most 3 uploads (a new one replaces their oldest). When the demo holds its maximum
(12), new uploads get `429 demo_capacity` instead of evicting someone else. Two visitor cookies are rejected.
**Alternatives:** Allow only cleared samples (no uploads); a database per visitor; signed server-side sessions.
**Consequences:** No sign-in is needed. Clearing cookies orphans a visitor's data until it expires (30 minutes at
most). Outside demo mode there is one local user and no cookie.

### Decision 6: Models that are trained locally are not shipped
**Context:** The clean checkout holds only the manifest. The classical and CNN weights come from training on PKLot
(4.9 GB, CC BY 4.0), and YOLOX-s is a public download.
**Decision:** Keep weights out of Git. The catalog reports each model's state and the exact commands to obtain it,
and the default sample runs with the built-in reference baseline.
**Alternatives:** Commit the 6.5 MB CNN; publish it as a release asset.
**Consequences:** Reproducing the headline results needs the dataset and training. Publishing the weights is an
owner decision because it is a release.

## Security and privacy

- **Local mode:** binds to `127.0.0.1` only and rejects clients that are not on this computer, other Hosts, foreign Origins and
  cross-site requests. Demo mode may bind `0.0.0.0` only when explicitly enabled.
- **Uploads:** size is counted while streaming, then dimensions, codec and frame count are checked before decoding.
  Folders are random; resolved paths must stay under the upload root.
- **Models:** hash-checked before use, as described in Decision 2.
- **Headers:** CSP `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'`,
  `no-store`, `nosniff`, no referrer. The visitor cookie is HttpOnly, SameSite=Lax, and Secure on HTTPS or any
  non-local host.
- **Privacy:** in demo mode uploads expire after at most 30 minutes, are deleted by the next cleanup (within 60
  seconds) or on request, and are never shown to other visitors. In local mode they stay until removed. No
  plate reading or tracking. Published sample and gallery images have plates blurred. Nothing leaves the process.
- **Rate limits:** demo mode limits requests per client address and total concurrent heavy work before decoding.
  Behind a proxy, all visitors share the proxy's address unless it is configured to pass the client address through.

## Testing

| Layer | Command | Covers |
| --- | --- | --- |
| Python | `python -m pytest --cov=backend --cov-branch --cov-fail-under=90` | Domain rules, API, visitor isolation, schema upgrade, model artifacts, evaluation statistics, type checks per platform |
| Lint and types | `python -m ruff check backend tools tests exercises`, `python -m mypy backend tools` | Style and types |
| Config | `npm run test:config` | Browser-test interpreter selection |
| Browser, no weights | `npm run test:browser` | The CI profile. Keyboard workflow, upload gating and removal, drawing and cancelling, model help, refusal of estimates, accessibility scan, at desktop width and 320 px |
| Browser, installed weights | `npm run test:browser:models` | The same, with a trained-model upload that must produce a stored replay |

Dated results are in [evidence/latest-checks.md](evidence/latest-checks.md).

## Deployment

See [deploy.md](deploy.md). The container runs in demo mode on a read-only filesystem with a small `tmpfs` for data.
The image build has not been run on the development machine.

## Appendix A: Feature traceability

| Feature | Done when | Code | Status | How it was checked | Risk |
| --- | --- | --- | --- | --- | --- |
| Bounded media decode | Oversized, mismatched or unsupported media is refused before decoding | `media.py`, `uploads.py`, `boundary.py` | Verified | `tests/test_uploads.py`, `tests/test_parking.py` | Corrupt containers rely on PyAV limits |
| Normalized polygons, PKLot import | Convex, non-overlapping bays at any resolution | `vision.py`, `layouts.py` | Verified | `tests/test_layouts.py`, browser suite | Shrinking PKLot rectangles changes edge pixels slightly |
| Model integrity | A changed or unlisted weight file is never loaded | `models.py`, `cnn.py`, `detector.py` | Verified | `tests/test_model_artifacts.py` | Settings changes in the manifest are trusted (it is in Git) |
| Model availability | Default sample completes on a clean clone; missing models list their steps | `models.py`, `app.py`, `web/ModelHelp.tsx` | Verified | `tests/test_model_availability.py`, clean-clone run in the evidence file | Training reproduces different weights than the published numbers |
| Prerequisites and freshness | Refused photo estimates create zero runs; previously valid observations retain their timestamps | `backend/app.py`, `backend/storage.py`, `web/Workspace.tsx` | Verified | missing/deleted model, empty observation, obscured feed, expiry and offline checks | Photo estimates need the supplied calibration and verified artifacts |
| Upload handling is confirmed first | No media leaves the page while the mode is unknown; a changed notice needs a second submit | `web/catalog.ts`, `web/Upload.tsx` | Verified | `tests/browser/upload-safety.spec.mjs` (failed, delayed, malformed, recovered, changed and out-of-order catalog) | A server restart can change the mode between a completed check and the upload |
| Upload retention and removal | The stated handling is true; the owner can delete an upload completely | `backend/app.py`, `backend/storage.py`, `web/Upload.tsx` | Verified | `tests/test_visitors.py`, `tests/browser/upload-safety.spec.mjs` | Demo deletion can lag expiry by one sweep |
| Visitor isolation | Another visitor's uploads, calibrations, runs and corrections are unreachable | `visitors.py`, `storage.py`, `app.py` | Verified | `tests/test_visitors.py` | Visitors behind one proxy address share rate limits |
| Evaluation | Every table cell has a command, a denominator and an interval | `tools/evaluate_real.py`, `tools/eval_stats.py` | Verified | `tests/test_eval_stats.py`, evaluation run in the evidence file | Few independent days; one held-out lot |
| Accessible interface | Keyboard use, 320 px reflow, no axe violations | `web/` | Partial | Playwright with axe at 1440 px and 320 px | No screen-reader session was run |
| Public demo limits | Rate, concurrency, CPU and retention limits hold | `demo_guard.py`, `boundary.py` | Partial | `tests/test_demo.py`, `tests/test_visitors.py` | Container build and hosted run not performed |

## Appendix B: Check records

December 13, 2026, Windows 11, Python 3.13.15, Node 22.13.1, Edge. Local uncommitted `v3/fixes` changes based on
`7b39708`, which is also the fetched `origin/main`.

| Command or workflow | Result |
| --- | --- |
| `python -m tools.fixture` | 16 standard clips generated |
| `python -m pytest --cov=backend --cov-branch --cov-fail-under=90` | 83 passed, 5 exercises deselected, 91.25% combined branch-enabled coverage |
| `python -m ruff check backend tools tests exercises`, `python -m mypy backend tools` | Passed |
| `npm run test:config`, `npm run lint`, `npm run build` | Passed. Four configuration tests |
| `npm run test:browser` (no weights) | 38 passed, desktop and 320 px. Also 38 passed in a fresh copy with no `.parking` folder |
| `npm run test:browser:models` (installed weights) | 38 passed, desktop and 320 px |
| Built app, local mode, installed weights | Three-bay 1 occupied / 1 free / 1 unknown; covered feed 0 / 0 / 3; UFPR04 sunny CNN 25 / 3 / 0, tuned YOLOX 24 / 4 / 0; the same photo uploaded with the exported 28-bay layout gave CNN 25 / 3 / 0, unchanged after reload; removal deleted it. No horizontal overflow at 320 px or at 720 CSS px with device scale 2 (the layout of 200% zoom on 1440 px). No console errors, failed responses or external requests |
| Built app, `PARKING_MODE=demo` | With the catalog answering 503 on reload: controls disabled, one **Retry**, no upload sent; after Retry the notice showed before any transfer; a second browser could not see the upload. Before this change the same steps returned `201` with no notice |

Hosted CI for these changes, physical devices and screen readers are not run. Earlier commands, hardware and revisions
are kept in [evidence/latest-checks.md](evidence/latest-checks.md).

### December 14, 2026 local verification

Windows 11, Python 3.13.15, Node 22.13.1 and Edge. Local changes on `v3/fixes` include reviewed base and fetched
`origin/main` `7b39708`. The model-free profile used a disposable source copy with no `.parking/models`; all three
artifacts in the installed profile matched `models/manifest.json` before the run.

| Command or journey | Result |
| --- | --- |
| `python -m tools.fixture` | 16 standard MP4 clips generated in each profile |
| `python -m pytest --cov=backend --cov-branch --cov-fail-under=90` | 83 passed and 5 learning exercises deselected in each profile. Combined branch-enabled coverage was 91.25% without weights and 91.18% with verified weights |
| `npm run test:config`, `npm run lint`, `npm run build` | Passed in both profiles. Four config tests. Ruff and mypy also passed |
| `npm run test:browser` on port 18040 | 40 passed, including desktop and 320 px. Saved uploaded calibration survived reload. The disabled estimate created no run, and the server returned both expected 422 codes. The recorded PKLot result was labeled, and the standard and covered samples returned 1/1/1 and 0/0/3 |
| `npm run test:browser:models` on port 18044 | 40 passed. An uploaded photo produced a trained-model run with two bays and the same run ID after reload |
| Demo-mode focused regression on port 18042 | Both viewports reproduced the enabled file picker after a catalog 503 with the reviewed build. Both passed on the updated build, with zero upload requests during the outage and transfer enabled after retry |
| Overlapping catalog reads | The prior implementation sent an upload after a late response superseded by a demo notice. Both viewports now keep the file and send it only after another submit |
| Built service on port 8040 | Loopback demo startup, liveness, built HTML, and a live catalog reporting 15-minute upload retention |

Windows logged intermittent connection resets during intercepted browser requests, and pytest logged a Starlette
TestClient deprecation. Both suites passed. Hosted CI, physical devices, screen readers and a new independent field
accuracy study were outside this verification.
