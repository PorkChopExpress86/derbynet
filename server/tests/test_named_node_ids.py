"""conftest.py refuses a run in which a `-k` or `-m` deselected every test
a node id on the command line names, since the run's count then reads as
covering a test it never ran (#744 retro)."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[1]

TESTS = (
    "import pytest\n\n\n"
    "def test_a():\n    pass\n\n\n"
    "def test_b():\n    pass\n\n\n"
    "@pytest.mark.parametrize('case', ['one', 'two'])\n"
    "def test_p(case):\n    pass\n\n\n"
    "class TestC:\n    def test_m(self):\n        pass\n"
)


def run(tmp_path, *args):
    """pytest in tmp_path, which holds TESTS as test_x.py and test_y.py,
    with the root conftest loaded as a plugin, since a file outside server/
    loads none."""
    for name in ("test_x.py", "test_y.py"):
        (tmp_path / name).write_text(TESTS)
    env = {**os.environ, "PYTHONPATH": str(SERVER)}
    env["DJANGO_SETTINGS_MODULE"] = "derbynet.settings"
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "conftest", "-p", "no:cacheprovider"]
        + list(args),
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize("workers", [[], ["-n", "2"]], ids=["one-process", "xdist"])
def test_a_named_test_the_k_deselects_refuses_the_run(tmp_path, workers):
    done = run(
        tmp_path, *workers, "test_x.py::test_a", "test_x.py::test_b", "-k", "test_a"
    )
    assert done.returncode == pytest.ExitCode.USAGE_ERROR, done.stdout + done.stderr
    assert (
        "-k or -m deselected every test test_x.py::test_b names: drop the -k, or run "
        "the node ids in a run of their own (#744 retro)"
    ) in done.stdout + done.stderr


@pytest.mark.parametrize(
    "args",
    [
        ["test_x.py::test_a", "test_x.py::test_p", "-k", "test_a or one"],
        ["test_x.py::TestC", "test_x.py::test_a", "-k", "test_m or test_a"],
        ["test_x.py::test_p[two]", "test_x.py::TestC::test_m"],
        ["test_x.py", "-k", "test_a"],
    ],
    ids=["one-case-kept", "class-kept", "no-k", "a-file"],
)
def test_a_k_that_keeps_a_test_of_each_named_id_passes(tmp_path, args):
    done = run(tmp_path, *args)
    assert done.returncode == pytest.ExitCode.OK, done.stdout + done.stderr


def test_a_named_class_or_case_the_k_deselects_refuses_the_run(tmp_path):
    done = run(
        tmp_path, "test_x.py::TestC", "test_x.py::test_p[two]", "test_x.py::test_a",
        "-k", "test_a",
    )  # fmt: skip
    assert done.returncode == pytest.ExitCode.USAGE_ERROR, done.stdout + done.stderr
    assert (
        "every test test_x.py::TestC test_x.py::test_p[two] names"
        in done.stdout + done.stderr
    )


def test_a_test_the_k_keeps_in_another_file_selects_nothing_here(tmp_path):
    done = run(tmp_path, "test_x.py::test_a", "test_y.py::test_a", "-k", "test_x")
    assert done.returncode == pytest.ExitCode.USAGE_ERROR, done.stdout + done.stderr
    assert "every test test_y.py::test_a names" in done.stdout + done.stderr
