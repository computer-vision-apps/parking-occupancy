# User Guide

Each feature below lists what it does, when to use it, the exact buttons to press, what the results mean, how it works, and where it fails.

---

## 1. Uploading a photo, video, or time-lapse

### What it does
Loads your own fixed-camera parking photo, short video clip, or ordered sequence of photos into the workspace as a named source.

### When to use it
When you want to calibrate bays and estimate occupancy on your own lot footage rather than the preloaded sample images.

### How to use it
1. In the **Upload photo, video, or time-lapse** panel, select **Choose media files**.
2. Pick either one `.png` or `.jpg`/`.jpeg` photo, one `.mp4` or `.webm` clip, or multiple ordered `.png`/`.jpg` frames for a time-lapse.
3. Click **Upload & inspect**.
4. Your new entry (`Uploaded · upload-...`) is selected automatically in **Source clip**.

The panel says how your media will be handled before you send it. The upload controls stay disabled while the app is
still checking, or if it cannot get a clear answer from the server; select **Retry** or **Check upload handling again**.
The app checks once more when you press **Upload & inspect**. If the handling changed (for example the server is now a
public demo, or the trained model is gone), nothing is sent until you have read the new notice and pressed it again.
Without a trained model the panel tells you that an upload can be outlined and saved but not estimated.

**Keeping and removing.** On your own computer uploads are saved in the app's data folder (`.parking/uploads` unless
`PARKING_DATA_DIR` is set) and stay there until removed. Select the upload in **Source clip**, then **Remove this
upload** and **Remove permanently**. This deletes its files, saved bays, runs and corrections. It cannot be undone.

### What you see
A confirmation status line reads `Loaded uploaded media (W × H, N frames).` and the preview canvas displays frame 1. Invalid files display a descriptive alert instead of freezing or crashing.

![Upload bar and PKLot preview image](guide-upload-source.png)

### How it works
Incoming multipart data streams to a temporary file bounded by byte caps (`LocalBoundary`), then headers (`IHDR` / JPEG `SOFn` / PyAV container & codec checks) are verified before decoding full pixel arrays and saving a content hash in [backend/uploads.py](../backend/uploads.py) and [backend/media.py](../backend/media.py).

### Limits
- On the public demo, your uploads and everything you do with them are visible only to your browser. They are deleted after the time shown in the banner (the cleanup runs at least once a minute), or at once if you remove them. Clearing your cookies hides them early. If the demo is full you will see "The demo is holding as many uploads as it allows"; try again in a few minutes.
- Images must be between `64 × 64` and `3840 × 2160` pixels (max 16 MiB).
- Videos are capped at 64 MiB, 30 seconds, and 300 frames (60 frames in public demo mode), supporting H.264 MP4 and VP8/VP9/AV1 WebM only.
- Time-lapses allow up to 60 matching-dimension frames locally (16 in demo mode); mismatched image dimensions are rejected.

---

## 2. Drawing and editing bays (mouse and keyboard)

### What it does
Defines 3 to 8 corner vertices per parking stall in normalized coordinates (`[0, 1]`) so models evaluate the exact pavement footprint regardless of display size.

### When to use it
Whenever you add a new camera view, resize bays for a row of parked cars, or adjust misaligned polygons.

### How to use it
- **Mouse click-draw:** Click **Draw bay**, click at least 3 corner points clockwise or counter-clockwise on the image, and click **Finish bay** or press `Enter` while the canvas is focused. Press **Undo point** (`Backspace`) or **Cancel drawing** (`Escape`) to revise or discard.
- **Drag vertices & duplicate:** Drag orange corner handles directly on the selected bay (`S001`), click **Duplicate bay** to clone an adjacent stall cleanly beside the current bay, or nudge with **Nudge left/up/down/right** (or keyboard arrow keys while focused).
- **Keyboard coordinates:** Choose a bay in **Bay to edit**, rename **Bay ID**, edit **Vertex 1 X** through **Vertex N Y**, use **Add vertex** / **Remove last vertex** / **Add bay** / **Remove bay**, and click **Save calibration**.

### What you see
Active stalls render with crisp cyan outlines and the currently selected bay highlights in amber with corner drag handles and its ID badge. After saving, the revision pill updates (`Revision 1`), enabling **Run estimate**. If someone saved a newer revision in another tab, an inline notice (`This calibration changed in another session. Your draft is still here.`) offers **Check latest revision** and **Keep draft on revision N**.

![Calibration editor with bay overlays and numeric vertex controls](guide-calibration.png)

### How it works
Polygons are validated on save in [backend/vision.py](../backend/vision.py) (`validate_spaces`) for distinct uppercase bay IDs, convexity without self-intersection, minimum normalized area (`>= 0.0002`), and zero pairwise overlapping area, while UI state is managed in [web/Calibration.tsx](../web/Calibration.tsx) and [web/Camera.tsx](../web/Camera.tsx).

### Limits
Overlapping neighboring bays, concave (U-shaped) polygons, and degenerate zero-area triangles are rejected with an inline error so neighboring cars cannot double-count a single stall.

---

## 3. Importing and exporting bay layouts

### What it does
Loads pre-existing PKLot XML stall annotations or JSON layouts into your draft, and exports your calibrated bays as portable JSON.

### When to use it
When calibrating large parking lots (20 to 100+ stalls) from an annotated reference or backing up a camera's geometry between sessions.

### How to use it
1. In the **Calibration** panel, click **Import XML / JSON** and choose a PKLot `.xml` file or exported `.json` layout file (up to 950 KB).
2. Inspect the imported stalls on the canvas, adjust if needed, and click **Save calibration**.
3. Click **Export JSON** to download `parking-layout-<source>.json`.

### What you see
A status message reports `Imported N bays into draft.` and all imported stalls immediately appear on **Fixed-camera view**.

### How it works
PKLot XML is parsed defensively using `defusedxml` (disabling external XML entities) in [backend/layouts.py](../backend/layouts.py), converting center/angle rotated rectangles into normalized polygons and trimming tiny overlaps between neighboring PKLot stalls when requested so strict calibration validation passes.

### Limits
Non-PKLot XML schemas and malformed coordinate arrays are rejected (`Could not import layout. Use a valid PKLot XML or exported JSON layout.`).

---

## 4. Choosing a model

### What it does
Selects which occupancy estimator inspects the calibrated bays when you click **Run estimate**.

### When to use it
When balancing CPU speed, whether you have an empty reference frame, and tolerance for small distant cars versus shadows.

### How to use it
1. Save a calibration (**Save calibration**).
2. In **Model** below **Fixed-camera view**, pick an installed model: **CNN crop classifier (MobileNetV3)**, **Classical crop baseline**, **Vehicle detector (YOLOX-s + overlap)**, or **Reference baseline**. The list shows only models that are installed on your computer.
3. Click **Run estimate**.
4. To add a model that is missing, open **Models you can add** under the button. It lists the exact commands: the detector is downloaded; the classical and CNN models are trained on the PKLot photos (a 4.9 GB download, run once) and are not published with the project.

### What you see
The summary banner updates to **Recent replay**, bay cards show counts per state, and the replay dropdown adds `<Model> · revision <N> · <time>`.

![Main workspace showing MobileNetV3 classification results on UFPR04](dashboard.png)

![The model list with the steps for models that are not installed](guide-models.png)

### How it works
Every model implements the shared `OccupancyAdapter` interface in [backend/vision.py](../backend/vision.py):
- **CNN crop classifier (`cnn-mobilenetv3-v1`):** Warps each bay crop to `128×128` RGB, checks brightness/visibility thresholds, and runs batched ONNX Runtime inference ([backend/cnn.py](../backend/cnn.py)).
- **Classical crop baseline (`classical-crop-v1`):** Evaluates calibrated HSV, brightness, and gradient variance weights from JSON ([backend/classifier.py](../backend/classifier.py)).
- **Vehicle detector (`detector-yolox-v1`):** Runs single-pass COCO `YOLOX-s` ONNX inference for cars/trucks/buses/motorcycles and marks a bay occupied when bounding-box intersection meets the polygon coverage threshold ([backend/detector.py](../backend/detector.py)).
- **Reference baseline (`reference-v1`):** Compares pixel difference against an empty background frame (usable when a clean empty reference frame exists).

### Limits
- **Reference baseline** needs an empty-lot photo. The three-bay sample has one; your uploads and the PKLot photos do not, so the app does not offer it for them. It picks an installed trained model, or blocks **Run estimate** and explains how to add one.
- A trained model whose file does not match its recorded checksum is not loaded; **Models you can add** says so and shows how to replace it.
- **YOLOX-s** loses accuracy on tiny vehicles in distant high-angle lots after input downscaling.

---

## 5. Reading occupied, free, unknown, and freshness

### What it does
Reports lot-wide bay totals and individual stall predictions using color, shape symbol, and hatch pattern without relying on color alone.

### When to use it
When checking live bay availability and confirming whether an estimate is current or stale due to camera loss or disconnection.

### How to use it
Read the three summary cards at the top of the workspace, then check individual bay overlays in **Fixed-camera view** and the per-bay list beneath it. Switch between **Calibration preview** and **Replay result** above the image if editing polygons.

### What you see
- **● Occupied** (amber): Vehicle detected inside the stall.
- **◇ Free** (teal): Stall appears open.
- **△ Unknown** (lavender with diagonal hatch): Low brightness, glare/contrast collapse, obscured view, or uncertain classifier margin.
- **Freshness banner:** Displays **Recent replay** within the freshness window, **Observation expired** when that window
  passes, **No usable observation** when a run could not establish an observation, and **Observation lost** when the bays
  are obscured. A service outage shows the offline message and keeps the stored replay available for historical review.

![Summary cards and per-bay symbol overlays on PKLot UFPR04](dashboard.png)

### How it works
The backend computes non-`UNKNOWN` frame timestamps and serves state totals in [backend/storage.py](../backend/storage.py), while [web/Camera.tsx](../web/Camera.tsx) and [web/Workspace.tsx](../web/Workspace.tsx) render distinct geometric symbols plus high-contrast diagonal striping on `UNKNOWN` polygons.

### Limits
`Unknown` prevents false confidence on covered lenses or extreme dusk, so total `Occupied + Free` counts may drop below `calibrated bays` whenever visibility fails.

---

## 6. Using the occupancy timeline

### What it does
Lists every frame where a bay changed state (or initial frame states on single photos) and lets you jump directly to that frame.

### When to use it
When analyzing multi-frame MP4/WebM clips or image time-lapses to inspect when a car entered, departed, or became occluded.

### How to use it
1. Scroll to **Occupancy timeline**.
2. Filter events with **Transitions for bay** (`All transitions` or a specific bay ID).
3. Click any time button (such as `Review 2.4 s, bay A`) to jump the preview scrubber directly to that frame and highlight that bay.

### What you see
Each row shows transition timestamp (`s`), Bay ID, state symbol + label (`● Occupied`, `◇ Free`, `△ Unknown`), and confidence percentage when scored.

![Run history, timeline table, and clip accuracy breakdown](guide-timeline-review.png)

### How it works
Multi-frame sequences (`>= 3` frames) pass through a 3-sample consecutive-reading temporal smoother (`Smoother` in [backend/vision.py](../backend/vision.py)), and `Replay.events()` in [backend/analysis.py](../backend/analysis.py) records only transitions where smoothed bay state changes.

### Limits
Single-frame uploads contain only frame `0 s`, and 2-frame uploads bypass smoothing (`< 3` frames).

---

## 7. Reviewing prediction disagreements and recording corrections

### What it does
Surfaces frame-by-bay mismatches (where ground truth exists) and stores manual human reviewer corrections alongside a run.

### When to use it
When auditing false vacancies on sample datasets or logging ground-truth corrections for difficult lighting cases without altering the original model output.

### How to use it
1. In **Clip accuracy**, expand **Prediction disagreements** (shown when labels exist and disagreements occur) and click a jump button to view the exact frame and bay.
2. In **Review correction**, pick **Bay** and **Reviewed state** (`Occupied`, `Free`, `Unknown`), then click **Record correction**.

### What you see
`Review correction recorded.` appears above the chronological list of reviewer entries (`time · Bay X · State · timestamp`).

### How it works
Corrections append immutable audit rows linked by `run_id` in SQLite (`corrections` table) via `POST /api/v1/lots/demo/runs/{run_id}/corrections` in [backend/storage.py](../backend/storage.py) and [web/Review.tsx](../web/Review.tsx).

### Limits
Recorded corrections annotate a run for auditing; they do not automatically re-train ONNX model weights online.

---

## 8. Comparing runs in run history

### What it does
Stores deterministic runs keyed by `(source_id, source_hash, config_version, model_version)` and compares false-vacancy rate, unknown rate, and per-frame p95 latency across models evaluated on the same saved calibration revision.

### When to use it
When comparing MobileNetV3 versus YOLOX-s or classical features on the exact same camera polygons.

### How to use it
1. Keep one saved calibration revision active.
2. Run two different models via **Model** and **Run estimate**.
3. Open **Run history**, inspect **Model comparison for this revision**, or switch runs using **Run to review**.

### What you see
A side-by-side table showing each model's false-vacancy ratio (`count/denominator`), unknown ratio, and `p95` CPU frame latency in milliseconds.

![Run history comparison and replay selector](guide-timeline-review.png)

### How it works
SQLite stores immutable run snapshots in `runs`, and [web/Review.tsx](../web/Review.tsx) (`Comparison`) queries matching revision runs via `GET /api/v1/lots/demo/runs/{runId}/evaluation`.

### Limits
Direct model comparison pairs runs created on the same calibration revision and only computes ground-truth precision/recall when the source provides labels matching the saved polygons.

---

## 9. Using the evaluation screen

### What it does
Shows how well each model did on real PKLot photos: F1 for all test days and for the held-out lot (PUCPR, never used for training), how many occupied bays each model called free, results by weather and by lot, the confusion matrix, CPU time on a fixed workload, and a gallery of failures. A second tab shows timing on synthetic clips.

### When to use it
Before choosing a model, or to see where a model fails: shadows, rain, or small distant cars.

### How to use it
1. Click **Evaluation** in the top navigation bar.
2. Read **Test photos by camera lot** first: it shows how many photos and how many separate days stand behind each number.
3. Compare models in **Real-lot model comparison**. Numbers in brackets are 95% intervals.
4. Pick a model under **Inspect breakdown for model** to see its confusion matrix, weather table and per-lot table.
5. Open **Synthetic video timing (not real footage)** to see how quickly state changes were detected on generated clips.

### What you see
Every rate shows its counts: "0.3% (612/192,216)" means 612 of 192,216 occupied bays were called free. "Photos / days" shows how many photos came from how many separate camera-days; a small number of days means a wide interval. The default-threshold detector row is the untuned baseline.

![Evaluation tables for the PKLot test photos](guide-evaluation.png)

### How it works
[tools/evaluate_real.py](../tools/evaluate_real.py) scores every test photo once per model and keeps the per-photo counts. [tools/eval_stats.py](../tools/eval_stats.py) turns them into rates and intervals by redrawing whole camera-days, because photos from one day look alike. The app reads the saved results through [backend/benchmarks.py](../backend/benchmarks.py) and draws them in [web/Benchmark.tsx](../web/Benchmark.tsx). The method, label sources and how the test set was used are in [evaluation.md](evaluation.md).

### Limits
The photos come from three daytime cameras in Brazil, and only one lot was held out. Night, snow and side-on views are not covered. The results show the trained models used here, which are not in the repository.
