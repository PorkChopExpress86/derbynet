"""`tools/mutate.py` runs a mutant only where it shows something (#319
retro): its text occurs once, the tests it names run and none is
deselected, and no other run holds or has changed the file."""

import os
import re
import select
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests import outside_process
from tools.mutate import (
    counts,
    failed_in_helper,
    killed_by,
    main,
    paired,
    refusal,
    stopped_on_error,
)

TOOL = Path(__file__).resolve().parents[1] / "tools" / "mutate.py"
MODULE = "def bound(a, b):\n    return a < b\n\n\ndef twice():\n    return 1 + 1\n"
TESTS = """\
import os
import time

import pytest
from mod import bound


def test_the_bound():
    assert bound(1, 2)
    assert not bound(2, 2)


def test_other():
    assert True


@pytest.mark.skip
def test_skipped():
    assert bound(1, 2)


@pytest.fixture
def broken():
    raise RuntimeError("an environment problem")


def test_broken(broken):
    assert True


def test_waits():
    with open("started", "w") as started:
        started.write(str(os.getpid()))
    time.sleep(60)
"""
GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
# `git commit` would start maintenance, which works in the project after the
# commit has returned: its prune can take a work tree git is still adding (#864).
GIT += ["-c", "maintenance.auto=false"]
# The project has no ini file, so no Django settings.
TOOL_UNSET = ("DJANGO_SETTINGS_MODULE",)
DEV_TOOLS = "DERBYNET_DEV_TOOLS"


@pytest.fixture(autouse=True)
def in_the_dev_image(monkeypatch):
    """The tool runs only where the dev image's variable is set, and
    server.yml's `pytest` jobs run this file on the runner, without it
    (#850)."""
    monkeypatch.setenv(DEV_TOOLS, "1")


@pytest.fixture
def project(tmp_path):
    """A repository whose `mod.py` is committed, as the tool requires."""
    (tmp_path / "mod.py").write_text(MODULE)
    (tmp_path / "test_mod.py").write_text(TESTS)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run([*GIT, "add", "."], cwd=tmp_path, check=True)
    subprocess.run([*GIT, "commit", "-qm", "base"], cwd=tmp_path, check=True)
    yield tmp_path
    # A test that kills the tool leaves its pytest asleep in test_waits.
    if (started := tmp_path / "started").exists():
        try:
            os.kill(int(started.read_text()), signal.SIGKILL)
        except ProcessLookupError, ValueError:
            pass


def mutate(
    project,
    old,
    new,
    *pytest_args,
    expect="fail",
    wait=False,
    tool=(),
    file="mod.py",
    unset=(),
    env=None,
    program=TOOL,
):
    """The tool's run of a mutant, with `env` added to its environment and
    the names in `unset` taken out."""
    command = [sys.executable, str(program), "--file", file, "--old", old]
    command += ["--new", new, "--expect", expect, *tool]
    command += ["--", "-p", "no:cacheprovider", *pytest_args]
    # The project has no ini file, so no `addopts` and no Django settings.
    env = {k: v for k, v in os.environ.items() if k not in (*TOOL_UNSET, *unset)} | (
        env or {}
    )
    if wait:
        return subprocess.Popen(command, cwd=project, env=env, text=True)
    return subprocess.run(command, cwd=project, env=env, text=True, capture_output=True)


def test_a_killed_mutant_exits_0_and_the_file_is_restored(project):
    run = mutate(project, "a < b", "a <= b", "test_mod.py::test_the_bound")
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1].startswith("KILLED  mod.py")
    assert run.stdout.count("test session starts") == 1, "pytest's output once"
    assert (project / "mod.py").read_text() == MODULE


def test_the_verdict_comes_before_pytest_s_output_too(project):
    """#463's round kept `grep ... | head -6` of the tool's output, which held
    pytest's `E` lines and cut the verdict after them (#463 retro). Only the
    last line starts with the verdict, so #702's `grep -c '^KILLED'` of a
    round counts each mutant once, where it read 4 KILLED for 3 (#702
    retro)."""
    run = mutate(project, "a < b", "a <= b", "test_mod.py::test_the_bound")
    lines = run.stdout.splitlines()
    assert lines[0] == f"mutate.py: {lines[-1]}", run.stdout
    assert lines[-1].startswith("KILLED  mod.py")
    assert [line for line in lines if line.startswith("KILLED")] == [lines[-1]]


@pytest.mark.parametrize(
    "order, spared",
    [
        (
            ["test_other", "test_the_bound"],
            "1 passed with the mutant in: test_mod.py::test_other",
        ),
        (["test_the_bound", "test_other"], "1 not run after the first failure (-x)"),
    ],
)
def test_a_kill_names_the_tests_that_did_not_kill_it(project, order, spared):
    """#463's `true` mutant read KILLED on a run of `..F`, and the
    implementer and the reviewer nearly took each test it named for a kill
    (#463 retro)."""
    ids = [f"test_mod.py::{name}" for name in order]
    run = mutate(project, "a < b", "a <= b", *ids)
    assert run.returncode == 0, run.stdout + run.stderr
    last = run.stdout.splitlines()[-1]
    by = "by test_mod.py::test_the_bound"
    assert last == f"KILLED  mod.py: 'a < b' -> 'a <= b'  ({by}; {spared})"


def test_a_kill_under_q_names_no_unrun_count(project):
    """`-q` drops pytest's `collected N items` line, so no count of the tests
    `-x` left unrun can be read."""
    ids = ["test_mod.py::test_the_bound", "test_mod.py::test_other"]
    run = mutate(project, "a < b", "a <= b", "-q", *ids)
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1] == (
        "KILLED  mod.py: 'a < b' -> 'a <= b'  (by test_mod.py::test_the_bound)"
    )


def test_a_kill_by_its_only_test_names_no_other(project):
    run = mutate(project, "a < b", "a <= b", "test_mod.py::test_the_bound")
    assert run.stdout.splitlines()[-1] == (
        "KILLED  mod.py: 'a < b' -> 'a <= b'  (by test_mod.py::test_the_bound)"
    )


HELPER_TESTS = """\
from mod import bound


def check(a, b):
    assert bound(a, b)


def test_through_a_helper():
    check(1, 2)


def test_in_its_body():
    assert bound(1, 2)
"""


@pytest.mark.parametrize(
    ("new", "test", "note"),
    [
        (
            "a > b",
            "test_through_a_helper",
            "; failed in helper check at test_helper.py:5, not a test",
        ),
        ("a > b", "test_in_its_body", ""),
        # Raised in the code under test, called from the test's body.
        ("[][1]", "test_in_its_body", ""),
        (
            "[][1]",
            "test_through_a_helper",
            "; failed in helper check at test_helper.py:5, not a test",
        ),
    ],
)
def test_a_mutant_killed_in_a_helper_names_it(project, new, test, note):
    """#417's M3, M10 and M11 read KILLED, killed by join_at's check that a
    run still waited, not by the order assert they aimed at (#417 retro)."""
    (project / "test_helper.py").write_text(HELPER_TESTS)
    run = mutate(project, "a < b", new, f"test_helper.py::{test}")
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1] == (
        f"KILLED  mod.py: 'a < b' -> {new!r}  (by test_helper.py::{test}{note})"
    )


HELPERS = """\
import pytest


def check(a, b):
    assert a < b


def test_outer():
    def inner():
        assert False

    inner()


class TestKind:
    def test_method(self):
        assert False


AT_MODULE_LEVEL = 1
"""


def failures(*places, after=""):
    """pytest's output for one failure whose traceback passes `places`."""
    lines = [
        "=" * 10 + " test session starts " + "=" * 10,
        "",
        "=" * 10 + " FAILURES " + "=" * 10,
    ]
    lines += ["_" * 5 + " test_x " + "_" * 5]
    for place in places:
        lines += ["    code", ">   raise", f"{place}"]
    return "\n".join(lines) + "\n" + after


@pytest.mark.parametrize(
    ("output", "found"),
    [
        (
            failures("test_h.py:12: ", "test_h.py:5: AssertionError"),
            "failed in helper check at test_h.py:5, not a test",
        ),
        # A library or the code under test below the helper.
        (
            failures("test_h.py:5: in check", "/usr/lib/python3/x.py:9: TimeoutError"),
            "failed in helper check at test_h.py:5, not a test",
        ),
        (
            failures("test_h.py:5: in check", "helpers.py:2: ValueError"),
            "failed in helper check at test_h.py:5, not a test",
        ),
        (
            failures("test_h.py:5: in check", "conftest.py:2: AssertionError"),
            "failed in helper fixture at conftest.py:2, not a test",
        ),
        (failures("test_h.py:12: AssertionError"), ""),
        (
            failures("test_h.py:12: in test_outer", "test_h.py:10: AssertionError"),
            "failed in helper inner at test_h.py:10, not a test",
        ),
        (failures("test_h.py:17: AssertionError"), ""),
        (failures("test_h.py:20: AssertionError"), ""),
        (failures("test_gone.py:5: AssertionError"), ""),
        (failures("test_broken.py:1: AssertionError"), ""),
        (failures("helpers.py:2: ValueError"), ""),
        # A place after the section, such as a warning's, is no frame.
        (
            failures(
                "test_h.py:12: AssertionError",
                after="=" * 5
                + " warnings summary "
                + "=" * 5
                + "\ntest_h.py:5: Warn\n",
            ),
            "",
        ),
        (failures("test_h.py:5: AssertionError").replace(" FAILURES ", " ERRORS "), ""),
        ("test_h.py:5: AssertionError\n", ""),
    ],
    # Ids by case, not by the output, which a mutant of failures() changes
    # (mutate.py's run then finds no such node id).
    ids=[
        "helper",
        "library-below",
        "code-below",
        "conftest",
        "test-body",
        "nested",
        "method",
        "module-level",
        "missing-file",
        "unparsable",
        "no-test-file",
        "after-section",
        "errors-section",
        "no-section",
    ],
)
def test_failed_in_helper_names_the_test_side_function_that_raised(
    tmp_path, monkeypatch, output, found
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "test_h.py").write_text(HELPERS)
    (tmp_path / "conftest.py").write_text("def fixture():\n    assert False\n")
    (tmp_path / "test_broken.py").write_text("def check(:\n")
    (tmp_path / "helpers.py").write_text("def run():\n    raise ValueError\n")
    assert failed_in_helper(output) == found


def test_an_absolute_place_is_no_frame(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "test_h.py").write_text(HELPERS)
    assert failed_in_helper(failures(f"{tmp_path}/test_h.py:5: AssertionError")) == ""


def test_a_surviving_mutant_exits_1(project):
    run = mutate(project, "1 + 1", "2", "test_mod.py::test_the_bound")
    assert run.returncode == 1
    assert run.stdout.splitlines()[-1].startswith("SURVIVED")
    assert (project / "mod.py").read_text() == MODULE


def test_a_should_pass_mutant_that_passes_exits_0(project):
    run = mutate(project, "1 + 1", "2", "test_mod.py::test_the_bound", expect="pass")
    assert run.returncode == 0
    assert run.stdout.splitlines()[-1].startswith("PASSED")


def test_a_should_pass_mutant_that_fails_exits_1(project):
    run = mutate(
        project, "a < b", "a <= b", "test_mod.py::test_the_bound", expect="pass"
    )
    assert run.returncode == 1
    assert run.stdout.splitlines()[-1].startswith("BROKE")


@pytest.mark.parametrize(("old", "times"), [("a > b", 0), ("return", 2)])
def test_a_text_that_does_not_occur_once_is_refused(project, old, times):
    run = mutate(project, old, "x", "test_mod.py::test_the_bound")
    assert run.returncode == 2
    assert f"occurs {times} times" in run.stderr
    assert "passed" not in run.stdout, "no test runs"
    assert (project / "mod.py").read_text() == MODULE


def test_a_new_text_that_equals_the_old_is_refused(project):
    """A mutant whose edit changes nothing passes as a survivor: #324's m7
    sed was never shown to apply, and its pass stood as an equivalent
    mutant (#324 retro)."""
    run = mutate(project, "a < b", "a < b", "test_mod.py::test_the_bound")
    assert run.returncode == 2
    assert "--new is --old" in run.stderr
    assert "passed" not in run.stdout, "no test runs"


def test_a_k_that_deselects_a_test_is_refused(project):
    run = mutate(project, "a < b", "a <= b", "test_mod.py", "-k", "the_bound")
    assert run.returncode == 2
    assert run.stdout.splitlines()[-1].startswith("REFUSED")
    assert "deselected" in run.stdout.splitlines()[-1]


def test_a_deselected_run_names_the_size_case():
    """A browser test marked `sizes("desktop")` and named without its case
    deselects the phone one: #509's round named test_replay.py's tests
    bare, and the refusal named no fix it hadn't already made (#509 retro)."""
    why = refusal({"passed": 1, "deselected": 1})
    assert "path::test[desktop-chromium]" in why


def test_a_k_that_matches_nothing_is_refused(project):
    run = mutate(project, "a < b", "a <= b", "test_mod.py", "-k", "no_such_test")
    assert run.returncode == 2
    assert run.stdout.splitlines()[-1].startswith("REFUSED")


def test_a_run_whose_tests_all_skip_is_refused(project):
    run = mutate(project, "1 + 1", "2", "test_mod.py::test_skipped")
    assert run.returncode == 2
    assert "every one skipped" in run.stdout.splitlines()[-1]


def test_a_node_id_that_does_not_exist_is_an_error(project):
    run = mutate(project, "a < b", "a <= b", "test_mod.py::test_no_such")
    assert run.returncode == 2
    assert run.stdout.splitlines()[-1].startswith("ERROR")
    assert (project / "mod.py").read_text() == MODULE


def started(project, tool):
    """Waits until test_waits runs under the tool's mutant."""
    deadline = time.monotonic() + 30
    while not (project / "started").exists() or not (project / "started").read_text():
        assert time.monotonic() < deadline, "the test never started"
        assert tool.poll() is None
        time.sleep(0.05)
    assert "return 2" in (project / "mod.py").read_text(), "mutated while it runs"


@pytest.mark.parametrize(
    "signum", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP], ids=lambda s: s.name
)
def test_a_stopped_run_restores_the_file(project, signum):
    tool = mutate(project, "1 + 1", "2", "test_mod.py::test_waits", wait=True)
    started(project, tool)
    tool.send_signal(signum)
    assert tool.wait(timeout=30) == 128 + signum
    assert (project / "mod.py").read_text() == MODULE


def test_after_a_sigkill_the_next_run_is_refused(project, tmp_path_factory):
    """A SIGKILL leaves the mutant in the file, and no run may take it as
    the original. The killed run's guard copy stays in its own TMPDIR, the
    only folder this test leaves it in."""
    folder = tmp_path_factory.mktemp("tmp")
    tmpdir = {"TMPDIR": str(folder)}
    tool = mutate(
        project, "1 + 1", "2", "test_mod.py::test_waits", wait=True, env=tmpdir
    )
    started(project, tool)
    tool.kill()
    tool.wait(timeout=30)
    assert "return 2" in (project / "mod.py").read_text()
    left = list(folder.iterdir())
    assert [p.name.startswith("mutate-guard-") for p in left] == [True]
    run = mutate(project, "a < b", "a <= b", "test_mod.py::test_the_bound", env=tmpdir)
    assert run.returncode == 2
    assert "refused" in run.stderr
    (project / "started").unlink()
    run = mutate(project, "1 + 1", "2", "test_mod.py::test_the_bound", env=tmpdir)
    assert run.returncode == 2, "the leftover lock or mutant, whichever it meets"
    assert list(folder.iterdir()) == left, "a refused run removes its own copy"


def test_a_file_that_differs_from_the_index_is_refused(project):
    """A mutant a killed run left reads as the original, and a different
    mutant then reads as KILLED against it."""
    (project / "mod.py").write_text(MODULE.replace("a < b", "a > b"))
    run = mutate(project, "1 + 1", "2", "test_mod.py::test_the_bound")
    assert run.returncode == 2
    assert "differs from the index" in run.stderr
    assert "a > b" in (project / "mod.py").read_text(), "left as it was"


def test_a_staged_change_is_the_original(project):
    (project / "mod.py").write_text(MODULE.replace("1 + 1", "1 + 1 + 0"))
    subprocess.run([*GIT, "add", "mod.py"], cwd=project, check=True)
    run = mutate(project, "a < b", "a <= b", "test_mod.py::test_the_bound")
    assert run.returncode == 0, run.stdout + run.stderr
    assert "1 + 1 + 0" in (project / "mod.py").read_text()


def test_an_untracked_file_is_refused(project):
    (project / "mod.py").rename(project / "other.py")
    subprocess.run([*GIT, "rm", "-q", "--cached", "mod.py"], cwd=project, check=True)
    (project / "other.py").rename(project / "mod.py")
    run = mutate(project, "a < b", "a <= b", "test_mod.py::test_the_bound")
    assert run.returncode == 2
    assert "not tracked" in run.stderr


def test_a_file_that_is_not_utf_8_is_refused(project):
    (project / "latin.py").write_bytes(b"a = '\xe9'\n")
    subprocess.run([*GIT, "add", "latin.py"], cwd=project, check=True)
    run = mutate(project, "a", "b", "test_mod.py::test_other", file="latin.py")
    assert run.stderr == "mutate.py: refused: latin.py is not UTF-8\n"
    assert run.returncode == 2


def test_a_second_run_on_the_file_is_refused(project):
    first = mutate(project, "1 + 1", "2", "test_mod.py::test_waits", wait=True)
    started(project, first)
    second = mutate(project, "a < b", "a <= b", "test_mod.py::test_the_bound")
    assert second.returncode == 2
    assert "another run" in second.stderr
    first.send_signal(signal.SIGTERM)
    assert first.wait(timeout=30) == 128 + signal.SIGTERM
    assert (project / "mod.py").read_text() == MODULE
    again = mutate(project, "a < b", "a <= b", "test_mod.py::test_the_bound")
    assert again.returncode == 0, "the lock goes with its run"


def asked_for_the_image(run):
    """The run printed only the refusal that says why and what to run."""
    assert run.returncode == 2
    assert run.stdout == ""
    assert run.stderr.startswith("mutate.py: refused: DERBYNET_DEV_TOOLS, which")
    assert "a mutant's signal can end your desktop session" in run.stderr
    assert "`tools/dev.sh --git-write uv run python tools/mutate.py ...`" in run.stderr
    assert "exports the variable empty, first `unset DERBYNET_DEV_TOOLS`" in run.stderr
    assert run.stderr.count("\n") == 1


# A run in each mode of a mutant or more against test_leaves_a_mark, which
# leaves the file `ran`, with options of the tool's own.
MARKS = ["-p", "no:cacheprovider", "test_mod.py::test_leaves_a_mark"]
IN_MODE = {
    "--file": lambda project, drafts, *args, tool=(): mutate(
        project, "1 + 1", "1 + 2", *args, *MARKS, tool=tool
    ),
    "--listed": lambda project, drafts, *args, tool=(): listed(
        project, *args, *MARKS, tool=tool
    ),
    "--hand": lambda project, drafts, *args, tool=(): by_hand(
        project,
        drafts,
        f"file = 'mod.py'\ntests = {[*args, *MARKS]}\n"
        "[[mutant]]\nname = 'one more'\nold = '1 + 1'\nnew = '1 + 2'\n",
        tool=tool,
    ),
}


@pytest.fixture
def marked(project):
    """`project` with a test that kills each mode's mutants and leaves the
    file `ran` here, from a copy of the tree too."""
    commit(
        project,
        MODULE + PICK,
        f"""

def test_leaves_a_mark():
    open({str(project / "ran")!r}, "w").close()
    from mod import pick, twice
    assert twice() == 2
    assert [pick(a, b) for a, b in ((1, 1), (0, 1), (1, 0))] == [1, 0, 0]
""",
    )
    return project


@pytest.mark.parametrize(
    "leave",
    [lambda env: env.delenv(DEV_TOOLS), lambda env: env.setenv(DEV_TOOLS, "")],
    ids=["unset", "empty"],
)
@pytest.mark.parametrize(
    ("mode", "tool", "said"),
    [
        ("--file", (), "\nKILLED  mod.py: '1 + 1' -> '1 + 2'"),
        ("--listed", (), "\n6 listed: 6 KILLED"),
        ("--listed", ("--jobs", "2"), "\n6 listed: 6 KILLED"),
        ("--listed", ("--shard", "1/2"), "\n3 listed: 3 KILLED"),
        ("--hand", (), "all 1 mutants can run\n"),
        ("--hand", ("--jobs", "2"), "all 1 mutants can run\n"),
        ("--hand", ("--shard", "0/2"), "\n1 listed: 1 KILLED"),
    ],
    ids=["file", "listed", "listed-jobs", "listed-shard"]
    + ["hand", "hand-jobs", "hand-shard"],
)
def test_a_run_outside_the_dev_image_is_refused(
    marked, tmp_path_factory, monkeypatch, mode, tool, said, leave
):
    """A mutant's signal ended the owner's desktop session (#448), and the
    kill guard covers no `kill` a script under test runs. The same call runs
    its test once the variable is set."""
    before = (marked / "mod.py").read_bytes()
    with monkeypatch.context() as outside:
        leave(outside)
        run = IN_MODE[mode](marked, tmp_path_factory, tool=tool)
    asked_for_the_image(run)
    assert (marked / "mod.py").read_bytes() == before
    assert list((marked / ".git").glob("mutate-*")) == []
    assert not (marked / "ran").exists()
    run = IN_MODE[mode](marked, tmp_path_factory, tool=tool)
    assert run.returncode == 0, run.stdout + run.stderr
    assert said in run.stdout
    assert (marked / "ran").exists()


@pytest.mark.parametrize("mode", IN_MODE)
@pytest.mark.parametrize(
    ("spoil", "args", "inside"),
    [
        (lambda file, lock: lock.write_text("1"), [], "another run (pid 1) holds"),
        (
            lambda file, lock: file.write_text(MODULE + PICK + "\n"),
            [],
            "differs from the index",
        ),
        (lambda file, lock: None, ["-n", "2"], "xdist leaves the deselected count"),
    ],
    ids=["held", "edited", "xdist"],
)
def test_the_dev_image_is_asked_for_before_the_lock_the_index_and_xdist(
    marked, tmp_path_factory, monkeypatch, mode, spoil, args, inside
):
    """A run that took the lock, or read the file, before it asked would name
    the lock another run holds or the edit instead."""
    from tools.mutate import _lock_path

    file, lock = marked / "mod.py", _lock_path(marked / "mod.py")
    spoil(file, lock)
    before, held = file.read_bytes(), lock.exists()
    with monkeypatch.context() as outside:
        outside.delenv(DEV_TOOLS)
        run = IN_MODE[mode](marked, tmp_path_factory, *args)
    asked_for_the_image(run)
    assert lock.exists() == held
    run = IN_MODE[mode](marked, tmp_path_factory, *args)
    assert run.returncode == 2
    assert inside in run.stderr
    assert file.read_bytes() == before
    assert not (marked / "ran").exists()


def test_help_works_outside_the_dev_image(tmp_path, monkeypatch):
    monkeypatch.delenv(DEV_TOOLS)
    command = [sys.executable, str(TOOL), "--help"]
    run = subprocess.run(command, cwd=tmp_path, text=True, capture_output=True)
    assert run.returncode == 0, run.stderr
    assert run.stdout.startswith("usage: mutate.py ")
    assert run.stderr == ""


@pytest.mark.parametrize("workers", [["-n", "2"], ["-n2"], ["--numprocesses=2"]])
def test_xdist_is_refused(project, workers):
    """xdist's summary leaves out the deselected count."""
    run = mutate(project, "a < b", "a <= b", *workers, "test_mod.py", "-k", "bound")
    assert run.returncode == 2
    assert "xdist" in run.stderr
    assert (project / "mod.py").read_text() == MODULE


SPLIT_ID = ["test_mod.py::test_the_bound[--keep", "DIR]"]


@pytest.mark.parametrize(
    "arg", ["test_mod.py::test_the_bound]a[", "test_mod.py::test_the_bound[a]]["]
)
def test_brackets_out_of_order_are_refused(project, arg):
    """Equal counts of `[` and `]` don't pair them."""
    run = mutate(project, "a < b", "a <= b", arg)
    assert run.returncode == 2
    assert repr(arg) in run.stderr
    assert run.stdout == ""


@pytest.mark.parametrize(
    "arg", ["t.py::test", "t.py::test[a-b]", "t.py::test[a[0]]", "-k", "not slow"]
)
def test_a_whole_node_id_or_option_pairs(arg):
    assert paired(arg)


def test_a_node_id_split_at_a_space_is_refused(project):
    """#578's `$(cat nodeids.txt)` split `test[--keep DIR]` in two, and each
    of 11 listed mutants read ERROR on pytest's `file or directory not
    found: DIR]` (#578 retro)."""
    run = mutate(project, "a < b", "a <= b", *SPLIT_ID)
    assert run.returncode == 2
    assert "'test_mod.py::test_the_bound[--keep'" in run.stderr
    assert "'DIR]'" in run.stderr
    assert "mapfile" in run.stderr
    assert run.stdout == ""


@pytest.mark.parametrize("count", [["--count", "2"], ["--count=2"]])
def test_a_case_with_count_is_refused(project, count):
    """#695's `test[desktop-webkit-ring]` with `--count 3` read ERROR on
    pytest's `not found`: pytest-repeat renames the case `[...-1-3]`."""
    run = mutate(project, "a < b", "a <= b", "test_mod.py::test_the_bound[a]", *count)
    assert run.returncode == 2
    assert "'test_mod.py::test_the_bound[a]'" in run.stderr
    assert "--count" in run.stderr
    assert run.stdout == ""
    assert (project / "mod.py").read_text() == MODULE


def test_a_test_without_its_case_runs_with_count(project):
    run = mutate(
        project, "a < b", "a <= b", "test_mod.py::test_the_bound", "--count", "2"
    )
    assert run.returncode == 0, run.stderr
    assert run.stdout.splitlines()[-1].startswith("KILLED")


def test_a_case_without_count_is_not_refused_for_it(project):
    run = mutate(project, "a < b", "a <= b", "test_mod.py::test_the_bound[a]")
    assert "pytest-repeat" not in run.stderr


def test_listed_refuses_a_case_with_count(project):
    commit(project, MODULE + PICK, PICK_TESTS)
    run = listed(project, "test_mod.py::test_the_bound[a]", "--count", "2")
    assert run.returncode == 2
    assert "--count" in run.stderr
    assert run.stdout == ""


def test_listed_refuses_a_node_id_split_at_a_space(project):
    commit(project, MODULE + PICK, PICK_TESTS)
    run = listed(project, *SPLIT_ID)
    assert run.returncode == 2
    assert "'DIR]'" in run.stderr
    assert run.stdout == ""


def test_an_ini_that_starts_xdist_gives_no_result(project):
    (project / "pytest.ini").write_text("[pytest]\naddopts = -n 2\n")
    run = mutate(project, "a < b", "a <= b", "test_mod.py", "-k", "the_bound")
    assert run.returncode == 2
    assert run.stdout.splitlines()[-1].split()[0] in {"REFUSED", "ERROR"}


def test_a_run_with_an_error_and_no_failure_is_refused(project):
    run = mutate(
        project, "1 + 1", "2", "test_mod.py::test_other", "test_mod.py::test_broken"
    )
    assert run.returncode == 2
    assert run.stdout.splitlines()[-1].startswith("REFUSED")
    assert "error" in run.stdout.splitlines()[-1]
    # Only a kill names a test that killed it.
    assert "by an error in" not in run.stdout.splitlines()[-1]


def test_a_failure_beside_an_error_is_killed(project):
    run = mutate(
        project,
        "a < b",
        "a <= b",
        "test_mod.py::test_the_bound",
        "test_mod.py::test_broken",
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1].startswith("KILLED")


def test_a_killed_run_stops_at_its_first_failure(project):
    """#344's `--listed` rounds ran every test after the one that killed
    each mutant, and were stopped part-way (#344 retro)."""
    run = mutate(
        project,
        "a < b",
        "a <= b",
        "test_mod.py::test_the_bound",
        "test_mod.py::test_waits",
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "stopping after 1 failures" in run.stdout, run.stdout
    assert not (project / "started").exists(), "test_waits ran"


def test_an_error_before_the_failure_still_kills(project):
    """`-x` stops at the error, which shows nothing about the mutant, so
    the run goes again without it and reaches the failure."""
    run = mutate(
        project,
        "a < b",
        "a <= b",
        "test_mod.py::test_broken",
        "test_mod.py::test_the_bound",
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1].startswith("KILLED")


@pytest.mark.parametrize(
    ("found", "again"),
    [
        ({"error": 1}, True),
        ({"error": 1, "failed": 1}, False),
        ({"error": 1, "passed": 2}, True),
        ({"passed": 2}, False),
        ({"failed": 1}, False),
        ({}, False),
    ],
)
def test_only_a_run_stopped_on_an_error_with_no_failure_goes_again(found, again):
    """A KILLED or SURVIVED run, or a timed-out run with no summary line,
    takes no second run."""
    assert stopped_on_error(found) is again


def test_a_maxfail_given_wins_over_x(project):
    run = mutate(
        project,
        "a < b",
        "a <= b",
        "--maxfail=2",
        "test_mod.py::test_the_bound",
        "test_mod.py::test_other",
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "1 failed, 1 passed" in run.stdout, run.stdout


def test_a_run_past_its_bound_is_stopped(project):
    """pytest names the test's file and then starts test_waits, and the
    bound's clock starts there (AfterStart), so the bound comes after that
    output on a host of any speed. Under load pytest once started later than
    the bound and had printed nothing (#630); the conftest's sleep starts it
    that late in every run."""
    (project / "conftest.py").write_text("import time\n\ntime.sleep(3)\n")
    tool = wrapped(
        project,
        "subprocess.Popen = AfterStart",
        "single",
        "test_mod.py::test_waits",
        tool=("--timeout", "2"),
    )
    try:
        stdout, _ = tool.communicate(timeout=40)
    except subprocess.TimeoutExpired:
        tool.kill()
        tool.communicate()
        raise AssertionError("test_waits sleeps a minute") from None
    assert tool.returncode == 2
    assert stdout.splitlines()[-1].startswith("ERROR")
    assert "timed out" in stdout.splitlines()[-1]
    assert "test_mod.py" in stdout, "what pytest printed before the bound"
    assert (project / "mod.py").read_text() == MODULE


def test_the_counts_come_from_the_last_summary_line():
    """The tool merges stderr into the output, so a line can follow pytest's
    summary."""
    output = "1 failed, 2 passed in 0.5s\n1 passed, 3 deselected in 0.1s\nwarning\n"
    assert counts(output) == {"passed": 1, "deselected": 3}


# A test that loads the module only when it runs, as a test of a script it
# starts in a subprocess does: a module that no longer parses fails it, and
# no collection error says why.
LAZY_TESTS = """

def test_runs_lazily():
    import subprocess, sys
    load = "import mod; assert mod.bound(1, 2)"
    subprocess.run([sys.executable, "-c", load], check=True)
"""


def run_tool(project, name, old, new, *pytest_args):
    command = [sys.executable, str(TOOL), "--file", name, "--old", old, "--new", new]
    command += ["--", "-p", "no:cacheprovider", *pytest_args]
    env = {k: v for k, v in os.environ.items() if k not in TOOL_UNSET}
    return subprocess.run(command, cwd=project, env=env, text=True, capture_output=True)


def test_a_python_mutant_that_does_not_parse_is_refused(project):
    """#345's m28 lost a newline to `$(...)` and glued two lines, and its
    test failed on a file that no longer parsed, which read as KILLED
    (#345 retro)."""
    (project / "test_mod.py").write_text(TESTS + LAZY_TESTS)
    subprocess.run([*GIT, "commit", "-qam", "lazy"], cwd=project, check=True)
    run = mutate(project, "a < b", "a < b)", "test_mod.py::test_runs_lazily")
    assert run.returncode == 2, run.stdout + run.stderr
    assert "the mutant does not parse as Python (line 2" in run.stderr
    assert "build --old and --new from a file or a heredoc" in run.stderr
    assert "passed" not in run.stdout and "failed" not in run.stdout, "no test runs"
    assert (project / "mod.py").read_text() == MODULE


def test_a_mutant_that_reads_a_name_bound_nowhere_is_refused(project):
    """#553's count-sleeps mutant read `passes` and left out the line that
    bound it; its test failed on the NameError, and the round read KILLED
    (#553 retro)."""
    run = mutate(
        project,
        "return a < b",
        "return next(passes) < b",
        "test_mod.py::test_the_bound",
    )
    assert run.returncode == 2, run.stdout + run.stderr
    assert "the mutant reads passes, which the file binds nowhere" in run.stderr
    assert "passed" not in run.stdout and "failed" not in run.stdout, "no test runs"
    assert (project / "mod.py").read_text() == MODULE


@pytest.mark.parametrize(
    "new",
    [
        "return twice() < b",  # a def of the file
        "return len([a]) < b",  # a builtin
        "return (c := a) < b",  # bound by the mutant itself
        "return __name__ < str(b)",  # a module global Python sets
    ],
)
def test_a_mutant_that_reads_a_bound_name_runs(project, new):
    run = mutate(project, "return a < b", new, "test_mod.py::test_the_bound")
    assert "binds nowhere" not in run.stderr, run.stderr


def test_a_name_bound_nowhere_is_found_beside_imports(tmp_path):
    """A star import may bind any name, so it turns the check off; a named
    import does not."""
    from tools.mutate import _unbound

    saved = b"import os\n\ndef f(a):\n    return a < os.sep\n"
    assert _unbound(Path("m.py"), saved, saved.replace(b"a <", b"gone <")) == (
        "the mutant reads gone, which the file binds nowhere, so its test fails"
        " on a NameError, not an assert"
    )
    assert _unbound(Path("m.py"), saved, saved.replace(b"a <", b"f <")) is None
    named = b"from json import dumps\n" + saved
    assert _unbound(Path("m.py"), named, named.replace(b"a <", b"gone <"))
    star = b"from os import *\n" + saved
    assert _unbound(Path("m.py"), star, star.replace(b"a <", b"sep <")) is None
    # A name the file already read unbound is no new one.
    odd = saved + b"x = undefined_before\n"
    assert (
        _unbound(Path("m.py"), odd, odd.replace(b"a <", b"undefined_before <")) is None
    )


BINDS = """\
import os.path
from json import dumps as to_json
import collections as col


def f(arg, *rest, kw=1, **more):
    global G
    try:
        pass
    except ValueError as caught:
        pass
    match arg:
        case {"k": captured, **others}:
            pass
    return READ


class Kind:
    pass
"""


@pytest.mark.parametrize(
    "name",
    [
        "os",  # import a.b binds a
        "to_json",  # from ... import ... as
        "col",  # import ... as
        "G",  # global
        "arg",
        "rest",
        "kw",
        "more",
        "caught",  # except ... as
        "captured",  # a match capture
        "others",  # a mapping pattern's rest
        "f",  # a def
        "Kind",  # a class
        "__file__",
        "__name__",
        "__spec__",
        "__loader__",
        # Python sets these in a module, a class body or a method (PR #571's
        # review).
        "__cached__",
        "__path__",
        "__builtins__",
        "__annotations__",
        "__class__",
        "__module__",
        "__qualname__",
        "len",
    ],
)
def test_every_kind_of_binding_counts(name):
    """Each way Python binds a name, so a mutant that reads one runs."""
    from tools.mutate import _unbound

    saved = BINDS.encode()
    assert _unbound(Path("m.py"), saved, saved.replace(b"READ", b"0")) is None
    mutated = saved.replace(b"return READ", f"return {name}".encode())
    swapped = saved.replace(b"return READ", b"return 0")
    assert _unbound(Path("m.py"), swapped, mutated) is None


def test_an_import_binds_only_the_name_it_gives():
    """`import os.path` binds os, and `from json import dumps as to_json`
    binds to_json, not dumps."""
    from tools.mutate import _unbound

    saved = b"import os.path\nfrom json import dumps as to_json\n\nx = 0\n"
    assert _unbound(Path("m.py"), saved, saved.replace(b"x = 0", b"x = path"))
    assert _unbound(Path("m.py"), saved, saved.replace(b"x = 0", b"x = dumps"))


def test_a_file_that_is_no_python_is_not_read():
    from tools.mutate import _unbound

    saved = b"a = 1\n"
    assert _unbound(Path("notes.txt"), saved, b"a = nowhere\n") is None


def test_a_python_script_mutant_that_does_not_parse_is_refused(project):
    """A script with no extension whose shebang names Python, such as
    `plan/bin/affected-tests`, is Python too."""
    (project / "tool").write_text("#!/usr/bin/env python3\nif 1 < 2:\n    pass\n")
    subprocess.run([*GIT, "add", "tool"], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-qm", "tool"], cwd=project, check=True)
    run = run_tool(project, "tool", "1 < 2", "1 <", "test_mod.py::test_other")
    assert run.returncode == 2, run.stdout + run.stderr
    assert "does not parse as Python" in run.stderr


def test_a_mutant_of_a_file_that_is_no_python_or_never_parsed_runs(project):
    """The refusal is for a mutant that breaks Python in a Python file: a
    text file whose text parses as Python before the mutant and not after,
    and a `.py` file that did not parse before, still run."""
    for name, text in (("notes.txt", "a < b\n"), ("old.py", "print 'a < b'\n")):
        (project / name).write_text(text)
    subprocess.run([*GIT, "add", "notes.txt", "old.py"], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-qm", "files"], cwd=project, check=True)
    for name in ("notes.txt", "old.py"):
        run = run_tool(project, name, "a < b", "a <", "test_mod.py::test_other")
        assert run.returncode == 1, (name, run.stdout + run.stderr)
        assert run.stdout.splitlines()[-1].startswith("SURVIVED"), name


# --listed (#336 retro): every mutant tools/operand_mutants.py lists.
# Its literals sit on the left, so operand_mutants.py lists no `bound` rows:
# six mutants, two conditions and four operands.
PICK = """

def pick(a, b):
    if 0 < a and 0 < b:
        return 1
    return 0
"""
PICK_TESTS = """

def test_pick():
    from mod import pick
    assert pick(1, 1) == 1
    assert pick(0, 1) == 0
"""


def listed(project, *pytest_args, tool=(), wait=False):
    command = [sys.executable, str(TOOL), "--listed", "--base", "HEAD~1", *tool]
    command += ["--", "-p", "no:cacheprovider", *pytest_args]
    env = {k: v for k, v in os.environ.items() if k not in TOOL_UNSET}
    if wait:
        return subprocess.Popen(
            command, cwd=project, env=env, text=True, stdout=subprocess.PIPE
        )
    return subprocess.run(command, cwd=project, env=env, text=True, capture_output=True)


def rows(run):
    """The listed run's rows, without the pytest lines indented under them."""
    return [line for line in run.stdout.splitlines() if not line.startswith(" ")]


def commit(project, module, tests=""):
    (project / "mod.py").write_text(module)
    (project / "test_mod.py").write_text(TESTS + tests)
    subprocess.run([*GIT, "commit", "-qam", "change"], cwd=project, check=True)


def test_a_commit_starts_no_background_maintenance(project, tmp_path_factory):
    trace = tmp_path_factory.mktemp("trace") / "trace"
    subprocess.run(
        [*GIT, "commit", "-q", "--allow-empty", "-m", "empty"],
        cwd=project,
        env={**os.environ, "GIT_TRACE2": str(trace)},
        check=True,
    )
    # Each git process traces its command's name, a child of the commit too.
    assert re.findall(r"cmd_name (\S+)", trace.read_text()) == ["commit"]


def test_listed_runs_each_mutant_and_names_each_survivor(project):
    """`pick(1, 1)` and `pick(0, 1)` leave `0 < b` made true alive: no case
    has b at 0 or below."""
    commit(project, MODULE + PICK, PICK_TESTS)
    run = listed(project, "test_mod.py::test_pick")
    assert rows(run)[:6] == [
        "KILLED    mod.py:10  condition  0 < a and 0 < b  ->  True",
        "KILLED    mod.py:10  condition  0 < a and 0 < b  ->  False",
        "KILLED    mod.py:10  operand  0 < a  ->  True",
        "KILLED    mod.py:10  operand  0 < a  ->  False",
        "SURVIVED  mod.py:10  operand  0 < b  ->  True",
        "KILLED    mod.py:10  operand  0 < b  ->  False",
    ], run.stdout
    assert "6 listed: 5 KILLED, 1 SURVIVED, 0 REFUSED, 0 ERROR\n" in run.stdout
    assert (
        run.stdout.splitlines()[-1] == "  SURVIVED  mod.py:10  operand  0 < b  ->  True"
    )
    assert run.returncode == 1
    assert (project / "mod.py").read_text() == MODULE + PICK


def test_listed_names_the_test_and_error_under_each_killed_row(project):
    """#347's KILLED rows named no test: a kill by a bound or a flake read
    as one by the test's assert, and the row was rerun by hand (#347 retro).
    `pick(1, 1) == 1` fails each mutant that makes the condition false, and
    `pick(0, 1) == 0` each that makes it true."""
    commit(project, MODULE + PICK, PICK_TESTS)
    run = listed(project, "test_mod.py::test_pick")
    lines = run.stdout.splitlines()
    assert lines[:3] == [
        "KILLED    mod.py:10  condition  0 < a and 0 < b  ->  True",
        "    FAILED test_mod.py::test_pick - assert 1 == 0",
        "      > assert pick(0, 1) == 0",
    ], run.stdout
    assert lines[3:6] == [
        "KILLED    mod.py:10  condition  0 < a and 0 < b  ->  False",
        "    FAILED test_mod.py::test_pick - assert 0 == 1",
        "      > assert pick(1, 1) == 1",
    ], run.stdout
    survivor = lines.index("SURVIVED  mod.py:10  operand  0 < b  ->  True")
    assert not lines[survivor + 1].startswith(" "), run.stdout


def test_killed_by_reads_only_the_short_summary():
    """A captured log's `ERROR` line above the summary is no test."""
    output = (
        "ERROR    asyncio:base_events.py:1893 Exception in callback\n"
        "==================== short test summary info ====================\n"
        "FAILED t.py::test_a - assert 1 == 2\n"
        "ERROR t.py::test_b - RuntimeError: an environment problem\n"
        "=================== 1 failed, 1 error in 0.10s ===================\n"
    )
    assert killed_by(output) == [
        "FAILED t.py::test_a - assert 1 == 2",
        "ERROR t.py::test_b - RuntimeError: an environment problem",
    ]
    assert killed_by("1 failed in 0.1s\n") == []


def test_listed_exits_0_when_every_mutant_is_killed(project):
    commit(project, MODULE + PICK, PICK_TESTS + "    assert pick(1, 0) == 0\n")
    run = listed(project, "test_mod.py::test_pick")
    assert "6 listed: 6 KILLED" in run.stdout
    assert run.returncode == 0, run.stdout + run.stderr


def test_listed_refuses_a_text_twice_on_its_line(project):
    """A line mutant's text is placed by its line, and a line that holds it
    twice is left to a run by hand."""
    commit(project, MODULE + "\n\ndef low(a, b):\n    return min(a, b) + min(a, b)\n")
    run = listed(project, "test_mod.py::test_the_bound")
    assert run.stdout.splitlines()[0].startswith("REFUSED   mod.py:10  min"), run.stdout
    assert "not once on its line" in run.stdout.splitlines()[0]
    assert run.returncode == 2


STOP_SCRIPT = """

STOP = "if (window.streams < %d) stop();"


def stop_script(n):
    return STOP % n
"""


def test_listed_refuses_a_mutant_that_drops_a_placeholder(project):
    """#692's listing made the JavaScript condition `window.ring_streams <
    %d` in a test helper true and false; the helper's `%` raised a
    TypeError at import, and both read as ERROR with a traceback (#692
    retro)."""
    tests = "\n\ndef test_stop():\n    from mod import stop_script\n"
    tests += "    assert '< 2)' in stop_script(2)\n"
    commit(project, MODULE + STOP_SCRIPT, tests)
    run = listed(project, "test_mod.py::test_stop")
    rows = [r for r in run.stdout.splitlines() if r.startswith(("REFUSED", "ERROR"))]
    assert len(rows) == 2, run.stdout
    for row in rows:
        assert row.startswith("REFUSED   mod.py:9  condition"), row
        assert "`%` formats at line 13 take 0 arguments, where it took 1" in row, row
    assert "rootdir" not in run.stdout, "no test runs"
    assert run.returncode == 2
    assert (project / "mod.py").read_text() == MODULE + STOP_SCRIPT


def test_a_mutant_that_keeps_its_placeholder_runs(project):
    commit(project, MODULE + STOP_SCRIPT)
    run = mutate(project, "< %d)", "<= %d)", "test_mod.py::test_the_bound")
    assert "placeholder" not in run.stderr, run.stderr
    run = mutate(project, "< %d)", "< 2)", "test_mod.py::test_the_bound")
    assert run.returncode == 2, run.stdout + run.stderr
    assert "take 0 arguments, where it took 1" in run.stderr
    assert (project / "mod.py").read_text() == MODULE + STOP_SCRIPT


@pytest.mark.parametrize(
    ("saved", "old", "new", "takes"),
    [
        (b'S = "x < %d"\nS % 1\n', b"< %d", b"true", "take 0 arguments"),
        (b'"100%%%d" % 1\n', b"%d", b"1", "take 0"),  # after a literal %
        (b'"%*d" % (2, 1)\n', b"%*d", b"%d", "take 1"),  # a * is an argument too
        (b'"%d" % 1\n', b"%d", b"%", "no valid format"),
        (b'B = b"%d"\nB % 1\n', b"%d", b"1", "take 0"),  # a bytes format
    ],
)
def test_a_mutant_that_changes_a_format_s_arguments_is_named(saved, old, new, takes):
    from tools.mutate import _dropped_placeholder

    why = _dropped_placeholder(Path("m.py"), saved, saved.replace(old, new))
    assert why.startswith("the mutant makes the string `%` formats at line"), why
    assert f" {takes}" in why, why


# Each % that is no format, and each binding of no string, beside
# the format the mutant changes.
OTHER_MODS = b'X = f()\na, b = "xy"\nf() % 1\ny % 2\n5 % 2\n'


@pytest.mark.parametrize(
    ("saved", "old", "new"),
    [
        (b'URL = "a%2fb"\n', b"%2f", b"/"),  # never %-formatted
        (b'"%(n)d" % {"n": 1}\n', b"%(n)d", b"1"),  # a mapping takes any keys
        (b'"%d" % 1\n', b"%d", b"%i"),  # as many arguments
        (OTHER_MODS + b'S = "%d" + "x"\n', b'"%d" +', b'"1" +'),  # no % format
        (b'A = "%d" % 1\nB = "%s" % 2\n', b" % 1", b""),  # a % taken away
    ],
)
def test_a_mutant_that_keeps_a_format_s_arguments_is_not_named(saved, old, new):
    from tools.mutate import _dropped_placeholder

    mutated = saved.replace(old, new)
    assert mutated != saved
    assert _dropped_placeholder(Path("m.py"), saved, mutated) is None
    # A JavaScript file's `%d` is no Python format.
    assert _dropped_placeholder(Path("m.js"), b'"%d" % 1\n', b'"1" % 1\n') is None


def test_listed_refuses_a_diff_with_no_mutant(project):
    """A Markdown file's `min(a, b)` is prose, not a mutant, and a test
    file's own condition is no code under test."""
    (project / "notes.md").write_text("Take min(a, b).\n")
    subprocess.run([*GIT, "add", "notes.md"], cwd=project, check=True)
    test_if = "\n\ndef test_if():\n    if bound(1, 2):\n        pass\n"
    commit(project, MODULE + "\n\ndef three():\n    return 3\n", test_if)
    run = listed(project, "test_mod.py::test_the_bound")
    assert run.returncode == 2
    assert "no mutant listed" in run.stderr
    # The refusal names the next step (#367 retro).
    assert "Mutate each step the changed tests take by hand" in run.stderr
    # At the diff's own call site: #519's hand mutant of a shared helper
    # errored in other callers' fixtures (#519 retro).
    assert "at the diff's own call site rather than in a helper" in run.stderr
    # A kill beside a scratch delay was #545's only proof of its fix, which
    # every committed test let survive (#545 retro).
    assert "KILLED only by such a run of the committed tests" in run.stderr
    assert run.stdout == (
        "SKIPPED   notes.md: 2 not run, in no source file\n"
        "SKIPPED   test_mod.py: 2 not run, in a test file"
        " (name it with --file to mutate its helpers)\n"
        # The round ends in its tally line, as the Implement step's hand-off
        # reads it: #513's and #519's refusals printed none (#519 retro).
        "0 listed: none for the diff, so the round is hand mutants\n"
    )


def test_listed_names_the_mutants_outside_a_file_that_holds_none(project):
    """#581's --file test_docker_entrypoint.py round listed none, its diff
    parametrize data only, and was sent to hand mutants while entrypoint.sh's
    mutant ran only without --file (#581 retro)."""
    commit(project, MODULE + PICK, PICK_TESTS + "    assert pick(1, 0) == 0\n")
    run = listed(project, "test_mod.py::test_pick", tool=("--file", "test_mod.py"))
    assert run.returncode == 2
    assert "6 are listed outside it; run them in a round without --file" in run.stderr
    assert "hand" not in run.stderr
    assert run.stdout == "0 listed: none in --file, so the round runs without --file\n"


def test_listed_sends_a_file_with_none_to_hand_mutants_when_the_diff_has_none(project):
    """A Markdown file's `min(a, b)` and a test function's condition are no
    mutant outside --file either."""
    (project / "notes.md").write_text("Take min(a, b).\n")
    subprocess.run([*GIT, "add", "notes.md"], cwd=project, check=True)
    test_if = "\n\ndef test_if():\n    if bound(1, 2):\n        pass\n"
    commit(project, MODULE, test_if)
    run = listed(project, "test_mod.py::test_the_bound", tool=("--file", "test_mod.py"))
    assert run.returncode == 2
    assert "Mutate each step the changed tests take by hand" in run.stderr
    assert run.stdout.endswith(
        "0 listed: none for the diff, so the round is hand mutants\n"
    )


# A guard that lives in a test file, as #345's `root_execs` scanner does in
# tests/test_docker_checks.py, with the test that holds it. Its body reads
# the next line, so the loop made `while True` ends in an IndexError, not a
# hang that runs to --timeout.
GUARD_TESTS = """

def ends(lines, end):
    def test_from(end):
        while lines[end].endswith("\\\\"):
            end = lines.index(lines[end + 1], end + 1)
        return end

    return test_from(end)


def test_ends():
    if ends(["b"], 0) == 0:
        assert ends(["a \\\\", "b"], 0) == 1


class TestEnds:
    def test_in_a_class(self):
        if ends(["b"], 0) == 0:
            assert ends(["a \\\\", "b"], 0) == 1


@pytest.mark.parametrize(
    "x", [1 if len("b") == 1 else 2]
)
def test_decorated(x):
    assert x


async def test_async():
    if ends(["b"], 0) == 0:
        pass
"""


def test_listed_mutates_a_guard_in_a_test_file_named_by_file(project):
    """#345's scanner loop survived review's `break` mutant, and --listed
    would have skipped it, since every test file was skipped (#345 retro).
    Named by --file, a test file's helpers are mutated, a function nested
    in one too, whatever its name, and the conditions of its test functions
    and test methods still are not: an `async def` test's, and a decorator's
    (PR #364's review found both counted as helpers)."""
    commit(project, MODULE, GUARD_TESTS)
    run = listed(project, "test_mod.py::test_ends", tool=("--file", "test_mod.py"))
    assert rows(run)[1:3] == [
        'KILLED    test_mod.py:39  condition  lines[end].endswith("\\\\")  ->  True',
        'KILLED    test_mod.py:39  condition  lines[end].endswith("\\\\")  ->  False',
    ], run.stdout
    assert "SKIPPED   test_mod.py: 8 not run, in a test function" in rows(run)
    # The tally names them too: #494's report read the two counts as one.
    assert "; 8 skipped, not run" in run.stdout, run.stdout
    assert run.returncode == 0, run.stdout + run.stderr
    assert (project / "test_mod.py").read_text() == TESTS + GUARD_TESTS


def test_listed_skips_a_test_file_it_is_not_named(project):
    commit(project, MODULE + PICK, PICK_TESTS + GUARD_TESTS)
    run = listed(project, "test_mod.py::test_pick")
    assert (
        "SKIPPED   test_mod.py: 10 not run, in a test file"
        " (name it with --file to mutate its helpers)" in run.stdout
    ), run.stdout
    # No row names a mutant in it; a KILLED row's pytest line names its test.
    listed_rows = "\n".join(rows(run)).replace("SKIPPED   test_mod.py:", "")
    assert "test_mod.py:" not in listed_rows, run.stdout


def test_listed_takes_no_old_or_new(project):
    run = listed(project, "test_mod.py", tool=("--old", "a"))
    assert run.returncode == 2
    assert "--listed takes no --old" in run.stderr


@pytest.mark.parametrize(
    "signum", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP], ids=lambda s: s.name
)
def test_a_stopped_listed_run_restores_the_file_and_names_what_it_left(project, signum):
    commit(project, MODULE + PICK, PICK_TESTS)
    tool = listed(project, "test_mod.py::test_waits", wait=True)
    deadline = time.monotonic() + 30
    while not (project / "started").exists() or not (project / "started").read_text():
        assert time.monotonic() < deadline, "the test never started"
        assert tool.poll() is None
        time.sleep(0.05)
    assert "if True:" in (project / "mod.py").read_text(), "mutated while it runs"
    tool.send_signal(signum)
    out, _ = tool.communicate(timeout=30)
    assert tool.returncode == 128 + signum
    assert (project / "mod.py").read_text() == MODULE + PICK
    assert "STOPPED  6 of 6 not run:" in out
    assert out.count("  NOT RUN  mod.py:10") == 6
    run = listed(project, "test_mod.py::test_pick")
    assert run.returncode == 1, "no lock is left behind: " + run.stderr


def git_worktrees(project):
    return subprocess.run(
        ["git", "worktree", "list", "--porcelain"],
        cwd=project,
        capture_output=True,
        text=True,
    )


def listed_in(run):
    """The work trees one `git_worktrees()` listed. One that failed fails the
    test with git's message."""
    assert run.returncode == 0, f"git worktree list: {run.returncode}: {run.stderr}"
    return [
        Path(line[9:])
        for line in run.stdout.splitlines()
        if line.startswith("worktree ")
    ]


def worktrees(project):
    """The work trees git lists for the project, its own first."""
    return listed_in(git_worktrees(project))


def test_listed_jobs_print_what_one_run_prints_and_leave_no_copy(project):
    """#763's rounds ran their mutants one after another (#763 retro):
    three copies split them, and the rows come in the listing's order with
    the pytest lines under each, as in one run."""
    commit(project, MODULE + PICK, PICK_TESTS)
    alone = listed(project, "test_mod.py::test_pick")
    run = listed(project, "test_mod.py::test_pick", tool=("--jobs", "3"))
    assert run.stdout == alone.stdout, run.stderr
    assert run.returncode == alone.returncode == 1
    assert worktrees(project) == [project]
    assert (project / "mod.py").read_text() == MODULE + PICK


def test_listed_jobs_leave_every_other_worktree_linked(project, tmp_path_factory):
    """Inside tools/dev.sh's container no other worktree's path exists, and
    the first form's `git worktree prune` unlinked #764's worktree and four
    more (#763 retro). Here the other worktree's folder is moved away during
    the run, as it is missing there, and its link stays."""
    commit(project, MODULE + PICK, PICK_TESTS)
    other = tmp_path_factory.mktemp("other") / "tree"
    subprocess.run(
        ["git", "worktree", "add", "-q", "--detach", other], cwd=project, check=True
    )
    away = other.with_name("away")
    other.rename(away)
    run = listed(project, "test_mod.py::test_pick", tool=("--jobs", "2"))
    away.rename(other)
    assert "6 listed: 5 KILLED, 1 SURVIVED" in run.stdout, run.stderr
    assert other in worktrees(project)


def test_listed_jobs_make_a_copy_a_mutant_in_the_git_directory(project):
    """No more copies than mutants. The git directory is where tools/dev.sh
    mounts it on the host too, so a copy's link names a path both see."""
    commit(project, MODULE + PICK, PICK_TESTS)
    tool = listed(project, "test_mod.py::test_waits", tool=("--jobs", "9"), wait=True)
    copies = waiting_copies(project, tool, 6)
    tool.send_signal(signal.SIGTERM)
    tool.communicate(timeout=60)
    assert len(copies) == 6
    assert all(copy.parent.parent == project / ".git" for copy in copies), copies
    assert all(copy.parent.name.startswith("mutate-jobs-") for copy in copies)


def test_listed_jobs_run_the_tree_as_it_is_with_its_changes(project):
    """Each copy holds the work tree's changes from HEAD, staged or not, and
    its untracked files: an uncommitted test that reads `pick(1, 0)` from an
    untracked file kills the survivor, and a run of HEAD would not."""
    commit(project, MODULE + PICK, PICK_TESTS)
    (project / "case.py").write_text("CASE = (1, 0)\n")
    with (project / "test_mod.py").open("a") as tests:
        tests.write("\n\ndef test_b_at_0():\n    from case import CASE\n")
        tests.write("    from mod import pick\n    assert pick(*CASE) == 0\n")
    run = listed(
        project,
        "test_mod.py::test_pick",
        "test_mod.py::test_b_at_0",
        tool=("--jobs", "2"),
    )
    assert "6 listed: 6 KILLED, 0 SURVIVED, 0 REFUSED, 0 ERROR" in run.stdout, (
        run.stderr
    )
    assert run.returncode == 0
    assert worktrees(project) == [project]


def test_a_commit_while_the_copies_are_made_leaves_them_alike(
    project, monkeypatch, capsys
):
    """#818's commit landed while the copies were made: the later copy came from
    the new HEAD, and refused its mutants (the joint retro of #815 to #850).
    Here the commit takes `pick()` out of mod.py and untracked case.py away."""
    commit(project, MODULE + PICK, PICK_TESTS)
    (project / "case.py").write_text("CASE = (1, 0)\n")
    with (project / "test_mod.py").open("a") as tests:
        tests.write("    from case import CASE\n    assert pick(*CASE) == 0\n")
    from tools import mutate as tool

    monkeypatch.chdir(project)
    for name in TOOL_UNSET:
        monkeypatch.delenv(name, raising=False)
    copy, made = tool._copy, []

    def then_commit(source, target):
        copy(source, target)
        if not made:
            (project / "case.py").unlink()
            commit(project, MODULE)
        made.append(target)

    monkeypatch.setattr(tool, "_copy", then_commit)
    args = ["--listed", "--base", "HEAD~1", "--jobs", "2", "--"]
    args += ["-p", "no:cacheprovider", "test_mod.py::test_pick"]
    assert tool._main(args) == 0
    assert len(made) == 2
    assert "6 listed: 6 KILLED, 0 SURVIVED, 0 REFUSED" in capsys.readouterr().out


def test_listed_jobs_point_an_absolute_path_into_each_copy(project):
    """A test or a --file named by its path in the tree would run the tree,
    which holds no mutant: each mutant would read SURVIVED, or the copy
    would list the other file's mutants too."""
    (project / "other.py").write_text(
        "def other(a):\n    if 0 < a:\n        return 1\n    return 0\n"
    )
    subprocess.run(["git", "add", "other.py"], cwd=project, check=True)
    commit(project, MODULE + PICK, PICK_TESTS)
    run = listed(
        project,
        f"{project}/test_mod.py::test_pick",
        tool=("--jobs", "2", "--file", str(project / "mod.py")),
    )
    assert "6 listed: 5 KILLED, 1 SURVIVED, 0 REFUSED, 0 ERROR" in run.stdout, (
        run.stderr
    )


def waiting_copies(project, tool, count):
    """The run's copies, once test_waits runs in `count` of them. Its file is
    empty until it has written its pid. git exits with 128 where a work
    tree's `commondir` is empty (#857): list again until the deadline."""
    deadline = time.monotonic() + 30
    while True:
        run = git_worktrees(project)
        late = time.monotonic() >= deadline
        making = run.returncode == 128 and not late
        copies = [] if making else listed_in(run)[1:]
        started = [copy / "started" for copy in copies]
        pids = [file.read_text() for file in started if file.exists()]
        if len(list(filter(None, pids))) >= count:
            return copies
        assert not late, "the copies' tests never started"
        assert tool.poll() is None, run.stderr
        time.sleep(0.05)


def half_made(project):
    """A work tree whose `commondir` is there and empty, and that file. A
    listing exits with 128 while it is empty. The rest is as git makes it, so
    a prune leaves it."""
    copy = project / "ghost"
    subprocess.run(
        ["git", "worktree", "add", "-q", "--detach", copy], cwd=project, check=True
    )
    commondir = project / ".git" / "worktrees" / "ghost" / "commondir"
    commondir.write_text("")
    subprocess.run(
        ["git", "worktree", "prune", "--expire=now"], cwd=project, check=True
    )
    return copy, commondir


def test_waiting_copies_lists_again_while_git_makes_a_work_tree(project):
    """The work tree is half made until the loop asks whether the tool still
    runs. No real tool runs here."""
    copy, commondir = half_made(project)
    (copy / "started").write_text("1")
    asked = []

    def poll():
        asked.append(commondir.read_text())
        commondir.write_text("../..\n")

    assert waiting_copies(project, SimpleNamespace(poll=poll), 1) == [copy]
    assert asked == [""]


def test_a_work_tree_that_stays_half_made_fails_with_gits_message(project, monkeypatch):
    """The loop lists again until its deadline, which the clock here passes once
    the loop has asked for the tool. A single listing fails at once, and so
    does the loop when the tool has died."""
    half_made(project)
    asked = []
    monkeypatch.setattr(time, "monotonic", lambda: 31 * len(asked))
    tool = SimpleNamespace(poll=lambda: asked.append(1))
    said = "git worktree list: 128: fatal: .*ghost/commondir"
    with pytest.raises(AssertionError, match=said):
        waiting_copies(project, tool, 1)
    assert asked == [1]
    monkeypatch.setattr(time, "sleep", lambda _: pytest.fail("it lists again"))
    with pytest.raises(AssertionError, match=said):
        worktrees(project)
    with pytest.raises(AssertionError, match="fatal: .*ghost/commondir"):
        waiting_copies(project, SimpleNamespace(poll=lambda: 1), 1)


def test_waiting_copies_fails_at_once_on_another_exit_of_git(
    project, monkeypatch, tmp_path_factory
):
    git = tmp_path_factory.mktemp("bin") / "git"
    git.write_text("#!/bin/sh\necho no such thing >&2\nexit 129\n")
    git.chmod(0o755)
    monkeypatch.setenv("PATH", str(git.parent), prepend=os.pathsep)
    tool = SimpleNamespace(poll=lambda: pytest.fail("it lists again"))
    with pytest.raises(AssertionError, match="list: 129: no such thing"):
        waiting_copies(project, tool, 1)


def test_a_stopped_listed_jobs_run_removes_its_copies_and_names_what_it_left(project):
    commit(project, MODULE + PICK, PICK_TESTS)
    tool = listed(project, "test_mod.py::test_waits", tool=("--jobs", "2"), wait=True)
    copies = waiting_copies(project, tool, 2)
    assert len(copies) == 2
    # The copies hold the mutants, and the tree is never written.
    assert (project / "mod.py").read_text() == MODULE + PICK
    tool.send_signal(signal.SIGTERM)
    out, _ = tool.communicate(timeout=60)
    assert tool.returncode == 128 + signal.SIGTERM
    assert "STOPPED  6 of 6 not run:" in out
    assert out.count("  NOT RUN  mod.py:10") == 6
    assert worktrees(project) == [project]
    assert not any(copy.exists() for copy in copies)
    assert (project / "mod.py").read_text() == MODULE + PICK


@pytest.mark.parametrize(
    ("argv", "why"),
    [
        (["--listed", "--old", "a"], "--listed takes no --old"),
        (["--listed", "--new", "a"], "--listed takes no --old, --new"),
        (["--listed", "--expect", "pass"], "or --expect"),
        (["--old", "a", "--new", "b"], "give one --file"),
        (["--file", "m.py", "--new", "b"], "give one --file"),
        (["--file", "m.py", "--old", "a"], "give one --file"),
        (["--file", "m.py", "--file", "n.py", "--old", "a", "--new", "b"], "give one"),
        (
            ["--file", "m.py", "--old", "a", "--new", "b", "--jobs", "2"],
            "--jobs is for",
        ),
        (["--listed", "--jobs", "0"], "--jobs takes a count of 1 or more"),
        (["--listed", "--check"], "--check is for --hand"),
        (["--hand", "h.toml"], "--hand takes no --listed, --file or tests"),
        (["--hand", "h.toml", "--old", "a"], "--hand takes no --old"),
    ],
)
def test_a_mode_given_the_other_modes_arguments_is_a_usage_error(argv, why, capsys):
    with pytest.raises(SystemExit) as stopped:
        main([*argv, "--", "test_mod.py"])
    assert stopped.value.code == 2
    assert why in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv", "why"),
    [
        (["--hand", "h.toml", "--listed"], "--hand takes no --listed, --file"),
        (["--hand", "h.toml", "--file", "m.py"], "--hand takes no --listed, --file"),
        (["--listed"], "name the tests after --"),
        (["--file", "m.py", "--old", "a", "--new", "b"], "name the tests after --"),
    ],
)
def test_a_mode_with_no_test_named_is_a_usage_error_but_for_hand(argv, why, capsys):
    with pytest.raises(SystemExit) as stopped:
        main(argv)
    assert stopped.value.code == 2
    assert why in capsys.readouterr().err


def by_pick_and_other():
    """A --hand file for PICK, its middle mutant against tests of its own and
    its texts on more lines than one."""
    return """\
file = "mod.py"
tests = ["-p", "no:cacheprovider", "test_mod.py::test_pick"]

[[mutant]]
name = "a's\\nbound"
old = '0 < a and'
new = '1 < a and'

[[mutant]]
name = "one more"
old = '''
def twice():
    return 1 + 1
'''
new = '''
def twice():
    return 1 + 2
'''
tests = ["-p", "no:cacheprovider", "test_mod.py::test_other"]

[[mutant]]
name = "b's bound"
old = '0 < b:'
new = '1 < b:'
"""


def by_hand(project, tmp_path_factory, text, tool=(), wait=False):
    """The tool's run of the mutants `text` gives, from a file outside the
    tree, as a ticket's drafts folder is."""
    given = tmp_path_factory.mktemp("drafts") / "hand.toml"
    given.write_text(text)
    command = [sys.executable, str(TOOL), "--hand", str(given), *tool]
    env = {k: v for k, v in os.environ.items() if k not in TOOL_UNSET}
    if wait:
        return subprocess.Popen(
            command, cwd=project, env=env, text=True, stdout=subprocess.PIPE
        )
    return subprocess.run(command, cwd=project, env=env, text=True, capture_output=True)


@pytest.mark.parametrize("tool", [(), ("--jobs", "2")])
def test_hand_runs_each_mutant_of_its_file_against_its_own_tests(
    project, tmp_path_factory, tool
):
    """#825 gave each hand mutant a call and a container of its own (#825
    retro). `pick(1, 1)` kills each bound, and test_other reads no `twice()`."""
    commit(project, MODULE + PICK, PICK_TESTS)
    run = by_hand(project, tmp_path_factory, by_pick_and_other(), tool)
    assert run.stdout.splitlines() == [
        "all 3 mutants can run",
        "KILLED    mod.py:10  a's bound  0 < a and  ->  1 < a and",
        "    FAILED test_mod.py::test_pick - assert 0 == 1",
        "      > assert pick(1, 1) == 1",
        "SURVIVED  mod.py:5  one more  def twice(): return 1 + 1  ->"
        "  def twice():     return 1 + 2 ",
        "KILLED    mod.py:10  b's bound  0 < b:  ->  1 < b:",
        "    FAILED test_mod.py::test_pick - assert 0 == 1",
        "      > assert pick(1, 1) == 1",
        "3 listed: 2 KILLED, 1 SURVIVED, 0 REFUSED, 0 ERROR",
        "  SURVIVED  mod.py:5  one more  def twice(): return 1 + 1  ->"
        "  def twice():     return 1 + 2 ",
    ], run.stderr
    assert run.returncode == 1
    assert (project / "mod.py").read_text() == MODULE + PICK
    assert worktrees(project) == [project]


@pytest.mark.parametrize("ci", [False, True])
def test_a_killed_row_gives_the_assert_that_failed_and_its_message_once_whole(
    project, tmp_path_factory, monkeypatch, ci
):
    """pytest cuts the summary line at the terminal's width, so #845's and
    #846's rounds ran each mutant again alone to read which assert had failed
    (the joint retro of #815 to #850). With CI set it cuts nothing."""
    monkeypatch.delenv("BUILD_NUMBER", raising=False)
    monkeypatch.delenv("CI", raising=False)
    if ci:
        monkeypatch.setenv("CI", "true")
    message = "a message that runs on " * 5 + "end"
    tests = f"""

def test_pick():
    from mod import pick
    first = pick(1, 1)
    assert first == 1, "{message}"
"""
    commit(project, MODULE + PICK, tests)
    text = by_pick_and_other().split("[[mutant]]")
    run = by_hand(project, tmp_path_factory, "[[mutant]]".join(text[:2]))
    lines = run.stdout.splitlines()
    assert lines[2].startswith("    FAILED test_mod.py::test_pick - AssertionError: a")
    assert lines[2].endswith("end" if ci else "...")
    assert lines[3] == f'      > assert first == 1, "{message}"'
    assert lines[4:-1] == ([] if ci else [f"      E AssertionError: {message}"])
    assert lines[-1] == "1 listed: 1 KILLED, 0 SURVIVED, 0 REFUSED, 0 ERROR"


def test_a_row_s_line_has_a_length_of_its_own():
    """A message can hold a whole page, and with CI set pytest cuts none."""
    from tools.mutate import ROW_WIDTH, short

    assert short("a" * ROW_WIDTH) == "a" * ROW_WIDTH
    assert short("a" * (ROW_WIDTH + 1)) == "a" * (ROW_WIDTH - 3) + "..."


def test_an_output_with_no_failure_section_names_no_statement():
    """A fixture's error, or a run under `--tb=no`."""
    from tools.mutate import failed_statement

    assert failed_statement("> not a failure\nE  nor an error\n") == []


@pytest.mark.parametrize("tool", [("--check",), ("--check", "--jobs", "2")])
def test_hand_check_reads_the_file_and_runs_nothing(project, tmp_path_factory, tool):
    """#842 waited for a turn at the lock to learn that a mutant did not parse
    (the joint retro of #815 to #850)."""
    commit(project, MODULE + PICK, PICK_TESTS)
    run = by_hand(project, tmp_path_factory, by_pick_and_other(), tool)
    assert run.stdout == (
        "all 3 mutants can run, where the tests each names exist: --check"
        " collected no test and ran no mutant\n"
    ), run.stderr
    assert run.returncode == 0
    odd = by_pick_and_other().replace("'1 < b:'", "'1 <'")
    run = by_hand(project, tmp_path_factory, odd, tool)
    assert "mutant 3 (b's bound): " in run.stderr
    assert "1 of 3 mutants cannot run, so none ran" in run.stderr
    assert run.stdout == ""
    assert run.returncode == 2


def test_hand_exits_0_when_every_mutant_is_killed(project, tmp_path_factory):
    """From a folder below the tree's top, as server/ is."""
    commit(project, MODULE + PICK, PICK_TESTS)
    (project / "sub").mkdir()
    (project / "sub" / "kept.py").touch()
    below = (
        by_pick_and_other()
        .replace("test_mod.py", "../test_mod.py")
        .replace('"mod.py"', '"../mod.py"')
    )
    first, _, _, last = below.split("[[mutant]]")
    run = by_hand(
        project / "sub", tmp_path_factory, f"{first}[[mutant]]{last}", ("--jobs", "2")
    )
    assert "1 listed: 1 KILLED, 0 SURVIVED" in run.stdout, run.stdout + run.stderr
    assert run.returncode == 0


@pytest.mark.parametrize(
    ("given", "why"),
    [
        ("old = 'a < b'\nnew = 'a < b'", "new is old"),
        ("old = 'return'\nnew = 'x'", "old occurs 2 times in mod.py"),
        ("old = 'absent'\nnew = 'x'", "old occurs 0 times in mod.py"),
        ("old = ''\nnew = 'x'", "times in mod.py; it must occur once"),
        ("old = 'a < b'\nnew = 'a <'", "does not parse"),
        ("old = 'a < b'\nnew = 'c'", "reads c"),
        ("old = 'a < b'", "it needs new, a string"),
        ("old = 'a < b'\nnew = 1", "it needs new, a string"),
        ("old = 'a < b'\nnew = 'b'\nexpected = 'pass'", "no such key: expected"),
        ("old = 'a < b'\nnew = 'b'\nexpect = 'maybe'", "expect is 'fail', as"),
        ("old = 'a'\nnew = 'b'\nfile = 'latin.py'", "latin.py is not UTF-8"),
        ("old = 'a'\nnew = 'b'\nfile = 'edited.py'", "edited.py differs from the"),
        ("old = 'a < b'\nnew = 'b'\ntests = []", "it needs tests, a list"),
        ("old = 'a < b'\nnew = 'b'\ntests = 't.py'", "it needs tests, a list"),
        ("old = 'a < b'\nnew = 'b'\ntests = [1]", "it needs tests, a list"),
        ("old = 'a < b'\nnew = 'b'\ntests = ['/t.py']", "/t.py is absolute"),
        ("old = 'a < b'\nnew = 'b'\nfile = '/mod.py'", "/mod.py is absolute"),
        ("old = 'a < b'\nnew = 'b'\ntests = ['-n', '2']", "xdist leaves"),
        ("old = 'a < b'\nnew = 'b'\ntests = ['t[a', 'b]']", "split at a space"),
        ("old = 'a < b'\nnew = 'b'\nfile = 'no.py'", "no.py is no file of this"),
        ("old = 'a < b'\nnew = 'b'\nfile = '../out.py'", "../out.py is no file of"),
        ("old = 'a < b'\nnew = 'b'\nfile = 'new.py'", "new.py is not tracked"),
    ],
)
def test_hand_names_every_mutant_that_cannot_run_before_the_first_run(
    project, tmp_path_factory, given, why
):
    """#724's hand mutants waited for the load lock, and then some of them
    were refused (#724 retro). The mutant named "fine" can run, and the
    others cannot."""
    (project / "new.py").write_text("a < b\n")
    (project.parent / "out.py").write_text("a < b\n")
    ran = project / "ran"
    (project / "latin.py").write_bytes(b"a = '\xe9'\n")
    (project / "edited.py").write_text("c = 1\n")
    subprocess.run([*GIT, "add", "latin.py", "edited.py"], cwd=project, check=True)
    commit(project, MODULE, f"\n\ndef test_runs():\n    open({str(ran)!r}, 'w')\n")
    (project / "edited.py").write_text("a = 1\n")
    run = by_hand(
        project,
        tmp_path_factory,
        "file = 'mod.py'\ntests = ['test_mod.py::test_runs']\n"
        "[[mutant]]\nname = 'fine'\nold = '1 + 1'\nnew = '2 + 2'\n"
        f"[[mutant]]\nname = 'odd'\n{given}\n"
        "[[mutant]]\nname = 'last'\nold = 'nowhere'\nnew = 'x'\n",
    )
    lines = run.stderr.splitlines()
    assert len(lines) == 3, run.stderr
    assert "hand.toml: mutant 2 (odd): " in lines[0]
    assert why in lines[0]
    assert "mutant 3 (last): old occurs 0 times" in lines[1]
    assert lines[2] == "mutate.py: 2 of 3 mutants cannot run, so none ran"
    assert run.stdout == ""
    assert run.returncode == 2
    assert not ran.exists()


@pytest.mark.parametrize(
    ("text", "why"),
    [
        (None, "No such file"),
        ("[[mutant]", "Expected"),
        ("file = 'mod.py'\n", "a [[mutant]] table for each mutant"),
        ("mutant = []\n", "a [[mutant]] table for each mutant"),
        ("mutant = ['a']\n", "a [[mutant]] table for each mutant"),
        ("mutant = 1\n", "a [[mutant]] table for each mutant"),
        ("[mutant]\nname = 'a'\n", "a [[mutant]] table for each mutant"),
        ("base = 'x'\n[[mutant]]\nname = 'a'\n", "it takes a file and tests at its"),
    ],
)
def test_hand_refuses_a_file_it_cannot_read(project, tmp_path_factory, text, why):
    given = tmp_path_factory.mktemp("drafts") / "hand.toml"
    if text is not None:
        given.write_text(text)
    run = subprocess.run(
        [sys.executable, str(TOOL), "--hand", str(given)],
        cwd=project,
        text=True,
        capture_output=True,
    )
    assert run.stderr.startswith(f"mutate.py: refused: {given}: "), run.stderr
    assert why in run.stderr
    assert run.returncode == 2


def test_hand_refuses_a_folder_in_no_git_tree(tmp_path):
    (tmp_path / "hand.toml").write_text(by_pick_and_other())
    run = subprocess.run(
        [sys.executable, str(TOOL), "--hand", "hand.toml"],
        cwd=tmp_path,
        text=True,
        capture_output=True,
    )
    assert run.stderr == "mutate.py: refused: not in a git work tree\n"
    assert run.returncode == 2


@pytest.mark.parametrize("tool", [(), ("--jobs", "2")])
@pytest.mark.parametrize("breaks", [False, True])
def test_hand_takes_a_should_pass_mutant(project, tmp_path_factory, tool, breaks):
    """The brief asks for a should-pass mutant beside a should-fail one, and
    one that breaks its tests fails the round."""
    commit(project, MODULE + PICK, PICK_TESTS)
    first, a, other, b = by_pick_and_other().split("[[mutant]]")
    given = [first, a, "\nexpect = 'pass'" + (b if breaks else other)]
    run = by_hand(project, tmp_path_factory, "[[mutant]]".join(given), tool)
    left, right = [row.split()[0] for row in rows(run) if "mod.py:" in row]
    assert left == "KILLED"
    assert right == ("BROKE" if breaks else "PASSED")
    counts = "0 PASSED, 1 BROKE" if breaks else "1 PASSED, 0 BROKE"
    tally = f"2 listed: 1 KILLED, 0 SURVIVED, 0 REFUSED, 0 ERROR, {counts}\n"
    after = run.stdout.split(tally)[1]
    assert after.startswith("  BROKE     mod.py:10  b's bound") is breaks, after
    assert bool(after) is breaks
    assert run.returncode == int(breaks)


def test_hand_jobs_run_a_file_with_unstaged_edits(project, tmp_path_factory):
    """Each copy holds the edits as its index does. Without --jobs the mutant
    would go into the edited file itself, so that is refused."""
    commit(project, MODULE + PICK, PICK_TESTS)
    (project / "mod.py").write_text((MODULE + PICK).replace("0 < b:", "0 < b :"))
    text = by_pick_and_other().replace("'0 < b:'", "'0 < b :'")
    run = by_hand(project, tmp_path_factory, text, ("--jobs", "2"))
    assert "3 listed: 2 KILLED, 1 SURVIVED" in run.stdout, run.stderr
    run = by_hand(project, tmp_path_factory, text)
    assert "3 of 3 mutants cannot run, so none ran" in run.stderr
    assert run.returncode == 2


def test_hand_checks_each_kill_against_its_own_arguments(project, tmp_path_factory):
    """The second mutant changes nothing its test reads, and the test fails
    for its `-W error` alone. The first one's kill, by the same test with no
    such argument, says nothing about that."""
    commit(
        project,
        MODULE + "\n\nA = 1\nB = 1\n",
        "\n\ndef test_a():\n    import warnings\n\n    from mod import A\n\n"
        "    warnings.warn('w', UserWarning)\n    assert A == 1\n",
    )
    given = """\
file = "mod.py"
tests = ["-p", "no:cacheprovider", "test_mod.py::test_a"]

[[mutant]]
name = "read"
old = 'A = 1'
new = 'A = 2'

[[mutant]]
name = "read by nothing"
old = 'B = 1'
new = 'B = 2'
tests = ["-p", "no:cacheprovider", "-W", "error::UserWarning", "test_mod.py::test_a"]
"""
    run = by_hand(project, tmp_path_factory, given)
    first, second = [row for row in rows(run) if "mod.py:" in row]
    assert first.startswith("KILLED "), run.stdout
    assert second.startswith("REFUSED "), run.stdout
    assert "test_a fails without the mutant too" in second
    assert run.returncode == 2


def test_hand_s_file_may_be_edited_while_the_round_runs(
    project, tmp_path_factory, monkeypatch, capfd
):
    """Each copy reads the file as the round's start read it."""
    from tools import mutate as tool

    given = tmp_path_factory.mktemp("drafts") / "hand.toml"
    given.write_text(by_pick_and_other())
    commit(project, MODULE + PICK, PICK_TESTS)
    real = tool._copy

    def edited(root, copy):
        given.write_text("edited while the round runs")
        real(root, copy)

    monkeypatch.setattr(tool, "_copy", edited)
    for name in TOOL_UNSET:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(project)
    assert tool._main(["--hand", str(given), "--jobs", "2"]) == 1
    out = capfd.readouterr().out
    assert "3 listed: 2 KILLED, 1 SURVIVED, 0 REFUSED, 0 ERROR" in out
    assert given.read_text() == "edited while the round runs"


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_a_stopped_hand_jobs_run_removes_its_copies_and_names_what_it_left(
    project, tmp_path_factory, signum
):
    """Its first line comes while each copy's test still runs."""
    commit(project, MODULE + PICK, PICK_TESTS)
    text = by_pick_and_other().replace("::test_pick", "::test_waits")
    text = text.replace("::test_other", "::test_waits")
    tool = by_hand(project, tmp_path_factory, text, ("--jobs", "2"), wait=True)
    copies = waiting_copies(project, tool, 2)
    said, _, _ = select.select([tool.stdout], [], [], 10)
    tool.send_signal(signum)
    out, _ = tool.communicate(timeout=60)
    assert said, "nothing printed while the tests ran"
    assert out.startswith("all 3 mutants can run\n")
    assert tool.returncode == 128 + signum
    assert "STOPPED  3 of 3 not run:" in out
    assert out.count("  NOT RUN  mod.py:") == 3
    assert worktrees(project) == [project]
    assert not any(copy.exists() for copy in copies)
    assert (project / "mod.py").read_text() == MODULE + PICK


def test_a_hand_round_with_a_copy_that_died_names_the_mutants_it_left(
    project, tmp_path_factory
):
    """The first copy is killed while its test waits; the other one's row
    stands, and the round has no tally to quote."""
    commit(project, MODULE + PICK, PICK_TESTS)
    first, a, other, _ = by_pick_and_other().split("[[mutant]]")
    first = first.replace("::test_pick", "::test_waits")
    text = "[[mutant]]".join([first, a, other])
    tool = by_hand(project, tmp_path_factory, text, ("--jobs", "2"), wait=True)
    copy = waiting_copies(project, tool, 1)[0]
    test = int((copy / "started").read_text())
    ran_it = int(Path(f"/proc/{test}/stat").read_text().rpartition(")")[2].split()[1])
    os.kill(ran_it, signal.SIGKILL)
    os.kill(test, signal.SIGKILL)
    out, _ = tool.communicate(timeout=60)
    assert tool.returncode == 2
    assert [line for line in out.splitlines() if not line.startswith("    ")] == [
        "all 2 mutants can run",
        "SURVIVED  mod.py:5  one more  def twice(): return 1 + 1  ->"
        "  def twice():     return 1 + 2 ",
        "STOPPED  1 of 2 not run:",
        "  NOT RUN  mod.py:10  a's bound  0 < a and  ->  1 < a and",
    ]
    assert worktrees(project) == [project]


def test_hand_shares_a_grown_bound_among_the_mutants_of_the_same_tests(
    project, tmp_path_factory, monkeypatch
):
    """_raised_bound() times a set of tests once, so a second mutant of the
    same tests needs the bound the first one's run grew."""
    from tools import mutate as tool

    given = tmp_path_factory.mktemp("drafts") / "hand.toml"
    given.write_text(by_pick_and_other())
    commit(project, MODULE + PICK, PICK_TESTS)
    ran = []

    def grow(path, data, m, args, expect):
        ran.append((m.kind, args.pytest_args[-1], args.timeout))
        args.timeout += 1
        return "KILLED", "", ""

    monkeypatch.setattr(tool, "_one", grow)
    monkeypatch.chdir(project)
    assert tool._main(["--hand", str(given)]) == 0
    assert ran == [
        ("a's bound", "test_mod.py::test_pick", 120),
        ("one more", "test_mod.py::test_other", 120),
        ("b's bound", "test_mod.py::test_pick", 121),
    ]


def test_listed_narrows_to_each_file_given_and_lists_scripts_and_stylesheets(project):
    """A stylesheet's call and a Python script with no extension are
    mutated; a file left out of --file is not."""
    (project / "tool").write_text("#!/usr/bin/env python3\nif a:\n    pass\n")
    (project / "a.css").write_text(".a { width: min(1px, 2px); }\n")
    subprocess.run([*GIT, "add", "tool", "a.css"], cwd=project, check=True)
    commit(project, MODULE + PICK, PICK_TESTS)
    run = listed(project, "test_mod.py::test_the_bound", tool=("--file", "tool"))
    assert [line.split()[1] for line in rows(run)[:2]] == [
        "tool:2",
        "tool:2",
    ], run.stdout
    assert "2 listed" in run.stdout
    run = listed(project, "test_mod.py::test_the_bound", tool=("--file", "a.css"))
    # The row names the stylesheet and its line 1; split, so no cite check
    # takes it for a cite of a real file.
    where = ("a.css", "1")
    assert any(
        line.split()[1] == ":".join(where)
        and line.endswith("  min  min(1px, 2px)  ->  1px")
        for line in run.stdout.splitlines()
    ), run.stdout
    assert "2 listed" in run.stdout


def test_listed_names_an_error_with_pytests_last_lines_and_exits_2(project):
    commit(project, MODULE + "\n\ndef low(a, b):\n    return min(a, b)\n")
    run = listed(project, "test_mod.py::test_no_such")
    assert run.stdout.splitlines()[0].startswith("ERROR     mod.py:10  min"), run.stdout
    assert "\n    ERROR: not found: " in run.stdout
    assert "2 listed: 0 KILLED, 0 SURVIVED, 0 REFUSED, 2 ERROR" in run.stdout
    assert run.returncode == 2


def test_listed_refuses_a_mutant_that_reads_a_name_bound_nowhere(project):
    """The listing's mutants pass the check a hand mutant does: #553's
    count-sleeps mutant read KILLED on a NameError (#553 retro). A stand-in
    listing offers the mutant, as the real one offers no new name."""
    module = MODULE + "\n\ndef low(a, b):\n    return min(a, b)\n"
    commit(project, module)
    patch = (
        "import dataclasses\n"
        "listing = mutate._listing()\n"
        "real = listing.mutants\n"
        "listing.mutants = lambda diff, root: [\n"
        "    dataclasses.replace(m, new='min(gone, b)')\n"
        "    for m in real(diff, root)[:1]\n"
        "]\n"
    )
    tool = wrapped(project, patch, "listed", "test_mod.py::test_the_bound")
    out, err = tool.communicate(timeout=60)
    assert tool.returncode == 2, out + err
    assert out.splitlines()[0] == (
        "REFUSED   mod.py:10  min  min(a, b)  ->  min(gone, b)  (the mutant reads"
        " gone, which the file binds nowhere, so its test fails on a NameError,"
        " not an assert)"
    ), out
    assert "1 listed: 0 KILLED, 0 SURVIVED, 1 REFUSED, 0 ERROR" in out
    assert (project / "mod.py").read_text() == module


def test_listed_refuses_a_mutant_that_does_not_parse_and_names_its_line(project):
    """#417 retro's listing offered `key=lambda node: node.lineno` for a
    `max()`, which made `return key=...`: its tests failed at collection,
    and the row read ERROR with no line named (#449). The listing no
    longer offers it, so a stand-in listing does."""
    module = MODULE + "\n\ndef low(a, b):\n    return min(a, b)\n"
    commit(project, module)
    patch = (
        "import dataclasses\n"
        "listing = mutate._listing()\n"
        "real = listing.mutants\n"
        "listing.mutants = lambda diff, root: [\n"
        "    dataclasses.replace(m, new='key=lambda node: node.lineno')\n"
        "    for m in real(diff, root)[:1]\n"
        "]\n"
    )
    tool = wrapped(project, patch, "listed", "test_mod.py::test_the_bound")
    out, err = tool.communicate(timeout=60)
    assert tool.returncode == 2, out + err
    row = out.splitlines()[0]
    assert row.startswith(
        "REFUSED   mod.py:10  min  min(a, b)  ->  key=lambda node: node.lineno"
        "  (the mutant does not parse as Python (line 10: "
    ), out
    assert "heredoc" not in row, "a listed mutant's text comes from no shell"
    assert "1 listed: 0 KILLED, 0 SURVIVED, 1 REFUSED, 0 ERROR" in out
    assert len(out.splitlines()) == 3, f"no pytest output: {out}"
    assert (project / "mod.py").read_text() == module


@pytest.mark.parametrize(
    ("tool", "why"),
    [(("--base", "no-such-rev"), "git diff"), ((), "not in a git work tree")],
)
def test_listed_refuses_a_base_git_cannot_read_or_no_git_tree(project, tool, why):
    if not tool:
        subprocess.run(["rm", "-rf", str(project / ".git")], check=True)
    command = [sys.executable, str(TOOL), "--listed", *tool, "--", "test_mod.py"]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["GIT_CEILING_DIRECTORIES"] = str(project.parent)
    run = subprocess.run(command, cwd=project, env=env, text=True, capture_output=True)
    assert run.returncode == 2
    assert why in run.stderr
    assert run.stderr.count("mutate.py: ") == 1


def test_a_listed_mutant_past_its_bound_is_an_error(project):
    commit(project, MODULE + "\n\ndef low(a, b):\n    return min(a, b)\n")
    run = listed(project, "test_mod.py::test_waits", tool=("--timeout", "3"))
    assert run.stdout.splitlines()[0].startswith("ERROR     mod.py:10  min"), run.stdout
    assert "(timed out after 3 s)" in run.stdout.splitlines()[0]
    assert "0 KILLED, 0 SURVIVED, 0 REFUSED, 2 ERROR" in run.stdout
    assert run.returncode == 2
    assert (project / "mod.py").read_text().endswith("return min(a, b)\n")


@pytest.mark.parametrize(
    "mode, given, bound",
    [
        (["--listed"], (), 120),
        (["--listed"], ("--timeout", "900"), 900),
        (["--file", "m.py", "--old", "a", "--new", "b"], (), 900),
        (["--file", "m.py", "--old", "a", "--new", "b"], ("--timeout", "5"), 5),
    ],
)
def test_a_listed_mutant_s_bound_is_two_minutes_unless_given(
    monkeypatch, mode, given, bound
):
    """#580's reviewer ran a round with no --timeout, its first mutant hung
    a loop, and the round was stopped with all 44 not run (#580 retro). One
    mutant run by hand keeps 900 s."""
    import argparse

    from tools import mutate as tool

    parsed = []
    parse = argparse.ArgumentParser.parse_args

    def keep(self, args=None, namespace=None):
        parsed.append(parse(self, args, namespace))
        return parsed[-1]

    def stop(path):
        raise tool.Refused("stopped before any run")

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", keep)
    monkeypatch.setattr(tool, "listed", lambda args: 0)
    monkeypatch.setattr(tool, "_check_tracked", stop)
    tool._main([*mode, *given, "--", "t.py::a"])
    assert [args.timeout for args in parsed] == [bound]


@pytest.mark.parametrize(
    "own, needs, given, bounds, said",
    [
        # The tests take 50 s, and a mutant that slows them 130 s.
        (50, 130, False, [120, 150], "KILLED"),
        # A mutant that ends within its bound has nothing timed.
        (50, 100, False, [120], "KILLED"),
        # It hangs: the row gives the tests' own time, under either bound.
        (
            50,
            1000,
            False,
            [120, 150],
            "timed out after 150 s; with no mutant the tests take 50 s",
        ),
        (
            40,
            1000,
            False,
            [120],
            "timed out after 120 s; with no mutant the tests take 40 s",
        ),
        # A bound the call gives stands, and nothing is timed.
        (50, 130, True, [120], "timed out after 120 s"),
        # The tests fail, or pass their own bound, with no mutant in.
        ("fails", 130, False, [120], "timed out after 120 s"),
        ("hangs", 130, False, [120], "timed out after 120 s"),
    ],
)
def test_a_listed_mutant_past_its_bound_runs_again_when_the_tests_are_slow(
    monkeypatch, tmp_path, own, needs, given, bounds, said
):
    """#802's and #833's rounds ran again with a --timeout picked by hand
    (#833 retro). The mutant after it runs at the raised bound at once, and
    the tests are not timed again."""
    from tools import mutate as tool

    path = tmp_path / "mod.py"
    path.write_text("a = 1\n")
    now, ran, timed = [0.0], [], []

    def with_the_mutant(pytest_args, timeout):
        assert path.read_text() == "a = 2\n"
        ran.append(timeout)
        if needs > timeout:
            return None, "cut"
        return subprocess.CompletedProcess([], 1), "FAILED t.py::a\n1 failed in 1s"

    def without_it(pytest_args, timeout):
        assert path.read_text() == "a = 1\n"
        timed.append((pytest_args, timeout))
        now[0] += own if isinstance(own, int) else 60
        if own == "hangs":
            return None, ""
        return subprocess.CompletedProcess([], int(own == "fails")), ""

    monkeypatch.setattr(tool, "_pytest", with_the_mutant)
    monkeypatch.setattr(tool, "_pytest_once", without_it)
    monkeypatch.setattr(tool, "_failed_unmutated", lambda output, args: None)
    monkeypatch.setattr(tool, "_own_seconds", {})
    monkeypatch.setattr(tool.time, "monotonic", lambda: now[0])
    args = type("Args", (), {"pytest_args": ["t.py"], "timeout": 120})
    args.given_timeout = given
    clean_runs = [] if given or needs <= 120 else [(["-x", "t.py"], 900)]
    mutant = type("Mutant", (), {"span": (4, 5), "old": "1", "new": "2"})
    results = [tool._one(path, b"a = 1\n", mutant, args)[:2] for _ in range(2)]
    for word, why in results:
        assert word == ("KILLED" if said == "KILLED" else "ERROR")
        assert why == said or word == "KILLED"
    second = bounds[-1:]
    assert ran == bounds + second
    assert timed == clean_runs


@pytest.mark.parametrize("jobs", ["1", "2"])
@pytest.mark.parametrize("given", [(), ("--timeout", "1")])
def test_each_copy_raises_its_bound_unless_the_call_gives_one(
    project, tmp_path_factory, monkeypatch, jobs, given
):
    """The tool's copy here has a bound so short that a test's sleep alone
    passes it, whatever the mutant. With --jobs each copy of the tree times
    the tests for itself (#833 retro's review)."""
    import shutil

    tools = tmp_path_factory.mktemp("copy") / "tools"
    shutil.copytree(TOOL.parent, tools, ignore=shutil.ignore_patterns("__pycache__"))
    text = TOOL.read_text()
    assert text.count("\nLISTED_TIMEOUT = 120\n") == 1
    (tools / "mutate.py").write_text(
        text.replace("\nLISTED_TIMEOUT = 120\n", "\nLISTED_TIMEOUT = 1\n")
    )
    seen = tmp_path_factory.mktemp("seen")
    (seen / "clean.py").write_text(MODULE + PICK)
    # A line for each whole run with no mutant in, not a kill's rerun.
    note = f"""():
    from pathlib import Path
    clean = Path("mod.py").read_text() == Path("{seen}/clean.py").read_text()
    if clean and "DERBYNET_MUTATE_ONLY" not in os.environ:
        Path("{seen}", str(os.getpid())).touch()
    time.sleep(1)
"""
    commit(project, MODULE + PICK, PICK_TESTS.replace("():\n", note))
    monkeypatch.setattr(sys.modules[__name__], "TOOL", tools / "mutate.py")
    run = listed(project, "test_mod.py::test_pick", tool=("--jobs", jobs, *given))
    if given:
        assert "6 listed: 0 KILLED, 0 SURVIVED, 0 REFUSED, 6 ERROR" in run.stdout
        assert run.stdout.count("(timed out after 1 s)") == 6, run.stdout
    else:
        assert "6 listed: 5 KILLED, 1 SURVIVED" in run.stdout, run.stdout
    timed = len(list(seen.iterdir())) - 1
    assert timed == (0 if given else int(jobs)), run.stdout


def test_a_run_past_its_bound_that_printed_nothing_is_an_error(project):
    """With -q pytest prints nothing before test_waits ends."""
    run = mutate(
        project, "1 + 1", "2", "-q", "test_mod.py::test_waits", tool=("--timeout", "3")
    )
    assert run.returncode == 2, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1].startswith("ERROR")
    assert (project / "mod.py").read_text() == MODULE


# A stand-in run of the tool with one of its steps slowed or followed by an
# edit, for the #358 review's cases: a second signal while the file is put
# back or the lock is taken, and an edit by someone else during the run; and
# for #630's, a run's bound counted from test_waits' start (AfterStart).
WRAPPER = """\
import os, pathlib, shutil, subprocess, sys, tempfile, time
sys.path.insert(0, {tools!r})
import mutate
rmtree = shutil.rmtree
ORIGINAL = pathlib.Path("mod.py").read_bytes()
write_bytes, fdopen, result = pathlib.Path.write_bytes, os.fdopen, mutate._result
unlink, mkdtemp = pathlib.Path.unlink, tempfile.mkdtemp


def mark(name):
    open(name, "w").close()


def slow_restore(self, data):
    if self.name != "mod.py" or data != ORIGINAL:
        return write_bytes(self, data)
    with open(self, "wb") as f:
        f.write(data[: len(data) // 2])
        f.flush()
        mark("restoring")
        time.sleep(2)
        f.write(data[len(data) // 2 :])
    return len(data)


def slow_lock(fd, *args, **kwargs):
    os.fdopen = fdopen
    mark("locking")
    time.sleep(2)
    return fdopen(fd, *args, **kwargs)


def slow_unlock(self, *args):
    if self.name.startswith("mutate-"):
        mark("unlocking")
        time.sleep(2)
    return unlink(self, *args)


def held_mkdtemp(*args, **kwargs):
    path = mkdtemp(*args, **kwargs)
    pathlib.Path("making.part").write_text(path)
    os.replace("making.part", "making")
    deadline = time.monotonic() + 30
    while not os.path.exists("go"):
        assert time.monotonic() < deadline, "no go"
        time.sleep(0.02)
    return path


def failing_mkdtemp(*args, **kwargs):
    raise OSError("no room for the guard")


def slow_rmtree(path, *args, **kwargs):
    pathlib.Path("removing").write_text(str(path))
    time.sleep(2)
    return rmtree(path, *args, **kwargs)


# A run whose bound is counted from test_waits' start, or from the run's own
# end when that comes first, as it does for the tool's git runs.
class AfterStart(subprocess.Popen):
    def communicate(self, input=None, timeout=None):
        while self.poll() is None and not os.path.exists("started"):
            time.sleep(0.02)
        return super().communicate(input, timeout)


def edit_after_first(*args):
    mutate._result = result
    with open("mod.py", "a") as f:
        f.write("# an edit\\n")
    return result(*args)


{patch}
sys.exit(mutate.main(sys.argv[1:]))
"""


def wrapped(project, patch, mode, *pytest_args, tool=(), env=None):
    """The tool, under `patch`, in `mode` (single: `1 + 1` -> `2`), with
    `env` added to its environment."""
    (project / "wrap.py").write_text(
        WRAPPER.format(tools=str(TOOL.parent), patch=patch)
    )
    first = ["--file", "mod.py", "--old", "1 + 1", "--new", "2"]
    command = [sys.executable, "wrap.py"] + (
        ["--listed", "--base", "HEAD~1"] if mode == "listed" else first
    )
    command += [*tool, "--", "-p", "no:cacheprovider", *pytest_args]
    env = {k: v for k, v in os.environ.items() if k not in TOOL_UNSET} | (env or {})
    return subprocess.Popen(
        command,
        cwd=project,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def wait_for(project, name, tool):
    deadline = time.monotonic() + 30
    while not (project / name).exists():
        assert time.monotonic() < deadline, f"no {name}"
        assert tool.poll() is None, tool.communicate()
        time.sleep(0.02)


def no_lock(project):
    return not list((project / ".git").glob("mutate-*.lock"))


@pytest.mark.parametrize("mode", ["single", "listed"])
def test_a_second_signal_while_the_file_is_put_back_waits_for_it(project, mode):
    """A SIGTERM comes each time a restore is half done: the restore
    finishes once, the lock goes, and the run ends on the signal. Before
    #358's fix the second left the file half written in a single run, and
    a third did in a listed run, which restored twice."""
    module = MODULE + "\n\ndef low(a, b):\n    return min(a, b)\n"
    commit(project, module)
    tool = wrapped(
        project,
        "pathlib.Path.write_bytes = slow_restore",
        mode,
        "test_mod.py::test_waits",
    )
    wait_for(project, "started", tool)
    tool.send_signal(signal.SIGTERM)
    restores, deadline = 0, time.monotonic() + 60
    while tool.poll() is None:
        assert time.monotonic() < deadline, "the run never ended"
        if (project / "restoring").exists():
            (project / "restoring").unlink()
            restores += 1
            tool.send_signal(signal.SIGTERM)
        time.sleep(0.02)
    _, err = tool.communicate(timeout=30)
    assert tool.returncode == 128 + signal.SIGTERM
    assert (project / "mod.py").read_bytes() == module.encode()
    assert no_lock(project)
    assert restores == 1
    assert "stopped:" not in err, "a signal is no edit by someone else"


@pytest.mark.parametrize("mode", ["single", "listed"])
@pytest.mark.parametrize(
    ("patch", "marker"),
    [
        ("os.fdopen = slow_lock", "locking"),
        ("pathlib.Path.unlink = slow_unlock", "unlocking"),
    ],
    ids=["taken", "removed"],
)
def test_a_signal_while_the_lock_is_taken_or_removed_leaves_no_lock(
    project, mode, patch, marker
):
    module = MODULE + "\n\ndef low(a, b):\n    return min(a, b)\n"
    commit(project, module)
    tool = wrapped(project, patch, mode, "test_mod.py::test_the_bound")
    wait_for(project, marker, tool)
    tool.send_signal(signal.SIGTERM)
    _, err = tool.communicate(timeout=30)
    assert tool.returncode == 128 + signal.SIGTERM
    assert no_lock(project)
    assert (project / "mod.py").read_text() == module
    assert "stopped:" not in err, "a signal is no edit by someone else"


FAILING_LOCK = """
import errno
def failing_open(path, *args, **kwargs):
    if os.path.basename(path).startswith("mutate-"):
        raise OSError(errno.{code}, "the lock fails", path)
    return real_open(path, *args, **kwargs)
real_open, os.open = os.open, failing_open
"""


def test_a_read_only_git_dir_is_refused_naming_git_write(project):
    """tools/dev.sh mounts a worktree's main .git read-only without
    --git-write, and the #554 Spec reviewer's run stopped on a bare
    `[Errno 30] Read-only file system` (#554 retro)."""
    patch = FAILING_LOCK.format(code="EROFS")
    tool = wrapped(project, patch, "single", "test_mod.py::test_the_bound")
    _, err = tool.communicate(timeout=30)
    assert tool.returncode == 2, err
    assert "is read-only; through tools/dev.sh, give it --git-write" in err
    assert "Traceback" not in err
    assert (project / "mod.py").read_text() == MODULE


def test_another_lock_error_is_not_called_read_only(project):
    patch = FAILING_LOCK.format(code="ENOSPC")
    tool = wrapped(project, patch, "single", "test_mod.py::test_the_bound")
    _, err = tool.communicate(timeout=30)
    assert tool.returncode != 0
    assert "the lock fails" in err
    assert "--git-write" not in err
    assert (project / "mod.py").read_text() == MODULE


EDIT_WAIT = 60
WAITS_FOR_THE_EDIT = f"""

def test_waits_for_the_edit():
    with open("started", "w") as started:
        started.write(str(os.getpid()))
    deadline = time.monotonic() + {EDIT_WAIT}
    while not os.path.exists("edited"):
        assert time.monotonic() < deadline, "no edit"
        time.sleep(0.02)
    open("ended", "w").close()
"""


@pytest.mark.parametrize("mode", ["single", "listed"])
def test_an_edit_during_the_run_is_left_as_it_is_and_named(project, mode):
    """Someone appends a line while the mutant's test runs: the tool puts
    nothing back over it, and names the file. The mutant's test ends on the
    edit, not on a `--timeout`: under load the bound passed before pytest
    reached the test, and the tool exited first (#367). The mutant's test
    waits `EDIT_WAIT` for the edit; the run's bound is `2 * EDIT_WAIT`, which
    leaves `EDIT_WAIT` for pytest's start and the tool's exit, so an edit it
    never sees ends on its own deadline, and `ended` is missing."""
    module = MODULE + "\n\ndef low(a, b):\n    return min(a, b)\n"
    commit(project, module, WAITS_FOR_THE_EDIT)
    tool = wrapped(project, "", mode, "test_mod.py::test_waits_for_the_edit")
    wait_for(project, "started", tool)
    mutant = (project / "mod.py").read_text()
    with open(project / "mod.py", "a") as f:
        f.write("# someone's edit\n")
    (project / "edited").touch()
    out, err = tool.communicate(timeout=2 * EDIT_WAIT)
    assert tool.returncode == 2, out + err
    assert (project / "ended").exists(), "the mutant's test never saw the edit"
    assert "mod.py changed while mutate.py held it" in err
    assert (project / "mod.py").read_text() == mutant + "# someone's edit\n"
    assert no_lock(project)
    if mode == "listed":
        assert "STOPPED  2 of 2 not run:" in out


def test_listed_stops_when_the_file_changes_between_mutants(project):
    """The edit lands after the first mutant's file is put back: the second
    mutant is never written over it."""
    module = MODULE + "\n\ndef low(a, b):\n    return min(a, b)\n"
    commit(project, module)
    tool = wrapped(
        project,
        "mutate._result = edit_after_first",
        "listed",
        "test_mod.py::test_the_bound",
    )
    out, err = tool.communicate(timeout=60)
    assert tool.returncode == 2, out + err
    assert "mod.py changed while mutate.py held it" in err
    assert "STOPPED  1 of 2 not run:" in out
    assert (project / "mod.py").read_text() == module + "# an edit\n"
    assert no_lock(project)


def test_after_a_sigkill_the_next_listed_run_is_refused(
    project, tmp_path_factory, monkeypatch
):
    folder = tmp_path_factory.mktemp("tmp")
    monkeypatch.setenv("TMPDIR", str(folder))
    commit(project, MODULE + PICK, PICK_TESTS)
    tool = listed(project, "test_mod.py::test_waits", wait=True)
    deadline = time.monotonic() + 30
    while not (project / "started").exists() or not (project / "started").read_text():
        assert time.monotonic() < deadline, "the test never started"
        time.sleep(0.05)
    tool.kill()
    tool.wait(timeout=30)
    assert "if True:" in (project / "mod.py").read_text(), "the mutant is left"
    left = list(folder.iterdir())
    assert [p.name.startswith("mutate-guard-") for p in left] == [True]
    run = listed(project, "test_mod.py::test_pick")
    assert run.returncode == 2
    assert "refused" in run.stderr
    assert "if True:" in (project / "mod.py").read_text(), "and left alone"
    assert list(folder.iterdir()) == left, "a refused run removes its own copy"


def test_listed_runs_a_crlf_files_mutants(project):
    """Each span of a CRLF file is its own, so its mutants run (#358 review:
    every one was refused)."""
    (project / "mod.py").write_bytes((MODULE + PICK).replace("\n", "\r\n").encode())
    (project / "test_mod.py").write_text(
        TESTS + PICK_TESTS + "    assert pick(1, 0) == 0\n"
    )
    subprocess.run([*GIT, "commit", "-qam", "crlf"], cwd=project, check=True)
    run = listed(project, "test_mod.py::test_pick")
    assert "6 listed: 6 KILLED" in run.stdout, run.stdout
    assert (project / "mod.py").read_bytes() == (MODULE + PICK).replace(
        "\n", "\r\n"
    ).encode()


def test_listed_reads_the_diff_from_the_merge_base(project):
    """#348's listing, run after master moved, held master's own lines: from
    BASE itself, a line master changed after the branch left it reads as
    added (#348 retro)."""
    master = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=project,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    gate = "\n\ndef gate(a):\n    return a > 0 and a < 9\n"
    commit(project, MODULE + gate)
    subprocess.run([*GIT, "checkout", "-qb", "branch"], cwd=project, check=True)
    commit(project, MODULE + gate + PICK, PICK_TESTS)
    subprocess.run([*GIT, "checkout", "-q", master], cwd=project, check=True)
    commit(project, MODULE + gate.replace("a < 9", "a < 10"))
    subprocess.run([*GIT, "checkout", "-q", "branch"], cwd=project, check=True)
    command = [sys.executable, str(TOOL), "--listed", "--base", master]
    command += ["--", "-p", "no:cacheprovider", "test_mod.py::test_pick"]
    env = {k: v for k, v in os.environ.items() if k not in TOOL_UNSET}
    run = subprocess.run(command, cwd=project, env=env, text=True, capture_output=True)
    # PICK's six: the branch's `a < 9`, which master changed, is not.
    assert "6 listed: " in run.stdout, run.stdout + run.stderr
    assert "a < 9" not in run.stdout


def test_listed_runs_a_member_taken_away(project):
    """operand_mutants.py lists each member of an `in` tuple taken away
    (#356 retro), and the row runs with its replacement: the member a test
    reads is killed, the one none reads survives. A pair keeps its comma, so
    `("a",)` is still a tuple, not the string `"a"` (#370 review). The two
    mutants have one length, so written in one second the second ran the
    first one's .pyc and read as KILLED too, in about half the runs;
    mutate.py now removes the file's .pyc after each write, the restore's
    too, which the empty __pycache__ shows every run."""
    commit(
        project,
        MODULE + '\n\ndef kind(x):\n    return x in ("a", "b")\n',
        '\n\ndef test_kind():\n    from mod import kind\n    assert kind("a")\n',
    )
    run = listed(project, "test_mod.py::test_kind")
    rows = run.stdout.splitlines()
    assert 'KILLED    mod.py:10  member  "a", "b"  ->  "b",' in rows, (
        run.stdout + run.stderr
    )
    assert 'SURVIVED  mod.py:10  member  "a", "b"  ->  "a",' in rows, run.stdout
    assert (project / "mod.py").read_text().endswith('x in ("a", "b")\n')
    assert list(project.glob("__pycache__/mod.*")) == []


def test_listed_kills_each_member_a_test_reads(project):
    """#356's case after #370's review: with every member asserted, each row
    reads KILLED, `("values_list", "values")` less `"values"` included,
    which as the string `("values_list")` passed `"values" in` it."""
    commit(
        project,
        MODULE + '\n\ndef reads(attr):\n    return attr in ("values_list", "values")\n',
        "\n\ndef test_reads():\n    from mod import reads\n"
        '    assert reads("values_list")\n    assert reads("values")\n',
    )
    run = listed(project, "test_mod.py::test_reads")
    assert "2 listed: 2 KILLED, 0 SURVIVED" in run.stdout, run.stdout + run.stderr


def test_a_mutant_runs_past_a_stale_pyc_of_its_file(project):
    """A .pyc of the original that Python takes without checking the source
    stands for one another process wrote in the mutant's second, with the
    mutant's size: read, it runs the original, and the mutant survives
    (#370 review round, mutant T5). mutate.py removes it with the write."""
    import py_compile

    py_compile.compile(
        str(project / "mod.py"),
        cfile=str(project / "__pycache__" / f"mod.{sys.implementation.cache_tag}.pyc"),
        invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
    )
    run = mutate(project, "a < b", "a <= b", "test_mod.py::test_the_bound")
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1].startswith("KILLED  mod.py")


def test_a_mutant_runs_past_a_stale_pyc_of_its_extensionless_script(project):
    """test_a_mutant_runs_past_a_stale_pyc_of_its_file for a script with no
    extension that its test loads through SourceFileLoader, as plan/tests
    loads plan/bin's tools. Python names its .pyc with no dot after the
    name, which mutate.py's glob for `tool.*.pyc` missed: the mutant ran the
    original and survived (#709)."""
    import importlib.util
    import py_compile

    loads = """\
import importlib.machinery
import importlib.util
from pathlib import Path


def test_the_bound():
    loader = importlib.machinery.SourceFileLoader("tool", str(Path("tool").resolve()))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    tool = importlib.util.module_from_spec(spec)
    loader.exec_module(tool)
    assert tool.bound(1, 2)
    assert not tool.bound(2, 2)
"""
    script = project / "tool"
    script.write_text("#!/usr/bin/env python3\n" + MODULE)
    (project / "test_tool.py").write_text(loads)
    subprocess.run([*GIT, "add", "."], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-qm", "tool"], cwd=project, check=True)
    pyc = Path(importlib.util.cache_from_source(str(script)))
    assert pyc.name == f"tool{sys.implementation.cache_tag}.pyc"
    py_compile.compile(
        str(script),
        cfile=str(pyc),
        invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
    )
    run = mutate(
        project, "a < b", "a <= b", "test_tool.py::test_the_bound", file="tool"
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1].startswith("KILLED  tool")
    assert script.read_text() == "#!/usr/bin/env python3\n" + MODULE


# kill_guard (#448): every pytest run mutate.py starts refuses a signal to a
# process outside its tree.
VICTIM = """\
from pathlib import Path


def victim():
    if Path("own").exists():
        return int(Path("own").read_text())
    return int(Path("outside.pid").read_text())
"""
SIGNAL_TESTS = """\
import os
import signal
import subprocess
from pathlib import Path

import pytest
from victim import victim


@pytest.fixture
def held():
    held = subprocess.Popen(["sleep", "120"])
    Path("own").write_text(str(held.pid))
    yield held
    held.kill()
    held.wait(timeout=10)


def test_stops_its_own_sleeper(held):
    os.kill(victim(), signal.SIGTERM)
    assert held.wait(timeout=10) == -signal.SIGTERM


def test_swallows_what_it_gets(held):
    try:
        os.kill(victim(), signal.SIGTERM)
    except BaseException:
        pass


@pytest.fixture
def stops_in_teardown(held):
    yield
    os.kill(victim(), signal.SIGTERM)


def test_stops_in_teardown(stops_in_teardown):
    pass
"""
# Where `victim()` names the sleeper outside the tree.
OUTSIDE_BRANCH = ('if Path("own").exists():', "if False:")


# The sleeper is started in `tmp_path`, which is the project.
outside = outside_process.outside


def with_victim(project):
    (project / "victim.py").write_text(VICTIM)
    (project / "test_guard.py").write_text(SIGNAL_TESTS)
    subprocess.run([*GIT, "add", "victim.py"], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-qm", "victim"], cwd=project, check=True)


@pytest.mark.parametrize(
    "test",
    [
        "test_stops_its_own_sleeper",
        "test_swallows_what_it_gets",
        "test_stops_in_teardown",
    ],
)
def test_a_mutant_that_signals_a_process_outside_the_tree_reads_killed_with_the_refusal(
    project, outside, test
):
    """The test's body, a refusal it swallowed, and a refusal in a fixture's
    teardown, which pytest counts as an error and not a failure."""
    with_victim(project)
    run = mutate(project, *OUTSIDE_BRANCH, f"test_guard.py::{test}", file="victim.py")
    assert run.returncode == 0, run.stdout + run.stderr
    last = run.stdout.splitlines()[-1]
    assert last.startswith("KILLED  victim.py: "), run.stdout
    assert f"::{test}; kill_guard refused os.kill(" in last
    # pytest counts a teardown's refusal as an error, not a failure.
    by = "by an error in" if test == "test_stops_in_teardown" else "by"
    assert f"({by} test_guard.py::{test}; " in last
    assert outside_process.alive(outside)


# A teardown that signals the sleeper outside the tree with no mutant in, as
# #549's fixture's os.killpg did, and counts its runs.
UNMUTATED_REFUSAL_TESTS = """\
import os
import signal
from pathlib import Path

import pytest


@pytest.fixture
def signals_outside():
    yield
    with open("runs", "a") as runs:
        runs.write(f"{Path('mod.py').read_text() == Path('original').read_text()}\\n")
    os.kill(int(Path("outside.pid").read_text()), signal.SIGTERM)


def test_the_bound(signals_outside):
    from mod import bound
    assert bound(1, 2)


def test_pick(signals_outside):
    from mod import pick
    assert pick(1, 1) == 1
"""


def test_a_refusal_without_the_mutant_too_is_refused(project, outside):
    """#549's six hand mutants of dev.sh read KILLED on a fixture's refused
    os.killpg, which the unmutated tests hit as well (#549 retro). `a <= b`
    keeps `bound(1, 2)` true, so the mutant survives the assert."""
    (project / "test_unmutated.py").write_text(UNMUTATED_REFUSAL_TESTS)
    (project / "original").write_text(MODULE)
    run = mutate(project, "a < b", "a <= b", "test_unmutated.py::test_the_bound")
    assert run.returncode == 2, run.stdout + run.stderr
    last = run.stdout.splitlines()[-1]
    assert last.startswith(
        "REFUSED  mod.py: 'a < b' -> 'a <= b'  (without the mutant too,"
        " kill_guard refused os.kill("
    ), last
    assert last.endswith(
        "so every mutant would read KILLED: signal only what the test started)"
    )
    runs = (project / "runs").read_text().splitlines()
    assert runs[0] == "False" and runs[-1] == "True", "the mutant's run, then one"
    assert runs.count("True") == 1
    assert (project / "mod.py").read_text() == MODULE
    assert outside_process.alive(outside)


# A test that notes, at each run, whether mod.py is the original, then
# asserts ASSERT.
COUNTED_TESTS = """\
from pathlib import Path

from mod import bound


def test_counted():
    with open("runs", "a") as runs:
        runs.write(f"{Path('mod.py').read_text() == Path('original').read_text()}\\n")
    assert ASSERT
"""


def counted(project, check):
    (project / "test_counted.py").write_text(COUNTED_TESTS.replace("ASSERT", check))
    (project / "original").write_text((project / "mod.py").read_text())


def test_a_kill_runs_the_tests_once_more_on_the_restored_file(project):
    counted(project, "not bound(2, 2)")
    run = mutate(project, "a < b", "a <= b", "test_counted.py::test_counted")
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1].startswith("KILLED"), run.stdout
    assert (project / "runs").read_text() == "False\nTrue\n"


def test_a_kill_reruns_its_failed_test_alone(project):
    """Another test of the run that fails without the mutant does not
    refuse the kill."""
    counted(project, "not bound(2, 2)")
    with (project / "test_counted.py").open("a") as tests:
        tests.write("\n\ndef test_broken():\n    assert False\n")
    run = mutate(
        project,
        "a < b",
        "a <= b",
        "test_counted.py::test_counted",
        "test_counted.py::test_broken",
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1].startswith(
        "KILLED  mod.py: 'a < b' -> 'a <= b'  (by test_counted.py::test_counted"
    ), run.stdout
    assert (project / "runs").read_text() == "False\nTrue\n"


def test_a_survivor_runs_the_tests_once(project):
    counted(project, "bound(1, 2)")
    run = mutate(project, "a < b", "a <= b", "test_counted.py::test_counted")
    assert run.stdout.splitlines()[-1].startswith("SURVIVED"), run.stdout
    assert (project / "runs").read_text() == "False\n"


@pytest.mark.parametrize("expect, word", [("fail", "KILLED"), ("pass", "BROKE")])
def test_a_failure_of_tests_that_fail_without_the_mutant_too_is_refused(
    project, expect, word
):
    """#561's round 2 read the first --keep of a line where it meant the
    last, so some of its tests failed on the real code, and every mutant of
    its round read KILLED (#561 retro)."""
    counted(project, "bound(1, 2) and bound(2, 3) and not bound(3, 3) and bound(4, 4)")
    run = mutate(
        project, "a < b", "a > b", "test_counted.py::test_counted", expect=expect
    )
    assert run.returncode == 2, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1] == (
        "REFUSED  mod.py: 'a < b' -> 'a > b'  (test_counted.py::test_counted fails"
        " without the mutant too when run alone, so its kill shows nothing: make it"
        " pass first)"
    ), run.stdout
    assert word not in run.stdout.splitlines()[-1]
    assert (project / "runs").read_text() == "False\nTrue\n"
    assert (project / "mod.py").read_text() == MODULE


def test_listed_refuses_each_mutant_with_one_unmutated_run(project, outside):
    commit(project, MODULE + PICK)
    (project / "test_unmutated.py").write_text(UNMUTATED_REFUSAL_TESTS)
    (project / "original").write_text(MODULE + PICK)
    run = listed(project, "test_unmutated.py::test_pick")
    listed_rows = [r for r in rows(run) if r[:8].strip() in ("KILLED", "REFUSED")]
    assert len(listed_rows) == 6, run.stdout
    assert all(
        r.startswith("REFUSED") and "(without the mutant too, kill_guard refused" in r
        for r in listed_rows
    ), run.stdout
    assert run.returncode == 2
    assert (project / "runs").read_text().count("True") == 1, "one unmutated run"
    assert outside_process.alive(outside)


def test_a_kill_from_below_the_rootdir_reruns_its_test_by_the_summary_s_name(project):
    """The summary names a test from the working folder, and its node id
    from the rootdir above it, as `../plan/tests/...` from server/ does."""
    (project / "pytest.ini").write_text("[pytest]\n")
    sub = project / "sub"
    sub.mkdir()
    (sub / "mod.py").write_text(MODULE)
    subprocess.run([*GIT, "add", "."], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-qm", "sub"], cwd=project, check=True)
    counted(sub, "bound(1, 2) and not bound(3, 3) and bound(4, 4)")
    run = mutate(sub, "a < b", "a > b", "test_counted.py::test_counted")
    assert run.stdout.splitlines()[-1].startswith("REFUSED"), run.stdout + run.stderr
    assert (sub / "runs").read_text() == "False\nTrue\n"


def test_a_kill_by_a_case_whose_id_holds_the_message_dash_reruns_that_case(project):
    """A parametrize id may hold " - ", which also starts the short
    summary's message (PR 582's review)."""
    counted(project, "bound(1, 2) and not bound(3, 3) and bound(4, 4)")
    tests = project / "test_counted.py"
    tests.write_text(
        "import pytest\n"
        + tests.read_text().replace(
            "def test_counted():",
            "@pytest.mark.parametrize('n', [pytest.param(1, id='a - b')])\n"
            "def test_counted(n):",
        )
    )
    run = mutate(project, "a < b", "a > b", "test_counted.py::test_counted")
    assert run.returncode == 2, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1] == (
        "REFUSED  mod.py: 'a < b' -> 'a > b'  (test_counted.py::test_counted[a - b]"
        " fails without the mutant too when run alone, so its kill shows nothing:"
        " make it pass first)"
    ), run.stdout
    assert (project / "runs").read_text() == "False\nTrue\n"


def summary(*lines):
    return "=== short test summary info ===\n" + "".join(f"{line}\n" for line in lines)


@pytest.mark.parametrize(
    "output, clean_status, refused",
    [
        (summary("FAILED t.py::a - assert 0"), 1, True),
        (summary("FAILED t.py::a - assert 0"), 0, False),
        # The rerun found no test by the node id, so it shows nothing.
        (summary("FAILED t.py::a - assert 0"), 5, False),
        (summary("ERROR t.py::a - RuntimeError"), 1, False),
        # None: the rerun ran past its bound, the run's own --timeout, which
        # the rerun is checked to get. A run of the tool for this case failed
        # at load 14 and 20, its mutant's own run past a 3 s bound, in #572's
        # and #580's hand-offs (#580 retro).
        (summary("FAILED t.py::a - assert 0"), None, False),
    ],
)
def test_only_a_failed_test_that_fails_alone_unmutated_refuses_the_kill(
    monkeypatch, output, clean_status, refused
):
    from tools import mutate as tool

    reruns = []

    def rerun(pytest_args, timeout, only=""):
        reruns.append((only, timeout))
        if clean_status is None:
            return None, ""
        return subprocess.CompletedProcess([], clean_status), ""

    monkeypatch.setattr(tool, "_pytest_once", rerun)
    monkeypatch.setattr(tool, "_fails_unmutated", {})
    args = type("Args", (), {"pytest_args": ["t.py"], "timeout": 5})
    why = tool._failed_unmutated(output, args)
    assert (why is not None) is refused, why
    assert reruns == ([("t.py::a", 5)] if output.count("FAILED") else [])


def test_a_failed_test_is_rerun_unmutated_once_for_each_set_of_arguments(monkeypatch):
    """Two of --hand's mutants may run one test, one of them with `-W error`
    (PR 841's review)."""
    from tools import mutate as tool

    reruns = []

    def rerun(pytest_args, timeout, only=""):
        reruns.append((*pytest_args, only))
        return subprocess.CompletedProcess([], 0), ""

    monkeypatch.setattr(tool, "_pytest_once", rerun)
    monkeypatch.setattr(tool, "_fails_unmutated", {})
    runs = [
        (args, node)
        for args in (["t.py"], ["-W", "error", "t.py"])
        for node in ("t.py::a", "t.py::b")
    ]
    for args, node in runs * 2:
        given = type("Args", (), {"pytest_args": args, "timeout": 5})
        tool._failed_unmutated(summary(f"FAILED {node} - assert 0"), given)
    assert reruns == [(*args, node) for args, node in runs]


@pytest.mark.parametrize("found", [True, False])
def test_the_unmutated_rerun_for_a_guard_refusal_gets_the_run_s_bound(
    monkeypatch, found
):
    """The rerun on the restored file is bounded by the run's own --timeout,
    as the kill's rerun is (#580 retro's review)."""
    from tools import mutate as tool

    refusal = "kill_guard refused os.kill(1, 15)"
    reruns = []

    def rerun(pytest_args, timeout, only=""):
        reruns.append((tuple(pytest_args), timeout, only))
        return None, refusal if found else ""

    monkeypatch.setattr(tool, "_pytest_once", rerun)
    monkeypatch.setattr(tool, "_unmutated", {})
    args = type("Args", (), {"pytest_args": ["t.py"], "timeout": 5})
    why = tool._refused_unmutated(
        subprocess.CompletedProcess([], 1), f"{refusal}\n", args
    )
    assert (why is not None) is found, why
    assert reruns == [(("t.py",), 5, "")]


@pytest.mark.parametrize(
    "text, node",
    [
        ("t.py::a - assert 0", "t.py::a"),
        ("t.py::a", "t.py::a"),
        ("t.py::a[a - b] - assert 0", "t.py::a[a - b]"),
        ("t.py::a[a - b]", "t.py::a[a - b]"),
        ("t.py::a - assert [1] - 2", "t.py::a"),
        ("t.py::a[x] - assert [1] - 2", "t.py::a[x]"),
    ],
)
def test_a_summary_line_names_its_whole_node_id(text, node):
    from tools import mutate as tool

    assert tool.summary_node(text) == node
    assert tool.killing_test(summary(f"FAILED {text}")) == f"by {node}"
    assert tool.killing_test(summary(f"ERROR {text}")) == f"by an error in {node}"


def test_listed_refuses_each_kill_by_tests_that_fail_without_it_with_one_run(project):
    commit(project, MODULE + PICK)
    (project / "test_counted.py").write_text(
        COUNTED_TESTS.replace("from mod import bound", "from mod import pick").replace(
            "ASSERT", "pick(1, 1) == 1 and pick(0, 1) == 0 and pick(1, 1) == 0"
        )
    )
    (project / "original").write_text(MODULE + PICK)
    run = listed(project, "test_counted.py::test_counted")
    listed_rows = [r for r in rows(run) if r[:8].strip() in ("KILLED", "REFUSED")]
    assert len(listed_rows) == 6, run.stdout
    assert all(
        r.startswith("REFUSED")
        and r.endswith(
            "(test_counted.py::test_counted fails without the mutant too when run"
            " alone, so its kill shows nothing: make it pass first)"
        )
        for r in listed_rows
    ), run.stdout
    assert run.returncode == 2
    assert (project / "runs").read_text().count("True") == 1, "one unmutated run"


def test_listed_runs_each_mutant_under_the_guard(project, outside):
    with_victim(project)
    run = listed(project, "test_guard.py::test_stops_its_own_sleeper")
    listed_rows = rows(run)
    assert len(listed_rows) >= 3, run.stdout
    assert listed_rows[0].startswith(
        'SURVIVED  victim.py:5  condition  Path("own").exists()  ->  True'
    )
    assert listed_rows[1].startswith(
        'KILLED    victim.py:5  condition  Path("own").exists()  ->  False'
    )
    assert "(kill_guard refused os.kill(" in listed_rows[1]
    assert outside_process.alive(outside)
    assert run.returncode == 1, run.stdout + run.stderr


def test_a_run_under_the_guard_names_it_and_a_test_that_signals_its_own_child_passes(
    project,
):
    with_victim(project)
    run = mutate(
        project,
        'int(Path("own").read_text())',
        'int(Path("own").read_text()) + 0',
        "test_guard.py::test_stops_its_own_sleeper",
        "-v",
        expect="pass",
        file="victim.py",
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "kill_guard: os.kill and os.killpg raises for a pid" in run.stdout
    assert run.stdout.splitlines()[-1].startswith("PASSED  victim.py")


def test_a_pythonpath_of_the_caller_is_kept_beside_the_guard(project, tmp_path_factory):
    folder = tmp_path_factory.mktemp("libs")
    (folder / "sentinel.py").write_text("VALUE = 1\n")
    (project / "test_path.py").write_text(
        "import sentinel\n\n\ndef test_it():\n    assert sentinel.VALUE == 1\n"
    )
    run = mutate(
        project,
        "1 + 1",
        "2",
        "test_path.py::test_it",
        expect="pass",
        env={"PYTHONPATH": str(folder)},
    )
    assert run.returncode == 0, run.stdout + run.stderr


def test_a_mutant_of_the_guard_itself_is_run_under_the_guard_as_it_was_before_it(
    project,
):
    """The run loads the copy of the plugin made before the first mutant, so
    a mutant of tools/kill_guard.py is judged by the tests and not by itself:
    the stand-in plugin's header names the text it had before the mutant."""
    (project / "plugin.py").write_text(
        'def pytest_report_header(config):\n    return "plugin says ORIGINAL"\n'
    )
    subprocess.run([*GIT, "add", "plugin.py"], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-qm", "plugin"], cwd=project, check=True)
    (project / "wrap.py").write_text(
        WRAPPER.format(
            tools=str(TOOL.parent), patch='mutate.GUARD = pathlib.Path("plugin.py")'
        )
    )
    run = mutate(
        project,
        "ORIGINAL",
        "MUTANT",
        "test_mod.py::test_other",
        expect="pass",
        file="plugin.py",
        program="wrap.py",
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "plugin says ORIGINAL" in run.stdout
    assert "MUTANT" not in run.stdout.replace("-> 'MUTANT'", "")
    assert (project / "plugin.py").read_text().count("ORIGINAL") == 1


def test_a_run_with_no_pythonpath_loads_the_guard_too(project):
    run = mutate(
        project,
        "1 + 1",
        "2",
        "test_mod.py::test_other",
        expect="pass",
        unset=("PYTHONPATH",),
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "kill_guard: os.kill and os.killpg raises for a pid" in run.stdout


def test_a_line_that_only_reads_like_a_refusal_does_not_kill_a_passing_run(project):
    """The tool reads the plugin's summary line from a failed run: a test
    that prints one and passes is no refusal."""
    (project / "test_says.py").write_text(
        "def test_says():\n"
        '    print("\\nkill_guard refused os.kill(1, SIGTERM) at x: y", flush=True)\n'
    )
    run = mutate(project, "1 + 1", "2", "-s", "test_says.py::test_says")
    assert run.returncode == 1, run.stdout + run.stderr
    assert "kill_guard refused os.kill(1" in run.stdout
    assert run.stdout.splitlines()[-1].startswith("SURVIVED  mod.py")


def test_a_should_pass_mutant_that_signals_a_process_outside_the_tree_breaks(
    project, outside
):
    with_victim(project)
    run = mutate(
        project,
        *OUTSIDE_BRANCH,
        "test_guard.py::test_stops_its_own_sleeper",
        expect="pass",
        file="victim.py",
    )
    assert run.returncode == 1, run.stdout + run.stderr
    last = run.stdout.splitlines()[-1]
    assert last.startswith("BROKE  victim.py: "), run.stdout
    assert "(by test_guard.py::test_stops_its_own_sleeper; kill_guard refused" in last
    assert outside_process.alive(outside)


def test_the_guard_copy_is_removed_when_the_run_ends(project, tmp_path_factory):
    folder = tmp_path_factory.mktemp("tmp")
    run = mutate(
        project,
        "1 + 1",
        "2",
        "test_mod.py::test_other",
        expect="pass",
        env={"TMPDIR": str(folder)},
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert list(folder.iterdir()) == []


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_a_stop_while_the_guard_copy_is_made_removes_it(
    project, tmp_path_factory, signum
):
    """The stop comes after mkdtemp made the folder and before main() has its
    name: it is delivered once the name is kept, and the folder goes."""
    folder = tmp_path_factory.mktemp("tmp")
    tool = wrapped(
        project,
        "mutate.tempfile.mkdtemp = held_mkdtemp",
        "single",
        "test_mod.py::test_the_bound",
        env={"TMPDIR": str(folder)},
    )
    wait_for(project, "making", tool)
    assert Path((project / "making").read_text()).parent == folder
    tool.send_signal(signum)
    (project / "go").touch()
    _, err = tool.communicate(timeout=30)
    assert tool.returncode == 128 + signum, err
    assert list(folder.iterdir()) == []
    assert (project / "mod.py").read_text() == MODULE
    assert no_lock(project)


def test_a_guard_copy_that_cannot_be_made_ends_the_run_on_that_error(project):
    tool = wrapped(
        project,
        "mutate.tempfile.mkdtemp = failing_mkdtemp",
        "single",
        "test_mod.py::test_the_bound",
    )
    _, err = tool.communicate(timeout=30)
    assert tool.returncode == 1, err
    assert err.splitlines()[-1] == "OSError: no room for the guard"
    assert "During handling" not in err
    assert (project / "mod.py").read_text() == MODULE


def test_a_second_signal_while_the_guard_copy_is_removed_waits_for_it(
    project, tmp_path_factory
):
    folder = tmp_path_factory.mktemp("tmp")
    tool = wrapped(
        project,
        "mutate.shutil.rmtree = slow_rmtree",
        "single",
        "test_mod.py::test_waits",
        env={"TMPDIR": str(folder)},
    )
    wait_for(project, "started", tool)
    tool.send_signal(signal.SIGTERM)
    wait_for(project, "removing", tool)
    tool.send_signal(signal.SIGTERM)
    _, err = tool.communicate(timeout=30)
    assert tool.returncode == 128 + signal.SIGTERM, err
    assert Path((project / "removing").read_text()).parent == folder
    assert list(folder.iterdir()) == []
    assert (project / "mod.py").read_text() == MODULE
    assert no_lock(project)


def test_after_a_sigkill_the_guard_copy_is_left_and_the_next_run_goes_on(
    project, tmp_path_factory
):
    """As the mutant and the lock are left; the next run makes a copy of its
    own, and removes only that."""
    folder = tmp_path_factory.mktemp("tmp")
    tmpdir = {"TMPDIR": str(folder)}
    tool = mutate(
        project, "1 + 1", "2", "test_mod.py::test_waits", wait=True, env=tmpdir
    )
    started(project, tool)
    tool.kill()
    tool.wait(timeout=30)
    left = list(folder.iterdir())
    # Beside it a __pycache__, unless PYTHONDONTWRITEBYTECODE is set.
    copy = (left[0] / "kill_guard.py").read_bytes()
    assert copy == (TOOL.parent / "kill_guard.py").read_bytes()
    assert len(left) == 1
    subprocess.run([*GIT, "checkout", "mod.py"], cwd=project, check=True)
    for lock in (project / ".git").glob("mutate-*.lock"):
        lock.unlink()
    run = mutate(project, "a < b", "a <= b", "test_mod.py::test_the_bound", env=tmpdir)
    assert run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines()[-1].startswith("KILLED  mod.py")
    assert list(folder.iterdir()) == left


STRAY_TEST = """\
import subprocess
from pathlib import Path

from mod import twice


def test_leaves_a_sleep():
    sleep = subprocess.Popen(["sleep", "1000"], start_new_session=True)
    with open("stray", "a") as stray:
        stray.write(f"{sleep.pid}\\n")
    assert twice() == 2
"""


def test_a_process_the_run_left_running_is_named_and_killed(project):
    """#463's hang mutants left load scripts asleep, each in a session of
    its own, seen only with `pgrep -fa 'sleep 100000'` (#463 retro)."""
    (project / "test_stray.py").write_text(STRAY_TEST)
    subprocess.run([*GIT, "add", "."], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-qm", "stray"], cwd=project, check=True)
    run = mutate(project, "1 + 1", "1 + 2", "test_stray.py::test_leaves_a_sleep")
    # The mutant's run, then the killing test's alone on the restored file.
    pid, clean_pid = map(int, (project / "stray").read_text().split())
    last = run.stdout.splitlines()[-1]
    assert last.startswith("KILLED  mod.py"), run.stdout + run.stderr
    assert last.endswith(f"; left 1 processes running, now killed: {pid} sleep)")
    for each in (pid, clean_pid):
        assert (
            not Path(f"/proc/{each}").exists()
            or "Z" in (Path(f"/proc/{each}/stat").read_text().split()[2])
        )


def test_a_run_that_leaves_nothing_names_nothing(project):
    run = mutate(project, "a < b", "a <= b", "test_mod.py::test_the_bound")
    assert "left" not in run.stdout.splitlines()[-1]


SCAFFOLD_TEST = """\
from mod import twice


class Tab:
    pass


def test_reads_the_tab():
    tab = Tab()
    if twice() != 2:
        {raises}


def unbound():
    if False:
        late = 1
    return late
"""


@pytest.mark.parametrize(
    "raises, error",
    [
        ('tab.blocker.send("Network.enable")', "AttributeError"),
        ("blocker", "NameError"),
        ("unbound()", "UnboundLocalError"),
        ("tab()", "TypeError"),
    ],
)
def test_a_kill_on_a_scaffolding_error_says_it_was_no_assert(project, raises, error):
    """#409's m2 read KILLED on `tab.blocker`'s AttributeError in its own
    test, which the mutant reached, not on an assert (#409 retro)."""
    (project / "test_scaffold.py").write_text(SCAFFOLD_TEST.format(raises=raises))
    subprocess.run([*GIT, "add", "."], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-qm", "scaffold"], cwd=project, check=True)
    run = mutate(project, "1 + 1", "1 + 2", "test_scaffold.py::test_reads_the_tab")
    last = run.stdout.splitlines()[-1]
    assert last.startswith("KILLED  mod.py"), run.stdout
    assert last.endswith(f"failed on {error}, not an assert)"), run.stdout


@pytest.mark.parametrize("tb", ["--tb=no", "--tb=native"])
def test_a_kill_with_no_traceback_line_names_no_error(project, tb):
    """`--tb=no` prints no failures section, and `--tb=native` no
    `file.py:N: Error` line, so no error is named."""
    (project / "test_scaffold.py").write_text(
        SCAFFOLD_TEST.format(raises='tab.blocker.send("Network.enable")')
    )
    subprocess.run([*GIT, "add", "."], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-qm", "scaffold"], cwd=project, check=True)
    run = mutate(project, "1 + 1", "1 + 2", tb, "test_scaffold.py::test_reads_the_tab")
    assert run.stdout.splitlines()[-1] == (
        "KILLED  mod.py: '1 + 1' -> '1 + 2'  (by test_scaffold.py::test_reads_the_tab)"
    )


def test_a_kill_on_an_assert_names_no_error(project):
    run = mutate(project, "a < b", "a <= b", "test_mod.py::test_the_bound")
    assert "not an assert" not in run.stdout.splitlines()[-1]


SOMETIMES_TEST = """\
from pathlib import Path

from mod import twice


def test_sometimes():
    runs = Path("runs")
    n = int(runs.read_text()) if runs.exists() else 0
    runs.write_text(str(n + 1))
    assert twice() == 2 or n % 2
"""


@pytest.mark.parametrize("count", [["--count", "4"], ["--count=4"]])
def test_a_kill_under_count_gives_the_runs_it_failed_in(project, count):
    """#409's mutant that deleted stop_sending survived a run, then was
    killed in only some of its repeats: a kill by chance (#409 retro)."""
    (project / "test_sometimes.py").write_text(SOMETIMES_TEST)
    subprocess.run([*GIT, "add", "."], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-qm", "sometimes"], cwd=project, check=True)
    run = mutate(project, "1 + 1", "1 + 2", *count, "test_sometimes.py::test_sometimes")
    last = run.stdout.splitlines()[-1]
    assert last == (
        "KILLED  mod.py: '1 + 1' -> '1 + 2'"
        "  (by test_sometimes.py::test_sometimes[1-4]; failed in 2 of 4 runs)"
    ), run.stdout + run.stderr


# A shell script and its test, for the shell mutants (#549 retro).
SCRIPT = '#!/bin/bash\n[ "$1" = ok ] || exit 3\necho fine\n'
SCRIPT_TESTS = """\
import subprocess


def test_a_bad_argument_exits_3():
    assert subprocess.run(["bash", "tool", "bad"]).returncode == 3
"""


def with_script(project):
    """`tool`, with no extension, added by the last commit."""
    (project / "tool").write_text(SCRIPT)
    (project / "test_tool.py").write_text(SCRIPT_TESTS)
    subprocess.run([*GIT, "add", "tool"], cwd=project, check=True)
    subprocess.run([*GIT, "commit", "-qm", "tool"], cwd=project, check=True)


def test_listed_runs_a_shell_scripts_mutants(project):
    """#549's twelve untested branches of dev.sh were reached by no listed
    mutant, since `--listed` skipped shell files (#549 retro)."""
    with_script(project)
    run = listed(project, "test_tool.py::test_a_bad_argument_exits_3")
    assert rows(run)[:1] == ["KILLED    tool:2  fallback  || exit 3  ->  || true"], (
        run.stdout
    )
    assert "1 listed: 1 KILLED" in run.stdout
    assert (project / "tool").read_text() == SCRIPT


def test_a_shell_mutant_that_does_not_parse_is_refused(project):
    with_script(project)
    run = mutate(
        project,
        "|| exit 3",
        "|| (exit 3",
        "test_tool.py::test_a_bad_argument_exits_3",
        file="tool",
    )
    assert run.returncode == 2, run.stdout + run.stderr
    assert "the mutant does not parse as shell (" in run.stderr
    assert (project / "tool").read_text() == SCRIPT


def test_a_shell_script_that_did_not_parse_is_not_refused_for_it(project):
    with_script(project)
    # An `if` with no `fi`, after the shebang that makes it a shell script.
    (project / "tool").write_text(SCRIPT.replace("\n", "\nif true; then\n", 1))
    subprocess.run([*GIT, "commit", "-qam", "broken"], cwd=project, check=True)
    run = mutate(
        project,
        "|| exit 3",
        "|| (exit 3",
        "test_tool.py::test_a_bad_argument_exits_3",
        file="tool",
    )
    assert "does not parse as shell" not in run.stderr, run.stderr
    # Refused for the test the unmutated script fails, not for the parse.
    assert run.stdout.splitlines()[-1].endswith(
        "(test_tool.py::test_a_bad_argument_exits_3 fails without the mutant too"
        " when run alone, so its kill shows nothing: make it pass first)"
    ), run.stdout
