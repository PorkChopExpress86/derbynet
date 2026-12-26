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
import importlib.util
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
from pathlib import Path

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
        assert os.getppid() != guard.stat(pid)[1]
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


def test_the_token_is_the_whole_value_of_its_variable(guard):
    entry = f"{guard.MARK}={guard.State.token}".encode()
    assert guard.holds_mark(b"A=1\0" + entry + b"\0B=2\0")
    assert not guard.holds_mark(b"A=1\0" + entry + b"0\0B=2\0")
    assert not guard.holds_mark(b"A_" + entry + b"\0")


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
        ["sh", "-c", "sleep 120 & echo $! > grandchild.pid; wait"],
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


def test_init_and_the_test_s_parent_are_not_the_test_s(guard):
    for target in (1, os.getppid()):
        with pytest.raises(KillRefused):
            guard.check("os.kill(...)", target)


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
    prefix, `env -u` to drop the run's token. The leader then sleeps. It runs
    no other program: killed before it reaps one, it would leave a dead
    process in the group, which the guard refuses (#842)."""

    def __init__(self, tmp_path, members=("",)):
        self.folder = tmp_path
        starts = "".join(
            f'{prefix} sleep 120 & pids="$pids $!"\n' for prefix in members
        )
        self.leader = subprocess.Popen(
            ["sh", "-c", f"pids=\n{starts}echo $pids > members\nexec sleep 120"],
            cwd=tmp_path,
            start_new_session=True,
        )
        line = until(lambda: outside_process.line_in(tmp_path / "members"))
        self.members = [int(pid) for pid in line.split()]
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


# Run by `setsid -f`, so outside the test's tree: starts a sleeper and, in its
# group, the command it is given, kills and reaps the sleeper, and prints both
# pids. It does not reap the other, as a parent that is slow to, and kills it
# once the test closes its stdin.
HOLDER = """\
import subprocess, sys

leader = subprocess.Popen(["sleep", "120"], process_group=0)
other = subprocess.Popen(sys.argv[1:], process_group=leader.pid)
leader.kill()
leader.wait()
print(leader.pid, other.pid, flush=True)
sys.stdin.read()
other.kill()
"""


def state(pid):
    """The state letter /proc gives `pid`: Z once its main thread has ended."""
    return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0]


@contextlib.contextmanager
def leaderless(*command):
    """The pid of a group whose leader is gone, and of `command` in it once
    /proc says that its main thread has ended. It was started with the run's
    token, by a parent outside the test's tree."""
    holder = subprocess.Popen(
        ["setsid", "-f", sys.executable, "-c", HOLDER, *command],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        pgid, other = map(int, holder.stdout.readline().split())
        until(lambda: state(other) == "Z")
        yield pgid, other
    finally:
        # The pipe ends once the holder and the process it held have.
        holder.communicate(timeout=10)


# Its main thread ends and another runs on: it lives, and /proc shows no
# environment of it, as for a moment of a process that starts a program.
HALF_ENDED = (
    "import ctypes, threading, time\n"
    "threading.Thread(target=time.sleep, args=(120,)).start()\n"
    "ctypes.CDLL(None).pthread_exit(None)"
)


@pytest.mark.parametrize(
    "command, threads",
    [(["true"], 1), ([sys.executable, "-c", HALF_ENDED], 2)],
    ids=["ended and not reaped", "alive"],
)
def test_a_group_with_a_process_of_the_run_s_that_shows_no_environment_is_refused(
    unsent, command, threads
):
    """What the guard does, and not what it should: #842 is open on it. So a
    helper here waits for the environment of what it starts."""
    with leaderless(*command) as (pgid, other):
        assert len(os.listdir(f"/proc/{other}/task")) == threads
        with pytest.raises(KillRefused, match=rf"\(pid {other}, "):
            os.killpg(pgid, signal.SIGTERM)


def refusal(target, pid, call="kill"):
    """What the message of a refused SIGTERM to `target` says from `pid` on.
    `mutate.py` reads the message by its start, a line at a time."""
    with pytest.raises(KillRefused) as refused:
        getattr(os, call)(target, signal.SIGTERM)
    message = str(refused.value)
    assert message.startswith(f"kill_guard refused os.{call}({target}, SIGTERM) at ")
    assert "\n" not in message
    return message[message.index(f"(pid {pid}, ") :]


def no_environment(pid):
    """What a message is to say of the environment of `pid`, which has ended:
    it is empty, or cannot be read, as the kernel has it."""
    try:
        assert Path(f"/proc/{pid}/environ").read_bytes() == b""
    except OSError as error:
        return f"could not be read ({error})"
    return "empty"


def test_a_refusal_of_a_live_stranger_says_that_its_environment_was_read(
    unsent, outside
):
    until(lambda: state(outside) == "S")
    parent = kill_guard.stat(outside)[1]
    assert refusal(outside, outside) == (
        f"(pid {outside}, comm 'sleep'); read after the refusal: state S,"
        f" parent {parent}, threads 1, environment read, without the run's token"
    )


@pytest.mark.parametrize(
    "command, threads",
    [(["true"], 1), ([sys.executable, "-c", HALF_ENDED], 2)],
    ids=["ended and not reaped", "alive"],
)
def test_a_refusal_of_a_zombie_says_its_state(unsent, command, threads):
    """The group's leader is gone, so the message is of the process in it. The
    one that lives has lost its main thread only."""
    with leaderless(*command) as (pgid, other):
        comm, parent, _ = kill_guard.stat(other)
        assert refusal(pgid, other, "killpg") == (
            f"(pid {other}, comm {comm!r}); read after the refusal: state Z,"
            f" parent {parent}, threads {threads},"
            f" environment {no_environment(other)}"
        )


def after_the_check(patched, step):
    """Has a refusal take `step` once the guard has decided and before it
    reads the process for its message."""
    find = kill_guard.call_site

    def call_site():
        step()
        return find()

    patched.setattr(kill_guard, "call_site", call_site)


def ends(pid, folder):
    """Ends the sleeper `pid` started in `folder`, until init has reaped it."""
    outside_process.stop(pid, folder)
    until(lambda: not Path(f"/proc/{pid}").exists())


def test_a_refusal_of_a_process_that_ends_before_it_is_read_says_so(
    unsent, outside, tmp_path
):
    after_the_check(unsent, lambda: ends(outside, tmp_path))
    assert refusal(outside, outside) == (
        f"(pid {outside}, comm '?'); read after the refusal: it had ended"
    )


def late_sleeper(folder, wait, *environment):
    """A command that reads as a sleeper does at its start, when the kernel
    has named it `sleep` and not set up its environment, until the shell's
    `wait` ends: its comm is `sleep` and its environ empty. Then it is a
    sleeper with `environment`."""
    script = folder / "sleep"
    script.write_text(
        f"#!/bin/sh\n{wait}\nexport {shlex.join(environment)}\nexec /bin/sleep 120\n"
    )
    script.chmod(0o755)
    return f"env -i {shlex.quote(str(script))}"


def test_a_process_that_was_starting_at_the_check_stays_refused(unsent, tmp_path):
    """Its environment is empty until the message is due, and holds the run's
    token when it is read. A pipe holds it at its start, and no clock."""
    os.mkfifo(tmp_path / "go")
    token = f"{kill_guard.MARK}={kill_guard.State.token}"
    slow = late_sleeper(tmp_path, "read line < go", token)
    start = f"echo $$ > outside.pid; exec {slow}"
    subprocess.run(["setsid", "-f", "sh", "-c", start], cwd=tmp_path, check=True)
    pid = until(lambda: pid_in(tmp_path / "outside.pid"))
    until(lambda: comm_of(pid) == "sleep")
    try:
        assert Path(f"/proc/{pid}/environ").read_bytes() == b""

        def starts():
            (tmp_path / "go").write_text("\n")
            until(lambda: outside_process.settled(pid))

        after_the_check(unsent, starts)
        said = refusal(pid, pid)
        assert said.startswith(f"(pid {pid}, comm 'sleep'); read after the refusal: ")
        assert said.endswith(", environment read, with the run's token")
        assert alive(pid)
    finally:
        outside_process.stop(pid, tmp_path)


def test_a_refusal_of_every_process_reads_none(unsent):
    assert refusal(-1, -1) == (
        "(pid -1, comm '?'); read after the refusal: nothing, for it is no one process"
    )


def raises(error):
    def stand_in(path):
        raise error

    return stand_in


def reads(patched, name, stand_in):
    """Has `stand_in` give what a refusal reads of the /proc file `name`."""
    real = Path.read_bytes

    def read_bytes(path):
        return (stand_in if path.name == name else real)(path)

    after_the_check(patched, lambda: patched.setattr(Path, "read_bytes", read_bytes))


@pytest.mark.parametrize(
    "read, said",
    [
        (raises(FileNotFoundError(errno.ENOENT, "gone")), "it had ended"),
        (raises(ProcessLookupError(errno.ESRCH, "gone")), "it had ended"),
        (
            raises(PermissionError(errno.EACCES, "a stand-in")),
            "its state could not be read ([Errno 13] a stand-in)",
        ),
        (
            lambda path: b"no such line",
            "its state could not be read (list index out of range)",
        ),
    ],
    ids=["no file", "ended as it is read", "denied", "another format"],
)
def test_a_state_that_cannot_be_read_leaves_the_refusal_as_it_is(
    unsent, outside, read, said
):
    reads(unsent, "stat", read)
    assert refusal(outside, outside) == (
        f"(pid {outside}, comm '?'); read after the refusal: {said}"
    )


@pytest.mark.parametrize(
    "read, said",
    [
        (lambda path: b"", "empty"),
        (
            raises(PermissionError(errno.EACCES, "a stand-in")),
            "could not be read ([Errno 13] a stand-in)",
        ),
        (
            raises(RuntimeError("a signal handler's\ntwo lines")),
            "could not be read (a signal handler's two lines)",
        ),
    ],
    ids=["empty", "denied", "any other error"],
)
def test_a_refusal_says_what_became_of_the_read_of_the_environment(
    unsent, outside, read, said
):
    reads(unsent, "environ", read)
    assert refusal(outside, outside).endswith(f", threads 1, environment {said}")


def test_a_process_that_ends_between_the_two_reads_shows_its_state_and_the_error(
    unsent, outside, tmp_path
):
    real = Path.read_bytes

    def ends_first(path):
        ends(outside, tmp_path)
        return real(path)

    reads(unsent, "environ", ends_first)
    assert refusal(outside, outside).endswith(
        ", threads 1, environment could not be read"
        f" ([Errno 2] No such file or directory: '/proc/{outside}/environ')"
    )


@pytest.mark.parametrize(
    "name, comm",
    [
        (b"a) Z 1 (b", "a) Z 1 (b"),
        (b"a\nb", "a\nb"),
    ],
    ids=["brackets and spaces", "a line break"],
)
def test_a_name_of_any_kind_is_told_from_the_state(guard, tmp_path, name, comm):
    """The kernel writes the name between brackets as the program has it, a
    line break too, and the message is one line."""
    script = os.fsencode(tmp_path) + b"/" + name
    Path(os.fsdecode(script)).write_text("#!/bin/sh\nread line\n")
    os.chmod(script, 0o755)
    held = subprocess.Popen([script], stdin=subprocess.PIPE)
    try:
        until(lambda: guard.seen(held.pid)[1].startswith("state S, "))
        with pytest.raises(KillRefused) as refused:
            guard.refuse("a call", held.pid, "why")
        message = str(refused.value)
        assert message.endswith(
            f"(pid {held.pid}, comm {comm!r}); read after the refusal: state S,"
            f" parent {os.getpid()}, threads 1,"
            " environment read, with the run's token"
        )
        assert len(message.splitlines()) == 1
    finally:
        held.communicate(timeout=10)


def test_a_name_that_is_not_utf_8_is_shown_as_far_as_it_is(unsent, outside):
    """The name is put into what is read, and no process has it."""
    line = Path(f"/proc/{outside}/stat").read_bytes()
    reads(unsent, "stat", lambda path: line.replace(b"(sleep)", b"(\xff) R)"))
    said = refusal(outside, outside)
    assert said.startswith(f"(pid {outside}, comm '\ufffd) R'); read after")
    assert ", threads 1, environment read, " in said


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
    """A `late_sleeper` that waits until `looks` saw it so."""
    return late_sleeper(folder, until_seen(folder, "sleep"), *environment)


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


@pytest.fixture
def few_programs(tmp_path, monkeypatch):
    """A PATH with the shell, `setsid` and what the helpers' scripts may run.
    Any other program would be a process of the group that has ended, and is
    not reaped when its shell is killed first: the guard refuses the group."""
    folder = tmp_path / "programs"
    folder.mkdir()
    for name in ("setsid", "sh", "sleep", "env"):
        (folder / name).symlink_to(shutil.which(name))
    with monkeypatch.context() as patched:
        patched.setenv("PATH", str(folder))
        yield patched


def test_the_helper_s_shell_runs_no_program_before_the_sleeper(few_programs, tmp_path):
    pid = outside_process.start(tmp_path)
    few_programs.undo()
    outside_process.stop(pid, tmp_path)


def test_a_group_s_shell_runs_no_program_but_the_sleepers(few_programs, tmp_path):
    held = Group(tmp_path, ("", f"env -u {kill_guard.MARK}"))
    few_programs.undo()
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
