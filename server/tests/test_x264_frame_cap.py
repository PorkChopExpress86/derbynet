"""Every x264 encode in the server's Python caps its frames with
`FRAME_CAP` (#742 retro).

The dev image's ffmpeg, which CI copies too, ends an RTMP publish when a
frame lands in librtmp's short write, as `ffmpeg()` in
ui/tests/browser/test_replay_livestream.py says. Whether one lands there
depends on x264's threads, so #742's publish dropped on CI's runner and
passed every local run. `FRAME_CAP` keeps each frame out of reach, and a
file an encode writes may be published too, so each ffmpeg argument list
that holds `"libx264"` spreads `*FRAME_CAP`.
"""

import ast
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]


def uncapped(source: str) -> list[int]:
    """The line of each list or tuple that holds `"libx264"` and no
    `*FRAME_CAP`."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.List, ast.Tuple)):
            continue
        if not any(
            isinstance(e, ast.Constant) and e.value == "libx264" for e in node.elts
        ):
            continue
        if not any(
            isinstance(e, ast.Starred) and ast.unparse(e.value) == "FRAME_CAP"
            for e in node.elts
        ):
            found.append(node.lineno)
    return found


def test_an_uncapped_encode_is_found():
    source = """
FRAME_CAP = ["-maxrate", "1M", "-bufsize", "200k"]
capped = ["ffmpeg", "-c:v", "libx264", *FRAME_CAP, "-f", "flv", url]
bare = ["ffmpeg", "-c:v", "libx264", "-f", "flv", url]
by_hand = ("-c:v", "libx264", "-maxrate", "1M")
other = [*CAP, "libx264"]
nested = ["-c:v", "libx264", FRAME_CAP]
copy = ["ffmpeg", "-c", "copy", "-f", "flv", url]
"""
    assert uncapped(source) == [4, 5, 6, 7]


def test_every_x264_encode_caps_its_frames():
    found = [
        f"{path.relative_to(SERVER)}:{line}"
        for path in sorted(SERVER.rglob("*.py"))
        if not {".venv", "node_modules", "var"} & set(path.relative_to(SERVER).parts)
        for line in uncapped(path.read_text())
    ]
    assert found == [], (
        "an x264 encode in Python spreads FRAME_CAP "
        "(ui/tests/browser/test_replay_livestream.py) into its arguments, "
        f"so no frame reaches librtmp's short write: {found}"
    )
