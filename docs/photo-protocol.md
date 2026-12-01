# Custom Parking Lot Photo Protocol

Use this checklist when capturing your own parking lot photos or short videos to test or fine-tune the models safely.

## 1. Permission and Privacy

- Capture only lots where you own the property or have written permission to photograph for testing.
- Mount or hold the camera from an elevated viewpoint (second floor, balcony, light pole, or overlook) so individual faces and license plates are small and unreadable.
- Never upload or publish photos containing readable license plates, identifiable people, or private badge details. Blur any readable plates or faces before sharing screenshots or samples.
- Do not enable any driver identification, vehicle tracking across sites, or parking enforcement workflows.

## 2. Camera Setup

- Keep the camera **fixed** if testing video or time-lapse smoothing (`3` or more frames).
- Use landscape orientation at `1280x720` or `1920x1080` in standard **PNG**, **JPEG**, **MP4 (H.264)**, or **WebM (VP8/VP9)** format.
- Keep clips under **30 seconds** and **300 frames** (recommended: 5–10 seconds at 5 FPS, or 5–20 time-lapse photos spaced 10–60 seconds apart).
- Capture at least two lighting or weather conditions (for example, bright sun with shadows and overcast/dusk) while keeping the camera stationary so the same bay polygons remain valid.

## 3. Labeling and Ground Truth

1. Upload one clear photo or clip into the dashboard.
2. Draw each parking bay polygon tightly inside the painted stall lines (skip distant bays smaller than ~24 pixels wide).
3. Export the bay layout JSON (`Export JSON`) and save it alongside your photo set.
4. Record for each bay whether it is `OCCUPIED`, `FREE`, or `UNKNOWN` (obscured by trees, glare, or occlusion) for independent evaluation.
