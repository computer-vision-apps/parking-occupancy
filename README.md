# Parking Occupancy Vision

[![CI](https://github.com/computer-vision-apps/parking-occupancy/actions/workflows/ci.yml/badge.svg)](https://github.com/computer-vision-apps/parking-occupancy/actions/workflows/ci.yml)

Draw bays on a fixed-camera photo, video or photo sequence, and see which are occupied, free or unknown. It also
shows which occupied bays an estimator wrongly calls free, which is what matters to a parking operator.

![Bay polygons and MobileNetV3 estimates on a held-out PKLot photo](docs/demo.gif)

*Drawing bays and running the CNN on a held-out PKLot photo (Almeida et al., 2015, CC BY 4.0; plates blurred).*

## What you can do

- **Upload** a PNG or JPEG photo, a short MP4 or WebM clip (30 s or 300 frames at most), or an ordered set of photos.
  Uploading stays paused until the server confirms how it will handle the media. If a check fails, retry it to resume.
  If the mode or retention changes, review the updated notice and submit again. The upload panel explains when
  trained models are missing. Local uploads are kept until you select **Remove this upload**.
- **Draw** bay outlines with the mouse or keyboard, or import PKLot XML and JSON layouts, and export them again.
- **Compare** four estimators on the same bays: a reference-photo baseline, a classical colour-and-edge classifier,
  a MobileNetV3 classifier and a YOLOX vehicle detector.
- **Review** counts, a timeline of arrivals and departures, confidence scores, and record your own corrections.
- **Inspect** measured accuracy on real PKLot photos: pooled and on a lot the models never saw, by weather, with
  denominators and uncertainty intervals, plus a gallery of failures.
- **Share a demo** safely: every visitor sees only their own uploads, which are deleted on expiry (30 minutes at most,
  plus up to one cleanup cycle of 60 seconds).

## Quick start

You need Python 3.13 and Node 22 or newer. These commands were run on a fresh clone on Windows (PowerShell); on
macOS or Linux use `.venv/bin/python`.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r backend/requirements.lock.txt
npm ci --ignore-scripts
npm run build
.\.venv\Scripts\python.exe -m backend.serve --port 8040
```

Open <http://127.0.0.1:8040>. Select **Save calibration**, then **Run estimate** on the three-bay clip. It uses the
built-in empty reference and returns one occupied, one free and one unknown bay. The PKLot photos and uploads need
a verified model. When none is available, the app offers the three-bay example and model setup. After adding weights
and restarting the server, select **Check model availability again** to use the saved calibration.
The sunny UFPR04 example also has a labeled recorded CNN result for the bundled photo and its original bay layout.

Clone the published `main` branch for the 0.1.0 source. Available model setup paths:

| Model | Get it | Tested |
| --- | --- | --- |
| Vehicle detector (YOLOX-s, Apache-2.0) | `python -m tools.download_models` (36 MB, checksum-verified) | yes |
| Classical crop baseline | `python -m tools.prepare_pklot`, then `python -m tools.train_classical` | not re-run for this release |
| CNN crop classifier | `python -m tools.prepare_pklot`, then `python -m tools.train_cnn` | not re-run for this release |

`prepare_pklot` downloads the 4.9 GB PKLot archive and checks its SHA-256. The two training steps need the training
environment: `python -m venv .venv-train` and `pip install --require-hashes -r backend/requirements-train.lock.txt`,
then run them with that Python. Training rewrites `models/manifest.json` with your files' checksums, and your weights
will not match the published numbers exactly. Restart the app after adding a model; the **Models you can add** panel
in the app lists whatever is still missing.

## How it works

```mermaid
flowchart LR
  Media["Photo, clip or photo set"] --> Check["Size, codec and frame checks"]
  Check --> Bays["Normalized bay polygons"]
  Bays --> Model{"Estimator"}
  Model --> Reference["Reference photo difference"]
  Model --> Classical["Colour and edge classifier"]
  Model --> CNN["MobileNetV3 (ONNX)"]
  Model --> Detector["YOLOX-s plus overlap"]
  Reference & Classical & CNN & Detector --> Smooth["3-reading smoother"]
  Smooth --> Result["Counts, timeline, SQLite history"]
```

Uploads are checked for size, dimensions, codec and frame count before they are decoded. Bays are stored as fractions
of the image, so a layout works at any resolution. Each estimator labels every bay occupied, free or unknown; the
classifiers look at the pixels inside the bay, and the detector marks a bay occupied when a detected vehicle covers
enough of it. Clips of three or more frames pass through a smoother so one noisy frame does not flip a bay. Model
files are checked against `models/manifest.json` before they are loaded.

## Results

Measured on every image in the held-out PKLot test days: 5,644 photos, 462,032 bays and 45 camera-days (9 days on UFPR04 and UFPR05, 36 on the held-out lot PUCPR). Hardware: AMD Ryzen 7 7840HS, 31 GB, Windows 11, Python 3.13, one CPU process (no GPU). Date: 2026-12-03.
Intervals are 95% bootstrap intervals that resample whole camera-days.

<!-- results:start -->
| Model | F1, all test days | F1, held-out lot | Occupied bays called free, held-out lot | CPU ms per image, p50 / p95 |
| --- | --- | --- | --- | --- |
| Classical crop baseline | 92.3% (91.0%–93.4%) | 92.3% (90.9%–93.5%) | 9.7% (18,671/192,216) | 34.2 / 55.0 |
| CNN crop classifier (MobileNetV3) | 99.4% (99.2%–99.6%) | 99.4% (99.1%–99.6%) | 0.3% (612/192,216) | 44.3 / 154.5 |
| Vehicle detector (YOLOX-s), tuned | 52.3% (47.4%–58.3%) | 45.3% (43.4%–47.3%) | 69.0% (132,642/192,216) | 225.1 / 296.8 |
| Vehicle detector (YOLOX-s), untuned | 29.8% (23.2%–38.1%) | 20.2% (18.3%–22.5%) | 88.7% (170,472/192,216) | 225.1 / 296.8 |
<!-- results:end -->

PUCPR was never used for training or tuning. "Occupied bays called free" is the number operators care about: the
denominator is the occupied bays in that view. The classifiers were trained on the other two lots, the detector was
not trained here, and the untuned row shows it without the thresholds picked on validation photos. Full tables
(weather, per-lot, denominators, latency workload, label sources and how the test set was used) are in
[docs/evaluation.md](docs/evaluation.md).

## Limitations

- Accuracy is measured on three PKLot cameras in daytime in Curitiba, Brazil, and only one of them (PUCPR) was held out. Night, snow, side-on cameras and other countries are untested.
- The reference baseline needs a compatible empty-lot photo. The three-bay and covered examples include one.
- The trained classical and CNN weights are not published. Training takes the 4.9 GB dataset and produces slightly different weights than the ones behind the table.
- On held-out PUCPR, the CNN called 0.3% of occupied bays free (612/192,216). Tuned YOLOX called 69% free
  (132,642/192,216), often missing small or distant cars. Prefer the CNN for similar overhead views.
- The CNN is weakest in strong sun and hard shadows, and on dark cars in rain (see the [failure gallery](docs/failures/)).
- Cameras must stay put. If the view moves, redraw the bays.
- The public demo is not for private photos. The container image has not been built or run on the development machine, and no screen-reader session has been done.

## Project layout

| Path | Contents |
| --- | --- |
| [backend/](backend/) | API, media checks, estimators, model registry, SQLite store |
| [web/](web/), [public/](public/) | React app and all of its text (`parking-occupancy.model.json`) |
| [tools/](tools/) | Dataset preparation, training, evaluation, latency measurement |
| [tests/](tests/) | Python and browser tests |
| [models/](models/), [assets/](assets/), [migrations/](migrations/) | Model checksums, samples and results, database schema |
| [exercises/](exercises/) | Practice tasks for the [learning guide](docs/learning.md) |

## Development and tests

Run from the repository root with the Python above (add `pip install --require-hashes -r backend/requirements-dev.lock.txt`):

```powershell
.\.venv\Scripts\python.exe -m pytest --cov=backend --cov-branch --cov-fail-under=90
.\.venv\Scripts\python.exe -m ruff check backend tools tests exercises
.\.venv\Scripts\python.exe -m mypy backend tools
npm run lint; npm run build; npm run test:config
npm run test:browser          # no trained weights, as in CI
npm run test:browser:models   # needs verified weights in .parking/models
```

The browser tests need `npx playwright install chromium` (or set `CV04_BROWSER` to a Chromium-based browser) and run
at desktop width and at 320 px. There are two model profiles. `test:browser` points the server at an empty model folder,
so it behaves like a clean clone even if weights are cached. `test:browser:models` uses the weights in `.parking/models`
(or `PARKING_MODELS_DIR`) and fails if no trained model is there; neither downloads anything. Both keep their database
and uploads in a throwaway folder under `.parking/browser-test/`. CI runs the model-free suite for pushes to `main`,
`v2/**` and `v3/**`, and for pull requests to `main`. There are no tagged releases.

## Documentation

[User guide](docs/user-guide.md) · [Architecture](docs/architecture.md) · [Evaluation](docs/evaluation.md) ·
[Deployment](docs/deploy.md) · [Datasets](docs/dataset-register.md) · [Learning guide](docs/learning.md) ·
[Check records](docs/evidence/latest-checks.md)

## License and credits

Code: [MIT](LICENSE). Photos: **PKLot**, Almeida, Oliveira, Silva Jr, Britto Jr and Koerich (2015), *PKLot – A robust
dataset for parking lot classification*, Expert Systems with Applications 42(11), CC BY 4.0. Models: **MobileNetV3-Small**
ImageNet weights from torchvision (BSD-3-Clause), fine-tuned here; **YOLOX-s** by Megvii (Apache-2.0). Runtime: OpenCV
(Apache-2.0), PyAV (BSD-3-Clause), ONNX Runtime (MIT), FastAPI (MIT), React (MIT).
