"""conftest.py's FailedIds appends each failed test's node id to
DERBYNET_FAILED_IDS_FILE as it fails, which tools/pytest-under-load.sh
sets, so a run stopped before pytest's summary and junit still names them:
#653's stopped load run left its F and E results unnamed (#556 retro)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[1]


def start(tmp_path, test_file, failed_ids="failed-ids.txt", workers="2"):
    """pytest with xdist workers (`-n 2`) on `test_file` in tmp_path, with the root
    conftest loaded as a plugin, since a file outside server/ loads none.
    DERBYNET_FAILED_IDS_FILE is `failed_ids` in tmp_path, or unset for None."""
    (tmp_path / "test_x.py").write_text(test_file)
    env = {**os.environ, "PYTHONPATH": str(SERVER)}
    env["DJANGO_SETTINGS_MODULE"] = "derbynet.settings"
    if failed_ids:
        env["DERBYNET_FAILED_IDS_FILE"] = str(tmp_path / failed_ids)
    return subprocess.Popen(
        [sys.executable, "-m", "pytest", "-p", "conftest", "-p", "no:cacheprovider"]
        + ["-n", workers, "test_x.py"],
        cwd=tmp_path,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def test_each_failure_and_error_is_named_once(tmp_path):
    """A failure, a setup error and a teardown error, each once though
    xdist workers run them, and no passed test. A test the run starts sees no
    DERBYNET_FAILED_IDS_FILE, so a pytest it starts writes nothing there."""
    run = start(
        tmp_path,
        "import os\n\nimport pytest\n\n\n"
        "@pytest.fixture\ndef broken():\n    raise RuntimeError\n\n\n"
        "@pytest.fixture\ndef broken_after():\n    yield\n    raise RuntimeError\n\n\n"
        "def test_passes():\n    pass\n\n\n"
        "def test_fails():\n    assert False\n\n\n"
        "def test_setup_error(broken):\n    pass\n\n\n"
        "def test_teardown_error(broken_after):\n    pass\n\n\n"
        "def test_no_file_in_the_environment():\n"
        "    assert 'DERBYNET_FAILED_IDS_FILE' not in os.environ\n",
    )
    out, _ = run.communicate(timeout=120)
    assert run.returncode == 1, out
    assert sorted((tmp_path / "failed-ids.txt").read_text().splitlines()) == [
        "ERROR at setup test_x.py::test_setup_error",
        "ERROR at teardown test_x.py::test_teardown_error",
        "FAILED test_x.py::test_fails",
    ], out


def test_a_failure_is_named_before_the_run_ends(tmp_path):
    """The id is in the file while another test of the run still runs, so a
    run stopped then keeps it, as #653's did not. That test copies what it
    finds there, waiting up to `60 s` for it."""
    run = start(
        tmp_path,
        "import time\nfrom pathlib import Path\n\n\n"
        "def test_fails():\n    assert False\n\n\n"
        "def test_runs_on():\n"
        "    failed = Path(__file__).with_name('failed-ids.txt')\n"
        "    for _ in range(600):\n"
        "        if failed.exists() and 'test_fails' in failed.read_text():\n"
        "            break\n"
        "        time.sleep(0.1)\n"
        "    failed.with_name('seen').write_text(failed.read_text())\n",
    )
    out, _ = run.communicate(timeout=120)
    assert run.returncode == 1, out
    assert (tmp_path / "seen").read_text() == "FAILED test_x.py::test_fails\n", out


def test_a_run_without_the_variable_writes_nothing(tmp_path):
    """Without DERBYNET_FAILED_IDS_FILE a failure ends the run as before."""
    run = start(tmp_path, "def test_fails():\n    assert False\n", failed_ids=None)
    out, _ = run.communicate(timeout=120)
    assert run.returncode == 1, out
    assert "1 failed" in out and "INTERNALERROR" not in out, out
    assert not (tmp_path / "failed-ids.txt").exists()


@pytest.mark.parametrize("workers", ["0", "2"])
def test_a_file_it_cannot_write_leaves_the_outcome_alone(tmp_path, workers):
    """A diagnostic file in a folder that does not exist changes neither
    the run's exit status nor its counts, and is named once, not per
    failure (PR 704's review): the open raised INTERNALERROR, exit 3."""
    run = start(
        tmp_path,
        "def test_passes():\n    pass\n\n\n"
        "def test_fails():\n    assert False\n\n\n"
        "def test_fails_too():\n    assert False\n",
        failed_ids="missing/failed-ids.txt",
        workers=workers,
    )
    out, _ = run.communicate(timeout=120)
    assert run.returncode == 1, out
    assert "2 failed, 1 passed" in out and "INTERNALERROR" not in out, out
    assert out.count("FailedIds cannot write") == 1, out
