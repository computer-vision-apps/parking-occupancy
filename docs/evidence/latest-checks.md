# Check records

Dated results of commands run on the development machine: Windows 11, AMD Ryzen 7 7840HS (8 cores, 16 threads), 31 GB,
Python 3.13.15, Node 22.13.1, Edge (Chromium) for browser tests. Starting point: `origin/main` at `2879d5c`.
Branch `v3/fixes`, nothing pushed. Local passes are listed apart from hosted CI.

## Hosted CI (GitHub Actions)

| Run | Revision | Job | Result |
| --- | --- | --- | --- |
| 46787980231 (read with `gh run view`, 2026-12-03) | `2879d5c` on `main` | Backend lint, types, and tests | failed at "Typecheck Python": `tools/evaluate.py:133: Module has no attribute "windll"` |
| same | same | Frontend checks, build, and Playwright tests | failed at "Run browser tests": `.venv/bin/python: not found`, exit 127 |
| none yet on `v3/fixes` | | both jobs | **not run**: the branch has not been pushed. The workflow now also triggers on `v3/**` |

## Local checks, revision `997ceb3` (2026-12-03)

| Check | Command | Result |
| --- | --- | --- |
| Python tests and coverage | `python -m pytest --cov=backend --cov-branch --cov-fail-under=90` | 73 passed, 5 deselected (reader exercises), 91.04% branch coverage |
| Lint | `python -m ruff check backend tools tests exercises` | passed |
| Types, this platform | `python -m mypy backend tools` | passed (36 files) |
| Types, Linux and macOS | `tests/test_platform_typing.py` (runs mypy with `--platform linux`, `win32`, `darwin`) | passed; failed on `linux` and `darwin` before the fix |
| Frontend | `npm run lint`, `npm run build` (includes `tsc --noEmit`) | passed |
| Browser-test configuration | `npm run test:config` | 4 passed |
| Browser tests | `npm run test:browser` | 12 passed: desktop 1440 px (7) and 320 px (5), with an axe scan for WCAG 2.2 AA on the evaluation tables, the model help, upload and the demo banner |
| Wording scan | the `rg` command from the contributor brief over `README.md docs public` | no hits |
| Links | every relative link in `README.md` and `docs/` | none broken |
| Secrets | pattern scan of tracked text files, positive control included | no hits |

## Clean-clone quick start (2026-12-03, revision `de654ac`)

Fresh `git clone`, new venv from `backend/requirements.lock.txt` with `--require-hashes`, `npm ci --ignore-scripts`,
`npm run build`, `python -m backend.serve --port 8040`. The catalog listed only `reference-v1` as installed and the other
three models as missing with their commands. The default sample (`three-bay`) saved a calibration and completed a run with
the reference baseline (1 occupied, 1 free, 1 unknown). `python -m tools.download_models` downloaded and verified
`yolox_s.onnx`, and after a restart the catalog listed the detector as installed.

Not re-run for this release: `tools.prepare_pklot`, `tools.train_classical` and `tools.train_cnn` (a 4.9 GB download and a
long training run); `docker build` and a container run.

## Model artifact check

`python -m tools.embed_onnx` folded the CNN's 6,064,864-byte tensor file into one 6,523,835-byte model and confirmed the
outputs match the old model exactly on a random batch. The manifest now pins that file
(`e210919520bd70ce656e0a812e41f36b44fee6bf…`). `tests/test_model_artifacts.py` covers a cold load, a changed digest,
tampered weights, a missing sidecar and an unlisted sidecar using tiny fixtures from `tools/make_model_fixtures.py`.

## Evaluation and latency

| Run | Command | Revision | Result |
| --- | --- | --- | --- |
| Accuracy, every frozen test image | `python -m tools.evaluate_real --hardware "…"` on 2026-12-03 | `de654ac` plus one docstring edit in `backend/serve.py` | 5,644 images, 462,032 bays, 45 camera-days; about 50 minutes; written to `assets/evaluation-real.json` and `assets/evaluation-real-records.json.gz` |
| Latency | `python -m tools.measure_latency --hardware "…"` on 2026-12-03, machine idle | `4cd01ff` | 60 images (30 per lot), written to `assets/latency.json` |
| Tables | `python -m tools.render_results` | `280333a` | README and [evaluation.md](../evaluation.md) tables |

The pooled and held-out results are in [evaluation.md](../evaluation.md). The 225-image sample from the earlier evaluation
reproduces inside that run (CNN 99.66%, classical 93.00%, tuned detector 71.69%).

## Not performed

- Hosted CI on `v3/fixes`; any Linux execution of the browser suite (the interpreter fallback is unit-tested, the Linux type
  check is run through mypy's platform setting).
- A screen-reader session, a physical phone or tablet, and browsers other than Edge/Chromium.
- Container build and run, and any hosted deployment.
- Hardware measurements other than the Ryzen laptop above; no latency measurement under a two-CPU container limit.
- Independent human labels beyond the PKLot authors'.
