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
    for name, pins in found.items():
        assert len(pins) == 1, (name, pins)
    assert len({pins[0] for pins in found.values()}) == 1, found
