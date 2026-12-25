"""The WebKit renderer guard (#702), with stand-ins: a process named
`WPEWebProcess` that holds a set amount of memory, as a renderer whose page
hung piles up camera frames. The browser harness's own use of it is in
`ui/tests/browser/test_harness.py`."""

import contextlib
import os
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from ui.tests.browser import renderer_guard
from ui.tests.browser.renderer_guard import RendererGuard

# The stand-ins' cap and sizes, in MB, far enough apart that a stand-in's
# own interpreter never decides a case.
CAP_MB = 60
OVER_MB = 120
UNDER_MB = 5
# How long a kill may take: the guard's poll, POLL_S, with 4.5 s to spare
# for a loaded machine.
KILL_WAIT_S = renderer_guard.POLL_S + 4.5
# A bounded block's time in these tests.
BOUND_S = 0.5
# A block that ends in time: it spans IN_TIME_S, three of the guard's
# polls, and ends 1.5 s before its bound; it is then watched for WATCH_S,
# past its deadline by a poll and 0.5 s to spare.
IN_TIME_BOUND_S = 3
IN_TIME_S = IN_TIME_BOUND_S - 1.5
WATCH_S = IN_TIME_BOUND_S - IN_TIME_S + renderer_guard.POLL_S + 0.5

HOLD = """import sys, time
held = b"x" * (int(sys.argv[1]) * 1_000_000)
print("ready", flush=True)
time.sleep(60)
"""


@pytest.fixture
def stand_in(tmp_path):
    """Starts a process named `name` (WPEWebProcess unless told) holding
    `mb` MB, a child of this test's process, and waits until it holds it."""
    started = []

    def start(mb, name="WPEWebProcess", orphan=False):
        exe = tmp_path / name
        if not exe.exists():
            exe.symlink_to(sys.executable)
        command = [str(exe), "-c", HOLD, str(mb)]
        if orphan:
            # Its parent exits at once, so it belongs to no process of this
            # test, as another worker's or another session's renderer.
            command = ["sh", "-c", '"$@" & echo $!', "sh", *command]
        process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True)
        if orphan:
            # The shell's line, its child's pid, and the child's ready line,
            # which shares the pipe, in either order.
            lines = {process.stdout.readline(), process.stdout.readline()}
            assert "ready\n" in lines
            process.wait()
            (pid,) = (int(line) for line in lines - {"ready\n"})
            started.append(pid)
            return pid
        assert process.stdout.readline() == "ready\n"
        started.append(process.pid)
        return process

    yield start
    for pid in started:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)


def rss_mb(pid) -> int:
    try:
        with open(f"/proc/{pid}/status") as f:
            line = next(x for x in f if x.startswith("VmRSS:"))
    except OSError, StopIteration:
        return 0
    return int(line.split()[1]) // 1000


def alive(pid) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    with open(f"/proc/{pid}/status") as f:
        return "\nState:\tZ" not in "\n" + f.read()


@pytest.fixture
def guard():
    found = []

    def make(**kwargs):
        made = RendererGuard(cap_kb=CAP_MB * 1000, **kwargs)
        found.append(made)
        return made

    yield make
    for made in found:
        assert stops_in_time(made), "the guard's stop() did not return"


def stops_in_time(made) -> bool:
    """Whether `made.stop()` returns within KILL_WAIT_S. It runs on a thread
    of its own, so a guard whose thread never ends fails its test rather
    than hanging the run."""
    stopping = threading.Thread(target=made.stop, daemon=True)
    stopping.start()
    stopping.join(KILL_WAIT_S)
    return not stopping.is_alive()


def test_a_guard_stops_in_time(guard):
    """stop() ends the guard's thread within KILL_WAIT_S. First in the
    file, so a guard that never stops fails here before any other test."""
    assert stops_in_time(guard())


def test_a_renderer_past_the_cap_is_killed_and_named(guard, stand_in):
    """A stand-in past CAP_MB is killed by the guard's own thread within
    KILL_WAIT_S, and the report names the pid, the cap, the memory it read
    and #702's deadlock as a known cause, and no hang (#865)."""
    watching = guard()
    renderer = stand_in(OVER_MB)
    assert renderer.wait(timeout=KILL_WAIT_S) == -signal.SIGKILL
    report = watching.report()
    named = f"WPEWebProcess {renderer.pid} passed {CAP_MB} MB of resident memory ("
    assert named in report
    read, _, cause = report.partition(named)[2].partition(" MB); ")
    assert int(read) > CAP_MB
    assert cause == (
        "#702's deadlock of Playwright's WebKit in GStreamer is one known cause"
    )


def test_the_cap_kills_a_hung_renderer_before_1_gb():
    """A renderer growing by GROWTH_KB_S is killed before 1 GB even when the
    poll that finds it past CAP_KB comes as late as a poll has under load:
    POLL_S after the check before it returned, and CHECK_DELAY_S more. The
    largest healthy renderer seen, HEALTHY_KB, is under the cap."""
    latest_poll_s = renderer_guard.POLL_S + renderer_guard.CHECK_DELAY_S
    reached_kb = renderer_guard.CAP_KB + renderer_guard.GROWTH_KB_S * latest_poll_s
    assert reached_kb < 1_000_000
    assert renderer_guard.HEALTHY_KB < renderer_guard.CAP_KB


def test_a_renderer_under_the_cap_is_left_alone(guard, stand_in):
    watching = guard()
    renderer = stand_in(UNDER_MB)
    watching.check()
    assert renderer.poll() is None
    assert watching.report() is None


def test_a_renderer_there_before_the_guard_is_never_killed(guard, stand_in):
    """A renderer the browser started before the test's guard, such as an
    earlier test's, is not this test's."""
    renderer = stand_in(OVER_MB)
    watching = guard()
    watching.check()
    assert renderer.poll() is None
    assert watching.report() is None


def test_a_stopped_guard_leaves_none_of_its_tests_renderers(guard, stand_in):
    """WebKit closes a context without waiting for its renderers, and a
    renderer still running after the close is in the `before` set of every
    later test's guard, which never kills it (#702). stop() kills every renderer
    its test started, under the cap or not, reports none, and leaves a
    renderer from before the guard alone."""
    earlier = stand_in(UNDER_MB)
    watching = guard()
    renderer = stand_in(UNDER_MB)
    watching.stop()
    assert renderer.wait(timeout=KILL_WAIT_S) == -signal.SIGKILL
    assert watching.report() is None
    assert earlier.poll() is None


def test_a_stop_passes_over_a_renderer_that_ended_as_it_was_listed(
    guard, stand_in, monkeypatch
):
    """A renderer can end between stop()'s listing and its kill: stop()
    returns all the same. Here the listing names a stand-in that has ended
    and been reaped, whose pid no process holds."""
    watching = guard()
    ended = stand_in(UNDER_MB)
    ended.kill()
    ended.wait()
    with monkeypatch.context() as patched:
        patched.setattr(renderer_guard, "renderers", lambda *_: {ended.pid: 0})
        watching.stop()
    assert watching.report() is None


def test_another_process_trees_renderer_is_never_killed(guard, stand_in):
    """A renderer that is no descendant of this process, as another
    worker's or another session's, is never killed, past the cap or not."""
    watching = guard()
    other = stand_in(OVER_MB, orphan=True)
    assert rss_mb(other) >= OVER_MB
    watching.check()
    assert alive(other)
    assert watching.report() is None


def test_a_process_of_another_name_is_left_alone(guard, stand_in):
    watching = guard()
    other = stand_in(OVER_MB, name="python-stand-in")
    watching.check()
    assert other.poll() is None
    assert watching.report() is None


def test_a_bounded_block_that_outlasts_its_time_kills_the_tests_renderers(
    guard, stand_in
):
    """A page that stops answering leaves the harness's read waiting: once
    the block's BOUND_S pass, the guard kills every renderer the test
    started, under the cap or not, which ends the wait, and names the block,
    with #702's deadlock as one known cause. A renderer from before the
    guard is left alone."""
    earlier = stand_in(UNDER_MB)
    watching = guard()
    renderer = stand_in(UNDER_MB)
    with watching.bounded(BOUND_S, "a stuck read"):
        assert renderer.wait(timeout=KILL_WAIT_S) == -signal.SIGKILL
    report = watching.report()
    assert (
        f"WPEWebProcess {renderer.pid} stopped answering for {BOUND_S} s (a stuck read)"
        in report
    )
    assert (
        "#702's deadlock of Playwright's WebKit in GStreamer is one known cause"
        in report
    )
    assert earlier.poll() is None


def test_a_bounded_block_that_ends_in_time_kills_nothing(guard, stand_in):
    """A block that ends before its bound kills nothing while it runs, nor
    once its deadline has passed."""
    watching = guard()
    renderer = stand_in(UNDER_MB)
    with watching.bounded(IN_TIME_BOUND_S, "a quick read"):
        time.sleep(IN_TIME_S)
    time.sleep(WATCH_S)
    watching.check()
    assert renderer.poll() is None
    assert watching.report() is None


def test_a_kill_is_reported_once(guard, stand_in):
    watching = guard()
    renderer = stand_in(OVER_MB)
    assert renderer.wait(timeout=KILL_WAIT_S) == -signal.SIGKILL
    assert watching.report() is not None
    assert watching.report() is None


@pytest.mark.parametrize("poll", ["the same poll", "the next poll"])
def test_a_renderer_the_cap_and_a_bound_both_kill_is_named_once(guard, stand_in, poll):
    """A renderer past the cap whose block outlasts its bound, in the poll
    that kills it or in the next, before its parent reaps it, is killed and
    named once, by the cap."""
    watching = guard()
    watching.stop()
    renderer = stand_in(OVER_MB)
    if poll == "the next poll":
        watching.check()
    with watching.bounded(0, "a stuck read"):
        time.sleep(0.01)
        watching.check()
    report = watching.report()
    assert report.count(f"WPEWebProcess {renderer.pid} ") == 1
    assert f"WPEWebProcess {renderer.pid} passed {CAP_MB} MB" in report


def test_a_block_entered_as_a_check_reads_the_last_ones_deadline_keeps_its_own(
    guard, stand_in, monkeypatch
):
    """check() reads the deadline, then clears it once it has passed. A
    block entered between the two, here held open for 1 s, keeps its own
    deadline, and outlasting it kills the test's renderer."""
    watching = guard()
    watching.stop()
    read, release = threading.Event(), threading.Event()
    checker = threading.Thread(target=watching.check)
    monotonic = time.monotonic

    def held_monotonic():
        if threading.current_thread() is checker:
            read.set()
            release.wait(KILL_WAIT_S)
        return monotonic()

    monkeypatch.setattr(
        renderer_guard, "time", SimpleNamespace(monotonic=held_monotonic)
    )
    with watching.bounded(0, "block A"):
        time.sleep(0.01)
        checker.start()
        assert read.wait(KILL_WAIT_S)
    renderer = stand_in(UNDER_MB)
    threading.Timer(1, release.set).start()
    with watching.bounded(0, "block B"):
        checker.join(KILL_WAIT_S)
        time.sleep(0.01)
        watching.check()
    assert renderer.wait(timeout=KILL_WAIT_S) == -signal.SIGKILL
    assert "stopped answering for 0 s (block B)" in watching.report()
