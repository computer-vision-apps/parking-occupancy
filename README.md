# Vehicle & Parking Occupancy Vision

CV-04 estimates parking occupancy from a synthetic fixed-camera clip. Save calibrated bay polygons, replay either CPU model, and inspect bay states, freshness, transitions, and disagreements in the dashboard.

![Parking Vision dashboard showing the three-bay synthetic replay](docs/dashboard.png)

Local preview 0.1.0. The verified setup uses Windows x64, Python 3.13 and Microsoft Edge. The browser connects to one loopback FastAPI process.

## Run locally

From this repository in PowerShell with Python 3.13 x64 and a patched Node 22 release. The frontend build was verified with Node 22.23.5.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r backend/requirements.lock.txt
npm.cmd ci
.\.venv\Scripts\python.exe -m backend.fixture
npm.cmd run build
.\.venv\Scripts\python.exe -m uvicorn backend.app:app --host 127.0.0.1 --port 8040 --no-proxy-headers
```

Open [Parking Vision](http://127.0.0.1:8040/) and [service liveness](http://127.0.0.1:8040/health/live). Use Ctrl+C to stop the server. The fixture generator needs approximately 346 MiB for 20 lossless clips and their labels. Runtime data goes in `.parking/local.sqlite3`. The service reads `CV04_PROFILE` from the process environment. `.env` is unused.

1. Choose **Clean · three-bay**. The first visit loads sample polygons into the draft. Edit the normalized vertices with the keyboard or keep the supplied coordinates, then choose **Save calibration**.
2. Choose **Reference baseline** and **Run replay**. The stored result should read **1 occupied · 1 free · 1 unknown**. The status above the cards ages out after 30 seconds. The replay result in **Run history** keeps the measured snapshot.
3. Use the frame slider or activate a timeline time to inspect a transition. A arrives at 2.0 s and B leaves at 4.8 s. The smoothed estimates change at 2.4 s and 5.2 s. Bay C stays unknown.
4. Select **Crop classifier** and replay the same revision. **Run history** compares both models. Open **Prediction disagreements**, choose a frame and use **Review correction** to record a label.
5. Switch to **Covered feed · covered-feed** and run the baseline again. The same camera calibration applies. The last ten frames yield **0 occupied · 0 free · 3 unknown**, with **Observation lost**.

If a calibration save conflicts, use **Check latest revision**. Apply the saved polygons or keep the current draft on the newer revision and explicitly save it.

## Check and reproduce

```powershell
.\.venv\Scripts\python.exe -m pip check
.\.venv\Scripts\python.exe -m tools.baseline
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m tools.evaluate
npm.cmd run build
npm.cmd run test:browser
npm.cmd audit --audit-level=high
```

Generate fixtures before the tests. Browser tests launch a separate service on port 18040 with an isolated test database. Stop the local server before setting `CV04_TEST_PORT=8040` for a browser check there. The runner uses installed Edge on Windows. Set `CV04_BROWSER` to a Chromium executable if needed. Run the following command to export standalone, visibly labeled 5 FPS AVI previews of the two acceptance clips.

```powershell
.\.venv\Scripts\python.exe -m tools.export_demo
```

The two videos are saved in `.parking/fixtures/` alongside the frame-aligned label manifest. The evaluation writes `.parking/evaluation.json`, including source hashes, confusion counts, transition delays and failure examples.

| Path | Responsibility |
| --- | --- |
| `backend/` | Pixel evidence, classifier, smoothing, evaluation, storage and HTTP |
| `migrations/` | Versioned SQLite schema |
| `web/`, `public/` | React dashboard and versioned content model |
| `tools/`, `tests/` | Fixture replay, evaluation and verification |

## Data, limitations and learning

The sample artwork is generated in this repository. It contains no people, plates, driver identifiers, audio or other identifying data. Frames stay local and the database retains derived estimates, geometry and reviewer labels. To reset the local history, stop Uvicorn and remove the exact `.parking/local.sqlite3` file after preserving any history you need. Regenerating fixtures preserves that database.

Both algorithms are calibrated against synthetic imagery. Reported scores are heuristic and the measured accuracy and latency apply to the included scenes and hardware. The input catalog accepts only the hash-pinned local fixtures. See the [architecture, evaluation denominators and review checkpoints](docs/architecture.md) for the coverage and failure details. OpenCV and its bundled licenses are described in the [OpenCV Python wheels project](https://github.com/opencv/opencv-python). There are no downloaded model weights or third-party footage.
