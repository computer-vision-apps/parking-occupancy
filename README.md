# Parking Occupancy Vision

[![CI](.github/workflows/ci.yml)](.github/workflows/ci.yml)

Estimates which parking bays are occupied, free, or unknown in fixed-camera photos, videos, or time-lapse image sequences.

![Parking bay drawing and MobileNetV3 occupancy estimates on PKLot UFPR04](docs/demo.gif)

*Interactive bay calibration and MobileNetV3-Small inference on a held-out PKLot UFPR04 image (Almeida et al., 2015, CC BY 4.0; vehicle plate regions blurred).*

## What you can do

- **Upload** PNG/JPEG images, short H.264 MP4 or WebM videos (up to 30 s / 300 frames), or ordered image time-lapses while byte and resolution caps enforce safety before decode.
- **Calibrate** normalized bay polygons interactively with click-to-draw (`Enter` closes), vertex drag, bay duplication, arrow-key nudging, numeric coordinate fields, or PKLot XML and JSON import/export.
- **Compare** four occupancy estimators behind one adapter interface (`reference-v1`, `classical-crop-v1`, fine-tuned `cnn-mobilenetv3-v1` in ONNX Runtime without PyTorch, and COCO `detector-yolox-v1` + polygon overlap).
- **Review** smoothed occupancy counts (`● Occupied`, `◇ Free`, `△ Unknown`), confidence scores, arrival/departure timelines, and manual reviewer corrections stored in SQLite.
- **Inspect** real-world PKLot test accuracy, false-vacancy rates, Sunny/Cloudy/Rainy weather breakdowns, unseen cross-lot generalization (`PUCPR`), CPU latency per bay count, and a 5-case failure gallery.
- **Deploy** safely in public demo mode (`PARKING_MODE=demo`) with an always-visible warning banner, automated temporary data deletion within 30 minutes, pre-decode rate limits, and CPU budgets.

## Quick start

- **Hosted demo:** `<link-to-hosted-demo>` (configuration details in [deployment guide](docs/deploy.md))
- **Run locally (Python 3.13 + Node 22+):**

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r backend/requirements.lock.txt
npm ci --ignore-scripts
npm run build
.\.venv\Scripts\python.exe -m backend.serve --port 8040
```

On macOS or Linux, use `.venv/bin/python` instead of `.\.venv\Scripts\python.exe`. Open `http://127.0.0.1:8040` to explore the 3 pre-packaged PKLot CC BY 4.0 sample lots and synthetic clips immediately, or optionally fetch ONNX/classical weights verified against `models/manifest.json` (`python -m tools.download_models`, `train_classical`, `train_cnn`).

## How it works

```mermaid
flowchart LR
  Media["Photo / MP4 / WebM / Time-lapse"] --> Validate["Stream & Container Validation (backend/media.py)"]
  Validate --> Polygon["Normalized Bay Polygons (backend/vision.py)"]
  Polygon --> Model{"Model Adapter"}
  Model --> Reference["Reference Diff (vision.py)"]
  Model --> Classical["HSV + Edge Classifier (classifier.py)"]
  Model --> CNN["MobileNetV3 ONNX (cnn.py)"]
  Model --> Detector["YOLOX-s + Polygon Overlap (detector.py)"]
  Reference & Classical & CNN & Detector --> Smooth["3-Sample Temporal Smoother (analysis.py)"]
  Smooth --> Store["SQLite History & UI Overlay (storage.py / web/)"]
```

Uploaded or selected media is validated by header dimensions, codec, frame count, and size limits before OpenCV or PyAV decodes frames. Each frame is evaluated against saved normalized polygons scaled dynamically to the source image resolution. Crop classifiers inspect luminance, visibility, and HSV/CNN features inside each stall, while the detector adapter computes what fraction of each stall polygon is overlapped by detected vehicle boxes. Multi-frame clips pass through a consecutive-reading temporal smoother so single-frame flicker does not trigger premature vacancy changes.

## Results

Measured on **2026-12-01** on **Windows 11, AMD Ryzen 7 7840HS (single-thread CPU), Python 3.13.15** across **225 held-out PKLot test images (12,371 bays, median 40 bays/image)** split by whole calendar days (`UFPR04` + `UFPR05` training lots vs unseen `PUCPR` cross-lot holdout).

| Model | Precision | Recall | F1 | False vacancy | Unknown | In-domain F1 | Unseen PUCPR F1 | CPU p50 / p95 ms |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `cnn-mobilenetv3-v1` | 99.6% | 99.7% | 99.7% | 0.1% (7/6,243) | 0.3% | 99.9% | 99.5% | 57.3 / 137.5 ms |
| `classical-crop-v1` | 97.9% | 88.6% | 93.0% | 9.6% (598/6,243) | 1.5% | 92.3% | 93.6% | 24.9 / 38.3 ms |
| `detector-yolox-v1` | 92.4% | 58.6% | 71.7% | 41.4% (2,587/6,243) | 0.1% | 92.8% | 45.8% | 165.8 / 195.8 ms |

See the **Evaluation** section in the web app, [assets/evaluation-real.json](assets/evaluation-real.json), and [test check logs](docs/evidence/latest-checks.md) for weather breakdowns, 3x3 confusion matrices, per-bay-count scaling, failure gallery cards, and synthetic clip timing.

## Limitations

- Zero-shot COCO `detector-yolox-v1` misses small distant vehicles on high wide-angle cameras (`PUCPR` cross-lot false vacancy 68.6% after 640px downscaling).
- Fixed overhead geometry is assumed: extreme side views, snow, or uncalibrated camera PTZ movement require re-drawing bay polygons.
- `cnn-mobilenetv3-v1` can confuse matte dark vehicles in rain with wet asphalt or interpret hard neighboring car shadows across empty bays (see [docs/failures/](docs/failures/)).
- Temporal smoothing requires clips of 3 frames or more; single uploaded photos skip smoothing and show raw predictions directly.

## Project layout, checks, and credits

| Path | Role |
| --- | --- |
| [backend/](backend/) | Validation (`media.py`, `boundary.py`, `uploads.py`), adapters (`vision.py`, `classifier.py`, `cnn.py`, `detector.py`), persistence (`storage.py`), demo guardrails (`demo_guard.py`), HTTP API (`app.py`) |
| [web/](web/), [public/](public/) | Accessible React/TypeScript dashboard, canvas editor, Evaluation screen, and text catalog (`parking-occupancy.model.json`) |
| [tools/](tools/) | Dataset splitter (`prepare_pklot.py`), offline trainers (`train_classical.py`, `train_cnn.py`, `tune_detector.py`), evaluators (`evaluate_real.py`, `evaluate.py`), gallery and sample exporters |
| [exercises/](exercises/) | Practice programming tasks (`pytest -m exercise`) paired with [docs/learning.md](docs/learning.md) |
| [migrations/](migrations/), [models/](models/), [assets/](assets/) | Versioned SQLite schema, SHA-256 model manifest, attributed sample images/clips, real & synthetic metrics |

- **Run verification suite:** `.venv\Scripts\python.exe -m pytest --cov=backend --cov-branch --cov-fail-under=90`, `.venv\Scripts\python.exe -m ruff check backend tools tests`, `.venv\Scripts\python.exe -m mypy backend`, `npm run lint`, `npm run build`, `npm run test:browser`.
- **Documentation:** [User Guide](docs/user-guide.md) · [Architecture](docs/architecture.md) · [Learning Guide](docs/learning.md) · [Deployment](docs/deploy.md) · [Dataset Register](docs/dataset-register.md) · [Photo Protocol](docs/photo-protocol.md) · [Check Logs](docs/evidence/latest-checks.md).
- **Releases:** No tagged prebuilt releases are published yet; run from source or build with `Dockerfile`.
- **License & credits:** Source code under the [MIT License](LICENSE) (Copyright (c) 2026 Gopichand). Real parking imagery from **PKLot** ([Almeida et al., 2015](https://web.inf.ufpr.br/vri/databases/parking-lot-database/), CC BY 4.0). Pretrained backbone from torchvision **MobileNetV3-Small** (BSD-3-Clause); detector from **YOLOX-s** (Apache-2.0); runtime powered by OpenCV (Apache-2.0), PyAV (BSD-3-Clause), and ONNX Runtime (MIT).
