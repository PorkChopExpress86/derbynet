"""The livestream's media service (#736) is one mediamtx, pinned by digest:
the README's compose file, server/docker/compose.yaml, server/compose.yaml
and the dev image, whose binary the browser tests run and CI's ui job
copies, all name the same image."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MEDIAMTX = re.compile(r"bluenviron/mediamtx:[\w.-]+@sha256:[0-9a-f]{64}")
FILES = (
    "README.md",
    "server/docker/compose.yaml",
    "server/compose.yaml",
    "server/docker/dev/Dockerfile",
)


def test_every_file_pins_the_same_mediamtx():
    found = {name: MEDIAMTX.findall((ROOT / name).read_text()) for name in FILES}
    # server/compose.yaml names it twice, for runserver and the image.
    assert {name: len(pins) for name, pins in found.items()} == {
        "README.md": 1,
        "server/docker/compose.yaml": 1,
        "server/compose.yaml": 2,
        "server/docker/dev/Dockerfile": 1,
    }, found
    assert len({pin for pins in found.values() for pin in pins}) == 1, found
