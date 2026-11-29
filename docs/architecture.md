# Vehicle & Parking Occupancy Vision architecture

**November 27, 2026 · Local implementation and verification.** CV-04 covers the calibration-to-summary journey and the model comparison on synthetic inputs. Human teach-backs and owner sign-off are pending.

[1. Starting point](#1-starting-point) · [2. Processing](#2-processing-and-ownership) · [3. API and data](#3-api-and-data) · [4. Model card and data](#4-model-card-and-data) · [5. Evaluation](#5-evaluation) · [6. Dashboard and privacy](#6-dashboard-and-privacy) · [7. Verification and checkpoints](#7-verification-and-checkpoints)

Follow the [project requirements](../../../portfolio_cv_backend_plan/projects/CV-04_PARKING.md), [CV engineering extension](../../../portfolio_cv_backend_plan/02_CV_AGENT_EXTENSION.md), [repository instructions](../AGENTS.md), and [assignment](../../Handoffs/CV-04_PARKING_PROMPT.md). See the [README](../README.md) for the exact local setup and replay sequence.

## 1. Starting point

A parking operator defines bays for a fixed source, checks estimated states and observation age, and reviews disagreements against labeled frames. A learner compares a reference-frame baseline with a trained crop classifier using the same pixels. The app runs as one FastAPI deployment boundary with SQLite and a same-origin React dashboard. The input boundary is the supplied synthetic catalog. No credentials or payments are involved. Entrance flow would measure directional crossings with independent evidence and storage. Bay totals are derived from calibrated spaces alone.

### Decisions

| Decision | Rationale and tradeoff |
| --- | --- |
| ADR-1 · Fixed-camera convex polygons | Normalized vertices support perspective-shaped bays and scale with the raster. Convexity allows exact intersection-area checks on the rasterized contours with OpenCV. The fixed-source profile assumes a stable view and a clean reference frame. Camera motion or homography would require new calibration evidence. |
| ADR-2 · Compare classical CPU models | Pixel difference makes the first experiment easy to explain. A five-feature nearest-exemplar classifier uses local, reviewable training data and needs more processing but no accelerator or downloaded weights. A pretrained detector would add weights, training provenance, license and validation requirements. [OpenCV shape operations](https://docs.opencv.org/4.13.0/d3/dc0/group__imgproc__shape.html) |
| ADR-3 · Store committed replay results in SQLite | A fixed, bounded clip fits a synchronous request. One transaction commits the result, transitions and evaluation. Interrupted work can be retried. Immutable revisions support history and optimistic conflict handling. Hosted inference, camera streaming and remote job workers would require separate consent, admission and operational controls. |
| ADR-4 · Keep the dashboard local and media-first | A media-first workspace pairs the image and editable coordinates. A table-first direction serves multi-lot scanning, while this task starts with calibrating one camera. Text and shape status cues remain readable alongside the overlay. |

## 2. Processing and ownership

```mermaid
flowchart LR
    Clip["Pinned synthetic clip"] --> Decode["Bounded BGR frames"]
    Decode --> Crop["Rasterize and mask saved polygons"]
    Crop --> Models["Reference difference or crop classifier"]
    Models --> Visibility["Bay observation and evidence score"]
    Visibility --> Smooth["Temporal state"]
    Smooth --> Counts["Summary and transition events"]
    Labels["Independent scene labels"] --> Evaluation["Confusion and delay"]
    Counts --> Evaluation
    Counts --> Storage["SQLite"]
    Evaluation --> Storage
    Storage --> Dashboard["Dashboard and review"]
```

```mermaid
sequenceDiagram
    participant Browser
    participant API
    participant Vision
    participant SQLite
    Browser->>API: Save spaces with expected revision
    API->>SQLite: Validate current revision and save
    SQLite-->>Browser: New revision or conflict
    Browser->>API: Replay source and model at saved revision
    API->>SQLite: Check revision and existing run
    API->>Vision: Validate clip and compute states if needed
    API->>SQLite: Recheck revision and commit result atomically
    SQLite-->>API: Stored snapshot and transition identities
    API-->>Browser: Result or stable error code
    Browser->>API: Refresh occupancy and review history
```

| Module | Public boundary and data ownership |
| --- | --- |
| [fixture](../backend/fixture.py) | Generates original scene pixels, per-frame truth and suggested calibration. Validates fixed dimensions, sampling cadence and clip checksum. Owns the [pinned digest register](../backend/catalog.sha256.json). |
| [vision](../backend/vision.py) and [classifier](../backend/classifier.py) | Geometry validation, crop masks, brightness/contrast gates, observations, evidence scores, and temporal smoothing. Depend on raster dimensions and development fixture functions. |
| [analysis](../backend/analysis.py) | Pure replay over validated frames. Owns raw and smoothed comparisons, confusion counts and transition search. |
| [storage](../backend/storage.py) | Local transaction boundary, revision and run identities, last usable observation, read models and review labels. [Migration 001](../migrations/001.sql) creates four tables. |
| [HTTP](../backend/app.py) and [React](../web/Workspace.tsx) | HTTP schema, local admission and static delivery. Browser handles draft geometry, overlays, focus and review. Python calculates authoritative totals. |

Raster coordinates have a top-left origin with Y increasing down. Multiply each normalized vertex by the raster dimensions, round and clip to valid indices. Validate three to eight distinct vertices, winding in convex hull order, minimum area of 0.5% of the raster, a usable interior and no positive-area overlap between bays. Raster masks erode the edge by two pixels to reduce the influence of painted bay lines. Perspective calibration remains tied to the source. A calibration save creates a new version when polygons or identifiers change.

Raw observations classify as OCCUPIED, FREE or UNKNOWN. Three consecutive valid samples settle a known state. At 5 FPS that is 0.4 s after the first matching sample. The previous known estimate can persist during those two intervening samples. Any missing or ambiguous observation moves its bay to UNKNOWN immediately and clears the candidate. Reacquiring valid evidence starts a new smoothing interval.

## 3. API and data

All paths below use lot `demo` and the base `/api/v1/lots/demo`. `GET /health/live` independently reports process liveness. IDs and source query values are bounded. The lot uses UTC for stored instants and browser locale for presentation.

| Method and suffix | Behavior |
| --- | --- |
| GET `/catalog`, `/frame?sourceId=&frame=` | Pinned source list, sample polygons, raster and model IDs. Frame index 0–44 renders a sanitized PNG from validated bytes. |
| GET `/spaces?sourceId=` | Saved geometry and `configVersion`. Revision 0 means the camera has no saved calibration. The `three-bay` and `covered-feed` clips share a camera. |
| POST `/spaces` | JSON `sourceId`, `expectedVersion`, `spaces: [{spaceId, polygon}]`. Version conflict is 409. Invalid geometry, duplicate IDs and overlap are 422. A same-version no-op repeats the existing revision. |
| POST `/runs` | JSON `sourceId`, `configVersion`, `modelVersion`. Admission validates local bytes before replay. A stale calibration is 409, corrupt input is 422, and missing input is 503. One preview/replay may hold the processing slot at once. Concurrent work receives 429 with a bounded retry hint. |
| GET `/occupancy?sourceId=` | Current calibration and latest committed run for that source and revision. Returns `occupied,free,unknown,total,asOf,stale,reason` and per-bay readings. Expired or lost observations yield all UNKNOWN with preserved observation time. |
| GET `/runs?sourceId=`, `/runs/{runId}` | Up to 30 recent summaries and one immutable replay snapshot with its calibration, transition events, and review labels. |
| GET `/runs/{runId}/evaluation` | Source hash and model/config version with raw and smoothed delays, confusion and disagreements. Edited geometry remains replayable. Evaluation requires the same polygons as the reference labels. |
| POST `/runs/{runId}/corrections` | JSON `frame,spaceId,label`. Appends a review label, deduplicated by that key and run ID. The reviewed label is stored alongside the estimates. |

The run ID hashes the source ID, verified clip bytes, calibration revision and model version. The event ID combines run ID, frame index and bay ID. SQLite uniqueness and one transaction protect retries across overlapping requests and process restarts. The run row pins calibration, source and model versions. An event records state, evidence score, frame index and relative seconds. Its UTC timestamp anchors the end of the synthetic clip at replay completion. `asOf` marks its last usable observation on that replay clock. The 30-second freshness budget uses server UTC. Replaying the same identity returns the stored result and original timestamps. Historical snapshot counts are independent of freshness polling.

The single process has no queue. A replay that finishes after a calibration edit fails the commit check. A process stop before commit leaves no partial run. Resume by submitting the same request. `BEGIN IMMEDIATE` serializes calibration updates and replay commits, with a two-second SQLite lock timeout. The app accepts up to 16 bays, 256 revisions per camera and 512 stored runs. Review labels are bounded by the finite frame, bay and state key. To back up or reset local synthetic history, stop the server and copy or remove the exact profile SQLite file. Backup restoration is unverified.

## 4. Model card and data

**Task and users.** Estimate fixed-view bay occupancy for a local operator and compare methods for learning. No external model weights have been loaded. The 0–1 evidence scores are heuristic margins or pixel evidence. They have not been calibrated as probabilities.

**Synthetic dataset register v1.** Repository-owned procedural artwork generated by [fixture.py](../backend/fixture.py). Generation uses OpenCV and NumPy. There are no human subjects, real cars, logos, plates, audio or capture consent requirements. The 480 × 280 lossless BGR clips contain 45 frames at a nominal 5 FPS. The PKV1 header and file-length budget allow exactly 18,144,000 pixel bytes with no compressed or auxiliary streams. `python -m backend.fixture` writes the clips and an annotation manifest in `.parking/fixtures/`. Per-frame arrays follow bay order A, B, C with zero-based frame numbers. Source hashes are checked against the tracked register. The labels come from scene state and effective obstructions before inference. The [export tool](../tools/export_demo.py) produces two checked MJPEG AVI previews with visible ground-truth bay labels and timestamps. Inference uses the separately pinned lossless bytes. Layout, lighting and vehicle variation are biased toward this renderer.

| Split | Clips | Purpose |
| --- | --- | --- |
| Acceptance | `three-bay` and `covered-feed`, seed 12 | Verify expected A/B/C states, arrival/departure, and a paired loss sequence. The clips share a camera. |
| Development | `train-0` through `train-3`, seeds 22–25 | Clean, shadow, partial and low light. Frame indices 0, 13 and 44 produce 36 labeled crop exemplars. |
| Evaluation | 14 clips with distinct seeds starting at 411 | Two separately seeded scenes each for clean, shadow, glare, partial vehicle, low light, occlusion and blur. Renderer family is shared across splits. The classifier uses development examples only. |

**Reference-v1.** Inside each mask, take the largest absolute channel difference from the empty reference per pixel. Treat over 32 intensity units as foreground. A foreground fraction up to 10% estimates FREE. A fraction at or above 22% estimates OCCUPIED. The gap, low contrast, near darkness and saturation can all yield UNKNOWN.

**Crop-exemplars-v1.** Use a 3 × 3 morphological gradient, median-normalized dark/light ratios and normalized chroma. Compare the five features by Euclidean distance to deterministic FREE and OCCUPIED exemplars. Abstain if the best distance exceeds 0.27 or the class margin is less than 0.018. Contrast and saturation gates reject unusable crops before feature extraction. There is no NMS, object tracker, GPU step or pretrained weight file. Training inputs and feature constants define the model version.

## 5. Evaluation

Run `.\.venv\Scripts\python.exe -m tools.evaluate`. The report includes the full confusion matrix per condition, source SHA-256, failure examples, raw and smoothed delay observations and runtime versions. A reference difference can confuse low-contrast objects with pavement. Normalized crop features should reduce partial-vehicle false vacancy and may abstain more under blur.

All counts use bay-frame examples. **False vacancy** is predicted FREE among physically occupied reference labels. **Unknown coverage** counts predicted UNKNOWN across all samples, including genuinely obscured truth. **Occupied precision** divides true occupied estimates by all occupied estimates. **Occupied recall** divides them by all occupied truth. Delay searches for an entry into the new state during the corresponding truth phase. A missed transition stays in the denominator. Initial states and transitions to UNKNOWN do not count as arrivals/departures.

| Condition | False vacancy baseline / classifier | UNKNOWN baseline / classifier | Arrivals detected baseline / classifier | Departures detected baseline / classifier |
| --- | --- | --- | --- | --- |
| Clean | 4/118 · 4/118 | 12/270 · 12/270 | 2/2 · 2/2 | 2/2 · 2/2 |
| Shadow | 4/118 · 4/118 | 12/270 · 12/270 | 2/2 · 2/2 | 2/2 · 2/2 |
| Glare | 4/118 · 4/118 | 36/270 · 36/270 | 2/2 · 2/2 | 2/2 · 2/2 |
| Partial vehicle | 70/118 · 4/118 | 12/270 · 12/270 | 0/2 · 2/2 | 2/2 · 2/2 |
| Low light | 0/118 · 2/118 | 86/270 · 86/270 | 1/2 · 2/2 | 0/2 · 1/2 |
| Occlusion | 4/118 · 4/118 | 98/270 · 98/270 | 2/2 · 2/2 | 2/2 · 2/2 |
| Blur | 4/118 · 0/118 | 12/270 · 106/270 | 2/2 · 0/2 | 2/2 · 2/2 |
| Total | 90/826 · 22/826 | 268/1890 · 362/1890 | 11/14 · 12/14 | 12/14 · 13/14 |

Every detected smoothed arrival and departure in this experiment took **0.4 s**. Raw hits took **0 s** at the fixture's resolution. The baseline occupied precision/recall were **706/802** and **706/826**. The classifier measured **682/706** and **682/826**. The three-state confusion tables are available in the dashboard for each exact sample calibration.

**Failure examples and case study.** At frame 15 of `test-partial-0`, the baseline considered bay A FREE with a 0.995 score. Only a small patch of its low-contrast vehicle changed enough pixels. The classifier detected both partial arrivals. At frame 15 of `test-blur-0`, the classifier abstained on occupied A because its morphology and intensity features were ambiguous. It missed both blurred arrivals. In `test-low-light-1` frame 15, background darkening led the reference model to label empty C OCCUPIED. The baseline's zero false-vacancy count in low light accompanies 86 unknown bay-frames and both departures missed. Smoothing explains the clean-condition false vacancy after arrival and the occupied persistence after departure, which are visible at frames 10–11 and 24–25. Complete cover resets candidates immediately. A threshold tuned to the clean case alone could hide either source-loss risk or the cost of abstention.

### CPU measurement

Windows 11 Home, Ryzen 7 7840HS, ~31.2 GiB RAM, Python 3.13.15, NumPy 2.4.6 and OpenCV 4.13.0. Single CPU thread, batch 1, 3 bays per frame. One process used a peak working set of **81.8 MiB** and **4.23 CPU seconds over 4.24 wall seconds** across fixture generation, decode and both models. No GPU or VRAM measurement applies. November 27, 2026 local run.

| Model | First complete replay, including feature initialization | Warm p50 / p95 over 616 frames | Mean compute throughput |
| --- | --- | --- | --- |
| Reference baseline | 73.93 ms | 1.503 / 1.834 ms | 690.1 frame/s |
| Crop classifier | 176.46 ms | 2.591 / 3.044 ms | 407.4 frame/s |

Compute timing includes frame inference and state updates. It excludes disk, checksum, HTTP, browser rendering and capture. The proposed budget of 50 ms p95 per frame on this CPU is for a short clip with three bays. The fixture's 5 FPS timestamp cadence is separate from measured compute throughput. Real fixed-camera accuracy and performance, adverse optics, and field browser performance are unmeasured.

## 6. Dashboard and privacy

The main page exposes source selection, freshness and count estimates, the annotated frame, coordinates, and model controls. Run history leads to the timeline, evidence tables, disagreements and review labels. Native labels and buttons support keyboard navigation. A timeline jump focuses the camera heading. Coordinates work without dragging. Draft coordinates survive source switches within the current page session and retain the revision they were based on. Bay labels, state text and marker shapes supplement color. Tables have captioned, keyboard-focusable scroll regions. Narrow layouts stack the editing and review panels.

Design references, reviewed November 27, 2026. CVAT's objects sidebar is a pattern for keeping spatial annotations tied to a list. Label Studio documents polygon annotation and region labeling. GOV.UK status tags inform passive, text-first freshness labels. Native inputs and a canvas overlay keep the implementation small. The design references supplied interaction patterns only. The app uses original artwork, system fonts and original styling. [CVAT objects sidebar](https://docs.cvat.ai/docs/annotation/annotation-editor/objects-sidebar/) · [Label Studio labeling](https://labelstud.io/guide/labeling) · [GOV.UK status tags](https://design-system.service.gov.uk/components/tag/)

The local content model supplies labels and accessibility text. The browser validates externally served schema version, required keys and named placeholders, with a bundled English fallback from the same file. The runtime targets current Windows Chromium with desktop keyboard and pointer. A 320 CSS-pixel touch viewport covers narrow and portrait reflow. Physical mobile devices, Safari, Firefox, screen readers, 200% browser zoom and Windows contrast modes remain owner checks. Browser camera capture and platform-native packaging are outside the local replay profile.

| Data | Destination and retention |
| --- | --- |
| Procedural clips and labels | Local fixture directory, reproducible from the pinned generator. Decode buffers are in process memory while processing. The browser gets only the selected synthetic PNG. |
| Geometry, derived bay states, review labels and times | Local SQLite profile with bounded revisions and runs. The operator controls local backup or deletion while the service is stopped. |
| Process diagnostics | The local terminal, with stable error codes for rejected inputs. Browser runtime has no remote API, telemetry or external asset fetch. Dependency installation and audit contact their package registries. |

The local operator controls all data through the loopback service. Request checks enforce the loopback peer, Host, exact Origin and Fetch Metadata. Mutations accept up to 32 KiB of JSON. Sources resolve by an allowlisted identifier under the fixture directory and validate file shape and bytes. The app disables camera, microphone and location permissions and uses a self-only CSP. No plate extraction, re-identification or enforcement is implemented. A shared deployment would require identity, tenant/access control, TLS, coordinated limits and monitoring. No hosted reliability, recovery-time guarantee, uptime or security certification is claimed.

## 7. Verification and checkpoints

**Workspace evidence.** Unborn local `main`, no remote or upstream revision to incorporate. Existing untracked starter files and original instructions were preserved. The canonical shared ledger is outside this repository. This section is the dated evidence for its owner.

| Milestone | Implementation and local acceptance | Owner exercise and remaining evidence |
| --- | --- | --- |
| M0 · Annotate | [Fixture and manifest generator](../backend/fixture.py) pins source data, bay polygons, state truth and provenance. Acceptance and development/evaluation use separately defined scenes. | Find A's arrival and B's departure in the manifest. Calculate how excluding C from the denominator changes the 1/1/1 display. |
| M1 · Rule-based occupancy | [Baseline CLI](../tools/baseline.py) verifies final counts 1/1/1, covered 0/0/3 and deterministic replay. Geometry checks reject bow-ties, overlap and invalid coordinates. | Trace how raster masks exclude paint pixels. Explain how IoU would differ from the foreground fraction used here. |
| M2 · Classifier | [Classifier](../backend/classifier.py) and [comparison tool](../tools/evaluate.py) run on CPU. Section 5 records held-out results and failures. | Compare a low-contrast partial vehicle with a blurred arrival and explain which evidence failed. |
| M3 · API and dashboard | Versioned edits, restart-safe replay, current aggregate, history and review use the normal HTTP routes. Keyboard editing and timeline navigation ran in Edge. | Open two windows, trigger a calibration conflict, recover the draft and explain why an earlier run still uses its own polygons. |
| M4 · Evaluation and recovery | Real process restart kept all seven existing event IDs. Covered replay never increased free. Concurrency test had one write winner. Missing or stale readings, malformed media, self-crossing and overlapping geometry and masks with no usable interior are exercised. | Recompute the partial-vehicle false-vacancy percentage and explain why a missed arrival stays in the delay denominator. |
| M5 · Case study | [Screenshot](dashboard.png), this guide and the [README walkthrough](../README.md) capture the local demo story and limits. | Record the narrated walkthrough, run the physical-device and manual accessibility checks, and give owner sign-off. |

### Dated checks

November 27, 2026, local uncommitted checkout on Windows 11 Home. All commands run from the repository root.

| Command or check | Observed result |
| --- | --- |
| Fresh Python 3.13 venv with `pip install --require-hashes -r backend/requirements.lock.txt`, then `pip check` | Passed. The baseline also ran from this rebuilt environment. |
| `python -m backend.fixture`, `python -m tools.baseline`, `python -m tools.export_demo` | Passed. 20 source clips matched their pins, with 45 frame labels each. Both exported AVI previews decoded all 45 frames at 5 FPS. |
| `python -m tools.evaluate` | Passed. 14 evaluation clips per algorithm and the measurements in section 5. |
| `python -m unittest discover -s tests -v` | 16 passed, including a loopback API across process restart. Coverage.py 7.17.5 traced test and server subprocesses. Backend lines 658/683 (96.34%) and branches 153/170 (90.00%). Separate function and frontend code coverage were unmeasured. |
| `python -m ruff check backend tools tests`, `npm ci`, `npm run build` | Passed. The React build and TypeScript check passed with Node 22.23.5, npm 10.9.2 and the locked dependency environment. |
| `GET /health/live` on 8040 and `npm run test:browser` with `CV04_TEST_PORT=8040` | CV-04 liveness returned 200. Three Playwright scenarios passed in Edge 158.0.4370.45. The keyboard journey, both models, correction, covered feed, 320 px touch emulation, offline recovery, calibration conflict, and content fallback ran. The axe pass found zero violations in the selected rule set and desktop state. |
| `pip-audit -r backend/requirements.lock.txt --no-deps`, `npm audit --audit-level=high` | No known advisories reported for those locked packages at the time of checking. Runtime binaries are outside that audit. |
| Diagram and source checks | Both Mermaid blocks parsed. A five-pattern source scan found zero matches across 41 Git-visible text files after five positive and five negative controls. The screenshot was excluded, and the unborn branch has no history to scan. |

The Python runtime used for local checks was 3.13.15. Verify a patched Windows Python build before widening the deployment scope. The current 3.13.18 patch is distributed upstream as source only. [Python 3.13.18 release](https://www.python.org/downloads/release/python-31318/) · [Node 22.23.5 security release](https://nodejs.org/en/blog/release/v22.23.5/)

The README walkthrough is the script for the owner's narrated demo. Any future source integration needs an explicit authorized input, ownership and retention review, fixed-camera calibration evidence and an independent labeled trial. Keep the two definitions of estimated occupancy and entrance flow independent if a flow model is added.
