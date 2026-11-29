"""Create portable, visibly labeled previews of the two pinned acceptance clips."""

from pathlib import Path
from tempfile import NamedTemporaryFile

import cv2
import numpy as np

from backend.fixture import (
    ACCEPTANCE,
    BAYS,
    COVERED,
    FPS,
    HEIGHT,
    PINS,
    ROOT,
    WIDTH,
    Scene,
    corners,
    load_clip,
    truth,
)

COLORS = {"OCCUPIED": (110, 180, 255), "FREE": (210, 239, 130), "UNKNOWN": (245, 200, 217)}


def annotate(scene: Scene, index: int, pixels: np.ndarray) -> np.ndarray:
    frame = pixels.copy()
    for col, (bay, label) in enumerate(zip(BAYS, truth(scene, index))):
        points = corners(scene, col)
        left, top = points[0]
        cv2.polylines(frame, [np.asarray(points)], True, COLORS[label], 2, cv2.LINE_AA)
        cv2.rectangle(frame, (left - 7, top - 26), (left + 95, top - 6), (19, 25, 28), -1)
        cv2.putText(
            frame,
            f"{bay} {label}",
            (left - 3, top - 12),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.42,
            COLORS[label],
            1,
            cv2.LINE_AA,
        )
    cv2.putText(
        frame,
        f"CV-04 synthetic labels  {index / FPS:.1f} s",
        (11, HEIGHT - 10),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.46,
        (236, 239, 241),
        1,
        cv2.LINE_AA,
    )
    return frame


def export(scene: Scene, directory: Path) -> Path:
    _, frames = load_clip(directory / f"{scene.id}.pkv", PINS[scene.id])
    target = directory / f"{scene.id}-labeled.avi"
    with NamedTemporaryFile(dir=directory, suffix=".avi", delete=False) as handle:
        temporary = Path(handle.name)
    try:
        writer = cv2.VideoWriter(str(temporary), cv2.VideoWriter_fourcc(*"MJPG"), FPS, (WIDTH, HEIGHT))
        try:
            if not writer.isOpened():
                raise RuntimeError("demo_video_encoder_unavailable")
            for index, frame in enumerate(frames):
                writer.write(annotate(scene, index, frame))
        finally:
            writer.release()
        reader = cv2.VideoCapture(str(temporary))
        try:
            if not reader.isOpened() or int(reader.get(cv2.CAP_PROP_FRAME_COUNT)) != len(frames):
                raise RuntimeError("demo_video_frame_count_mismatch")
            if reader.get(cv2.CAP_PROP_FPS) != FPS or not reader.read()[0]:
                raise RuntimeError("demo_video_decode_failed")
        finally:
            reader.release()
        temporary.replace(target)
        return target
    finally:
        temporary.unlink(missing_ok=True)


if __name__ == "__main__":
    directory = ROOT / ".parking" / "fixtures"
    if directory.resolve() != directory:
        raise RuntimeError("invalid_fixture_directory")
    for scene in (ACCEPTANCE, COVERED):
        print(export(scene, directory).relative_to(ROOT))
