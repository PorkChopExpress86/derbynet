"""`tools/parity-django.sh` (#561): its server runs through tools/dev.sh on
the host's network, with each folder outside the checkout mounted at its
host path, unless DERBYNET_DEV_TOOLS says uv is at hand, as on parity.yml's
runner. A copy runs in a stand-in checkout whose `tools/dev.sh`, `uv`,
`curl` and `testing/docker/run-suite.sh` log their calls."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "parity-django.sh"

LOGGER = """#! /bin/bash
args="$*"
echo "NAME ${args//$'\\n'/ }" >> "$STUB_LOG"
"""
# A server answers only once runserver is up: answering sooner let the suite's
# line land ahead of the server's (#606). Without DERBYNET_DEV_TOOLS no uv
# line is logged, and the wait ends on the runserver in dev.sh's own line.
CURL = """#! /bin/bash
[ -z "${STUB_NO_SERVER:-}" ] || exit 1
until grep -q runserver "$STUB_LOG" || [ "$SECONDS" -ge 10 ]; do sleep 0.01; done
grep -q runserver "$STUB_LOG"
"""
SUITE = """#! /bin/bash
echo "run-suite.sh $* $DERBYNET_PARITY_URL $DERBYNET_PARITY_DIR" >> "$STUB_LOG"
"""


@pytest.fixture
def run(tmp_path):
    repo = tmp_path / "repo"
    tools = repo / "server" / "tools"
    tools.mkdir(parents=True)
    shutil.copy(SCRIPT, tools / "parity-django.sh")
    (repo / "testing" / "docker").mkdir(parents=True)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for path, text in [
        (tools / "dev.sh", LOGGER.replace("NAME", "dev.sh")),
        (bin_ / "uv", LOGGER.replace("NAME", "uv")),
        (bin_ / "curl", CURL),
        (repo / "testing" / "docker" / "run-suite.sh", SUITE),
    ]:
        path.write_text(text)
        path.chmod(0o755)
    log = tmp_path / "log"
    log.touch()

    def go(leg, dev_tools="", **env):
        result = subprocess.run(
            ["bash", str(tools / "parity-django.sh"), str(leg), "8765"],
            capture_output=True,
            text=True,
            env={
                "PATH": f"{bin_}:{os.environ['PATH']}",
                "STUB_LOG": str(log),
                "DERBYNET_DEV_TOOLS": dev_tools,
                **env,
            },
            timeout=60,
        )
        return result, log.read_text().splitlines()

    return go


def test_a_leg_outside_the_checkout_is_mounted_and_its_data_folder_with_it(
    run, tmp_path
):
    leg = tmp_path / "legs" / "django"
    result, calls = run(leg)

    assert result.returncode == 0, result.stderr
    assert calls[0].startswith(f"dev.sh --network host -v {leg}:{leg} bash -c ")
    assert calls[0].endswith(" serve 8765")
    assert calls[-1] == f"run-suite.sh parity http://127.0.0.1:8765 {leg}/suite"


def test_a_data_folder_outside_the_leg_is_mounted_too(run, tmp_path):
    leg, data = tmp_path / "legs" / "django", tmp_path / "data"
    result, calls = run(leg, DERBYNET_PARITY_DATA_DIR=str(data))

    assert result.returncode == 0, result.stderr
    assert calls[0].startswith(
        f"dev.sh --network host -v {leg}:{leg} -v {data}:{data} bash -c "
    )


def test_a_leg_inside_the_checkout_mounts_nothing(run, tmp_path):
    result, calls = run(tmp_path / "repo" / "server" / "var" / "leg")

    assert result.returncode == 0, result.stderr
    assert calls[0].startswith("dev.sh --network host bash -c ")


def test_where_uv_is_at_hand_it_runs_the_server_right_there(run, tmp_path):
    result, calls = run(tmp_path / "legs" / "django", dev_tools="1")

    assert result.returncode == 0, result.stderr
    assert calls[:2] == [
        "uv run python manage.py migrate --verbosity 0",
        "uv run python manage.py runserver 127.0.0.1:8765 --noreload",
    ]


def test_a_server_that_never_answers_stops_with_1_before_the_suite(run, tmp_path):
    leg = tmp_path / "legs" / "django"
    leg.mkdir(parents=True)
    (leg / "server.log").write_text("")
    result, calls = run(leg, STUB_NO_SERVER="1")

    assert result.returncode == 1
    assert "the server never answered on port 8765" in result.stderr
    assert not any(c.startswith("run-suite.sh") for c in calls)
