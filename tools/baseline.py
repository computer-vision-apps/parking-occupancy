"""Exercise the synthetic acceptance clips through standard MP4 decoding."""

from pathlib import Path
from tempfile import TemporaryDirectory

from backend.analysis import replay
from backend.media import decode_video_file
from backend.vision import STATES, ReferenceAdapter, Space, State
from tools.fixture import ACCEPTANCE, COVERED, FPS, ROOT, Scene, background, build_clip


def run(scene: Scene, folder: Path) -> tuple[list[dict[str, int]], list[tuple[int, tuple[State, ...]]]]:
    manifest = build_clip(scene, folder)
    decoded = decode_video_file(folder / manifest["mediaPath"])
    reference = background(scene)
    spaces = [Space.model_validate(space) for space in manifest["suggestedSpaces"]]
    reviewed = replay(decoded.frames, spaces, ReferenceAdapter(), fps=FPS, reference=reference)
    previous = None
    summaries, transitions = [], []
    for index, row in enumerate(reviewed.smooth):
        current = tuple(reading.state for reading in row.values())
        if current != previous:
            transitions.append((index, current))
        previous = current
        summaries.append({state.lower(): current.count(state) for state in STATES})
    return summaries, transitions


if __name__ == "__main__":
    output = ROOT / ".parking"
    output.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=output) as folder:
        baseline, transitions = run(ACCEPTANCE, Path(folder))
        covered, _ = run(COVERED, Path(folder))
        assert baseline[-1] == {"occupied": 1, "free": 1, "unknown": 1}
        assert covered[:35] == baseline[:35]
        assert all(summary["free"] == 0 and summary["unknown"] == 3 for summary in covered[35:])
        assert run(ACCEPTANCE, Path(folder))[1] == transitions
        print("Final:", baseline[-1], "Covered:", covered[-1])
        print("Deterministic transitions:", transitions)
