# Learning Guide

This guide walks you through the computer-vision and systems geometry inside Parking Vision. Each lesson pairs concrete worked numbers with the module implementing it, followed by hands-on coding tasks in [exercises/](../exercises/) and a real failure-analysis problem.

---

## Lesson 1: Polygon rasterization and normalized coordinates

Parking stalls change shape depending on lens focal length and viewing angle, so storing rectangular axis-aligned boxes wastes asphalt corners and bleeds into adjacent bays. Instead, Parking Vision stores each bay as a closed polygon of `[x, y]` vertices normalized to `[0, 1]` inside [backend/vision.py](../backend/vision.py).

**Worked example:** Suppose bay `S001` has corners `[[0.25, 0.40], [0.35, 0.40], [0.35, 0.65], [0.25, 0.65]]`.
- On a `1280 × 720` PKLot camera frame: `x` maps to `[320, 448]` px (`width = 128 px`) and `y` maps to `[288, 468]` px (`height = 180 px`).
- In pixel space, `Crop(space, width, height)` scales normalized coordinates to integers, takes the bounding box crop `[y0:y1, x0:x1]`, and rasterizes a binary mask with `cv2.fillPoly` so background lane markings outside the slanted edges are ignored.
- On a downscaled `960 × 540` preview, the identical normalized JSON maps to `x in [240, 336]` and `y in [216, 351]` with zero recalibration.

To enforce geometric sanity on every calibration save, `validate_spaces` checks convex simple polygons via `is_convex_simple_polygon`, rejects tiny slivers below `MIN_POLYGON_AREA = 0.0002`, and rasterizes `320 × 320` masks to verify zero pairwise overlap between stalls. Try implementing parts of this geometry yourself in [exercises/tasks.py](../exercises/tasks.py).

---

## Lesson 2: Polygon overlap and coverage

When running an object detector (`detector-yolox-v1`), the network outputs axis-aligned bounding boxes `(x1, y1, x2, y2)` rather than parking stall states. To translate boxes into stall occupancy, naive intersection-over-union (`IoU = Area(box ∩ bay) / Area(box ∪ bay)`) misbehaves when an SUV or truck spans two stalls or sits at an angle.

**Worked example:** Suppose a bay is `40 × 80 px` (`area = 3,200 px²`) and a truck box is `120 × 100 px` (`area = 12,000 px²`), overlapping the stall by `40 × 60 = 2,400 px²`.
- `IoU = 2,400 / (12,000 + 3,200 - 2,400) = 2,400 / 12,800 = 0.1875`. If a strict IoU cutoff were `0.30`, the bay would wrongly register as empty!
- **Stall coverage** (`box_polygon_coverage` in [backend/vision.py](../backend/vision.py)) divides only by the bay area: `2,400 / 3,200 = 0.75` (`75%` of the parking stall is covered).

Under skewed overhead views, however, large vehicles parked steeply can overhang neighboring empty bays (`coverage > 0.10`), causing false occupancy as seen in [shadow-adjacent-spill-yolox.png](failures/shadow-adjacent-spill-yolox.png). Selecting balanced thresholds (`coverageThreshold = 0.10` in [models/manifest.json](../models/manifest.json)) trades precision against missed detections.

---

## Lesson 3: Classification vs detection for occupancy

Two fundamentally different computer-vision architectures solve parking occupancy behind `OccupancyAdapter`:

| Property | Per-bay crop classifier (`backend/cnn.py`) | Single-pass object detector (`backend/detector.py`) |
| --- | --- | --- |
| Inference unit | One warped `128 × 128` crop per bay (`N` batches) | One full resized `640 × 640` frame |
| CPU scaling (`UFPR04` 28 bays vs `PUCPR` 100 bays) | `38.9 ms -> 124.2 ms` p50 (scales with bay count) | `225.5 ms -> 225.1 ms` p50 (constant) |
| Sensitivity to bay count / distance | Preserves full local stall pixel texture regardless of distance | Shrinks a `1280 × 720` lot to `640 × 360`; small stalls become ~20 px wide |
| Held-out lot (`PUCPR`, every test photo) | `99.4%` F1 (`0.3%` called free) | `45.3%` F1 (`69.0%` called free) |

**Key lesson:** Per-bay classification allocates equal `128 × 128` spatial resolution to every known stall, making it dramatically more resilient when cameras sit far above wide lots (`PUCPR`). Detection shines only where bays shift dynamically or vehicle classes matter on close-up feeds (`UFPR04`/`UFPR05` `91.8%` F1).

---

## Lesson 4: Transfer learning and fine-tuning

Training a modern vision network from random weights on 29,395 PKLot crops on CPU takes hours and risks overfitting camera backgrounds. [tools/train_cnn.py](../tools/train_cnn.py) uses torchvision **MobileNetV3-Small** pretrained on ImageNet (`BSD-3-Clause` weights) and swaps only the final linear classification head for 2 classes (`FREE`, `OCCUPIED`).

**Worked numbers from training (`seed = 42`):**
- Frozen/fine-tuned with `AdamW`, batch size `64`, `CosineAnnealingLR` over `5` epochs on whole-day split `UFPR04 + UFPR05` (`29,395` training crops, `8,121` validation crops).
- After `727.0 s` on CPU, validation reached `99.88%` F1 with `0.23%` false-vacancy rate.
- At serving time in [backend/cnn.py](../backend/cnn.py), raw logits convert to `softmax` probabilities `p_free, p_occ`. When confidence margin `|p_occ - p_free| < 0.25` (`abstain_margin`) or mean bay luminance falls below `18`, the model abstains with `UNKNOWN` rather than issuing an overconfident guess.

---

## Lesson 5: ONNX export and numerical verification

Shipping PyTorch into production adds gigabytes of GPU/autograd binaries for no benefit when serving CPU predictions. After training converges, [tools/train_cnn.py](../tools/train_cnn.py) exports the model graph via `torch.onnx.export(..., dynamo=True)` and validates numerical parity on golden validation inputs.

**Worked verification trace:**
1. Run `model(golden_batch)` in PyTorch -> logit vector `y_pt`.
2. Run `ort.InferenceSession("cnn-mobilenetv3-v1.onnx").run(...)` in ONNX Runtime -> `y_ort`.
3. Observed maximum absolute deviation: `max(|y_pt - y_ort|) = 4.10e-05`, safely under the `1e-3` budget.
4. Record file digest (`e35f336d61c7fca88e4be801a83c3cbbdc29289f01eb415aa16958952d79cf96`) in [models/manifest.json](../models/manifest.json). At API startup, [backend/models.py](../backend/models.py) refuses to load any tampered or mismatched file when strict mode is enabled.

---

## Lesson 6: Temporal smoothing and hysteresis

Individual video frames suffer transient glare reflections, wind-blown shadows, or compression artifacts. Emitting raw frame-by-frame flips floods operator dashboards and creates false-vacancy flicker. `Smoother` in [backend/vision.py](../backend/vision.py) requires `SMOOTH_SAMPLES = 3` consecutive identical non-`UNKNOWN` predictions (or consecutive settled states) before updating its stabilized output.

**Worked trace at `5 FPS` (`0.2 s` per frame):**
- Frames `0..9`: `FREE` -> steady `◇ Free`.
- Frame `10` (`2.0 s`): vehicle crosses curb, raw model outputs `OCCUPIED`. `Smoother` holds `FREE` (consecutive count = `1/3`).
- Frame `11` (`2.2 s`): raw outputs `OCCUPIED` (count = `2/3`). Still `FREE`.
- Frame `12` (`2.4 s`): raw outputs `OCCUPIED` (count = `3/3`). **Transition fires at `2.4 s`** (`+0.4 s` intentional latency filter!).
- Single photos (`len(frames) < 3` in [backend/analysis.py](../backend/analysis.py)) bypass `Smoother` completely so you see immediate predictions without artificial `UNKNOWN` warmup delays.

---

## Lesson 7: Why cross-lot accuracy drops (domain shift)

Models trained on camera angles A (`UFPR04`) and B (`UFPR05`) often lose accuracy on an unseen camera C (`PUCPR`):
- **Scale & pixel density:** `UFPR04` is close enough that vehicles span `70–130 px`; `PUCPR` views `100` bays from higher up (`30–60 px` wide). Zero-shot `detector-yolox-v1` falls from `91.8%` F1 (`UFPR04/05`) to **`45.3%` F1** on `PUCPR` (`69.0%` of occupied bays called free). See [evaluation.md](evaluation.md).
- **Pavement & lighting:** Wet asphalt reflection, tree canopy shadows, and different painted curb markings shift HSV/luminance distributions that classical hand-crafted rules rely on (`UFPR04` false vacancy `14.4%` vs `UFPR05` `8.1%`).
- **Evaluating honestly:** Freezing whole calendar days per split and holding out `PUCPR` prevents temporal leakage, ensuring your test metrics reflect what happens when you point the model at a brand-new parking lot.

---

## Debug this failure

Look at the real MobileNetV3 failure on unseen lot `PUCPR` during rain in [rain-dark-car-cnn.png](failures/rain-dark-car-cnn.png) (`Bay S011`):
- **Observed error:** Ground truth is `OCCUPIED` (a matte dark SUV parked in `S011`), yet `cnn-mobilenetv3-v1` predicted `FREE` with confidence `0.858` (`reason = "cnn_classifier"`).
- **Question for you:** Why did `cnn-mobilenetv3-v1` report `FREE` instead of `OCCUPIED` or `UNKNOWN` (poor visibility / ambiguous class), and which two preprocessing or abstention parameters would let you investigate whether contrast normalization or crop alignment explains the miss without leaking test labels?
- **Where to look (no answer key provided here):**
  - Inspect how `Crop` pads and extracts pixels from normalized corners in [backend/vision.py](../backend/vision.py).
  - Inspect image normalization, visibility checks (`mean_luma`, contrast thresholds), and `abstain_margin` logic in [backend/cnn.py](../backend/cnn.py).
  - Inspect exact metrics and confidence scores recorded for `PUCPR` `Rainy` in [assets/evaluation-real.json](../assets/evaluation-real.json) and how [tools/evaluate_real.py](../tools/evaluate_real.py) invokes `adapter.observe_frame`.
