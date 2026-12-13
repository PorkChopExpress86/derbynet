""".github/browser-deps.sh copies mediamtx and ffmpeg from the images the
head's docker/dev/Dockerfile pins. ci-load.yml runs it on any head, one from
before the pins (#737) or before the Dockerfile (#224's 832e0ee6) too: there
it skips each binary with a notice, as those heads' shards ran before it.
server.yml's ui job passes `--require`, so a pin it cannot read fails the
job (PR 754's review).

The script runs here with stand-ins for sudo, uv, apt-get, docker,
mediamtx and ffmpeg, which write each call to a log."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / ".github" / "browser-deps.sh"
PINS = """\
COPY --from=bluenviron/mediamtx:1.22.1@sha256:aa \\
     /mediamtx /usr/local/bin/mediamtx
COPY --from=mwader/static-ffmpeg:9.1@sha256:bb \\
     /ffmpeg /usr/local/bin/ffmpeg
"""
UNPINNED = """\
FROM ubuntu:24.04
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /uvx /usr/local/bin/
"""
STANDINS = {
    # sudo runs its command, but not the mirror script, which edits /etc.
    "sudo": '[ "$1" != sh ] || exit 0\nexec "$@"',
    "uv": "",
    "apt-get": "",
    "docker": '[ "$1" != create ] || echo id1',
    "mediamtx": "echo a; echo b; echo mediamtx v1.22.1",
    "ffmpeg": "echo ffmpeg version 9.1",
}


def run(tmp_path, dockerfile, *args):
    """The script's exit code, its output, and the stand-ins' calls, run
    from a server/ folder whose docker/dev/Dockerfile holds `dockerfile`,
    or that has none when it is None."""
    bin_dir, server = tmp_path / "bin", tmp_path / "server"
    bin_dir.mkdir()
    server.mkdir()
    log = tmp_path / "calls"
    for name, body in STANDINS.items():
        path = bin_dir / name
        path.write_text(f'#!/bin/sh\necho "{name} $*" >>"{log}"\n{body}\n')
        path.chmod(0o755)
    if dockerfile is not None:
        (server / "docker" / "dev").mkdir(parents=True)
        (server / "docker" / "dev" / "Dockerfile").write_text(dockerfile)
    done = subprocess.run(
        ["bash", str(SCRIPT), *args],
        cwd=server,
        env={"PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=30,
    )
    # sudo runs first and writes it in every case.
    return done.returncode, done.stdout + done.stderr, log.read_text().splitlines()


@pytest.mark.parametrize("args", [(), ("--require",)], ids=["ci-load", "--require"])
def test_pinned_binaries_are_copied_from_their_images(tmp_path, args):
    code, out, calls = run(tmp_path, PINS, *args)
    assert code == 0, out
    assert [c for c in calls if c.startswith("docker create")] == [
        "docker create bluenviron/mediamtx:1.22.1@sha256:aa",
        "docker create mwader/static-ffmpeg:9.1@sha256:bb",
    ]
    assert "mediamtx v1.22.1" in out and "ffmpeg version 9.1" in out
    assert "apt-get install -y --no-install-recommends xvfb openbox" in calls


@pytest.mark.parametrize(
    "dockerfile", [UNPINNED, None], ids=["no pins", "no Dockerfile"]
)
def test_a_head_without_the_pins_skips_each_binary_with_a_notice(tmp_path, dockerfile):
    code, out, calls = run(tmp_path, dockerfile, "fonts-noto-core")
    assert code == 0, out
    assert not [c for c in calls if c.startswith("docker")]
    # Its notices alone: no grep error for a Dockerfile that is not there.
    assert out.splitlines() == [
        "browser-deps.sh: docker/dev/Dockerfile pins no mediamtx",
        "browser-deps.sh: mediamtx is left out at this head",
        "browser-deps.sh: docker/dev/Dockerfile pins no ffmpeg",
        "browser-deps.sh: ffmpeg is left out at this head",
    ]
    assert (
        "apt-get install -y --no-install-recommends xvfb openbox fonts-noto-core"
        in calls
    )


@pytest.mark.parametrize(
    "dockerfile", [UNPINNED, None], ids=["no pins", "no Dockerfile"]
)
def test_require_fails_a_head_without_the_pins(tmp_path, dockerfile):
    code, out, calls = run(tmp_path, dockerfile, "--require")
    assert code == 1
    assert "browser-deps.sh: docker/dev/Dockerfile pins no mediamtx" in out
    assert not [c for c in calls if c.startswith("docker")]
