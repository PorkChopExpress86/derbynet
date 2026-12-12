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


def _files(root: Path, pattern: str) -> list[Path]:
    """Each file under `root` that matches `pattern`, outside a virtualenv,
    node_modules and var/, where probes and scratch copies live."""
    return [
        path
        for path in sorted(root.rglob(pattern))
        if not {".venv", "node_modules", "var"} & set(path.relative_to(root).parts)
    ]


def test_the_scan_skips_what_no_commit_holds(tmp_path):
    for name in (".venv/a.sh", "node_modules/b.sh", "var/c.sh", "docker/d.sh"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("")
    assert _files(tmp_path, "*.sh") == [tmp_path / "docker/d.sh"]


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
            isinstance(e, ast.Starred)
            and ast.unparse(e.value).split(".")[-1] == "FRAME_CAP"
            for e in node.elts
        ):
            found.append(node.lineno)
    return found


def uncapped_shell(text: str) -> list[int]:
    """The line of each shell line outside a comment that runs `libx264`
    without `-maxrate` and `-bufsize`."""
    return [
        n
        for n, line in enumerate(text.splitlines(), 1)
        if "libx264" in line.split("#")[0]
        and not ("-maxrate" in line and "-bufsize" in line)
    ]


def test_an_uncapped_encode_is_found():
    source = """
FRAME_CAP = ["-maxrate", "1M", "-bufsize", "200k"]
capped = ["ffmpeg", "-c:v", "libx264", *FRAME_CAP, "-f", "flv", url]
bare = ["ffmpeg", "-c:v", "libx264", "-f", "flv", url]
by_hand = ("-c:v", "libx264", "-maxrate", "1M")
other = [*CAP, "libx264"]
nested = ["-c:v", "libx264", FRAME_CAP]
copy = ["ffmpeg", "-c", "copy", "-f", "flv", url]
qualified = ["-c:v", "libx264", *replay.FRAME_CAP]
"""
    assert uncapped(source) == [4, 5, 6, 7]


def test_an_uncapped_shell_encode_is_found():
    text = """\
publish=(ffmpeg -f lavfi -i testsrc2
         -t 3 -c:v libx264 -maxrate 1M -bufsize 200k -f flv)
bare=(ffmpeg -c:v libx264 -f flv)
half=(ffmpeg -c:v libx264 -maxrate 1M -f flv)
other_half=(ffmpeg -c:v libx264 -bufsize 200k -f flv)
# libx264 in a comment
ffmpeg -c copy -f flv "$url"
"""
    assert uncapped_shell(text) == [3, 4, 5]


def test_every_shell_x264_encode_caps_its_frames():
    """checks.sh's readme_media publish runs the image's ffmpeg over RTMP
    as #742's tests did, so it is capped by the same rule."""
    found = [
        f"{path.relative_to(SERVER)}:{line}"
        for path in _files(SERVER, "*.sh")
        for line in uncapped_shell(path.read_text())
    ]
    assert found == [], (
        "a shell x264 encode gives -maxrate and -bufsize on its libx264 line, "
        f"as FRAME_CAP does, so no frame reaches librtmp's short write: {found}"
    )


def test_every_x264_encode_caps_its_frames():
    found = [
        f"{path.relative_to(SERVER)}:{line}"
        for path in _files(SERVER, "*.py")
        for line in uncapped(path.read_text())
    ]
    assert found == [], (
        "an x264 encode in Python spreads FRAME_CAP "
        "(ui/tests/browser/test_replay_livestream.py) into its arguments, "
        f"so no frame reaches librtmp's short write: {found}"
    )
