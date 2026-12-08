"""plan/tests/conftest.py makes `tools/pytest-under-load.sh --count N`
run each of plan/tests' unittest.TestCase methods N times: pytest-repeat
ran each once, and #633's hand-off ran 21 tests once with exit 0 (#640).
These tests copy the conftest beside a stand-in unittest file and run the
script on it."""

import os
import subprocess
from pathlib import Path

SERVER = Path(__file__).resolve().parents[1]
SCRIPT = SERVER / "tools" / "pytest-under-load.sh"
PLAN_CONFTEST = SERVER.parent / "plan" / "tests" / "conftest.py"

# Two unittest methods that each log their name and fail when their
# TestCase instance ran a test before, and a plain function and a plain
# class's method beside them.
UNITTEST_CASES = """\
import unittest
from pathlib import Path

LOG = Path(__file__).parent / "ran"


class Cases(unittest.TestCase):
    def check(self, name):
        assert not hasattr(self, "ran"), "an instance ran twice"
        self.ran = True
        with LOG.open("a") as log:
            log.write(name + "\\n")

    def test_a(self):
        self.check("a")

    def test_b(self):
        self.check("b")


def test_plain():
    pass


class TestPlain:
    def test_method(self):
        pass
"""


def run_under_count(tmp_path, cases, count):
    """Runs the script at --count `count` on `cases`, a test file beside a
    copy of plan/tests/conftest.py, and returns the result and the summary
    the script printed."""
    (tmp_path / "conftest.py").write_text(PLAN_CONFTEST.read_text())
    (tmp_path / "test_cases.py").write_text(cases)
    result = subprocess.run(
        [
            "bash",
            "-c",
            f"'{SCRIPT}' --loops 0 -p no:cacheprovider --count {count}"
            f" '{tmp_path}/test_cases.py' >out",
        ],
        capture_output=True,
        text=True,
        timeout=120,
        cwd=tmp_path,
        env={
            **os.environ,
            "DERBYNET_LOAD_RUN_DIR": str(tmp_path / "run"),
            "DERBYNET_LOAD_LOCK": str(tmp_path / "load.lock"),
        },
    )
    return result, (tmp_path / "out").read_text()


def test_count_repeats_each_unittest_method_in_a_row_in_fresh_instances(tmp_path):
    """Each unittest method runs --count times, its copies in a row, each in
    a TestCase instance of its own; the plain function and the plain
    class's method stay pytest-repeat's, which runs each 3 times."""
    result, summary = run_under_count(tmp_path, UNITTEST_CASES, 3)
    assert result.returncode == 0, summary + result.stderr
    assert "12 passed in" in summary
    assert (tmp_path / "ran").read_text().split() == ["a"] * 3 + ["b"] * 3


def test_a_repeat_that_fails_fails_the_run(tmp_path):
    """A method that fails on its second run fails the run, as a flake that
    strikes on one repeat of a flake ticket's run must."""
    cases = (
        "import unittest\n"
        "from pathlib import Path\n\n"
        "LOG = Path(__file__).parent / 'ran'\n\n\n"
        "class Cases(unittest.TestCase):\n"
        "    def test_second_run_fails(self):\n"
        "        with LOG.open('a') as log:\n"
        "            log.write('run\\n')\n"
        "        assert len(LOG.read_text().split()) != 2\n"
    )
    result, summary = run_under_count(tmp_path, cases, 3)
    assert result.returncode == 1, summary + result.stderr
    assert "1 failed, 2 passed in" in summary
