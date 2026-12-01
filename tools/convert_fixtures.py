"""Convert legacy .pkv synthetic clips into standard H.264 MP4 + JSON catalog."""

import hashlib
import json
import sys
from pathlib import Path

import cv2

from tools.fixture import CATALOG, PINS, ROOT, background, calibration, encode_mp4, load_clip, truth


def convert_directory(directory: Path) -> Path:
    entries = []
    for scene in CATALOG.values():
        pkv = directory / f"{scene.id}.pkv"
        if not pkv.is_file():
            continue
        raw_hash, frames = load_clip(pkv, PINS[scene.id])
        mp4 = directory / f"{scene.id}.mp4"
        mp4_hash = encode_mp4(frames, mp4)
        ref = background(scene)
        ref_path = directory / f"{scene.id}-ref.png"
        ok, buf = cv2.imencode(".png", ref)
        if not ok:
            raise RuntimeError("reference_png_encode_failed")
        ref_path.write_bytes(buf.tobytes())
        entries.append(
            {
                "sourceId": scene.id,
                "camera": "demo-camera" if scene.id in ("three-bay", "covered-feed") else scene.id,
                "kind": "video",
                "split": scene.split,
                "condition": scene.condition,
                "width": int(frames.shape[2]),
                "height": int(frames.shape[1]),
                "fps": 5,
                "frames": int(frames.shape[0]),
                "mediaPath": mp4.name,
                "mediaSha256": mp4_hash,
                "referencePath": ref_path.name,
                "referenceSha256": hashlib.sha256(buf.tobytes()).hexdigest(),
                "rawSha256": raw_hash,
                "attribution": "Synthetic parking scene (MIT)",
                "suggestedSpaces": calibration(scene),
                "annotations": [list(truth(scene, i)) for i in range(int(frames.shape[0]))],
            }
        )
    out = directory / "catalog.json"
    out.write_text(json.dumps({"version": 2, "sources": entries}, indent=2) + "\n", encoding="utf-8")
    return out


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / ".parking" / "fixtures"
    result = convert_directory(target)
    print(f"Converted fixtures catalog written to {result}")
