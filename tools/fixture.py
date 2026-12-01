"""Original, plate-free synthetic fixed-camera clips for regression tests and tools."""

import hashlib
import json
import struct
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile

import av
import cv2
import numpy as np

WIDTH, HEIGHT, FPS, FRAMES = 480, 280, 5, 45
BAYS = ("A", "B", "C")
ROOT = Path(__file__).resolve().parents[1]
FORMAT = struct.pack(">4sHHHH", b"PKV1", WIDTH, HEIGHT, FPS, FRAMES)
FRAME_BYTES = WIDTH * HEIGHT * 3
PINS: dict[str, str] = json.loads(Path(__file__).with_name("catalog.sha256.json").read_text(encoding="utf-8"))
CONDITIONS = ("clean", "shadow", "glare", "partial", "low-light", "occlusion", "blur")


@dataclass(frozen=True)
class Scene:
    id: str
    split: str
    condition: str
    seed: int


ACCEPTANCE = Scene("three-bay", "acceptance", "clean", 12)
COVERED = Scene("covered-feed", "acceptance", "loss", 12)
DEVELOPMENT = tuple(
    Scene(f"train-{i}", "development", c, 22 + i)
    for i, c in enumerate(("clean", "shadow", "partial", "low-light"))
)
EVALUATION = tuple(
    Scene(f"test-{c}-{i}", "evaluation", c, 411 + j * 13 + i * 7)
    for j, c in enumerate(CONDITIONS)
    for i in range(2)
)
CATALOG = {scene.id: scene for scene in (ACCEPTANCE, COVERED, *EVALUATION)}


def corners(scene: Scene, index: int) -> list[tuple[int, int]]:
    x = 66 + 116 * index + scene.seed % 25 - 12
    return [(x + 8, 72), (x + 103, 72), (x + 110, 211), (x, 211)]


def calibration(scene: Scene) -> list[dict]:
    return [
        {
            "spaceId": bay,
            "polygon": [[round(x / WIDTH, 6), round(y / HEIGHT, 6)] for x, y in corners(scene, index)],
        }
        for index, bay in enumerate(BAYS)
    ]


def truth(scene: Scene, frame: int) -> tuple[str, ...]:
    if scene.condition == "loss" and frame >= 35:
        return ("UNKNOWN",) * 3
    third = "UNKNOWN" if scene.split == "acceptance" or scene.condition == "occlusion" else "FREE"
    if scene.condition == "glare" and 19 <= frame < 29:
        third = "UNKNOWN"
    return ("OCCUPIED" if frame >= 10 else "FREE", "OCCUPIED" if frame < 24 else "FREE", third)


def background(scene: Scene) -> np.ndarray:
    noise = np.random.default_rng(scene.seed).integers(-5, 6, (HEIGHT, WIDTH, 1))
    img = (np.array([62, 65, 65]) + noise).astype(np.uint8)
    img[:44] = (42, 56, 34)
    cv2.rectangle(img, (0, 42), (WIDTH - 1, 55), (122, 128, 125), -1)
    for x in range(12, WIDTH, 48):
        cv2.circle(img, (x, 19), 13, (55, 76, 48), -1, cv2.LINE_AA)
        cv2.circle(img, (x - 3, 16), 8, (65, 95, 59), -1, cv2.LINE_AA)
    for index in range(3):
        cv2.polylines(img, [np.array(corners(scene, index))], True, (154, 167, 164), 2, cv2.LINE_AA)
    for x in range(5, WIDTH, 64):
        cv2.line(img, (x, 249), (x + 28, 249), (122, 123, 105), 2, cv2.LINE_AA)
    return img


def vehicle(img: np.ndarray, x: int, y: int, color: tuple[int, int, int], width: int) -> None:
    cv2.ellipse(img, (x + 6, y + 3), (width // 2 + 3, 54), 0, 0, 360, (40, 43, 45), -1)
    half = width // 2
    body = np.array(
        [
            (x - half, y - 37),
            (x - 16, y - 50),
            (x + 16, y - 50),
            (x + half, y - 37),
            (x + half, y + 42),
            (x + 15, y + 49),
            (x - 15, y + 49),
            (x - half, y + 42),
        ]
    )
    cv2.fillConvexPoly(img, body, color, cv2.LINE_AA)
    cv2.rectangle(img, (x - 16, y - 28), (x + 16, y - 12), (56, 49, 45), -1)
    cv2.rectangle(img, (x - 16, y + 13), (x + 16, y + 24), (52, 48, 44), -1)
    for dx in (-15, 15):
        cv2.circle(img, (x + dx, y - 42), 3, (203, 215, 220), -1)
        cv2.circle(img, (x + dx, y + 42), 3, (63, 85, 156), -1)


def render(scene: Scene, index: int, reference: np.ndarray) -> np.ndarray:
    img = reference.copy()
    label = truth(scene, index)
    if label == ("UNKNOWN",) * 3:
        return np.full_like(img, 12)
    variation = scene.seed % 17
    for bay in (0, 1):
        if label[bay] != "OCCUPIED":
            continue
        x = corners(scene, bay)[0][0] + 46
        y = 144 + scene.seed % 9
        color = ((172, 115 + variation, 62), (68, 103, 177 - variation))[bay]
        if scene.condition == "partial" and bay == 0:
            x, y, color = x - 36, y + 38, (71, 73, 75)
        vehicle(img, x, y, color, 46 if scene.condition == "partial" else 53)
    if scene.condition == "shadow":
        shade = np.zeros(img.shape[:2], np.uint8)
        cv2.fillConvexPoly(shade, np.array([(53, 65), (310, 65), (265, 233), (19, 233)]), 1)
        img[shade == 1] = (img[shade == 1] * (0.56 + variation / 100)).astype(np.uint8)
    if scene.condition == "low-light":
        img = (img * (0.27 + variation / 100)).astype(np.uint8)
    if scene.condition == "blur":
        img = cv2.GaussianBlur(img, (17, 17), 5)
    if label[2] == "UNKNOWN":
        points = np.array(corners(scene, 2))
        center = points.mean(axis=0)
        cover = np.rint(center + (points - center) * 1.06).astype(np.int32)
        tone = (252, 252, 252) if scene.condition == "glare" else (24, 24, 24)
        cv2.fillConvexPoly(img, cover, tone)
    return img


def load_clip(path: Path, expected: str) -> tuple[str, np.ndarray]:
    """Read legacy .pkv bytes and verify their SHA-256 pin (tests/tools only)."""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        header = stream.read(len(FORMAT))
        if header != FORMAT:
            raise ValueError("invalid_clip")
        digest.update(header)
        payload = stream.read(FRAMES * FRAME_BYTES + 1)
    digest.update(payload)
    if len(payload) != FRAMES * FRAME_BYTES or digest.hexdigest() != expected:
        raise ValueError("invalid_clip")
    return digest.hexdigest(), np.frombuffer(payload, np.uint8).reshape(FRAMES, HEIGHT, WIDTH, 3)


def encode_mp4(frames: np.ndarray, target: Path, fps: int = FPS) -> str:
    """Write H.264 MP4 frames atomically and return its SHA-256 hex digest."""
    with NamedTemporaryFile(dir=target.parent, suffix=".mp4", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        with av.open(str(temporary), mode="w") as container:
            stream = container.add_stream("libx264", rate=fps)
            stream.width = int(frames.shape[2])
            stream.height = int(frames.shape[1])
            stream.pix_fmt = "yuv420p"
            stream.options = {"crf": "10", "preset": "ultrafast"}
            for bgr in frames:
                for pkt in stream.encode(av.VideoFrame.from_ndarray(bgr, format="bgr24")):
                    container.mux(pkt)
            for pkt in stream.encode():
                container.mux(pkt)
        temporary.replace(target)
        return hashlib.sha256(target.read_bytes()).hexdigest()
    finally:
        temporary.unlink(missing_ok=True)


def build_clip(scene: Scene, output: Path) -> dict:
    reference = background(scene)
    frames = np.stack([render(scene, index, reference) for index in range(FRAMES)])
    digest = hashlib.sha256(FORMAT)
    digest.update(frames.tobytes())
    if digest.hexdigest() != PINS[scene.id]:
        raise RuntimeError("fixture_version_or_digest_changed")

    mp4_path = output / f"{scene.id}.mp4"
    mp4_hash = encode_mp4(frames, mp4_path, FPS)
    ref_path = output / f"{scene.id}-ref.png"
    ok, png_bytes = cv2.imencode(".png", reference)
    if not ok:
        raise RuntimeError("reference_png_encode_failed")
    ref_path.write_bytes(png_bytes.tobytes())
    ref_hash = hashlib.sha256(png_bytes.tobytes()).hexdigest()
    return {
        "sourceId": scene.id,
        "camera": "demo-camera" if scene in (ACCEPTANCE, COVERED) else scene.id,
        "kind": "video",
        "split": scene.split,
        "condition": scene.condition,
        "seed": scene.seed,
        "width": WIDTH,
        "height": HEIGHT,
        "fps": FPS,
        "frames": FRAMES,
        "mediaPath": mp4_path.name,
        "mediaSha256": mp4_hash,
        "referencePath": ref_path.name,
        "referenceSha256": ref_hash,
        "rawSha256": digest.hexdigest(),
        "attribution": "Synthetic parking scene (CC0 / MIT)",
        "suggestedSpaces": calibration(scene),
        "annotations": [list(truth(scene, i)) for i in range(FRAMES)],
    }


def generate_catalog(output: Path) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    catalog_entries = [build_clip(scene, output) for scene in CATALOG.values()]
    catalog = {"version": 2, "sources": catalog_entries}
    (output / "catalog.json").write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
    return catalog


if __name__ == "__main__":
    output = ROOT / ".parking" / "fixtures"
    if output.resolve() != output:
        raise RuntimeError("invalid_fixture_directory")
    catalog = generate_catalog(output)
    print(f"Generated {len(catalog['sources'])} standard MP4 clips in {output.relative_to(ROOT)}")
