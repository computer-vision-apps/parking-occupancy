# Verification & Evaluation Check Logs

Raw outputs and exact verification runs recorded during builds on **Windows 11 Home (AMD Ryzen 7 7840HS, 8 cores / 16 threads, 31.2 GiB RAM, Python 3.13.15, Node v22.13.1)**.

## Automated test, typecheck, and audit summary (2026-12-01)

| Check | Command | Latest verified result |
| --- | --- | --- |
| Backend linter | `.venv\Scripts\python.exe -m ruff check backend tools tests` | 0 warnings/errors across backend, tools, and tests |
| Static typing | `.venv\Scripts\python.exe -m mypy backend` | 0 issues across 16 source files |
| Unit & API tests + coverage | `.venv\Scripts\python.exe -m pytest --cov=backend --cov-branch --cov-fail-under=90` | 38 passed; 90.83% total statement/branch coverage |
| Frontend lint & typecheck | `npm run lint && npm run typecheck` | 0 ESLint warnings; 0 TypeScript errors |
| Frontend bundle | `npm run build` | `dist/` built cleanly with Vite 8.4.0 |
| Browser & accessibility tests | `npm run test:browser` | 5 passed (Playwright headless Edge + `axe-core` WCAG 2.2 AA 0 violations, 320 px mobile reflow verified) |
| Dependency checks | `pip check`, `npm audit --audit-level=high` | 0 broken Python deps; 0 high/critical JS vulnerabilities |
| Docker container smoke test | `docker compose up -d --build` | **Not run** (Docker Engine not installed on this Windows host) |

## Dataset & model verification pins

- **PKLot archive SHA-256 (`PKLot.tar.gz`):** `e89bbc1dc735298c478688d50c7a682fb3b0076a87b6634923132709f2d2fa9b`
- **Frozen split manifest (`pklot_splits.json` SHA-256):** `30b48948da2a5bc4b7ccead66cf048cd85e8729d0f7c5b2b00972e0a43c58b79` (0 overlapping `(lot, date)` pairs across `train`, `val`, `test_in_domain`, and held-out `PUCPR`)
- **`classical-crop-v1.json` SHA-256:** `7516eccab43483e0bf51d0b3aa6ffd852e0a93cfd16ef24dcc217d134d41e9ba`
- **`cnn-mobilenetv3-v1.onnx` SHA-256:** `e35f336d61c7fca88e4be801a83c3cbbdc29289f01eb415aa16958952d79cf96` (PyTorch vs ONNX Runtime max abs diff `4.10e-05` on golden crops)
- **`yolox_s.onnx` SHA-256:** `c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063`

## Real PKLot held-out evaluation command & metrics (2026-12-01)

Command: `.venv\Scripts\python.exe -u -m tools.evaluate_real --per-bucket 25` (artifact: [assets/evaluation-real.json](../../assets/evaluation-real.json))

- Evaluated 225 images across `UFPR04` (75, median 28 bays), `UFPR05` (75, median 40 bays), and unseen cross-lot `PUCPR` (75, median 100 bays), totaling 12,371 labeled stalls.
- `cnn-mobilenetv3-v1`: Overall `F1=0.9966`, Precision `0.9962`, Recall `0.9971`, False-vacancy `0.0011` (`7/6243`), Unknown `0.0032` (`39/12371`), CPU `p50=57.28ms` / `p95=137.48ms`. In-domain `F1=0.9986`; cross-lot `PUCPR` `F1=0.9949` (`43.37/50.51ms` on `UFPR04`, `57.62/80.27ms` on `UFPR05`, `121.37/150.83ms` on `PUCPR`).
- `classical-crop-v1`: Overall `F1=0.9300`, Precision `0.9791`, Recall `0.8856`, False-vacancy `0.0958` (`598/6243`), Unknown `0.0153`, CPU `p50=24.92ms` / `p95=38.25ms`.
- `detector-yolox-v1`: Overall `F1=0.7169`, Precision `0.9239`, Recall `0.5856`, False-vacancy `0.4144` (`2587/6243`), Unknown `0.0011`, CPU `p50=165.83ms` / `p95=195.83ms`. In-domain `F1=0.9283`; cross-lot `PUCPR` `F1=0.4584`.

## Synthetic time-to-detect regression metrics (not real footage)

Command: `.venv\Scripts\python.exe -m tools.evaluate` (summary artifact: [assets/evaluation-synthetic.json](../../assets/evaluation-synthetic.json))

- 14 procedural 3-bay 480×280 5 FPS MP4 clips:
  - `reference-v1`: CPU `p50=2.553ms`, `p95=3.755ms` (391.6 compute FPS), smoothed arrival/departure transition delay `0.4 s` on clean, shadow, glare, occlusion, and blur scenes.
  - `crop-exemplars-v1`: CPU `p50=3.306ms`, `p95=4.625ms`, peak working set `120.4 MiB`.
