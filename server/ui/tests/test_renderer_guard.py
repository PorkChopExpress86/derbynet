"""The WebKit renderer guard (#702), with stand-ins: a process named
`WPEWebProcess` that holds a set amount of memory, as a renderer whose page
hung piles up camera frames. The browser harness's own use of it is in
`ui/tests/browser/test_harness.py`."""

import os
import signal
import subprocess
import sys
import time

import pytest

from ui.tests.browser.renderer_guard import RendererGuard

# The stand-ins' cap and sizes, in MB, far enough apart that a stand-in's
# own interpreter never decides a case.
CAP_MB = 60
OVER_MB = 120
UNDER_MB = 5
KILL_WAIT_S = 5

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
            pid = int(process.stdout.readline())
            process.wait()
            started.append(pid)
            deadline = time.monotonic() + KILL_WAIT_S
            while rss_mb(pid) < mb and time.monotonic() < deadline:
                time.sleep(0.05)
            return pid
        assert process.stdout.readline() == "ready\n"
        started.append(process)
        return process

    yield start
    for p in started:
        try:
            os.kill(p if isinstance(p, int) else p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        if not isinstance(p, int):
            p.wait()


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
        made.stop()


def test_a_renderer_past_the_cap_is_killed_and_named(guard, stand_in):
    """The 120 MB stand-in passes the 60 MB cap: the guard's own thread
    kills it within 5 s, and its failure names #702, the pid and the cap."""
    watching = guard()
    renderer = stand_in(OVER_MB)
    assert renderer.wait(timeout=KILL_WAIT_S) == -signal.SIGKILL
    failure = watching.failure()
    assert "#702" in failure
    assert f"WPEWebProcess {renderer.pid} passed {CAP_MB} MB" in failure


def test_a_renderer_under_the_cap_is_left_alone(guard, stand_in):
    watching = guard()
    renderer = stand_in(UNDER_MB)
    watching.check()
    assert renderer.poll() is None
    assert watching.failure() is None


def test_a_renderer_there_before_the_guard_is_never_killed(guard, stand_in):
    """One the browser started before the test's guard, such as an earlier
    test's, is not this test's."""
    renderer = stand_in(OVER_MB)
    watching = guard()
    watching.check()
    assert renderer.poll() is None
    assert watching.failure() is None


def test_another_process_trees_renderer_is_never_killed(guard, stand_in):
    """A renderer that is no descendant of this process, as another
    worker's or another session's, is never killed, past the cap or not."""
    watching = guard()
    other = stand_in(OVER_MB, orphan=True)
    assert rss_mb(other) >= OVER_MB
    watching.check()
    assert alive(other)
    assert watching.failure() is None


def test_a_process_of_another_name_is_left_alone(guard, stand_in):
    watching = guard()
    other = stand_in(OVER_MB, name="python-stand-in")
    watching.check()
    assert other.poll() is None
    assert watching.failure() is None


def test_a_bounded_block_that_outlasts_its_time_kills_the_tests_renderers(
    guard, stand_in
):
    """A page that stops answering leaves the harness's read waiting: the
    block's 0.5 s pass, the guard kills every renderer of the test, under
    the cap or not, which ends the wait, and names the block."""
    watching = guard()
    renderer = stand_in(UNDER_MB)
    with watching.bounded(0.5, "a stuck read"):
        assert renderer.wait(timeout=KILL_WAIT_S) == -signal.SIGKILL
    assert (
        f"WPEWebProcess {renderer.pid} stopped answering for 0.5 s (a stuck read)"
        in watching.failure()
    )


def test_a_bounded_block_that_ends_in_time_kills_nothing(guard, stand_in):
    watching = guard()
    renderer = stand_in(UNDER_MB)
    with watching.bounded(5, "a quick read"):
        time.sleep(1)
    watching.check()
    assert renderer.poll() is None
    assert watching.failure() is None
