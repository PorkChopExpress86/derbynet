"""`tools/kill_guard.py` makes `os.kill` and `os.killpg` refuse a process the
test run did not start (#448).

Each process this file signals is a stand-in it started itself, so a mutant
of the guard that lets a call through kills a stand-in and nothing else.
`check()` classifies and never signals, so the checks of init and of the
test's own parent are made to it, and the kill of every process the user may
signal goes to the guard with each call it signals by replaced (`unsent`),
never to `os.kill`. No test here sends a signal to a pid it did not start
(the `systemd --user` kill of retro-391, memory note
`killpg-checks-target.md`)."""

import contextlib
import errno
import functools
import importlib.util
import itertools
import json
import mmap
import os
import re
import select
import shlex
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple

import pytest

from tests import outside_process
from tests.outside_process import alive, pid_in, until
from tools import kill_guard
from tools.kill_guard import KillRefused, comm_of

TOOLS = Path(kill_guard.__file__).resolve().parent
# The real call, which the `unsent` fixture replaces.
SEND = signal.pidfd_send_signal


@pytest.fixture
def guard():
    """The guard installed in this process, over a guard that
    `mutate.py`'s run already loaded, if any."""
    kill_guard.install()
    yield kill_guard
    kill_guard.uninstall()


outside = outside_process.outside


@pytest.fixture
def child():
    """A sleeper of this test, in a session of its own."""
    held = subprocess.Popen(["sleep", "120"], start_new_session=True)
    yield held
    held.kill()
    held.wait(timeout=10)


def test_a_kill_of_the_test_s_own_child_goes_through(guard, child):
    os.kill(child.pid, signal.SIGTERM)
    assert child.wait(timeout=10) == -signal.SIGTERM


def test_a_killpg_of_the_test_s_own_setsid_child_goes_through(guard, child):
    assert os.getpgid(child.pid) == child.pid
    os.killpg(child.pid, signal.SIGTERM)
    assert child.wait(timeout=10) == -signal.SIGTERM


def test_a_child_with_an_environment_of_its_own_is_a_descendant(guard, tmp_path):
    """Its parent chain reaches the test, with no token in its environment."""
    env = {k: v for k, v in os.environ.items() if k != kill_guard.MARK}
    held = subprocess.Popen(["sleep", "120"], env=env)
    os.kill(held.pid, signal.SIGTERM)
    assert held.wait(timeout=10) == -signal.SIGTERM


def test_a_session_parted_from_its_parents_carries_the_runs_token(guard, tmp_path):
    """`setsid -f` leaves the sleeper to the subreaper, as it leaves
    detach.sh's session; the token it inherited is the run's."""
    pid = outside_process.start(tmp_path, mark=guard.State.token)
    try:
        assert os.getppid() != guard.stat(pid).parent
        os.killpg(pid, signal.SIGTERM)
        until(lambda: not alive(pid))
    finally:
        outside_process.stop(pid, tmp_path)


def test_a_token_of_another_run_is_refused(unsent, tmp_path):
    pid = outside_process.start(tmp_path, mark="another run's")
    try:
        with pytest.raises(KillRefused):
            os.kill(pid, signal.SIGTERM)
        assert alive(pid)
    finally:
        outside_process.stop(pid, tmp_path)


@pytest.mark.parametrize(
    "earlier", [{}, {kill_guard.MARK: "another run's"}], ids=["none", "inherited"]
)
def test_a_guard_in_a_process_of_its_own_takes_a_token_of_its_own(tmp_path, earlier):
    """A pytest that mutate.py starts inherits the token of the run that
    started it, and takes none of that run's processes for its own. The
    environment holds the token only while the guard is installed."""
    body = (
        "print(kill_guard.State.token, os.environ[kill_guard.MARK])\n"
        "kill_guard.uninstall()\n"
        "print(os.environ.get(kill_guard.MARK))"
    )
    env = {k: v for k, v in os.environ.items() if k != kill_guard.MARK} | earlier
    run = subprocess.run(
        inner_python(tmp_path, body),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    during, after = run.stdout.splitlines()
    token, environ = during.split(" ", 1)
    assert re.fullmatch("[0-9a-f]{32}", token) and environ == token, run.stdout
    assert after == str(earlier.get(kill_guard.MARK))


def einval(*args):
    raise OSError(errno.EINVAL, "a stand-in for a kernel older than 6.9")


def test_a_guard_installed_over_another_in_the_process_shares_its_token(
    guard, tmp_path, monkeypatch
):
    """mutate.py's run loads the plugin, and this file installs the guard
    again over it: a sleeper with the token is the run's for both. The
    group's handle refuses its flag here, so each guard checks the sleeper
    and passes the call on to the guard beneath it."""
    spec = importlib.util.spec_from_file_location("again", kill_guard.__file__)
    again = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(again)
    again.install()
    try:
        assert again.State.token == guard.State.token
        pid = outside_process.start(tmp_path, mark=guard.State.token)
        try:
            with pytest.MonkeyPatch.context() as patched:
                patched.setattr(signal, "pidfd_send_signal", einval)
                os.killpg(pid, signal.SIGTERM)
            until(lambda: not alive(pid))
        finally:
            outside_process.stop(pid, tmp_path)
    finally:
        again.uninstall()


def test_a_grandchild_is_a_descendant(guard, tmp_path):
    held = subprocess.Popen(
        ["sh", "-c", "sleep 120 & echo $! > g.part; mv g.part grandchild.pid; wait"],
        cwd=tmp_path,
    )
    try:
        grandchild = until(lambda: pid_in(tmp_path / "grandchild.pid"))
        os.kill(grandchild, signal.SIGKILL)
        until(lambda: not alive(grandchild))
    finally:
        held.kill()
        held.wait(timeout=10)


@pytest.mark.parametrize("call", ["kill", "killpg", "negative"])
def test_a_signal_to_a_process_outside_the_tree_is_refused_and_it_lives(
    unsent, outside, call
):
    """The `negative` form, `os.kill(-pgid, ...)`, is a group's kill by
    another spelling."""
    send = {
        "kill": lambda: os.kill(outside, signal.SIGTERM),
        "killpg": lambda: os.killpg(outside, signal.SIGTERM),
        "negative": lambda: os.kill(-outside, signal.SIGTERM),
    }[call]
    with pytest.raises(KillRefused) as refused:
        send()
    message = str(refused.value)
    assert f"pid {outside}, comm 'sleep'" in message
    assert f"test_kill_guard.py:{send.__code__.co_firstlineno}" in message
    assert "in <lambda>" in message
    assert alive(outside)


def test_the_refusal_is_no_oserror_for_a_cleanup_to_swallow(unsent, outside):
    with pytest.raises(KillRefused) as refused:
        os.kill(outside, signal.SIGTERM)
    assert not isinstance(refused.value, Exception)


def test_signal_0_is_an_existence_check_for_any_pid(guard, outside):
    os.kill(outside, 0)
    os.killpg(outside, 0)
    child = subprocess.Popen(["true"])
    child.wait()
    with pytest.raises(ProcessLookupError):
        os.kill(child.pid, 0)


def never(*args):
    pytest.fail(f"a signal sent: {args}")


@pytest.fixture
def unsent(guard):
    """Every call the guard signals by fails the test instead. A test that
    expects a refusal or a gone pid takes it: under `mutate.py` the guard
    passes a call on to the plugin's copy, whose refusal would stand in for
    a mutant's missing one."""
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(kill_guard.State, "real_kill", never)
        patched.setattr(kill_guard.State, "real_killpg", never)
        patched.setattr(signal, "pidfd_send_signal", never)
        yield patched


@pytest.fixture
def naps(unsent):
    """The guard's sleeps, by a clock that moves on a second at each read and
    in no sleep."""
    taken = []

    def sleep(seconds):
        taken.append(seconds)
        assert len(taken) < 100, "the guard's wait has no end"

    clock = SimpleNamespace(monotonic=itertools.count().__next__, sleep=sleep)
    unsent.setattr(kill_guard, "time", clock)
    return taken


def test_init_and_the_test_s_parent_are_not_the_test_s(guard, naps):
    """Init's environment may not be read, so it is waited for."""
    for target in (1, os.getppid()):
        with pytest.raises(KillRefused):
            guard.check("os.kill(...)", target)


def test_a_pid_that_is_gone_reads_as_gone_and_nothing_is_sent(unsent):
    gone = subprocess.Popen(["true"])
    gone.wait(timeout=10)
    with pytest.raises(ProcessLookupError, match=f"pid {gone.pid} is gone; nothing"):
        os.kill(gone.pid, signal.SIGTERM)


def test_a_group_with_no_process_left_reads_as_gone_and_nothing_is_sent(unsent):
    gone = subprocess.Popen(["true"], start_new_session=True)
    gone.wait(timeout=10)
    with pytest.raises(ProcessLookupError, match="group .* has no process left"):
        os.killpg(gone.pid, signal.SIGTERM)


def test_a_kill_of_every_process_is_refused(unsent):
    with pytest.raises(KillRefused, match="it names every process"):
        kill_guard.guarded_kill(-1, signal.SIGTERM)


@pytest.mark.parametrize("call", ["kill", "killpg"])
def test_a_process_with_no_handle_to_hold_it_by_is_refused(child, unsent, call):
    opened = os.open

    def denied(path, *args, **kwargs):
        if path == f"/proc/{child.pid}":
            raise PermissionError(errno.EACCES, "a stand-in")
        return opened(path, *args, **kwargs)

    unsent.setattr(os, "open", denied)
    send = {"kill": os.kill, "killpg": os.killpg}[call]
    with pytest.raises(KillRefused, match="no handle to hold it by"):
        send(child.pid, signal.SIGTERM)


def test_a_second_install_is_refused_and_leaves_the_first(guard):
    token = guard.State.token
    with pytest.raises(RuntimeError, match="already installed"):
        kill_guard.install()
    assert guard.State.token == token == os.environ[kill_guard.MARK]


def test_a_second_uninstall_changes_nothing(monkeypatch):
    kill_guard.install()
    kill_guard.uninstall()
    monkeypatch.setattr(os, "kill", stand_in := lambda *args: None)
    monkeypatch.setenv(kill_guard.MARK, "after")
    kill_guard.uninstall()
    assert os.kill is stand_in
    assert os.environ[kill_guard.MARK] == "after"


def test_pid_0_names_the_callers_own_group_and_negative_pids_a_leader():
    assert kill_guard.leader_of(0) == os.getpgrp()
    assert kill_guard.leader_of(-1) is None
    assert kill_guard.leader_of(-4242) == 4242
    assert kill_guard.leader_of(4242) == 4242


def test_a_process_that_exits_before_the_check_reads_as_gone_and_is_not_signalled(
    child, unsent, monkeypatch
):
    read = kill_guard.stat

    def exits_first(pid):
        monkeypatch.setattr(kill_guard, "stat", read)
        subprocess.run(["kill", "-KILL", str(child.pid)], check=True)
        child.wait(timeout=10)
        return read(pid)

    monkeypatch.setattr(kill_guard, "stat", exits_first)
    with pytest.raises(ProcessLookupError, match="kill_guard: pid .* is gone"):
        os.kill(child.pid, signal.SIGTERM)


def test_a_process_that_exits_after_the_check_is_not_signalled_by_its_pid(
    child, unsent
):
    """The signal goes through the pidfd the check's pid was held by, so the
    exit, and a reuse of the pid after it, reach no other process."""

    def exits_first(handle, sig):
        subprocess.run(["kill", "-KILL", str(child.pid)], check=True)
        child.wait(timeout=10)
        return SEND(handle, sig)

    unsent.setattr(signal, "pidfd_send_signal", exits_first)
    with pytest.raises(ProcessLookupError):
        os.kill(child.pid, signal.SIGTERM)


def test_no_descendant_set_outlives_a_call(guard, tmp_path):
    """A child started after a call that killed another is a descendant, and
    the group of the one that died is gone, not the test's."""
    first = subprocess.Popen(["sleep", "120"])
    os.kill(first.pid, signal.SIGKILL)
    first.wait(timeout=10)
    second = subprocess.Popen(["sleep", "120"])
    try:
        os.kill(second.pid, signal.SIGTERM)
        assert second.wait(timeout=10) == -signal.SIGTERM
    finally:
        second.kill()
        second.wait(timeout=10)
    with pytest.raises(ProcessLookupError, match="group .* has no process left"):
        os.killpg(first.pid, signal.SIGTERM)


class Group:
    """A shell that leads a session and group of its own, in `tmp_path`, and
    starts a sleeper in its group for each item of `members`: a command
    prefix, `env -u` to drop the run's token. The leader then sleeps."""

    def __init__(self, tmp_path, members=("",)):
        self.folder = tmp_path
        starts = "".join(
            f"{prefix} sleep 120 & echo $! >> m.part\n" for prefix in members
        )
        self.leader = subprocess.Popen(
            ["sh", "-c", f": > m.part\n{starts}mv m.part members\nexec sleep 120"],
            cwd=tmp_path,
            start_new_session=True,
        )
        until(lambda: (tmp_path / "members").exists())
        self.members = [int(x) for x in (tmp_path / "members").read_text().split()]
        # Each sleeper's pid is written before its `sleep` runs.
        for pid in self.members:
            until(lambda pid=pid: outside_process.settled(pid))

    def part(self):
        """Kills the leader, by the command, and reaps it: the sleepers are
        left to the subreaper, in a group whose leader is gone."""
        subprocess.run(["kill", "-KILL", str(self.leader.pid)], check=True)
        self.leader.wait(timeout=10)

    def stop(self):
        for pid in self.members:
            outside_process.stop(pid, self.folder)
        self.leader.kill()
        self.leader.wait(timeout=10)


@pytest.fixture
def group(guard, tmp_path):
    """A group started under the guard, so its sleeper carries the token."""
    held = Group(tmp_path)
    yield held
    held.stop()


GROUP_CALLS = {
    "killpg": lambda pgid: os.killpg(pgid, signal.SIGTERM),
    "negative": lambda pgid: os.kill(-pgid, signal.SIGTERM),
}


@pytest.mark.parametrize("call", GROUP_CALLS)
def test_a_signal_to_the_test_s_own_group_reaches_each_process_in_it(
    guard, group, call
):
    GROUP_CALLS[call](group.leader.pid)
    assert group.leader.wait(timeout=10) == -signal.SIGTERM
    until(lambda: not alive(group.members[0]))


@pytest.mark.parametrize("call", GROUP_CALLS)
def test_a_group_goes_through_its_leader_s_handle(group, unsent, call):
    sent = []

    def record(handle, sig, siginfo, flags):
        sent.append((os.readlink(f"/proc/self/fd/{handle}"), sig, siginfo, flags))

    unsent.setattr(signal, "pidfd_send_signal", record)
    GROUP_CALLS[call](group.leader.pid)
    flag = kill_guard.PIDFD_SIGNAL_PROCESS_GROUP
    assert sent == [(f"/proc/{group.leader.pid}", signal.SIGTERM, None, flag)]
    assert flag == 4, "PIDFD_SIGNAL_PROCESS_GROUP in include/uapi/linux/pidfd.h"


@pytest.mark.parametrize("call", GROUP_CALLS)
def test_a_kernel_that_refuses_the_group_flag_gets_the_call_by_number(
    guard, group, monkeypatch, call
):
    monkeypatch.setattr(signal, "pidfd_send_signal", einval)
    GROUP_CALLS[call](group.leader.pid)
    assert group.leader.wait(timeout=10) == -signal.SIGTERM
    until(lambda: not alive(group.members[0]))


def test_any_other_error_from_the_group_s_handle_is_raised_and_nothing_sent(
    group, unsent
):
    def refused(*args):
        raise PermissionError(errno.EPERM, "a stand-in")

    unsent.setattr(signal, "pidfd_send_signal", refused)
    with pytest.raises(PermissionError, match="a stand-in"):
        os.killpg(group.leader.pid, signal.SIGTERM)
    assert alive(group.leader.pid) and alive(group.members[0])


def test_a_group_whose_leader_is_gone_reaches_its_processes_that_are_the_run_s(
    guard, group
):
    """A cleanup of the test's own group after its leader was reaped."""
    group.part()
    assert not alive(group.leader.pid)
    os.killpg(group.leader.pid, signal.SIGTERM)
    until(lambda: not alive(group.members[0]))


@pytest.fixture
def mixed(guard, tmp_path):
    """A group started under the guard whose second sleeper has no token:
    once its leader is gone, no parent in the run leads to it."""
    held = Group(tmp_path, ("", f"env -u {kill_guard.MARK}"))
    yield held
    held.stop()


def test_a_group_whose_leader_is_gone_is_refused_for_one_process_not_the_run_s(
    mixed, unsent
):
    """The group is refused, and the first sleeper, which is the run's, is
    not signalled either."""
    mixed.part()
    with pytest.raises(KillRefused) as refused:
        os.killpg(mixed.leader.pid, signal.SIGTERM)
    assert f"(pid {mixed.members[1]}, comm 'sleep')" in str(refused.value)
    assert alive(mixed.members[0]) and alive(mixed.members[1])


def test_a_leader_that_exits_after_its_handle_is_held_leaves_its_group_checked(
    guard, group, monkeypatch
):
    """The leader's check finds it gone, so its sleeper is checked, and the
    group is still signalled."""
    read = kill_guard.stat

    def exits_first(pid):
        monkeypatch.setattr(kill_guard, "stat", read)
        subprocess.run(["kill", "-KILL", str(group.leader.pid)], check=True)
        group.leader.wait(timeout=10)
        return read(pid)

    monkeypatch.setattr(kill_guard, "stat", exits_first)
    os.killpg(group.leader.pid, signal.SIGTERM)
    until(lambda: not alive(group.members[0]))


def test_a_leader_that_exits_after_its_handle_is_held_leaves_its_group_refused(
    mixed, unsent
):
    """The same exit, in a group with a sleeper not the run's."""
    read = kill_guard.stat

    def exits_first(pid):
        unsent.setattr(kill_guard, "stat", read)
        mixed.part()
        return read(pid)

    unsent.setattr(kill_guard, "stat", exits_first)
    with pytest.raises(KillRefused) as refused:
        os.killpg(mixed.leader.pid, signal.SIGTERM)
    assert f"(pid {mixed.members[1]}, comm 'sleep')" in str(refused.value)
    assert alive(mixed.members[0]) and alive(mixed.members[1])


# Run by `setsid -f`, so outside the test's tree: starts each command it is
# given in the group of a sleeper, which it then kills, and prints the group
# and the commands' pids. It reaps none of them, only the sleeper (unless it
# is told to leave it dead), as a parent that is slow to reap. Once the test
# closes its stdin, or when it cannot start one, it ends the whole group.
HOLDER = """\
import ctypes, json, os, signal, subprocess, sys

# PR_SET_CHILD_SUBREAPER: this process reaps what the held ones leave behind,
# which not every init does. Its child, the holder, reaps none that it holds.
ctypes.CDLL(None).prctl(36, 1)
if os.fork():
    while True:
        try:
            os.wait()
        except ChildProcessError:
            os._exit(0)
leader = subprocess.Popen(["sleep", "120"], process_group=0)
held = []
try:
    for command in json.loads(sys.argv[1]):
        held.append(subprocess.Popen(command, process_group=leader.pid))
    leader.kill()
    if sys.argv[2] == "reaped":
        leader.wait()
    else:
        os.waitid(os.P_PID, leader.pid, os.WEXITED | os.WNOWAIT)
    print(json.dumps([leader.pid, *(one.pid for one in held)]), flush=True)
    sys.stdin.read()
finally:
    # The group's number is theirs until they are reaped.
    if held:
        os.killpg(leader.pid, signal.SIGKILL)
    leader.kill()
"""


def state(pid):
    """The state letter /proc gives `pid`: Z once its main thread has ended."""
    return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0]


def shows_environment(pid):
    try:
        return bool(Path(f"/proc/{pid}/environ").read_bytes())
    except OSError:
        return False


def dropped_token(pid):
    """Whether it shows an environment, without the token: what a shell forks
    shows the shell's until it starts `env`, and none at each start."""
    environ = Path(f"/proc/{pid}/environ").read_bytes()
    return bool(environ) and kill_guard.MARK.encode() not in environ


class Member(NamedTuple):
    """A process for `leaderless()` to hold: its command, and whether the
    process of a pid is as the test wants it."""

    command: list
    ready: Callable


WITHOUT_TOKEN = ["env", "-u", kill_guard.MARK]
SLEEPER = Member(["sleep", "120"], outside_process.settled)
# Neither its token nor its parents lead to the run.
STRANGER = Member([*WITHOUT_TOKEN, "sleep", "120"], outside_process.settled)
DEAD = Member(["true"], lambda pid: state(pid) == "Z")


@contextlib.contextmanager
def leaderless(*members, leader="reaped"):
    """The pid of a group whose leader is gone, or `leader="dead"`, and the
    pid of each of `members`, run in it by a parent outside the test's tree
    that reaps none of them. Each has the run's token, unless it drops it."""
    commands = json.dumps([member.command for member in members])
    holder = subprocess.Popen(
        ["setsid", "-f", sys.executable, "-c", HOLDER, commands, leader],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        until(lambda: select.select([holder.stdout], [], [], 0)[0])
        held = holder.stdout.readline()
        assert held, "the holder held no group; its stderr says why"
        pgid, *pids = json.loads(held)
        for member, pid in zip(members, pids, strict=True):
            until(functools.partial(member.ready, pid))
        yield pgid, *pids
    finally:
        # The pipe ends once the holder and each of its processes has.
        holder.communicate(timeout=10)


def test_a_group_that_cannot_be_held_says_so():
    """And does not wait for the sleeper that did start."""
    missing = Member(["/nonexistent"], alive)
    with pytest.raises(AssertionError, match="the holder held no group"):
        with leaderless(SLEEPER, missing):
            pytest.fail("held")


def test_a_dead_process_in_a_group_with_no_leader_leaves_the_group_signalled(guard):
    """As the `mv` a killed shell did not reap, whose environment went with
    it: it is not taken for a process that is not the run's."""
    with leaderless(SLEEPER, DEAD) as (pgid, sleeper, dead):
        assert not Path(f"/proc/{pgid}").exists() and state(dead) == "Z"
        os.killpg(pgid, signal.SIGTERM)
        until(lambda: not alive(sleeper))
        assert state(dead) == "Z", "reaped before the signal"


@pytest.mark.parametrize("stranger_at", [0, 2], ids=["first", "last"])
def test_a_live_process_with_no_token_refuses_the_group_with_nothing_sent(
    unsent, stranger_at
):
    """With a dead process, and a sleeper of the run checked before or after it."""
    members = [SLEEPER, DEAD]
    members.insert(stranger_at, STRANGER)
    with leaderless(*members) as (pgid, *pids):
        stranger = pids.pop(stranger_at)
        sleeper, dead = pids
        with pytest.raises(KillRefused) as refused:
            os.killpg(pgid, signal.SIGTERM)
        assert f"(pid {stranger}, comm 'sleep')" in str(refused.value)
        assert alive(sleeper) and alive(stranger) and state(dead) == "Z"


# No token; its main thread ends, and another runs on.
HALF_ENDED = Member(
    [
        *WITHOUT_TOKEN,
        sys.executable,
        "-c",
        "import ctypes, threading, time\n"
        "threading.Thread(target=time.sleep, args=(120,)).start()\n"
        "ctypes.CDLL(None).pthread_exit(None)",
    ],
    lambda pid: state(pid) == "Z",
)


def test_a_live_process_whose_main_thread_has_ended_is_refused(naps):
    """/proc gives it the state of a dead process and no environment to read,
    so only its thread count tells it apart. It is waited for until
    ENVIRON_SECONDS, 2, are over."""
    with leaderless(SLEEPER, HALF_ENDED) as (pgid, sleeper, half):
        threads = os.listdir(f"/proc/{half}/task")
        assert len(threads) == 2 and not shows_environment(half)
        with pytest.raises(KillRefused, match=rf"\(pid {half}, "):
            os.killpg(pgid, signal.SIGTERM)
        assert os.listdir(f"/proc/{half}/task") == threads and alive(sleeper)
    assert len(naps) == 1


def test_a_live_process_with_an_empty_environment_is_refused(naps):
    bare = Member(["env", "-i", "sleep", "120"], lambda pid: comm_of(pid) == "sleep")
    with leaderless(SLEEPER, bare) as (pgid, sleeper, stranger):
        assert not dropped_token(stranger), "it shows an environment"
        with pytest.raises(KillRefused, match=rf"\(pid {stranger}, "):
            os.killpg(pgid, signal.SIGTERM)
        assert alive(sleeper) and alive(stranger)


# Starts itself again and again.
STARTS_ITSELF = ["sh", "-c", 'exec sh -c "$0" "$0"', 'exec sh -c "$0" "$0"']


@pytest.mark.parametrize("filled", [1, 100_000], ids=["short", "long"])
def test_a_process_of_the_run_is_known_while_it_starts_a_program(guard, filled):
    """/proc shows no environment for a moment of each start. The token is
    the last of it, where a read in parts looks when the next program has
    started."""
    token = f"{kill_guard.MARK}={guard.State.token}"
    drop = [*WITHOUT_TOKEN, "FILL=" + "x" * filled, token]
    starts = Member([*drop, *STARTS_ITSELF], lambda pid: comm_of(pid) == "sh")
    with leaderless(starts) as (pgid, pid):
        for _ in range(1000):
            guard.check("a check", pid)


def test_a_stranger_is_refused_while_it_starts_a_program(guard):
    starts = Member([*WITHOUT_TOKEN, *STARTS_ITSELF], dropped_token)
    with leaderless(starts) as (pgid, stranger):
        for _ in range(200):
            with pytest.raises(KillRefused):
                guard.check("a check", stranger)


@pytest.mark.parametrize(
    "threads, dead", [("0", False), ("1", True), ("2", False)], ids=["0", "1", "2"]
)
def test_what_one_read_of_stat_says_of_a_process_in_state_z(monkeypatch, threads, dead):
    """By the man page's field numbers, past a comm that holds a `)`."""
    fields = {2: "(a) b)", 3: "Z", 4: "5", 5: "6", 20: threads}
    line = " ".join(fields.get(number, "0") for number in range(1, 53))
    with monkeypatch.context() as patched:
        patched.setattr(Path, "read_text", lambda path: line)
        now = kill_guard.stat(os.getpid())
    assert now.comm == "a) b"
    assert now.parent == 5
    assert now.group == 6
    assert now.dead is dead


# 256 MB in small pages, which take the kernel a while to give back.
LARGE_BYTES = 256 << 20
LARGE = f"""\
import mmap, sys, threading, time

for _ in range(int(sys.argv[1]) - 1):
    threading.Thread(target=time.sleep, args=(120,)).start()
held = mmap.mmap(-1, {LARGE_BYTES})
held.madvise(mmap.MADV_NOHUGEPAGE)
for at in range(0, len(held), mmap.PAGESIZE):
    held[at] = 1
time.sleep(120)
"""


def holds_large_bytes(pid):
    pages = int(Path(f"/proc/{pid}/statm").read_text().split()[1])
    return pages * mmap.PAGESIZE >= LARGE_BYTES


@pytest.mark.parametrize("threads", [1, 2])
def test_a_process_that_is_ending_is_waited_for_and_its_group_signalled(guard, threads):
    """Killed once the guard has listed it, and checked while the kernel
    gives back its memory: its environment is gone, and /proc does not say
    yet that it is dead. Tried again when it was dead before its check."""
    large = Member([sys.executable, "-c", LARGE, str(threads)], holds_large_bytes)

    def checked_before_it_was_dead():
        seen = []

        def kill():
            subprocess.run(["kill", "-KILL", str(ending)], check=True)
            until(lambda: not shows_environment(ending))
            seen.append((state(ending), len(os.listdir(f"/proc/{ending}/task"))))

        with leaderless(SLEEPER, large) as (pgid, sleeper, ending):
            assert len(os.listdir(f"/proc/{ending}/task")) == threads
            with pytest.MonkeyPatch.context() as patched:
                while_listed(patched, kill)
                os.killpg(pgid, signal.SIGTERM)
            until(lambda: not alive(sleeper))
        return seen != [("Z", 1)]

    # Time for several tries, each with waits of its own.
    until(checked_before_it_was_dead, seconds=60)


# Once its first argument, a fifo, is written to, it starts a sleeper, writes
# the sleeper's pid to its second one, and ends.
STARTS_ANOTHER = 'read go < "$0"; sleep 120 & echo $! > "$1"'


def while_listed(patched, *steps):
    """Runs the first of `steps` inside the guard's first listing of the
    group, the second in its second, and so on: once it has read the pids,
    and before it reads a stat."""
    scan, left = os.scandir, iter(steps)

    def read(path):
        entries = list(scan(path))
        next(left, lambda: None)()
        return iter(entries)

    patched.setattr(os, "scandir", read)


def reaped(pid):
    return not Path(f"/proc/{pid}").exists()


def let_end(fifo, ended):
    """Has the shell that reads `fifo` start a process and end."""
    # Opened both ways, which does not wait for a shell to read it.
    with open(fifo, "r+b", buffering=0) as go:
        go.write(b"\n")
        until(ended)


def in_folder(folder, script, ready):
    """A shell for `leaderless()` that runs `script` in `folder`, with
    STARTS_ANOTHER for its `$0`."""
    command = ["env", "-C", str(folder), "sh", "-c", script, STARTS_ANOTHER]
    return Member(command, ready)


def test_a_stranger_started_while_the_group_is_listed_is_refused(unsent, tmp_path):
    """The first listing lacks it, and the one that started it is dead when
    its stat is read."""
    os.mkfifo(tmp_path / "go")
    files = str(tmp_path / "go"), str(tmp_path / "started")
    shell = Member([*WITHOUT_TOKEN, "sh", "-c", STARTS_ANOTHER, *files], dropped_token)
    with leaderless(SLEEPER, shell) as (pgid, sleeper, parent):
        while_listed(
            unsent, lambda: let_end(tmp_path / "go", lambda: state(parent) == "Z")
        )
        with pytest.raises(KillRefused) as refused:
            os.killpg(pgid, signal.SIGTERM)
        started = pid_in(tmp_path / "started")
        assert f"(pid {started}, comm " in str(refused.value)
        assert alive(sleeper) and alive(started)


def test_a_stranger_that_the_first_two_listings_lack_is_refused(unsent, tmp_path):
    """In each, the one that started it, or was to, starts another and ends:
    dead in the first, and reaped in the second."""
    for fifo in ("go", "again"):
        os.mkfifo(tmp_path / fifo)
    script = 'read go < go; sh -c "$0" again started & echo $! > second'
    chain = ["-C", str(tmp_path), "sh", "-c", script, STARTS_ANOTHER]
    first = Member([*WITHOUT_TOKEN, *chain], dropped_token)
    with leaderless(SLEEPER, first) as (pgid, sleeper, parent):
        while_listed(
            unsent,
            lambda: let_end(tmp_path / "go", lambda: state(parent) == "Z"),
            lambda: let_end(
                tmp_path / "again", lambda: reaped(pid_in(tmp_path / "second"))
            ),
        )
        with pytest.raises(KillRefused) as refused:
            os.killpg(pgid, signal.SIGTERM)
        started = pid_in(tmp_path / "started")
        assert f"(pid {started}, comm " in str(refused.value)
        assert alive(sleeper) and alive(started)


def test_a_stranger_in_a_first_listing_with_a_dead_process_is_refused(unsent, tmp_path):
    """And not left to a second listing, in which it would start another
    process and be reaped."""
    os.mkfifo(tmp_path / "go")
    script = (
        f'env -u {kill_guard.MARK} sh -c "$0" go started & echo $! > stranger\n'
        "wait; sleep 120"
    )
    reaps = in_folder(
        tmp_path,
        script,
        lambda pid: (at := pid_in(tmp_path / "stranger")) and dropped_token(at),
    )
    with leaderless(SLEEPER, DEAD, reaps) as (pgid, sleeper, dead, parent):
        stranger = pid_in(tmp_path / "stranger")
        assert dropped_token(stranger) and not dropped_token(sleeper)
        while_listed(
            unsent,
            lambda: None,
            lambda: let_end(tmp_path / "go", lambda: reaped(stranger)),
        )
        with pytest.raises(KillRefused, match=rf"\(pid {stranger}, "):
            os.killpg(pgid, signal.SIGTERM)
        assert alive(sleeper) and alive(parent) and alive(stranger)


@pytest.mark.parametrize("listing", [1, 2])
def test_a_process_that_the_last_live_one_starts_while_listed_is_signalled(
    guard, monkeypatch, tmp_path, listing
):
    """That listing holds no live process, and the group is not gone. The
    second holds no newly dead process either."""
    os.mkfifo(tmp_path / "go")
    # The shell ends, and is not reaped; init reaps what it started.
    starts = 'sh -c "$0" go started & echo $! > last'
    shell = in_folder(tmp_path, starts, lambda pid: state(pid) == "Z")
    with leaderless(shell) as (pgid, dead):
        last = pid_in(tmp_path / "last")
        while_listed(
            monkeypatch,
            *[lambda: None] * (listing - 1),
            lambda: let_end(tmp_path / "go", lambda: reaped(last)),
        )
        os.killpg(pgid, signal.SIGTERM)
        started = until(lambda: pid_in(tmp_path / "started"))
        until(lambda: not alive(started))


def test_the_signal_reaches_a_process_started_after_the_check(
    guard, monkeypatch, tmp_path
):
    """It is one to the group, and not one to each process that was checked."""
    os.mkfifo(tmp_path / "go")
    real = kill_guard.State.real_killpg

    def after_the_check(pgid, sig):
        let_end(tmp_path / "go", lambda: state(parent) == "Z")
        real(pgid, sig)

    shell = in_folder(
        tmp_path, 'exec sh -c "$0" go started', lambda pid: state(pid) == "S"
    )
    with leaderless(SLEEPER, shell) as (pgid, sleeper, parent):
        with monkeypatch.context() as patched:
            patched.setattr(kill_guard.State, "real_killpg", after_the_check)
            os.killpg(pgid, signal.SIGTERM)
        started = until(lambda: pid_in(tmp_path / "started"))
        until(lambda: not alive(sleeper) and not alive(started))


def test_the_signal_reaches_what_a_chain_ends_with_that_the_listings_lack(
    guard, monkeypatch, tmp_path
):
    """The run's: a shell starts another in the first listing, and is reaped.
    That other does the same in a second listing, if there is any."""
    for fifo in ("go", "again", "never"):
        os.mkfifo(tmp_path / fifo)
    script = (
        '(read go < go; sh -c "$0" again started & echo $! > second) &\n'
        "echo $! > first; wait; read never < never"
    )
    shell = in_folder(tmp_path, script, lambda pid: pid_in(tmp_path / "first"))
    with leaderless(SLEEPER, shell) as (pgid, *pids):
        while_listed(
            monkeypatch,
            lambda: let_end(
                tmp_path / "go", lambda: reaped(pid_in(tmp_path / "first"))
            ),
            lambda: let_end(
                tmp_path / "again", lambda: reaped(pid_in(tmp_path / "second"))
            ),
        )
        os.killpg(pgid, signal.SIGTERM)
        files = tmp_path / "second", tmp_path / "started"
        pids += [pid for pid in map(pid_in, files) if pid]
        until(lambda: not any(map(alive, pids)))


def test_a_caller_in_a_group_with_no_leader_signals_it_whole(tmp_path):
    """And not itself first, which would leave the rest of the group."""
    body = (
        "import subprocess\n"
        "held = subprocess.Popen(['sleep', '120'])\n"
        "print(held.pid, flush=True)\n"
        "sys.stdin.readline()\n"
        "os.killpg(os.getpgrp(), signal.SIGTERM)\n"
    )
    leader = subprocess.Popen(["sleep", "120"], process_group=0)
    caller = subprocess.Popen(
        inner_python(tmp_path, body),
        cwd=tmp_path,
        process_group=leader.pid,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    leader.kill()
    leader.wait(timeout=10)
    held = int(caller.stdout.readline())
    try:
        caller.communicate("\n", timeout=10)
        assert caller.returncode == -signal.SIGTERM
        until(lambda: not alive(held))
    finally:
        outside_process.stop(held, tmp_path)


@pytest.fixture
def gone():
    """The pid of a process that has ended and is reaped."""
    held = subprocess.Popen(["true"], start_new_session=True)
    held.wait(timeout=10)
    return held.pid


def listing_by_listing(patched, *listings):
    """Has the guard's listings of /proc hold these pids, the last of them
    from then on. Returns the list that each is added to as it is taken."""
    taken = []

    def scan(path):
        taken.append(listings[min(len(taken), len(listings) - 1)])
        return iter([SimpleNamespace(name=str(pid)) for pid in taken[-1]])

    patched.setattr(os, "scandir", scan)
    return taken


# Of a group with no leader, the processes that each listing holds, the last
# from then on; what comes of the call; how many listings it takes.
LISTED = {
    "none ends": (["run"], "signalled", 1),
    "one is dead": (["run dead"], "signalled", 2),
    "one is gone": (["run gone", "run"], "signalled", 2),
    "one after another": (["run dead", "run gone", "run"], "signalled", 3),
    "one of another group is new": (["run dead", "run other"], "signalled", 2),
    "a stranger behind a dead one": (["run dead", "run stranger"], "refused", 2),
    "a stranger behind one gone": (["run gone", "run stranger"], "refused", 2),
    "the last one is gone": (["gone", ""], "gone", 2),
    "a new one behind the last": (["gone", "run"], "signalled", 2),
    "none is left": ([""], "gone", 1),
}


@pytest.mark.parametrize("found, outcome, listings", LISTED.values(), ids=LISTED)
def test_what_the_listings_of_a_group_lead_to(
    unsent, gone, outside, found, outcome, listings
):
    """What a listing lacks is there, but not in it."""
    came = []
    unsent.setattr(kill_guard.State, "real_killpg", lambda *_: came.append("signalled"))
    with leaderless(SLEEPER, DEAD, STRANGER) as (pgid, *pids):
        named = dict(zip(["run", "dead", "stranger"], pids, strict=True))
        named |= {"gone": gone, "other": outside}
        with pytest.MonkeyPatch.context() as patched:
            taken = listing_by_listing(
                patched, *({named[name] for name in names.split()} for names in found)
            )
            try:
                os.killpg(pgid, signal.SIGTERM)
            except KillRefused:
                came.append("refused")
            except ProcessLookupError:
                came.append("gone")
    assert came == [outcome]
    assert len(taken) == listings


def test_a_group_that_never_settles_is_refused(unsent):
    """After LISTINGS, 1000."""
    # Above each pid that the kernel gives, so none is there to read.
    none = 1 << 22
    with leaderless(SLEEPER) as (pgid, sleeper):
        listings = ({sleeper, none + number} for number in range(1, 1002))
        with pytest.MonkeyPatch.context() as patched:
            taken = listing_by_listing(patched, *listings)
            with pytest.raises(KillRefused, match="while each of 1000 listings"):
                os.killpg(pgid, signal.SIGTERM)
    assert len(taken) == 1000


def test_a_group_of_dead_processes_reads_as_gone_and_nothing_is_sent(unsent):
    with leaderless(DEAD) as (pgid, dead):
        with pytest.raises(ProcessLookupError, match="group .* has no process left"):
            os.killpg(pgid, signal.SIGTERM)
        assert state(dead) == "Z"


def test_a_group_whose_leader_is_dead_and_not_reaped_is_signalled(guard):
    """A leader outside the test's tree, whose environment is gone, reads as
    one that is gone."""
    with leaderless(SLEEPER, leader="dead") as (pgid, sleeper):
        assert state(pgid) == "Z" and guard.stat(pgid).parent != os.getpid()
        os.killpg(pgid, signal.SIGTERM)
        until(lambda: not alive(sleeper))


def test_a_group_whose_leader_is_dead_is_refused_for_a_process_not_the_run_s(unsent):
    """And at once: only a process that is ending is waited for."""
    clock = SimpleNamespace(monotonic=time.monotonic, sleep=never)
    unsent.setattr(kill_guard, "time", clock)
    with leaderless(SLEEPER, STRANGER, leader="dead") as (pgid, sleeper, stranger):
        assert state(pgid) == "Z"
        with pytest.raises(KillRefused, match=rf"\(pid {stranger}, "):
            os.killpg(pgid, signal.SIGTERM)
        assert alive(sleeper) and alive(stranger)


def test_a_dead_leader_that_is_the_run_s_own_child_answers_for_its_group(guard, mixed):
    """As a live leader does, for a process with no token too."""
    subprocess.run(["kill", "-KILL", str(mixed.leader.pid)], check=True)
    os.waitid(os.P_PID, mixed.leader.pid, os.WEXITED | os.WNOWAIT)
    os.killpg(mixed.leader.pid, signal.SIGTERM)
    for pid in mixed.members:
        until(lambda pid=pid: not alive(pid))


def test_a_kill_of_a_dead_process_outside_the_tree_reads_as_gone(unsent):
    with leaderless(DEAD) as (_, dead):
        with pytest.raises(ProcessLookupError, match="has ended, and is not reaped"):
            os.kill(dead, signal.SIGTERM)


def inner_python(tmp_path, body, *args, **popen):
    """A Python that loads the guard from this folder, in a process of its
    own, and runs `body`."""
    script = tmp_path / "inner.py"
    script.write_text(
        f"import os, signal, sys\nsys.path.insert(0, {str(TOOLS)!r})\n"
        f"import kill_guard\nkill_guard.install()\n{body}\n"
    )
    return [sys.executable, str(script), *args]


def test_a_killpg_of_the_parent_s_group_is_refused_and_the_group_lives(tmp_path):
    """The parent here is a bash this test holds, the leader of its group: a
    mutant's `$PPID` and `systemd --user` have the same shape."""
    body = (
        "try:\n"
        "    os.killpg(os.getpgid(os.getppid()), signal.SIGTERM)\n"
        "except BaseException as error:\n"
        "    print(type(error).__name__, error)\n"
    )
    command = " ".join(map(str, inner_python(tmp_path, body)))
    parent = subprocess.Popen(
        ["bash", "-c", f"{command} > out; touch survived; exec sleep 120"],
        cwd=tmp_path,
        start_new_session=True,
    )
    try:
        until(lambda: (tmp_path / "survived").exists())
        said = (tmp_path / "out").read_text()
        assert said.startswith("KillRefused kill_guard refused os.killpg("), said
        assert f"(pid {parent.pid}, comm 'bash')" in said
        assert alive(parent.pid)
    finally:
        parent.kill()
        parent.wait(timeout=10)


INNER_TESTS = """\
import os
import signal
import subprocess
from pathlib import Path


def test_swallows_the_refusal():
    try:
        os.kill(int(Path("outside.pid").read_text()), signal.SIGTERM)
    except BaseException:
        pass


def test_goes_on_after_a_refusal():
    os.killpg(int(Path("outside.pid").read_text()), signal.SIGTERM)
    Path("after").write_text("reached")


def test_signals_its_own_child():
    held = subprocess.Popen(["sleep", "120"], start_new_session=True)
    os.killpg(held.pid, signal.SIGTERM)
    assert held.wait(timeout=10) == -signal.SIGTERM


def test_the_test_after_a_refusal_is_not_failed_for_it():
    held = subprocess.Popen(["sleep", "120"])
    os.kill(held.pid, signal.SIGTERM)
    assert held.wait(timeout=10) == -signal.SIGTERM
"""


def inner_pytest(tmp_path, *args, only):
    """pytest in `tmp_path` under the plugin over the inner tests named by
    `only`: a name, or a tuple of them."""
    names = [only] if isinstance(only, str) else only
    (tmp_path / "test_inner.py").write_text(INNER_TESTS)
    # No DJANGO_SETTINGS_MODULE, and no guard token of this run.
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(TOOLS)}
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-p",
            "kill_guard",
            *args,
            *[f"test_inner.py::{name}" for name in names],
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_a_test_that_swallows_the_refusal_still_fails_with_its_message(
    tmp_path, outside
):
    (tmp_path / "outside.pid").write_text(str(outside))
    run = inner_pytest(tmp_path, only="test_swallows_the_refusal")
    assert run.returncode == 1, run.stdout
    assert "1 failed" in run.stdout
    assert "kill_guard: os.kill and os.killpg raises for a pid" in run.stdout
    lines = [x for x in run.stdout.splitlines() if x.startswith("kill_guard refused ")]
    assert len(lines) == 1 and f"(pid {outside}, comm 'sleep')" in lines[0], run.stdout
    assert f"\n  {lines[0]}\n" in run.stdout, "the failure's own report names it"
    assert alive(outside)


def test_a_refusal_raises_and_the_test_does_not_go_on(tmp_path, outside):
    (tmp_path / "outside.pid").write_text(str(outside))
    run = inner_pytest(tmp_path, only="test_goes_on_after_a_refusal")
    assert run.returncode == 1, run.stdout
    assert "KillRefused" in run.stdout
    assert not (tmp_path / "after").exists()
    assert alive(outside)


def test_the_print_mode_sends_nothing_raises_nothing_and_lists_the_refusal(
    tmp_path, outside
):
    (tmp_path / "outside.pid").write_text(str(outside))
    run = inner_pytest(
        tmp_path, "--kill-guard-print", only="test_goes_on_after_a_refusal"
    )
    assert (tmp_path / "after").read_text() == "reached"
    assert "KillRefused" not in run.stdout
    assert "kill_guard: os.kill and os.killpg prints for a pid" in run.stdout
    lines = [x for x in run.stdout.splitlines() if x.startswith("kill_guard refused ")]
    assert len(lines) == 1 and f"(pid {outside}, comm 'sleep')" in lines[0], run.stdout
    assert run.returncode == 1, "a refusal printed still fails its test"
    assert alive(outside)


def test_a_test_that_signals_its_own_child_passes_under_the_plugin(tmp_path):
    run = inner_pytest(tmp_path, only="test_signals_its_own_child")
    assert run.returncode == 0, run.stdout
    assert "1 passed" in run.stdout
    assert "kill_guard refused" not in run.stdout


def test_the_test_after_one_that_took_a_refusal_passes(tmp_path, outside):
    (tmp_path / "outside.pid").write_text(str(outside))
    run = inner_pytest(
        tmp_path,
        only=(
            "test_swallows_the_refusal",
            "test_the_test_after_a_refusal_is_not_failed_for_it",
        ),
    )
    assert run.returncode == 1, run.stdout
    assert "1 failed, 1 passed" in run.stdout
    assert alive(outside)


def until_seen(folder, comm):
    """Shell that waits until `looks` saw a process named `comm` that was not
    settled. The wait is bounded, for a test that fails before."""
    seen = shlex.quote(str(folder / f"{comm}-settled-False"))
    return (
        f'i=0; until [ -e {seen} ] || [ "$i" -ge 3000 ]; do'
        " i=$((i + 1)); /bin/sleep 0.01; done"
    )


@pytest.fixture
def looks(tmp_path, monkeypatch):
    """Has the helpers' waits drive the stand-ins below, in place of a clock:
    each look that `settled` takes at a process leaves a file named for its
    comm and the answer."""
    settled = outside_process.settled

    def look(pid):
        comm = comm_of(pid)
        found = settled(pid)
        (tmp_path / f"{comm}-settled-{found}").touch()
        return found

    monkeypatch.setattr(outside_process, "settled", look)


def slow_to_show(folder, *environment):
    """A command that reads as a sleeper does at its start, when the kernel
    has named it `sleep` and not set up its environment, until `looks` saw it
    so: its comm is `sleep` and its environ empty. Then it is a sleeper with
    `environment`."""
    script = folder / "sleep"
    script.write_text(
        f"#!/bin/sh\n{until_seen(folder, 'sleep')}\n"
        f"export {shlex.join(environment)}\nexec /bin/sleep 120\n"
    )
    script.chmod(0o755)
    return f"env -i {shlex.quote(str(script))}"


def started_by(monkeypatch, folder, command, **start):
    """What `outside_process.start` gives when its shell runs `command` where
    it runs `exec sleep 120`."""
    assert outside_process.SCRIPT.count("exec sleep 120") == 1
    script = outside_process.SCRIPT.replace("exec sleep 120", command)
    monkeypatch.setattr(outside_process, "SCRIPT", script)
    return outside_process.start(folder, **start)


def test_the_helper_waits_for_the_environment_of_the_sleeper_it_starts(
    guard, tmp_path, monkeypatch, looks
):
    token = guard.State.token
    slow = slow_to_show(tmp_path, f"{kill_guard.MARK}={token}")
    pid = started_by(monkeypatch, tmp_path, f"exec {slow}", mark=token)
    try:
        os.killpg(pid, signal.SIGTERM)
        until(lambda: not alive(pid))
    finally:
        outside_process.stop(pid, tmp_path)


def test_the_helper_waits_for_its_shell_to_become_a_sleeper(
    guard, tmp_path, monkeypatch, looks
):
    """The shell shows an environment too, with the token."""
    wait = until_seen(tmp_path, "sh")
    pid = started_by(monkeypatch, tmp_path, f"{wait}; exec sleep 120")
    try:
        assert comm_of(pid) == "sleep"
    finally:
        (tmp_path / "sh-settled-False").touch()
        until(lambda: comm_of(pid) == "sleep")
        outside_process.stop(pid, tmp_path)


@pytest.mark.parametrize("written", ["", "12"], ids=["empty", "cut short"])
def test_the_helper_reads_a_pid_once_its_line_is_whole(tmp_path, written):
    """The shell makes the file before it writes the line to it."""
    path = tmp_path / "pid"
    assert pid_in(path) is None
    path.write_text(written)
    assert pid_in(path) is None
    path.write_text("1234\n")
    assert pid_in(path) == 1234


def test_a_group_waits_for_the_environment_of_a_sleeper_with_no_token(
    guard, tmp_path, looks
):
    held = Group(tmp_path, (slow_to_show(tmp_path, "NO_TOKEN=1"),))
    try:
        environ = Path(f"/proc/{held.members[0]}/environ").read_bytes()
        assert b"NO_TOKEN=1" in environ.split(b"\0")
    finally:
        held.stop()


@pytest.mark.parametrize("cwd", ["here", "elsewhere"])
def test_the_helper_stops_only_the_sleeper_started_in_its_folder(tmp_path, cwd):
    """`outside_process.stop` sends by the `kill` command, which no guard
    wraps, so it checks the pid's `comm` and folder first."""
    command = {"here": ["sh", "-c", "exec cat"], "elsewhere": ["sleep", "120"]}[cwd]
    folder = {"here": tmp_path, "elsewhere": tmp_path / "elsewhere"}[cwd]
    folder.mkdir(exist_ok=True)
    held = subprocess.Popen(command, cwd=folder, stdin=subprocess.PIPE)
    try:
        until(lambda: comm_of(held.pid) in ("cat", "sleep"))
        with pytest.raises(AssertionError):
            outside_process.stop(held.pid, tmp_path)
        assert held.poll() is None
    finally:
        held.kill()
        held.wait(timeout=10)


@pytest.mark.parametrize("call", ["kill", "killpg"])
def test_a_signal_leaves_no_descriptor_open(guard, child, call):
    send = {"kill": os.kill, "killpg": os.killpg}[call]
    before = len(os.listdir("/proc/self/fd"))
    send(child.pid, signal.SIGTERM)
    assert len(os.listdir("/proc/self/fd")) == before
