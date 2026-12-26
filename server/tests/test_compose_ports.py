"""The port of the pages' links to https (#873) is the port Docker Compose
publishes for the same DERBYNET_HTTPS_PORT: `compose_ports/record.sh` asked
Compose about each value of `compose_ports/values.py`, and `published.tsv`
holds what it took."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from derbynet.settings import _published_port
from tests.compose_ports.values import SEEDS, values

TABLE = Path(__file__).with_name("compose_ports") / "published.tsv"


def published() -> dict[str, str]:
    """What Compose publishes for each value it takes: a port, a range, or
    nothing where Docker picks the port."""
    lines = TABLE.read_text().removesuffix("\n").split("\n")[1:]
    return dict(line.split("\t") for line in lines)


def fixed(port: str) -> int:
    """The port the links should name: 443 where Compose publishes no port
    that stays the same."""
    return int(port) if port.isdigit() and int(port) else 443


def test_the_links_name_the_port_compose_publishes():
    table = published()
    swept = values()
    assert set(table) <= set(swept)
    # The ones Compose refuses start no server from its file.
    assert {seed for seed in SEEDS if seed not in table} == {"::1", "127.0.0.1"}
    asked = {value: _published_port(value, 443) for value in swept}
    assert {value: asked[value] for value in table} == {
        value: fixed(port) for value, port in table.items()
    }


def test_a_value_compose_refuses_gives_a_port_all_the_same():
    refused = set(values()) - set(published())
    assert refused
    assert [v for v in refused if not 1 <= _published_port(v, 443) <= 65535] == []


# `docker compose` for a few values: "wide" is a range, and "away" meets
# a fault that is not the value's.
DOCKER = """\
#!/bin/bash
[ "$2" != version ] || { echo 9.9.9; exit; }
case "$DERBYNET_HTTPS_PORT" in
  8443) echo '        published: "8443"' ;;
  wide) echo '        published: 8443-8450' ;;
  none) echo '        target: 443' ;;
  bad) echo 'invalid hostPort: bad' >&2; exit 1 ;;
  *) echo 'the daemon is away' >&2; exit 1 ;;
esac
"""


@pytest.mark.parametrize("fault", [False, True], ids=["", "fault"])
def test_record_writes_what_compose_takes_and_stops_at_another_fault(tmp_path, fault):
    """record.sh in a copy of its folders, with a stand-in docker."""
    asked = ["wide", "8443", "none", "bad"] + ["away"] * fault
    folder = tmp_path / "tests" / "compose_ports"
    folder.mkdir(parents=True)
    shutil.copy(TABLE.with_name("record.sh"), folder)
    (folder / "values.py").write_text(f"def values():\n    return {asked}\n")
    (folder / "published.tsv").write_text("before\n")
    for name, text in {"docker": DOCKER, "tools/dev.sh": '#!/bin/bash\n"$@"\n'}.items():
        tool = tmp_path / name
        tool.parent.mkdir(exist_ok=True)
        tool.write_text(text)
        tool.chmod(0o755)
    done = subprocess.run(
        [folder / "record.sh"],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )
    table = (folder / "published.tsv").read_text()
    if fault:
        assert done.returncode != 0
        assert "record.sh: away: the daemon is away" in done.stderr
        assert table == "before\n"
    else:
        assert done.returncode == 0, done.stderr
        assert table == (
            "# Docker Compose 9.9.9\n8443\t8443\nnone\t\nwide\t8443-8450\n"
        )
