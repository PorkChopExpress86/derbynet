"""A pytest plugin that makes `os.kill` and `os.killpg` refuse a process the
test run did not start (#448).

On 2026-11-17 a mutant of `tools/detach.sh` changed `session $$` to
`session $PPID`. Under `setsid -f` that is `systemd --user`, and a test's
`os.killpg` on the parsed pid ended the owner's desktop session twice. A
mutation round deliberately makes a parsed pid wrong, so every pytest run
`tools/mutate.py` starts loads this plugin (`-p kill_guard`, with this
folder on the child's PYTHONPATH):

- a signal sent to a pid, or to a process group, that is not this pytest
  process or one it started raises KillRefused. A process is the run's when
  this one is among its parents (the chain read from `/proc/<pid>/stat`,
  afresh at each call), or when it carries the run's token in its
  environment (`MARK`). The token covers a process `setsid -f` or a killed
  parent left to the subreaper, which no parent chain reaches:
  `--kill-guard-print` over the tests that signal such processes showed
  tests/test_detach.py's `stop()`, `test_pytest_under_load.py`'s
  `kill_all()`, `test_mutate.py`'s `project` fixture and
  `test_ubuntu_mirror.py`'s dpkg-lock test refused by the chain alone. A
  guard installed over another in the same process, as test_kill_guard.py
  installs one under mutate.py's, shares its token: one run, one token. The
  error is a BaseException, so a cleanup's `except Exception` or
  `suppress(OSError)` does not take it for "already gone". The message
  names the pid, its `comm` and the call site. Signal 0, an existence
  check, passes through;
- the run records each refusal, and the test that took one fails even when
  it swallowed the exception, so a mutant that reaches the guard reads
  KILLED, never SURVIVED (`pytest_runtest_makereport`). The terminal summary
  lists each as a `kill_guard refused ...` line, which `mutate.py` reads;
- `--kill-guard-print` sends nothing and raises nothing: each refusal is
  recorded and listed, so a run shows what the guard would refuse before
  anything signals a real process (memory note `killpg-checks-target.md`).

A group is the run's when its leader is. When the leader is gone, or is dead
and not known for the run's, the group may live on, so its processes are
signalled one by one, each through a handle of its own (`signal_each()`): one
that the guard did not check gets no signal, whatever /proc showed. A group
with no process left reads as ProcessLookupError, with nothing signalled.

A process that has ended and is not reaped yet reads as gone too, unless its
parents lead to the run (#842): its token went with its environment, and no
signal reaches it. It counts as ended only when one read of its
`/proc/<pid>/stat` gives state Z and no other thread (`has_ended()`); a live
process with no token to read is refused.

The signal goes through a handle opened before the check, the target's
`/proc/<pid>` directory, which `pidfd_send_signal` takes for a pidfd: only
the process the check read, or the group it leads, can receive it, and one
that exited and whose pid was reused is never the target. A group goes
through its leader's handle with `PIDFD_SIGNAL_PROCESS_GROUP`. A kernel older
than 6.9 refuses that flag (EINVAL): there the group is checked and then
signalled by number, so a group reused in between is a residual race.

What it does not cover: a `kill` command a test or a script under test runs
(`subprocess.run(["kill", ...])`), `signal.pthread_kill` and
`signal.pidfd_send_signal`.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import os
import signal
import time
import traceback
import uuid
from pathlib import Path
from typing import NamedTuple, NoReturn

import pytest

OPTION = "kill_guard_print"
# Set in the run's environment to a token of its own: a process the run
# started carries it through `setsid -f`, which leaves it no parent in the run.
MARK = "DERBYNET_KILL_GUARD"
# include/uapi/linux/pidfd.h, Linux 6.9.
PIDFD_SIGNAL_PROCESS_GROUP = 4
# include/linux/sched.h: the task is on its way out. A bit of the flags of
# /proc/<pid>/stat.
PF_EXITING = 0x4
# How long a process that is ending is waited for before it is refused. It
# takes milliseconds, and longer for one with much memory or on a loaded
# machine; the bound is for one that is stuck.
ENDING_SECONDS = 5
# How often a group with no leader to go by is listed while new processes show
# up in it, before it is refused. Two or three do for one that settles.
LISTINGS = 100


class KillRefused(BaseException):
    """A signal to a process outside this run; nothing was sent."""


class State:
    """What `install()` changed, and what the run has refused since."""

    token = ""
    earlier_mark = None
    real_kill = None
    real_killpg = None
    installed = False
    print_only = False
    refusals: list[str]
    pending: list[str]


class Stat(NamedTuple):
    """What one read of /proc/<pid>/stat says of a process."""

    comm: str
    parent: int
    group: int
    # Its main thread is on its way out, or has ended.
    ending: bool
    # It has ended, with no thread left to run, and waits to be reaped.
    dead: bool
    # In clock ticks since boot: with the pid, it names one process for good.
    started: int


def stat(pid: int) -> Stat:
    """The `Stat` of a pid; OSError when it is gone. Read afresh at each
    call, so no process is taken for a descendant that was one a moment ago."""
    text = Path(f"/proc/{pid}/stat").read_text()
    comm = text[text.index("(") + 1 : text.rindex(")")]
    # proc(5)'s fields from the third, the state.
    fields = text[text.rindex(")") + 2 :].split()
    ending = bool(int(fields[6]) & PF_EXITING)
    # State Z is the main thread's: a live process whose main thread has ended
    # reads Z too, with the threads that run on in its count, or none for a
    # moment while one of them runs another program.
    dead = fields[0] == "Z" and int(fields[17]) == 1
    parent, group, started = int(fields[1]), int(fields[2]), int(fields[19])
    return Stat(comm, parent, group, ending, dead, started)


def has_ended(pid: int) -> bool:
    """Whether `pid` is dead and waits to be reaped. One that is ending loses
    its environment before it is dead, so it is waited for, no longer than
    ENDING_SECONDS: the kernel's flag decides the wait, never the answer.
    Raises OSError when it is gone."""
    deadline = time.monotonic() + ENDING_SECONDS
    while (now := stat(pid)).ending and not now.dead:
        if time.monotonic() >= deadline:
            return False
        # Of the order of an ending process's last steps, and no busy loop.
        time.sleep(0.001)
    return now.dead


def comm_of(pid: int) -> str:
    try:
        return stat(pid).comm
    except OSError:
        return "?"


def carries_mark(pid: int) -> bool:
    """Whether the process was started with this run's token in its
    environment, as every process the run started is unless the test gave it
    an environment of its own. An unreadable environment is not the run's."""
    try:
        environ = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except OSError:
        return False
    return f"{MARK}={State.token}".encode() in environ


def is_ours(pid: int, me: int) -> bool:
    """Whether `pid` is `me`, has `me` among its parents, or carries the
    run's mark (a process `setsid -f` parted from its parents). Raises
    OSError when a process on the way is gone, or when `pid` has ended and
    is not reaped, whose environment is gone: that reads as not provable,
    and the caller says so."""
    leader = pid
    while pid > 0:
        if pid == me:
            return True
        pid = stat(pid).parent
    if carries_mark(leader):
        return True
    if has_ended(leader):
        raise ProcessLookupError(errno.ESRCH, "it has ended, and is not reaped yet")
    return False


def leader_of(pid: int) -> int | None:
    """The group a `kill(pid, ...)` with `pid` <= 0 names, by its leader's
    pid: the group `-pid` names, or the caller's own for 0. None for -1,
    which names every process the caller may signal."""
    if pid == -1:
        return None
    if pid == 0:
        return os.getpgrp()
    return abs(pid)


def call_site() -> str:
    for frame in reversed(traceback.extract_stack()):
        if Path(frame.filename) != Path(__file__):
            return f"{frame.filename}:{frame.lineno} in {frame.name}"
    return "?"


def refuse(call: str, pid: int, why: str) -> NoReturn:
    """Records the refusal and raises KillRefused."""
    message = (
        f"kill_guard refused {call} at {call_site()}: {why}"
        f" (pid {pid}, comm {comm_of(pid)!r})"
    )
    State.refusals.append(message)
    State.pending.append(message)
    raise KillRefused(message)


def check(call: str, pid: int) -> None:
    """Returns when `pid` is this run's; raises KillRefused for a process
    not this run's, and ProcessLookupError for one that is gone, or has ended
    and carries nothing to tell whose it was. Sends nothing."""
    try:
        ours = is_ours(pid, os.getpid())
    except OSError as error:
        raise ProcessLookupError(
            errno.ESRCH,
            f"kill_guard: pid {pid} is gone ({error}); nothing was signalled",
        ) from None
    if not ours:
        refuse(
            call,
            pid,
            f"it is neither this pytest run (pid {os.getpid()}) nor a process"
            f" it started (a child, or one that carries its {MARK})",
        )


def members(pgid: int) -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    """The live processes of group `pgid`, and the dead ones not reaped yet,
    from /proc: the pid and start time of each."""
    live, dead = set(), set()
    for entry in os.scandir("/proc"):
        if entry.name.isdigit():
            pid = int(entry.name)
            try:
                now = stat(pid)
            except OSError:
                continue
            if now.group == pgid:
                (dead if now.dead else live).add((pid, now.started))
    return live, dead


def hold(call: str, pid: int) -> int | None:
    """A handle on the process `pid`, opened before its check: its /proc
    directory, which `pidfd_send_signal` takes for a pidfd. None when it is
    gone."""
    try:
        return os.open(f"/proc/{pid}", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as error:
        refuse(call, pid, f"no handle to hold it by ({error}); not signalled")


def signal_one(call: str, pid: int, sig) -> None:
    handle = hold(call, pid)
    if handle is None:
        raise ProcessLookupError(
            errno.ESRCH, f"kill_guard: pid {pid} is gone; nothing was signalled"
        )
    try:
        check(call, pid)
        signal.pidfd_send_signal(handle, sig)
    finally:
        os.close(handle)


def signal_each(call: str, pgid: int, sig) -> None:
    """Signals the processes of group `pgid`, whose leader is gone or dead,
    one by one and each once, through a handle opened before its check. All
    that a listing finds are checked before one is signalled, and the first
    that is not this run's raises KillRefused.

    The group is listed until nothing in it is new, since a process can start
    another and end while /proc is read, and the listing then lacks the new
    one. One that no listing has gets no signal."""
    done, signalled = set(), set()
    for _ in range(LISTINGS):
        live, dead = members(pgid)
        if live | dead <= done:
            if signalled:
                return
            raise ProcessLookupError(
                errno.ESRCH,
                f"kill_guard: group {pgid} has no process left; nothing was signalled",
            )
        with contextlib.ExitStack() as held:
            checked = {}
            for pid, started in sorted(live - done):
                handle = hold(call, pid)
                if handle is None:
                    continue
                held.callback(os.close, handle)
                # One that has ended since is dead or gone in the next listing.
                with contextlib.suppress(OSError):
                    now = stat(pid)
                    if (now.group, now.started) == (pgid, started):
                        check(call, pid)
                        checked[pid, started] = handle
            for one, handle in checked.items():
                with contextlib.suppress(ProcessLookupError):
                    signal.pidfd_send_signal(handle, sig)
                    signalled.add(one)
        done = dead | signalled
    refuse(
        call,
        pgid,
        f"its group still starts processes after {LISTINGS} listings;"
        f" signalled: {len(signalled)}",
    )


def signal_group(call: str, pgid: int, sig, by_number) -> None:
    """Signals group `pgid` through its leader's handle, or each process of it
    when the leader is gone or dead. `by_number`, the real call, signals the
    group instead on a kernel that refuses the handle's flag."""
    handle = hold(call, pgid)
    if handle is None:
        signal_each(call, pgid, sig)
        return
    try:
        try:
            check(call, pgid)
        except ProcessLookupError:
            # Dead with nothing to tell whose it was. A dead child of the run
            # passes the check by its parents, and answers for its group.
            signal_each(call, pgid, sig)
            return
        try:
            signal.pidfd_send_signal(handle, sig, None, PIDFD_SIGNAL_PROCESS_GROUP)
        except OSError as error:
            if error.errno != errno.EINVAL:
                raise
            by_number()
    finally:
        os.close(handle)


def signame(sig) -> str:
    try:
        return signal.Signals(sig).name
    except ValueError:
        return str(int(sig))


def printed_only(guarded):
    """`guarded` as `os.kill` or `os.killpg`: it takes the target as an int
    and returns None; in print mode a refusal returns too, unsent."""

    @functools.wraps(guarded)
    def call(target, sig):
        try:
            guarded(int(target), sig)
        except KillRefused:
            if not State.print_only:
                raise

    return call


@printed_only
def guarded_killpg(pgid: int, sig) -> None:
    if int(sig) == 0:
        State.real_killpg(pgid, sig)
        return
    call = f"os.killpg({pgid}, {signame(sig)})"
    signal_group(call, pgid, sig, lambda: State.real_killpg(pgid, sig))


@printed_only
def guarded_kill(pid: int, sig) -> None:
    if int(sig) == 0:
        State.real_kill(pid, sig)
        return
    call = f"os.kill({pid}, {signame(sig)})"
    if pid > 0:
        signal_one(call, pid, sig)
        return
    pgid = leader_of(pid)
    if pgid is None:
        refuse(call, pid, "it names every process, not one of this run's")
    signal_group(call, pgid, sig, lambda: State.real_kill(pid, sig))


def install(print_only: bool = False) -> None:
    if State.installed:
        raise RuntimeError("kill_guard is already installed")
    # A guard installed earlier in this process left its token on os.kill.
    State.token = getattr(os.kill, "run_token", None) or uuid.uuid4().hex
    State.real_kill, State.real_killpg = os.kill, os.killpg
    State.print_only = print_only
    State.refusals, State.pending = [], []
    State.earlier_mark = os.environ.get(MARK)
    os.environ[MARK] = State.token
    guarded_kill.run_token = State.token
    os.kill, os.killpg = guarded_kill, guarded_killpg
    State.installed = True


def uninstall() -> None:
    if State.installed:
        os.kill, os.killpg = State.real_kill, State.real_killpg
        State.installed = False
        if State.earlier_mark is None:
            os.environ.pop(MARK, None)
        else:
            os.environ[MARK] = State.earlier_mark


def pytest_addoption(parser):
    parser.addoption(
        "--kill-guard-print",
        action="store_true",
        dest=OPTION,
        help="kill_guard: send nothing and raise nothing; list each refusal",
    )


def pytest_configure(config):
    install(print_only=bool(config.getoption(OPTION)))


def pytest_unconfigure(config):
    uninstall()


def pytest_report_header(config):
    how = "prints" if State.print_only else "raises"
    return f"kill_guard: os.kill and os.killpg {how} for a pid outside this run"


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item, call):
    """A test that took a refusal fails, whatever it did with the exception;
    a refusal in a fixture's teardown fails that phase."""
    report = yield
    taken = list(State.pending)
    State.pending.clear()
    if taken and report.passed:
        report.outcome = "failed"
        report.longrepr = "\n".join(f"  {message}" for message in taken)
    return report


def pytest_terminal_summary(terminalreporter):
    for message in State.refusals:
        terminalreporter.write_line(message)
