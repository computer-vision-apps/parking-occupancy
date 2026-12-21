# Deploying the Public Demo

You can run the Parking Vision container in public demo mode (`PARKING_MODE=demo`) without installing PyTorch.

> **Not tested:** The image build and container run have not been performed on the development machine (Docker is not installed on its Windows host). Every other statement here comes from the code and its tests.

## Measured resource budget

| Resource | Measured figure | Recommended container allocation |
| --- | --- | --- |
| Image runtime dependencies | FastAPI, OpenCV headless, PyAV, ONNX Runtime (no PyTorch) | Python 3.13 slim runtime (~450 MiB base + deps) |
| Peak process working set | 120.4 MiB during synthetic suite; ~250–400 MiB with ONNX models loaded | 1.5 GiB (`mem_limit: 1536m`) |
| CPU inference latency (1 thread) | MobileNetV3-Small: 57.3 ms p50 (40 bays); YOLOX-s: 165.8 ms p50 | 2 vCPU (`cpus: "2.0"`) |
| Ephemeral upload storage | Max 64 MiB per upload request, deleted at `PARKING_DEMO_TTL_SECONDS` (<= 30 min) | 256 MiB `tmpfs` at `/tmp/parking-demo` |

## What public demo mode changes

- **Explicit network opt-in:** `backend.serve` only binds `0.0.0.0` when `PARKING_MODE=demo` (or `CV04_PROFILE=demo`) is set. Default local startup binds `127.0.0.1` only.
- **Rate limits and concurrency before decoding:** Each client IP is gated by a sliding-window rate limiter (`PARKING_DEMO_RPM`, default 12 heavy uploads/runs per minute) and a global concurrency semaphore (`PARKING_DEMO_CONCURRENCY`, default 2) before reading or decoding uploaded media. Exceeded requests receive `429 Too Many Requests` with a `Retry-After` header.
- **Private to each visitor:** Each browser gets a random cookie (`parking_visitor`, HttpOnly, SameSite=Lax, Secure on HTTPS or any non-local host). Uploads, calibrations, runs and corrections belong to that cookie's owner; other visitors get `404`. Behind a TLS proxy, set `PARKING_COOKIE_SECURE=1` if the app cannot see that the request was HTTPS.
- **Caps that never evict someone else:** A visitor keeps at most `PARKING_DEMO_UPLOADS_PER_VISITOR` uploads (default 3); a further upload replaces that visitor's oldest. The demo holds at most `PARKING_DEMO_MAX_UPLOADS` (default 12) in total; beyond that new uploads get `429 demo_capacity`.
- **Ephemeral retention (<= 30 minutes):** Uploads, calibrations, and runs write to `tmpfs` and expire after `PARKING_DEMO_TTL_SECONDS` (clamped to `<= 1800` seconds). A background sweep (every 10 to 60 seconds, plus on catalog, upload and run requests) deletes expired files and SQLite rows, so deletion can lag the limit by up to one sweep. A visitor can also delete an upload at once.
- **Per-job CPU cap:** Replays abort with HTTP `422` (`job_cpu_limit`) if processing exceeds `PARKING_DEMO_CPU_SECONDS` (default 15s), and uploads in demo mode are capped at 60 video frames or 16 time-lapse images.
- **Public demo banner & curated samples:** Every page shows a warning banner not to upload private images, while 3 CC BY 4.0 PKLot lot photos (with blurred plate regions) and synthetic clips are available out of the box.

---

## Option A (Recommended): Small Linux VPS with Docker Compose and Caddy

Use a small Linux VPS (2 vCPU, 2 GiB RAM or higher) running Docker Engine and Caddy for automatic HTTPS termination.

1. Put the model files you want into `.parking/models/` on the host. The detector comes from `python -m tools.download_models`; the classical and CNN models are trained locally (see the README) and are not published, so copy your trained files across. Each file must match its SHA-256 in `models/manifest.json`; the app skips a model that does not match and tells the visitor why. Set `PARKING_STRICT_MODELS=1` to refuse to start instead.
2. Configure `PARKING_ALLOWED_HOSTS` in `compose.yaml` to match your domain (for example, `parking.example.com`).
3. Start the read-only container bound to `127.0.0.1:8040`:

```bash
docker compose up -d --build
```

4. Terminate TLS with Caddy (`/etc/caddy/Caddyfile`):

```caddyfile
parking.example.com {
    reverse_proxy 127.0.0.1:8040
}
```

5. Confirm health:

```bash
curl -fsS https://parking.example.com/health/live
```

---

## Option B: Hugging Face Spaces (Docker SDK)

You can deploy the multi-stage `Dockerfile` on Hugging Face Spaces using the Docker Space SDK:

1. Create a Space with `sdk: docker` and add `app_port: 7860` to the Space README frontmatter.
2. Notice the container command honors `${PORT:-8040}`, automatically listening on `7860`.
3. Include or fetch verified artifacts matching `models/manifest.json` SHA-256 sums if you want ONNX inference models enabled (without them, the Space starts cleanly with `reference-v1` and any available artifact).
4. **Hardware note:** Check Hugging Face Spaces free CPU tier limits and runtime availability at deploy time; if memory/CPU throttling affects ONNX latency, choose a 2-vCPU plan or Option A.

## Configuration reference

| Variable | Default | Purpose |
| --- | --- | --- |
| `PARKING_MODE` | `local` | Set to `demo` to enable `0.0.0.0` binding, TTL purge, rate limits, and demo UI banner |
| `PARKING_DATA_DIR` | `.parking` | Storage directory for SQLite DB and uploads (set `/tmp/parking-demo` in Docker) |
| `PARKING_MODELS_DIR` | `.parking/models` | Folder the server reads model weights from; each file is still checksum-verified |
| `PARKING_DEMO_TTL_SECONDS` | `900` | Retention limit in demo mode (hard-clamped between 30s and 1800s / 30 min) |
| `PARKING_DEMO_RPM` | `12` | Per-client heavy request limit per minute (`POST /uploads`, `POST /runs`) |
| `PARKING_DEMO_CONCURRENCY` | `2` | Max simultaneous decode/inference requests before returning `429` |
| `PARKING_DEMO_CPU_SECONDS` | `15` | Per-job CPU cap for replays in demo mode |
| `PARKING_ALLOWED_HOSTS` | unset | Comma-separated allowed `Host` headers in demo mode |
| `PARKING_DEMO_MAX_UPLOADS` | `12` | Uploads the demo holds at once (1–64); more are refused with `429 demo_capacity` |
| `PARKING_DEMO_UPLOADS_PER_VISITOR` | `3` | Uploads one visitor keeps (1–12); the oldest is replaced |
| `PARKING_COOKIE_SECURE` | unset | Set to `1` to always mark the visitor cookie Secure |
| `PARKING_STRICT_MODELS` | `0` | Set to `1` to abort startup if any model in `models/manifest.json` is missing or fails its SHA-256 check |
