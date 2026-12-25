"""Runs a mutant, or every listed one: replaces a text in a file, runs the
tests it targets, restores the file, and names the result (#319 retro).

#319's hand-written mutation script asserted that its old text occurred once
and, when it occurred twice, ran pytest on the unmutated tree, so two
mutants read as survivors until the traceback was read. Its `-k` misspelt a
test name, and pytest deselected the test without a word. This refuses:

- any run where DERBYNET_DEV_TOOLS, which the dev image sets, is unset or
  empty (#850); the paragraph on what the kill guard does not cover says why;
- an old text that does not occur exactly once in the file; give more
  context. A new text equal to it, which would change nothing (#324 retro).
  A mutant of a Python file (a `.py` file, or a script whose shebang names
  Python) that no longer parses, where the file did: a test that loads the
  file only when it runs fails on it, which reads as KILLED (#345 retro).
  A Python mutant that reads a name the file binds nowhere, where the file
  did not: its test fails on the NameError, which reads as KILLED too, as
  #553's count-sleeps mutant did without the line that bound `passes`
  (#553 retro);
- a run that deselects a test, runs none, or errors with no failure, so name
  the tests by node id (`path::test`, with `[param]` for one case of a
  parametrized test) and give `-m browser` for a browser test, which
  `addopts` deselects;
- an argument whose `[` and `]` don't pair, a node id split at its space,
  as `$(cat FILE)` splits `test[--keep DIR]` (#578 retro);
- a node id with its `[case]` beside pytest-repeat's `--count`, which
  renames each case `[case-I-N]`, so the id names no test (#695 retro);
- xdist (`-n`): its summary leaves out the deselected count, so the run is
  in one process (`-p no:xdist`);
- a file git doesn't track, or one that differs from the index: a run
  killed with SIGKILL leaves its mutant in the file, and the next run would
  take it as the original. Stage a change under test with `git add` first;
- a second run on the same file while one holds its lock, a file under the
  git directory named for the file. A SIGKILL leaves the lock behind too,
  and the refusal names it.

Every pytest run it starts loads `tools/kill_guard.py` (`-p kill_guard`), so
`os.kill` and `os.killpg` refuse a process the run did not start: a mutant
that turns a parsed pid into the wrong one, as retro-391's `$PPID` named
`systemd --user` and ended the desktop session, fails its test instead of
signalling it. A run in which the guard refused a signal reads `KILLED`
(`BROKE` with `--expect pass`) with the refusal in its parentheses (#448),
unless the tests, run again on the restored file, are refused a signal too:
then every mutant would read KILLED, and the result is `REFUSED`, naming the
refusal. #549's fixture killed a process group its stand-in had started in
a session of its own, and six hand mutants read KILLED on that teardown
error alone (#549 retro). A kill's first failed test runs once more, alone,
on the restored file, and when it fails there too the result is `REFUSED`:
#561's round 2 ran its mutants against tests that failed with no mutant in,
and each read KILLED, one by a test its mutant cannot reach (#561 retro).
Alone, a test that needs an earlier test in the run to pass fails too, and
its kill is refused though the mutant may have caused it: run such a test
by hand.
Each pytest run gets a token of its own in its environment
(`DERBYNET_MUTATE_RUN`), and every process still carrying it when the run
ends is killed with SIGKILL and named on the result line (`left N
processes running, now killed: PID COMM, ...`): #463's hang mutants left 5
load scripts running, which only `pgrep` showed (#463 retro). A process a
test started with an environment of its own carries no token.

The guard covers the Python tests' own calls, not a `kill` a script under
test runs. So the tool refuses, before it takes a lock, changes a file or
starts a test, wherever DERBYNET_DEV_TOOLS is unset or empty: the dev image
sets it, and in a container of that image such a `kill` finds none of the
computer's own processes (D146, #850). The variable is all it reads, so one
set by hand passes for the image, as tests/test_mutate.py sets it on CI's
runner. `--help` works anywhere.

To see each refusal of a test run without a mutant, run it with
`--kill-guard-print`, which sends nothing and lists them:

    tools/dev.sh -e PYTHONPATH=tools uv run python -m pytest -p kill_guard \\
        --kill-guard-print tests/test_detach.py

Run it from server/, in the worktree under test, for one mutant:

    tools/dev.sh --git-write uv run python tools/mutate.py --file ui/views.py \\
        --old 'a < b' --new 'a <= b' -- ui/tests/test_views.py::test_the_bound

or, with `--listed`, for every mutant `tools/operand_mutants.py` lists for
the diff from the merge base with `--base` (origin/master by default),
narrowed to each `--file` given, one after another against the same tests:

    tools/dev.sh --git-write uv run python tools/mutate.py --listed \\
        --file ../plan/bin/affected-tests \\
        -- ../plan/tests/test_affected_tests.py::ChangedTests

With `--jobs N`, the listed mutants run in N copies of the tree at once:
linked worktrees at HEAD with the tree's changes and untracked files in
them, made in a `mutate-jobs-*` folder of the git directory, which
tools/dev.sh mounts at its host path, and removed by path at the end, a
stop included. Nothing else is removed: the first form made its copies in
the container's /tmp and ran `git worktree prune` after them, and inside
the container, where no other worktree's path exists, that unlinked #764's
worktree and four more (#763 retro). Each copy runs every N-th mutant in
one process, as an xdist worker runs its share, and the rows and tally
come in the listing's order, as one run in the tree prints them, once
every copy's run has ended. The copies' runs start together, so a browser
round's start-up, such as its Tailwind check, runs N at once. The tree is
never written, so it may be edited, and committed, during the round.
#763's rounds ran their 105 to 142 mutants one after another, 15 to 16 min
a file (#763 retro).

#336's mutants were picked by hand, mostly one way, and 21 of 98 survived
on branches no test reached; the listing's every condition and operand,
each made true and made false, is what "each condition is mutated" means
(#336 retro). It prints a row per mutant as it runs (`KILLED` with
pytest's short summary lines, the test and the error that killed it, and the
statement of the test it failed at,
`SURVIVED`, or `REFUSED` or `ERROR` with pytest's last lines), then the
count of each in its tally line (`0 listed: none for the diff, so the round
is hand mutants` when none is listed, #519 retro, and `0 listed: none in
--file, so the round runs without --file` when `--file` holds none and the
rest of the diff does, #581 retro),
and exits 0 when every one is KILLED, 1 when one survived, and 2 when one
was refused or errored, or none is listed. It mutates `.py`, `.js` and
`.css` files, Python scripts and shell scripts (#549 retro), and names
each other file whose mutants it skips: a `min()` a Markdown file
quotes, and a test file's own conditions, since `affected-tests` prints
this line with no `--file` and #336 retro's last diff held 115 in its
three test files. A test file that
`--file` names has the mutants of its helpers run, outside its test
functions, for a guard that lives beside its tests, such as #345's scanner
in `tests/test_docker_checks.py` (#345 retro). A mutant whose text occurs
more than once on its line is refused, to be run by hand (not one a
JavaScript if's condition holds once, such as replay.js's `stream` guard
on `stop_camera(stream)`: #723 retro), and so is one
that no longer parses where its file did, with the line Python stops at:
its tests would fail at collection, an ERROR that names no line (#449),
and one that changes the arguments a %-formatted string takes, such as
one that drops its `%d` (#692 retro).
A stop restores each file and names the mutants not run.

The cases the listing reads past are mutated by hand, all in one call of
`--hand FILE`, with `--jobs` as above:

    tools/dev.sh --git-write uv run python tools/mutate.py --hand FILE.toml --jobs 4

FILE is TOML, and its paths are relative to the folder mutate.py runs in. A
`file` and `tests` at its top are each mutant's unless it gives its own:

    file = "../.github/ubuntu-mirror.sh"
    tests = ["tests/test_ubuntu_mirror.py::test_a", "-m", "browser"]

    [[mutant]]
    name = "the host in any case"
    old = 'tolower(url) == drop_host'
    new = 'url == drop_host'

`'...'` takes a backslash as it is, and `'''...'''` a quote and more lines too.
`expect = 'pass'` in a table makes it a should-pass mutant. Every mutant is
checked before the first run: each one that cannot run is named at once, or
`all N mutants can run` is printed; `--check` stops there and needs no turn
at a lock, where #842 waited 26 min to be told that a mutant did not parse. It
collects no test, so a node id that names none passes it. Then come
--listed's rows, each with the mutant's name, its tally and its exit status; a
round with a should-pass mutant counts PASSED and BROKE too, and a BROKE one
exits 1. #825 ran 131
hand mutants, each in a call and a container of its own, for 27 of its 118
min, from a shell loop that #817, #821 and #833 had each written too (#825
retro).

Each run stops at its first failure (`-x`; a `--maxfail` given after it
wins), since one failure kills the mutant (#344 retro). It prints one
line, `mutate.py: ` and the verdict, then pytest's output, then the
verdict alone, so a `grep -c '^KILLED'` of a round's runs counts each
mutant once (#702's rounds counted 4 KILLED for 3 mutants: #702 retro):
`KILLED` (a test
failed; with `by NODE`, the first test pytest's short summary names as
failed, or `by an error in NODE`, so a `grep '^KILLED'` of a round's runs
keeps each mutant beside its test: #549's table of hand mutants, built from
separate lines, named the wrong test for some (#549 retro); with
`failed in helper NAME` when a helper in a test file raised,
not the test itself, so read whether the assert the mutant aims at
failed, and with each test that passed with the mutant in and the count
`-x` left unrun, since only the one that failed killed it; under
pytest-repeat's `--count`, which runs on past a failure, the runs it
failed in, `failed in F of N runs`, and when the first failure raised an
AttributeError, NameError or TypeError, `failed on NAME, not an assert`),
`SURVIVED` (every test passed), or with `--expect pass`, for a should-pass
mutant, `PASSED` or `BROKE`. It exits 0 when the result is the one
expected, 1 when it is not, and 2 when it refuses, when pytest errors (an
error during collection, a usage error) or when the run passes `--timeout`
(seconds, 900 by default, 120 per mutant with `--listed`), naming why. When
`--listed` has no `--timeout`, its first mutant past 120 s has the tests
timed on the restored file. Where three times that is more, it is the bound
from there on, and the mutant runs again; where it is not, the `ERROR` row
gives the tests' own time, so a mutant that hangs reads apart from slow
tests. Each copy of `--jobs` times them, and has a bound, of its own. 19
mutants of #802's and #833's rounds read `ERROR`, and each round ran again
with a `--timeout` picked by hand (#833 retro). The file is restored, and
checked against its saved bytes, on every exit, a SIGTERM, SIGINT or SIGHUP
included; a SIGKILL leaves it mutated, and the next run refuses it.

A second SIGTERM, SIGINT or SIGHUP waits while the file is written or put
back and the lock is taken or removed, so it can't leave either half done
(#358 review). Before each write it checks that the file still holds what
it last wrote. When it holds anything else, an edit by someone else, it
stops, leaves the file as it is, names it, and exits 2.
"""

from __future__ import annotations

import argparse
import ast
import builtins
import contextlib
import errno
import hashlib
import importlib
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import uuid
from pathlib import Path

REFUSED = 2
# pytest's last summary line, such as "1 failed, 3 passed, 2 deselected in 1.2s".
COUNT = re.compile(r"(\d+) (passed|failed|skipped|deselected|xfailed|xpassed|error)")
XDIST = re.compile(r"^(-n|--numprocesses|--dist|--tx)")
REPEAT_COUNT = re.compile(r"^--count(=|$)")
OUTCOMES = {
    "fail": {1: "KILLED", 0: "SURVIVED"},
    "pass": {0: "PASSED", 1: "BROKE"},
}
EXPECTED = {"fail": "KILLED", "pass": "PASSED"}
# The summary line tools/kill_guard.py prints for each signal it refused.
GUARD_REFUSAL = re.compile(r"^kill_guard refused .*$", re.M)
GUARD = Path(__file__).resolve().with_name("kill_guard.py")
# The folder holding the copy of GUARD that each pytest run loads; main() sets it.
_guard_folder: str | None = None
# What --listed mutates: a `min()` a Markdown file quotes is no code.
SOURCES = (".py", ".js", ".css")


class Refused(Exception):
    pass


class Changed(Exception):
    """The file holds something mutate.py didn't write."""


STOPS = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)


@contextlib.contextmanager
def _held():
    """Holds SIGTERM, SIGINT and SIGHUP back; one that comes in meanwhile
    is delivered, and stops the run, when the block ends."""
    old = signal.pthread_sigmask(signal.SIG_BLOCK, STOPS)
    try:
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, old)


def _swap(path: Path, expect: bytes, new: bytes) -> None:
    """Writes `new` where the file still holds `expect`, with the stops held;
    raises Changed and leaves the file when it holds anything else."""
    with _held():
        if path.read_bytes() != expect:
            raise Changed(
                f"{path} changed while mutate.py held it: it is not what"
                f" mutate.py last wrote, so it is left as it is (git diff -- {path})"
            )
        path.write_bytes(new)
        if path.read_bytes() != new:
            raise Changed(f"{path} does not hold what mutate.py wrote")
        _drop_bytecode(path)


def _drop_bytecode(path: Path) -> None:
    """Removes the file's .pyc files, pytest's rewritten ones too. Python
    reuses a .pyc whose source has the same mtime, in whole seconds, and
    size: the next mutant of the same length written in the same second ran
    the last one's bytecode (test_listed_runs_a_member_taken_away), and a
    mutant that keeps the file's length ran one any import of the original
    wrote in its second (test_a_mutant_runs_past_a_stale_pyc_of_its_file).
    _swap() calls it after each write, the restore's too, so the .pyc a
    mutant's run writes goes with it. A script with no extension, loaded
    through SourceFileLoader, has its .pyc named with no dot after the name,
    `pr-evidencecpython-314.pyc`, which a glob for `pr-evidence.*.pyc` left:
    a mutant ran the original's
    (test_a_mutant_runs_past_a_stale_pyc_of_its_extensionless_script), and a
    restore within the mutant's second ran the mutant's, so its kill read
    REFUSED (#709)."""
    name = f"{path.stem}." if path.suffix else path.name + sys.implementation.cache_tag
    for pyc in (path.parent / "__pycache__").glob(f"{name}*.pyc"):
        pyc.unlink(missing_ok=True)


def counts(output: str) -> dict[str, int]:
    """The counts of pytest's summary line, the last line that has any."""
    for line in reversed(output.splitlines()):
        if found := COUNT.findall(line):
            return {kind: int(n) for n, kind in found}
    return {}


def refusal(found: dict[str, int]) -> str | None:
    """Why a run's tests don't show what the mutant does, or None."""
    if found.get("deselected"):
        return (
            f"{found['deselected']} deselected: name each test by node id,"
            " and give -m browser for a browser test; a browser test marked"
            ' sizes("desktop") runs at one size, so name its case, as'
            " path::test[desktop-chromium]"
        )
    if not found.get("passed") and not found.get("failed"):
        return "no test ran, or every one skipped"
    if found.get("error") and not found.get("failed"):
        return f"{found['error']} error and no failure: fix what errors first"
    return None


def _git(path: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=path.parent, capture_output=True, text=True
    )


def _text(path: Path, data: bytes) -> str:
    try:
        return data.decode()
    except UnicodeDecodeError:
        raise Refused(f"{path} is not UTF-8") from None


def _check_tracked(path: Path) -> None:
    if _git(path, "ls-files", "--error-unmatch", "--", path.name).returncode:
        raise Refused(f"{path} is not tracked by git; add it first")


def _check_clean(path: Path) -> None:
    if _git(path, "diff", "--quiet", "--", path.name).returncode:
        raise Refused(
            f"{path} differs from the index: a killed run may have left its"
            f" mutant there (git diff -- {path}); stage a change under test"
            " with git add"
        )


def _lock_path(path: Path) -> Path:
    # `_check_tracked` has found the repository.
    found = _git(path, "rev-parse", "--absolute-git-dir")
    name = hashlib.sha1(str(path.resolve()).encode()).hexdigest()[:16]
    return Path(found.stdout.strip()) / f"mutate-{name}.lock"


def _lock(lock: Path, path: Path) -> None:
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        owner = lock.read_text().strip() if lock.exists() else "?"
        raise Refused(
            f"another run (pid {owner}) holds {lock} for {path}; if that run"
            f" is gone, check git diff -- {path}, then remove the lock"
        ) from None
    except OSError as error:
        # tools/dev.sh mounts a worktree's main .git read-only unless it is
        # given --git-write: the #554 Spec reviewer's run stopped on a bare
        # `[Errno 30] Read-only file system` (#554 retro).
        if error.errno != errno.EROFS:
            raise
        raise Refused(
            f"cannot take the lock {lock}: {lock.parent} is read-only; through"
            " tools/dev.sh, give it --git-write, which mounts the main .git"
            " writable"
        ) from None
    with os.fdopen(fd, "w") as held:
        held.write(str(os.getpid()))


def _stop(signum, frame):
    sys.exit(128 + signum)


def stopped_on_error(found: dict[str, int]) -> bool:
    """Whether a `-x` run stopped on an error before any failure: an error
    shows nothing about the mutant, so the run goes again without `-x`."""
    return bool(found.get("error")) and not found.get("failed")


def _pytest(pytest_args: list[str], timeout: float):
    """pytest's run, stopped at its first failure, or None and what it
    printed when it passes `timeout`. One failure kills the mutant, so the
    tests after it only cost time: #344's first `--listed` rounds ran
    without `-x` and were stopped part-way, their mutants NOT RUN (#344
    retro). A `--maxfail` in the arguments comes after `-x` and wins. `-x`
    stops at a fixture's error too (stopped_on_error())."""
    # A run of pytest-repeat's --count goes on past a failure, so its rate
    # shows: #409's mutant that deleted stop_sending survived one run, then
    # was killed in 5 of 10 and 1 of 3 (#409 retro).
    if any(arg == "--count" or arg.startswith("--count=") for arg in pytest_args):
        return _pytest_once(pytest_args, timeout)
    run, output = _pytest_once(["-x", *pytest_args], timeout)
    if stopped_on_error(counts(output)):
        return _pytest_once(pytest_args, timeout)
    return run, output


def _pythonpath() -> list[str]:
    return [os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else []


def _pytest_once(pytest_args: list[str], timeout: float, only: str = ""):
    """pytest's run, or None and what it printed when it passes `timeout`;
    with `only`, a test's node id, of that test alone (ONLY_PLUGIN)."""
    # A mutant's .pyc goes with each write (_drop_bytecode). An empty
    # pycache prefix, tried first, recompiled every module each run, and the
    # tool's timing tests missed their bounds (#370 review round).

    # tools/kill_guard.py refuses a signal to a process outside the run. Its
    # copy from before the first mutant is what each run loads, so a mutant of
    # the guard is judged by the tests and not by itself (#448).
    assert _guard_folder, "main() copies the guard before a mutant is written"
    token = uuid.uuid4().hex
    env = {
        **os.environ,
        "PYTHONPATH": os.pathsep.join([_guard_folder, *_pythonpath()]),
        RUN_MARK: token,
    }
    if only:
        env[ONLY] = only
        pytest_args = ["-p", ONLY_PLUGIN_NAME, *pytest_args]
    try:
        return _with_strays(_run_pytest(pytest_args, env, timeout), token)
    finally:
        # A timeout or a stop leaves pytest's children too.
        _kill_strays(token)


def _run_pytest(pytest_args: list[str], env: dict, timeout: float):
    try:
        run = subprocess.run(
            # `-rfEp`: the summary names each test that passed, for spared();
            # an `-r` in the arguments comes after it and wins.
            [sys.executable, "-m", "pytest", "-p", "no:xdist", "-p", "kill_guard"]
            + ["-rfEp", *pytest_args],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as late:
        # Bytes whatever `text` says (the subprocess docs, TimeoutExpired).
        return None, (late.stdout or b"").decode()
    return run, run.stdout


# Set in each pytest run's environment to a token of the run's own, which
# every process it starts inherits, `setsid` or not.
RUN_MARK = "DERBYNET_MUTATE_RUN"
# The line _with_strays() adds to a run's output, which _result() reads.
STRAYS = re.compile(r"^mutate\.py: (left \d+ process.*)$", re.M)


def _carries(pid: int, token: str) -> bool:
    """Whether the process's environment holds the run's token; one this
    user can't read, or a zombie's, is no run's."""
    try:
        environ = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except OSError:
        return False
    return f"{RUN_MARK}={token}".encode() in environ


def _carriers(token: str) -> list[tuple[int, str]]:
    """Each live process that carries the run's token, with its `comm`."""
    found = []
    for proc in Path("/proc").iterdir():
        if proc.name.isdigit() and _carries(int(proc.name), token):
            with contextlib.suppress(OSError):
                found.append((int(proc.name), (proc / "comm").read_text().strip()))
    return found


def _kill_strays(token: str) -> list[tuple[int, str]]:
    """SIGKILLs each process that still carries the run's token, until none
    does, and returns those it found first. Each signal goes through a pidfd
    opened before the token is read again, so a pid reused meanwhile is
    never signalled."""
    if sys.platform != "linux":
        return []
    first = found = _carriers(token)
    for _ in range(50):
        if not found:
            break
        for pid, _comm in found:
            try:
                fd = os.pidfd_open(pid)
            except OSError:
                continue
            try:
                if _carries(pid, token):
                    signal.pidfd_send_signal(fd, signal.SIGKILL)
            except OSError:
                pass
            finally:
                os.close(fd)
        time.sleep(0.1)
        found = _carriers(token)
    return first


def _with_strays(result, token: str):
    """The run, with a line added to its output naming the processes it left
    running, which are then killed. #463's hang mutants (`sleep 100000`)
    left 5 load scripts running, seen only with `pgrep`, beside other
    agents' load runs (#463 retro)."""
    run, output = result
    strays = _kill_strays(token)
    if not strays:
        return run, output
    named = ", ".join(f"{pid} {comm}" for pid, comm in strays)
    line = f"mutate.py: left {len(strays)} processes running, now killed: {named}\n"
    return run, output + line


def _result(run, output: str, expect: str) -> tuple[str, str]:
    """The result word for a finished run, and why when it shows nothing,
    or for a failed run, the helper that raised (failed_in_helper()). A run
    in which tools/kill_guard.py refused a signal reads KILLED (BROKE for
    `--expect pass`) with its first refusal, ahead of the counts: a refusal in
    a fixture's teardown is an error with no failure beside it (#448)."""
    if run.returncode == 1 and (refused := GUARD_REFUSAL.search(output)):
        return OUTCOMES[expect][1], refused.group(0)
    # Exit status 5: pytest collected no test, or deselected every one.
    if run.returncode in (0, 1, 5) and (why := refusal(counts(output))):
        return "REFUSED", why
    outcome = OUTCOMES[expect].get(run.returncode)
    if outcome is None:
        return "ERROR", f"pytest exit status {run.returncode}"
    why = [failed_in_helper(output)]
    if outcome == OUTCOMES[expect][1]:
        why.append(raised_outside_an_assert(output))
        why.append(spared(output))
    if strays := STRAYS.search(output):
        why.append(strays.group(1))
    return outcome, "; ".join(w for w in why if w)


# The node id of the one test a run of ONLY_PLUGIN keeps, in its environment.
ONLY = "DERBYNET_MUTATE_ONLY"
ONLY_PLUGIN_NAME = "mutate_only"
# A pytest plugin, written beside the guard's copy, that deselects every
# test but ONLY's: the arguments, so the collection and the node ids, stay
# the mutant's run's. The short summary names a test from the working
# folder, which differs from its node id, from the rootdir, when the
# rootdir is above it, as server/'s is above plan/tests.
ONLY_PLUGIN = f"""\
import os


def named(config, nodeid):
    path, sep, rest = nodeid.partition("::")
    rel = os.path.relpath(config.rootpath / path, config.invocation_params.dir)
    return rel.replace(os.sep, "/") + sep + rest


def pytest_collection_modifyitems(config, items):
    only = os.environ[{ONLY!r}]
    kept = [i for i in items if named(config, i.nodeid) == only]
    config.hook.pytest_deselected(items=[i for i in items if i not in kept])
    items[:] = kept
"""
# Whether each test a mutant's run failed fails on the restored file too, by
# the run's pytest arguments and the test: two of --hand's mutants may run one
# test, one of them with `-W error`.
_fails_unmutated: dict[tuple[str, ...], bool] = {}


def _failed_unmutated(output: str, args) -> str | None:
    """Why a run's kill shows nothing about its mutant, or None: its first
    failed test fails alone on the restored file too. One run per test and
    set of pytest arguments, and none for a run with no failed test."""
    failed = summary_lines(output, "FAILED ")
    if not failed:
        return None
    node = summary_node(failed[0].removeprefix("FAILED "))
    key = (*args.pytest_args, node)
    if key not in _fails_unmutated:
        clean, _ = _pytest_once(args.pytest_args, args.timeout, only=node)
        _fails_unmutated[key] = clean is not None and clean.returncode == 1
    if not _fails_unmutated[key]:
        return None
    return (
        f"{node} fails without the mutant too when run alone, so its kill shows"
        " nothing: make it pass first"
    )


# Each unmutated run's first guard refusal, or None, by its pytest arguments.
_unmutated: dict[tuple[str, ...], str | None] = {}


def _refused_unmutated(run, output: str, args) -> str | None:
    """Why a run the guard refused shows nothing about its mutant, or None:
    the tests, run again with each file restored, are refused a signal too.
    One rerun per set of pytest arguments, when a mutant's run first holds a
    refusal."""
    if run is None or run.returncode != 1 or not GUARD_REFUSAL.search(output):
        return None
    key = tuple(args.pytest_args)
    if key not in _unmutated:
        # Every test runs, not only up to the first failure.
        # A rerun that times out is read for a refusal as far as it got.
        _, clean_output = _pytest_once(args.pytest_args, args.timeout)
        refused = GUARD_REFUSAL.search(clean_output)
        _unmutated[key] = refused.group(0) if refused else None
    if _unmutated[key] is None:
        return None
    return (
        f"without the mutant too, {_unmutated[key]}; the tests signal a process"
        " the run did not start, so every mutant would read KILLED: signal only"
        " what the test started"
    )


# A short summary line's node id: a name up to its first "[", and its
# parametrize id up to the first "]" that ends the line or comes before the
# message's " - ".
SUMMARY_NODE = re.compile(r"[^\[]*?(?:\[.*?\])?(?= - |$)")


def summary_node(text: str) -> str:
    """The node id that starts a short summary line's text after its FAILED
    or ERROR. A parametrize id may hold " - " too, which also starts the
    message (PR 582's review); an id that holds "] - " reads cut short
    there."""
    return SUMMARY_NODE.match(text).group(0)


def killing_test(output: str) -> str:
    """`by NODE` for the first test pytest's short summary names as failed,
    `by an error in NODE` for an error, or empty."""
    for line in killed_by(output):
        kind, _, rest = line.partition(" ")
        node = summary_node(rest)
        return f"by {node}" if kind == "FAILED" else f"by an error in {node}"
    return ""


# The errors a test's own code raises when a mutant breaks its scaffolding,
# not the behaviour it asserts.
SCAFFOLD_ERRORS = {"AttributeError", "NameError", "UnboundLocalError", "TypeError"}
# The last line of a failure's traceback: `test_x.py:12: AttributeError`.
RAISED = re.compile(r"^\S+\.py:\d+: (\w+)$", re.M)


def raised_outside_an_assert(output: str) -> str:
    """`failed on NAME, not an assert` when pytest's first failure raised one
    of SCAFFOLD_ERRORS. #409's m2 read KILLED on `tab.blocker`'s
    AttributeError in its test, not on an assert (#409 retro)."""
    failures = FAILURES.search(output)
    if failures is None:
        return ""
    raised = RAISED.search(output, failures.end())
    if raised is None or raised.group(1) not in SCAFFOLD_ERRORS:
        return ""
    return f"failed on {raised.group(1)}, not an assert"


# pytest's header line for a run in one process: "collected 3 items".
COLLECTED = re.compile(r"^collected (\d+) items?", re.M)


def spared(output: str) -> str:
    """The tests a failed run passed with the mutant in, from the `PASSED`
    lines of its short summary (`-rp`), and how many `-x` left unrun. #463's
    `true` mutant read KILLED against three node ids, two of which passed
    with it (`..F`), and both its implementer and reviewer nearly read each
    of the three as a kill (#463 retro)."""
    passed = [line.removeprefix("PASSED ") for line in summary_lines(output, "PASSED ")]
    found = counts(output)
    ran = sum(found.get(k, 0) for k in ("passed", "failed", "skipped", "error"))
    ran += found.get("xfailed", 0) + found.get("xpassed", 0)
    collected = COLLECTED.search(output)
    unrun = int(collected.group(1)) - ran if collected else 0
    parts = []
    failed = found.get("failed", 0)
    # pytest-repeat names each of --count's runs `[I-N]` or `[case-I-N]`.
    if passed and failed and all(re.search(r"[\[-]\d+-\d+\]$", p) for p in passed):
        parts.append(f"failed in {failed} of {failed + len(passed)} runs")
    elif passed:
        parts.append(f"{len(passed)} passed with the mutant in: {', '.join(passed)}")
    if unrun > 0:
        parts.append(f"{unrun} not run after the first failure (-x)")
    return "; ".join(parts)


# A traceback entry's place in pytest's output: `test_x.py:12: AssertionError`
# for the entry that raised, `test_x.py:9: in join` or `test_x.py:9: ` for
# one on the way to it.
PLACE = re.compile(r"^(\S+\.py):(\d+): ", re.M)
FAILURES = re.compile(r"^=+ FAILURES =+$", re.M)
SECTION_END = re.compile(r"^={3,} ", re.M)
# The test side of a traceback: below it, in the code under test or a
# library, a raise is the mutant's effect, not the test's check.
TEST_FILE = re.compile(r"^(?:test_\w*|\w+_test|conftest)\.py$")


def failed_in_helper(output: str) -> str:
    """`failed in helper NAME at FILE:LINE, not a test` when pytest's first
    failure was raised outside a test function: in the last entry of its
    traceback that lies in a test file (test_*.py, *_test.py or
    conftest.py) under the working directory, the innermost function is
    not named `test*`. Empty otherwise. #417's M3, M10 and M11 read KILLED,
    killed by join_at's check that a run was still waiting, not by the
    order assert they aimed at (#417 retro)."""
    failures = FAILURES.search(output)
    if failures is None:
        return ""
    end = SECTION_END.search(output, failures.end())
    section = output[failures.end() : end.start() if end else len(output)]
    place = None
    for m in PLACE.finditer(section):
        path = Path(m.group(1))
        if TEST_FILE.match(path.name) and not path.is_absolute() and path.is_file():
            place = (m.group(1), int(m.group(2)))
    if place is None:
        return ""
    name = _function_at(Path(place[0]), place[1])
    if name is None or name.startswith("test"):
        return ""
    return f"failed in helper {name} at {place[0]}:{place[1]}, not a test"


def _function_at(path: Path, line: int) -> str | None:
    """The innermost function whose lines hold `line`, or None."""
    try:
        tree = ast.parse(path.read_bytes())
    except SyntaxError:
        return None
    holders = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.lineno <= line <= node.end_lineno
    ]
    # Each function that holds the line starts inside the one before it.
    holders.sort(key=lambda node: node.lineno)
    return holders[-1].name if holders else None


def killed_by(output: str) -> list[str]:
    """The `FAILED` and `ERROR` lines of pytest's short test summary: the
    test that killed a mutant and its error. #347's KILLED rows named no
    test, so a kill by a bound or a flake read as one by an assert, and a
    row was rerun by hand to see which (#347 retro)."""
    return summary_lines(output, "FAILED ", "ERROR ")


# The most of a line that a row prints: a message can hold a whole page.
ROW_WIDTH = 300


def short(line: str) -> str:
    return line if len(line) <= ROW_WIDTH else f"{line[: ROW_WIDTH - 3]}..."


def failed_statement(output: str) -> list[str]:
    """The statement of the test that pytest's first failure stopped at, and
    the first line of its message where the short summary has not got it
    whole: pytest cuts that at the terminal's width, but not with CI set.
    #845's and #846's mutants were each run again alone to read which assert
    had failed (the joint retro of #815 to #850)."""
    failures = FAILURES.search(output)
    if failures is None:
        return []
    lines = output[failures.end() :].splitlines()
    shown = [f"> {line[1:].strip()}" for line in lines if line.startswith(">")][:1]
    message = [line[1:].strip() for line in lines if line.startswith("E  ")][:1]
    summary = "\n".join(killed_by(output))
    return shown + [f"E {text}" for text in message if text not in summary]


def summary_lines(output: str, *starts: str) -> list[str]:
    """The lines of pytest's short test summary that start with `starts`."""
    lines = output.splitlines()
    found = [i for i, line in enumerate(lines) if "short test summary info" in line]
    if not found:
        return []
    return [line for line in lines[found[-1] + 1 :] if line.startswith(starts)]


def _listing():
    try:
        return importlib.import_module("operand_mutants")
    except ImportError:
        return importlib.import_module("tools.operand_mutants")


def _unparsed(path: Path, saved: bytes, mutated: bytes) -> str | None:
    """Why a mutant of a Python file or shell script that parsed no longer
    parses, or None. A test that loads the file only when it runs fails on a
    broken file, and reads as KILLED: #345's m28 lost a newline to `$(...)`
    (#345 retro). A shell script is read by `bash -n`."""
    if _listing().is_shell(Path.cwd(), str(path)):
        return _unparsed_shell(saved, mutated)
    if not _listing().is_python(Path.cwd(), str(path)):
        return None
    try:
        ast.parse(saved)
    except SyntaxError:
        return None
    try:
        ast.parse(mutated)
    except SyntaxError as err:
        return f"the mutant does not parse as Python (line {err.lineno}: {err.msg})"
    return None


def _unbound_reads(tree: ast.Module) -> set[str]:
    """The names `tree` reads and binds nowhere, in any scope, and Python
    does not provide; none when a star import may bind any name."""
    # The builtins module's own names cover __name__, __spec__ and __loader__;
    # the rest Python sets in a module, a class body or a method (PR #571's
    # review).
    bound = set(dir(builtins)) | {
        "__file__",
        "__cached__",
        "__path__",
        "__builtins__",
        "__annotations__",
        "__class__",
        "__module__",
        "__qualname__",
    }
    read = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and any(a.name == "*" for a in node.names):
            return set()
        if isinstance(node, ast.Name):
            (read if isinstance(node.ctx, ast.Load) else bound).add(node.id)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            bound |= {(a.asname or a.name).split(".")[0] for a in node.names}
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bound |= set(node.names)
        elif isinstance(node, ast.arg):
            bound.add(node.arg)
        elif isinstance(node, ast.MatchMapping):
            bound.add(node.rest)  # None when it has no `**rest`
        elif not isinstance(node, ast.alias) and (name := getattr(node, "name", None)):
            # A def, a class, `except ... as name`, a match capture or a type
            # parameter.
            bound.add(name)
    return read - bound


def _unbound(path: Path, saved: bytes, mutated: bytes) -> str | None:
    """Why a mutant of a Python file reads a name the file binds nowhere,
    where the file did not, or None. Its test fails on the NameError, which
    reads as KILLED: #553's count-sleeps mutant read `passes` without the
    line that bound it, and the battery logged it killed (#553 retro)."""
    if not _listing().is_python(Path.cwd(), str(path)):
        return None
    try:
        new = _unbound_reads(ast.parse(mutated)) - _unbound_reads(ast.parse(saved))
    except SyntaxError:
        return None
    if not new:
        return None
    return (
        f"the mutant reads {', '.join(sorted(new))}, which the file binds"
        " nowhere, so its test fails on a NameError, not an assert"
    )


def _format_arguments(text: object) -> int | None:
    """How many arguments Python's `%` takes for `text`, or None for a
    mapping format or no valid one: `%` itself reads the format."""
    for n in range(64):
        try:
            text % ((0,) * n)
        except TypeError:  # too few arguments, or a mapping format
            continue
        except ValueError:
            return None
        return n
    return None


def _formatted(tree: ast.Module) -> list[tuple[int, int | None]]:
    """Each `%` whose left side is a literal, or a name a module-level
    assignment binds to one: its line and the arguments that value takes,
    None for a number. A bytes format counts as a string's does."""
    names = {
        target.id: node.value.value
        for node in tree.body
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod)):
            continue
        left = node.left
        if isinstance(left, ast.Constant):
            found.append((node.lineno, _format_arguments(left.value)))
        elif isinstance(left, ast.Name) and left.id in names:
            found.append((node.lineno, _format_arguments(names[left.id])))
    return found


def _dropped_placeholder(path: Path, saved: bytes, mutated: bytes) -> str | None:
    """Why a mutant of a Python file changes the arguments a %-formatted
    string takes, or None. The string's `%` then raises at import, which
    reads as ERROR with a traceback: #692's listed mutants made the
    JavaScript condition `window.ring_streams < %d` in a test helper true
    and false (#692 retro)."""
    if not _listing().is_python(Path.cwd(), str(path)):
        return None
    try:
        old, new = _formatted(ast.parse(saved)), _formatted(ast.parse(mutated))
    except SyntaxError:
        return None
    if len(old) != len(new):
        # The mutant took a `%` away or made one, so the pairs would not line up.
        return None
    for (line, before), (_, after) in zip(old, new, strict=True):
        if before is not None and after != before:
            takes = "no valid format" if after is None else f"take {after} arguments"
            return (
                f"the mutant makes the string `%` formats at line {line} {takes},"
                f" where it took {before}, so the `%` raises at import, not an"
                " assert: run it by hand with each placeholder kept, such as"
                " `true || %d` in JavaScript"
            )
    return None


def _unparsed_shell(saved: bytes, mutated: bytes) -> str | None:
    def bash_n(text: bytes) -> str | None:
        done = subprocess.run(["bash", "-n"], input=text, capture_output=True)
        return done.stderr.decode(errors="replace").strip() if done.returncode else None

    if bash_n(saved) is not None:
        return None
    if (why := bash_n(mutated)) is not None:
        return f"the mutant does not parse as shell ({why})"
    return None


def _test_lines(path: Path) -> set[int]:
    """The lines of each test function in a test file, as pytest finds
    them: a top-level function named `test*`, `async def` too, or such a
    method of a top-level class, from its first decorator's line. A helper
    nested in a function is no test, whatever its name. Every line when the
    file does not parse."""
    text = path.read_bytes().decode()
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return set(range(1, text.count("\n") + 2))
    lines = set()
    for node in tree.body:
        for f in node.body if isinstance(node, ast.ClassDef) else [node]:
            if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)) and (
                f.name.startswith("test")
            ):
                start = f.decorator_list[0].lineno if f.decorator_list else f.lineno
                lines |= set(range(start, f.end_lineno + 1))
    return lines


# A listed mutant's seconds when the call gives no --timeout, and the times
# the tests' own seconds that bound grows to.
LISTED_TIMEOUT = 120
OWN_TIMES = 3
# What the tests took with no mutant in, once a mutant has passed its bound;
# None when they failed or passed 900 s. By their pytest arguments.
_own_seconds: dict[tuple[str, ...], float | None] = {}


def _raised_bound(args) -> bool:
    """Whether a listed mutant past its bound gets another run: the call
    gave no --timeout, and OWN_TIMES what the tests take on the restored
    file is more than the bound, which becomes that. Once a process, so once
    in each copy of --jobs."""
    key = tuple(args.pytest_args)
    if args.given_timeout or key in _own_seconds:
        return False
    started = time.monotonic()
    run, _ = _pytest_once(["-x", *args.pytest_args], 900)
    took = time.monotonic() - started
    passed = run is not None and run.returncode == 0
    _own_seconds[key] = took if passed else None
    if not passed or OWN_TIMES * took <= args.timeout:
        return False
    args.timeout = OWN_TIMES * took
    return True


def _past_bound(args) -> str:
    took = _own_seconds.get(tuple(args.pytest_args))
    own = "" if took is None else f"; with no mutant the tests take {took:.0f} s"
    return f"timed out after {args.timeout:.4g} s{own}"


def _mutated_run(path: Path, data: bytes, mutated: bytes, args):
    try:
        _swap(path, data, mutated)
        return _pytest(args.pytest_args, args.timeout)
    finally:
        _swap(path, mutated, data)


def _unrunnable(path: Path, data: bytes, mutated: bytes) -> str | None:
    """Why a kill of the mutant would show nothing, read from its text. One
    that does not parse fails at collection, which reads as ERROR with no
    line named (#449)."""
    return (
        _unparsed(path, data, mutated)
        or _unbound(path, data, mutated)
        or _dropped_placeholder(path, data, mutated)
    )


def _one(path: Path, data: bytes, m, args, expect="fail") -> tuple[str, str, str]:
    """One mutant of a round's result word, why, and pytest's output; the file
    holds `data` again when it returns or raises, unless it raises Changed."""
    text = data.decode()
    if m.span is None or text[m.span[0] : m.span[1]] != m.old:
        return "REFUSED", "not once on its line: run it by hand", ""
    start, end = m.span
    mutated = (text[:start] + m.new + text[end:]).encode()
    if why := _unrunnable(path, data, mutated):
        return "REFUSED", why, ""
    run, output = _mutated_run(path, data, mutated, args)
    if run is None and _raised_bound(args):
        run, output = _mutated_run(path, data, mutated, args)
    if run is None:
        return "ERROR", _past_bound(args), output
    if why := _refused_unmutated(run, output, args) or _failed_unmutated(output, args):
        return "REFUSED", why, output
    return (*_result(run, output, expect), output)


def _diff(base, files):
    return subprocess.run(
        # From the merge base, as operand_mutants.py diffs (#348 retro).
        ["git", "diff", "-U0", "--merge-base", base, "--", *map(str, files)],
        capture_output=True,
        text=True,
    )


def _source(listing, root, path) -> bool:
    return (
        path.endswith(SOURCES)
        or listing.is_python(root, path)
        or listing.is_shell(root, path)
    )


# A row a --shard run prints for a mutant, which _in_copies() reads.
ROW = re.compile(r"^(KILLED|SURVIVED|REFUSED|ERROR|PASSED|BROKE) ")


def _copy(root: Path, copy: Path) -> None:
    """Checks the HEAD of the work tree at `root` out at `copy`, a linked
    worktree, with that tree's changes from HEAD, staged or not, in its index
    and files, and the untracked files git does not ignore: the tree under
    test, each file of it clean."""
    git = ["git", "-C", root]
    subprocess.run([*git, "worktree", "add", "-q", "--detach", copy], check=True)
    diff = subprocess.run(
        [*git, "diff", "--binary", "--no-ext-diff", "--no-color"]
        + ["--src-prefix=a/", "--dst-prefix=b/", "HEAD"],
        capture_output=True,
        check=True,
    ).stdout
    subprocess.run(
        ["git", "-C", copy, "apply", "--index", "--allow-empty"], input=diff, check=True
    )
    others = subprocess.run(
        [*git, "ls-files", "-z", "--others", "--exclude-standard"],
        capture_output=True,
        check=True,
    ).stdout
    for name in filter(None, others.split(b"\0")):
        target = copy / os.fsdecode(name)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / os.fsdecode(name), target, follow_symlinks=False)


def _moved(arg: str, root: Path, copy: Path) -> str:
    """`arg` with a path into `root` pointed into `copy`: a test named by
    its absolute path would run the unmutated tree, and its mutants read
    SURVIVED."""
    if arg.startswith(f"{root}{os.sep}"):
        return f"{copy}{arg[len(str(root)) :]}"
    return arg


def _in_copies(args, root: Path, found: list, left: int) -> int:
    """Runs the round's mutants in `--jobs` copies of the tree at once, each
    copy every n-th mutant from its own (a run with `--shard J/N`), and
    prints their rows in the listing's order and the tally, as one run in
    the tree prints them. The tree itself is never written, so it may be
    edited, and committed, while the round runs, and so may --hand's file."""
    jobs = min(args.jobs, len(found))
    here = Path.cwd().resolve().relative_to(root)
    common = subprocess.run(
        ["git", "-C", root, "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    try:
        with _held():
            folder = Path(tempfile.mkdtemp(prefix="mutate-jobs-", dir=common))
    except OSError as error:
        print(
            f"mutate.py: refused: cannot make the copies' folder in {common}:"
            f" {error.strerror}; through tools/dev.sh, give it --git-write,"
            " which mounts the main .git writable",
            file=sys.stderr,
        )
        return REFUSED
    copies, runs, stop = [], [], None
    try:
        if args.hand:
            (folder / "hand.toml").write_text(args.hand_text)
        for j in range(jobs):
            copies.append(folder / f"copy{j}")
            # From the first copy, which no commit moves: #818's commit landed
            # between two copies, and the later one, made from the new HEAD,
            # refused its mutants (the joint retro of #815 to #850).
            _copy(copies[0] if j else root, copies[-1])
        for j, copy in enumerate(copies):
            command = [sys.executable, str(Path(__file__).resolve())]
            command += ["--shard", f"{j}/{jobs}"]
            if args.given_timeout:
                command += ["--timeout", f"{args.timeout:g}"]
            if args.hand:
                command += ["--hand", folder / "hand.toml"]
            else:
                command += ["--listed", "--base", args.base]
                for path in args.file or []:
                    command += ["--file", _moved(str(path), root, copy)]
                command += ["--"]
                command += [_moved(arg, root, copy) for arg in args.pytest_args]
            # Its refusals go to stderr as they come; its rows to the file.
            with (folder / f"copy{j}.out").open("w") as out:
                runs.append(subprocess.Popen(command, cwd=copy / here, stdout=out))
        for run in runs:
            run.wait()
    except SystemExit as stopped:
        stop = stopped
    finally:
        # Only the copies made here are removed, by path. `git worktree
        # prune` in tools/dev.sh's container, where no other worktree's path
        # exists, unlinked #764's worktree and four more (#763 retro).
        with _held():
            for run in runs:
                run.terminate()
            for run in runs:
                try:
                    # A copy's run restores its file and stops within seconds.
                    run.wait(timeout=60)
                except subprocess.TimeoutExpired:
                    run.kill()
                    run.wait()
            for copy in copies:
                subprocess.run(
                    ["git", "-C", root, "worktree", "remove", "--force", copy],
                    capture_output=True,
                )
            outputs = [
                (folder / f"copy{j}.out").read_text(errors="replace")
                for j in range(len(runs))
            ]
            shutil.rmtree(folder, ignore_errors=True)
    # Copy j's i-th row is the listing's mutant j + i * jobs.
    blocks: list[list[str] | None] = [None] * len(found)
    for j, output in enumerate(outputs):
        at = j - jobs
        for line in output.splitlines():
            if ROW.match(line):
                at += jobs
                blocks[at] = [line]
            elif line.startswith("    "):
                blocks[at].append(line)
    rows = []
    for m, block in zip(found, blocks, strict=True):
        if block:
            print("\n".join(block), flush=True)
            rows.append((ROW.match(block[0])[1], m))
    left_out = [m for m, block in zip(found, blocks, strict=True) if not block]
    if left_out:
        print(f"STOPPED  {len(left_out)} of {len(found)} not run:", flush=True)
        for m in left_out:
            print(f"  NOT RUN  {m}", flush=True)
        if stop:
            raise stop
        return REFUSED
    return _tally(rows, left)


def _root() -> Path | None:
    """The work tree's top folder; None, said on stderr, outside one."""
    top = subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True
    )
    if top.returncode:
        print("mutate.py: refused: not in a git work tree", file=sys.stderr)
        return None
    return Path(top.stdout.strip())


HAND_KEYS = ("name", "file", "old", "new", "tests", "expect")


def _hand_mutant(row: dict, root: Path):
    """The mutant a [[mutant]] table of --hand's file gives; raises Refused
    for one that cannot run."""
    odd = sorted(row.keys() - set(HAND_KEYS))
    if odd:
        raise Refused(
            f"no such key: {', '.join(odd)} (it takes {', '.join(HAND_KEYS)})"
        )
    for key in ("name", "file", "old", "new"):
        if not isinstance(row.get(key), str):
            raise Refused(f"it needs {key}, a string")
    tests = row.get("tests")
    if (
        not isinstance(tests, list)
        or not tests
        or not all(isinstance(arg, str) for arg in tests)
    ):
        raise Refused("it needs tests, a list of pytest's arguments")
    if row.get("expect", "fail") not in ("fail", "pass"):
        raise Refused("expect is 'fail', as without it, or 'pass'")
    for arg in (row["file"], *tests):
        # In a copy of the tree, --jobs' or the reader's, it would name the
        # tree itself, which holds no mutant.
        if arg.startswith("/"):
            raise Refused(f"{arg} is absolute: name it from the folder this runs in")
    if why := _refused_args(tests):
        raise Refused(why)
    path = Path(os.path.normpath(Path.cwd() / row["file"]))
    if not path.is_file() or not path.is_relative_to(root):
        raise Refused(f"{row['file']} is no file of this work tree")
    _check_tracked(path)
    data = path.read_bytes()
    text = _text(path, data)
    old, new = row["old"], row["new"]
    if old == new:
        raise Refused("new is old: the mutant would change nothing")
    if (times := text.count(old)) != 1:
        raise Refused(
            f"old occurs {times} times in {row['file']}; it must occur once, so"
            " give more of the lines around it"
        )
    start = text.index(old)
    mutated = text[:start] + new + text[start + len(old) :]
    if why := _unrunnable(path, data, mutated.encode()):
        raise Refused(why)
    where, line = str(path.relative_to(root)), text.count("\n", 0, start) + 1
    # On one line, as _in_copies() reads a row.
    name, span = " ".join(row["name"].split()), (start, start + len(old))
    return _listing().Mutant(where, line, name, old, new, span)


def hand(args) -> int:
    """Runs every mutant of --hand's file, once each of them can run."""
    root = _root()
    if root is None:
        return REFUSED
    try:
        args.hand_text = args.hand.read_text()
        table = tomllib.loads(args.hand_text)
    except (OSError, ValueError) as why:
        print(f"mutate.py: refused: {args.hand}: {why}", file=sys.stderr)
        return REFUSED
    mutants = table.pop("mutant", None)
    if (
        table.keys() - {"file", "tests"}
        or not isinstance(mutants, list)
        or not mutants
        or not all(isinstance(row, dict) for row in mutants)
    ):
        print(
            f"mutate.py: refused: {args.hand}: it takes a file and tests at its"
            " top, and a [[mutant]] table for each mutant",
            file=sys.stderr,
        )
        return REFUSED
    # Mutants of the same tests share their arguments, and so the bound those
    # tests grow (_raised_bound()).
    found, shared, refused = [], {}, 0
    for n, row in enumerate(mutants, 1):
        row = table | row
        try:
            m = _hand_mutant(row, root)
            if args.jobs == 1:
                # It is mutated where it is; a copy's files are clean.
                _check_clean(root / m.path)
        except Refused as why:
            refused += 1
            print(
                f"mutate.py: refused: {args.hand}: mutant {n}"
                f" ({row.get('name', 'no name')}): {why}",
                file=sys.stderr,
            )
            continue
        key = tuple(row["tests"])
        if key not in shared:
            shared[key] = argparse.Namespace(
                **vars(args) | {"pytest_args": row["tests"]}
            )
        found.append((m, shared[key], row.get("expect", "fail")))
    if refused:
        print(
            f"mutate.py: {refused} of {len(mutants)} mutants cannot run, so none ran",
            file=sys.stderr,
        )
        return REFUSED
    if args.check:
        print(
            f"all {len(found)} mutants can run, where the tests each names exist:"
            " --check collected no test and ran no mutant"
        )
        return 0
    if args.shard:
        j, jobs = args.shard
        found = found[j::jobs]
    else:
        # Before the first run: with --jobs no row comes before the last one ends.
        print(f"all {len(found)} mutants can run", flush=True)
    return _round(args, root, found, 0)


def listed(args) -> int:
    """Runs every mutant tools/operand_mutants.py lists for the diff."""
    root = _root()
    if root is None:
        return REFUSED
    diff = _diff(args.base, args.file or [])
    if diff.returncode:
        print(f"mutate.py: refused: git diff: {diff.stderr.strip()}", file=sys.stderr)
        return REFUSED
    listing = _listing()
    named = {Path(f).resolve() for f in args.file or []}
    found, skipped, tests = [], {}, {}
    for m in listing.mutants(diff.stdout, root):
        if Path(m.path).name.startswith("test_"):
            # A test file named by --file has its helpers mutated, such as
            # #345's scanner in tests/test_docker_checks.py (#345 retro).
            if (root / m.path).resolve() not in named:
                why = "in a test file (name it with --file to mutate its helpers)"
            else:
                if m.path not in tests:
                    tests[m.path] = _test_lines(root / m.path)
                if m.line not in tests[m.path]:
                    found.append(m)
                    continue
                why = "in a test function"
        elif _source(listing, root, m.path):
            found.append(m)
            continue
        else:
            why = "in no source file"
        skipped[m.path, why] = skipped.get((m.path, why), 0) + 1
    if args.shard:
        # Every n-th mutant from the j-th; _in_copies() prints the skips.
        j, jobs = args.shard
        found = found[j::jobs]
    else:
        for (path, why), n in skipped.items():
            print(f"SKIPPED   {path}: {n} not run, {why}", flush=True)
    if not found:
        # #581's affected-tests printed a --file line for its changed test
        # file, whose diff was parametrize data only, and the refusal below
        # sent it to hand mutants while entrypoint.sh's listed one stood
        # outside --file (#581 retro).
        outside = [
            m
            for m in listing.mutants(_diff(args.base, []).stdout, root)
            if not Path(m.path).name.startswith("test_")
            and _source(listing, root, m.path)
        ]
        if outside:
            print(
                f"mutate.py: refused: --file {' '.join(map(str, args.file))} holds no"
                f" listed mutant, and {len(outside)} are listed outside it;"
                " run them in a round without --file",
                file=sys.stderr,
            )
            print("0 listed: none in --file, so the round runs without --file")
            return REFUSED
        # #367's diff (PR #392) changed only tests/test_mutate.py, so it
        # listed no mutant, and its dropped marker write died only by a clock
        # race (#367 retro). The tally line still ends the round: #513's and
        # #519's refusals printed none, which the hand-off step reads for
        # (#519 retro). #519's hand mutant of a helper other callers share
        # errored in their fixtures, so the refusal names the call site.
        # #545's hand mutant, its fix reverted, died only beside a scratch
        # delay; this run of the committed tests left it SURVIVED, so the
        # refusal says a kill counts only here (#545 retro).
        print(
            "mutate.py: refused: no mutant listed for the diff. Mutate each step"
            " the changed tests take by hand (--hand, or --file, --old and --new),"
            " at the diff's own call site rather than in a helper other callers"
            " share, and see each fail on the test's own assert, not on a bound."
            " A mutant is KILLED only by such a run of the committed tests: one"
            " that dies only beside a scratch edit, such as a delay, needs a test",
            file=sys.stderr,
        )
        print("0 listed: none for the diff, so the round is hand mutants")
        return REFUSED
    runs = [(m, args, "fail") for m in found]
    return _round(args, root, runs, sum(skipped.values()))


def _round(args, root: Path, runs: list, skipped: int) -> int:
    """Runs each mutant of `runs`, beside the arguments of its pytest runs and
    what they should do, and prints its row, then the tally."""
    found = [m for m, _, _ in runs]
    if args.jobs > 1:
        return _in_copies(args, root, found, skipped)
    paths = list(dict.fromkeys(root / m.path for m in found))
    locks, saved = [], {}
    rows: list[tuple[str, object]] = []
    try:
        try:
            for path in paths:
                _check_tracked(path)
                lock = _lock_path(path)
                with _held():
                    _lock(lock, path)
                    locks.append(lock)
                _check_clean(path)
                saved[path] = path.read_bytes()
        except Refused as why:
            print(f"mutate.py: refused: {why}", file=sys.stderr)
            return REFUSED
        try:
            for m, its, expect in runs:
                path = root / m.path
                word, why, output = _one(path, saved[path], m, its, expect)
                rows.append((word, m))
                print(f"{word:<8}  {m}" + (f"  ({why})" if why else ""), flush=True)
                if word in ("REFUSED", "ERROR") and output:
                    for line in output.splitlines()[-15:]:
                        print(f"    {line}")
                else:
                    # Only a failed run has a short summary: a KILLED one.
                    for line in killed_by(output):
                        print(f"    {short(line)}")
                    for line in failed_statement(output):
                        print(f"      {short(line)}")
        except (SystemExit, Changed) as stop:
            left = found[len(rows) :]
            if isinstance(stop, Changed):
                print(f"mutate.py: stopped: {stop}", file=sys.stderr)
            print(f"STOPPED  {len(left)} of {len(found)} not run:", flush=True)
            for m in left:
                print(f"  NOT RUN  {m}", flush=True)
            if isinstance(stop, Changed):
                return REFUSED
            raise
    finally:
        with _held():
            for lock in locks:
                lock.unlink()
    return _tally(rows, skipped)


def _tally(rows: list[tuple[str, object]], left: int) -> int:
    """Prints the round's tally line, with PASSED and BROKE where a should-pass
    mutant ran, and each mutant whose result is not the expected; the exit."""
    seen = [word for word, _ in rows]
    words = ["KILLED", "SURVIVED", "REFUSED", "ERROR"]
    if "PASSED" in seen or "BROKE" in seen:
        words += ["PASSED", "BROKE"]
    tally = {w: seen.count(w) for w in words}
    # #494's report took the 73 mutants operand_mutants.py listed as the
    # round's total and read "61 of 73 killed", where the round ran 37 and
    # skipped the rest in test functions; the tally names both.
    print(
        f"{len(rows)} listed: "
        + ", ".join(f"{n} {w}" for w, n in tally.items())
        + (f"; {left} skipped, not run" if left else "")
    )
    for word, m in rows:
        if word not in EXPECTED.values():
            print(f"  {word:<8}  {m}")
    if tally["REFUSED"] or tally["ERROR"]:
        return REFUSED
    return 1 if "SURVIVED" in seen or "BROKE" in seen else 0


def main(argv: list[str] | None = None) -> int:
    """Runs the tool with a copy of the guard that is removed when it ends,
    a stop while it is made, a stop or a second stop during the removal
    included; a SIGKILL leaves the copy behind, as it leaves the mutant and
    the lock."""
    global _guard_folder
    for signum in STOPS:
        signal.signal(signum, _stop)
    try:
        # The stops are held until the name is kept: a stop that lands inside
        # mkdtemp, after it made the folder, has no name to remove it by.
        with _held():
            _guard_folder = tempfile.mkdtemp(prefix="mutate-guard-")
        shutil.copy(GUARD, Path(_guard_folder) / "kill_guard.py")
        (Path(_guard_folder) / f"{ONLY_PLUGIN_NAME}.py").write_text(ONLY_PLUGIN)
        return _main(argv)
    finally:
        with _held():
            if _guard_folder:
                shutil.rmtree(_guard_folder, ignore_errors=True)
        _guard_folder = None


def _shard(text: str) -> tuple[int, int]:
    j, _, jobs = text.partition("/")
    return int(j), int(jobs)


def paired(arg: str) -> bool:
    """Whether each `]` of `arg` closes an earlier `[` and every `[` closes."""
    depth = 0
    for char in arg:
        if char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth < 0:
                return False
    return depth == 0


def _refused_args(pytest_args: list[str]) -> str | None:
    """Why pytest's arguments would give a mutant no result, or None."""
    if any(XDIST.match(arg) for arg in pytest_args):
        return (
            "xdist leaves the deselected count out of its summary; drop -n, and"
            " the run is in one process"
        )
    # #578's `$(cat nodeids.txt)` split `test[--keep DIR]` at its space, and
    # each of 11 listed mutants read ERROR on pytest's `file or directory not
    # found: DIR]` (#578 retro).
    split = [arg for arg in pytest_args if not paired(arg)]
    if split:
        return (
            "a node id split at a space: "
            + ", ".join(repr(arg) for arg in split)
            + '; read the ids with `mapfile -t IDS <FILE` and pass "${IDS[@]}"'
        )
    # #695's hand mutants named `test[desktop-webkit-ring]` with `--count 3`,
    # which pytest-repeat renames `[desktop-webkit-ring-1-3]`, and each read
    # ERROR on pytest's `not found` (#695 retro).
    cased = [arg for arg in pytest_args if "[" in arg]
    if cased and any(REPEAT_COUNT.match(arg) for arg in pytest_args):
        return (
            "pytest-repeat's --count names each case `[case-I-N]`, so these name"
            " no test: "
            + ", ".join(repr(arg) for arg in cased)
            + "; drop --count, or name the test without its case"
        )
    return None


def _outside_the_image() -> str | None:
    """Why no mutant may run here, or None in the dev image, whose Dockerfile
    sets the variable."""
    if os.environ.get("DERBYNET_DEV_TOOLS"):
        return None
    return (
        "DERBYNET_DEV_TOOLS, which the dev image sets, is unset or empty, and"
        " outside the image a mutant's signal can end your desktop session. From"
        " server/, run `tools/dev.sh --git-write uv run python tools/mutate.py ...`;"
        " if your shell exports the variable empty, first `unset DERBYNET_DEV_TOOLS`"
    )


def _main(argv: list[str] | None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument(
        "--file",
        type=Path,
        action="append",
        help="the file to mutate; with --listed, each file to list",
    )
    parser.add_argument("--old")
    parser.add_argument("--new")
    parser.add_argument(
        "--listed",
        action="store_true",
        help="every mutant tools/operand_mutants.py lists",
    )
    parser.add_argument(
        "--hand",
        type=Path,
        metavar="FILE",
        help="every mutant FILE, a TOML file, gives",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="with --hand, name each mutant that cannot run, and run none",
    )
    parser.add_argument("--base", default="origin/master", help="with --listed")
    parser.add_argument(
        "--jobs",
        type=int,
        default=1,
        help="with --listed or --hand, the copies of the tree that run mutants at once",
    )
    parser.add_argument("--shard", type=_shard, help=argparse.SUPPRESS)
    parser.add_argument("--expect", choices=("fail", "pass"), default="fail")
    parser.add_argument(
        "--timeout",
        type=float,
        help="seconds: 900, or with --listed or --hand 120 per mutant, or 3 times the"
        " tests' own when a mutant passes that",
    )
    parser.add_argument("pytest_args", nargs="*", help="after --: node ids, -m ...")
    args = parser.parse_args(argv)
    args.given_timeout = args.timeout is not None
    if args.timeout is None:
        # #580's reviewer ran its round with no --timeout, and its first
        # mutant hung a loop: 900 s passed before the round was stopped, all
        # 44 not run. A listed mutant's tests take seconds (#580 retro).
        args.timeout = LISTED_TIMEOUT if args.listed or args.hand else 900
    if args.check and not args.hand:
        parser.error("--check is for --hand")
    if args.listed or args.hand:
        if args.old is not None or args.new is not None or args.expect != "fail":
            mode = "--hand" if args.hand else "--listed"
            parser.error(f"{mode} takes no --old, --new or --expect")
        if args.jobs < 1:
            parser.error("--jobs takes a count of 1 or more")
        if args.hand and (args.listed or args.file or args.pytest_args):
            parser.error(
                "--hand takes no --listed, --file or tests: its file names both"
            )
    elif args.jobs != 1:
        parser.error("--jobs is for --listed and --hand")
    elif args.old is None or args.new is None or not args.file or len(args.file) > 1:
        parser.error("give one --file, --old and --new, or --listed, or --hand")
    if not args.hand and not args.pytest_args:
        parser.error("name the tests after --")
    if why := _outside_the_image() or _refused_args(args.pytest_args):
        print(f"mutate.py: refused: {why}", file=sys.stderr)
        return REFUSED
    if args.hand:
        return hand(args)
    if args.listed:
        return listed(args)
    path = args.file[0]

    lock = None
    try:
        if args.new == args.old:
            raise Refused("--new is --old: the mutant would change nothing")
        _check_tracked(path)
        lock_path = _lock_path(path)
        with _held():
            _lock(lock_path, path)
            lock = lock_path
        _check_clean(path)
        saved = path.read_bytes()
        text = _text(path, saved)
        if (times := text.count(args.old)) != 1:
            raise Refused(
                f"--old occurs {times} times in {path};"
                " it must occur once, so give more of the line around it"
            )
        mutated = text.replace(args.old, args.new).encode()
        if why := _unparsed(path, saved, mutated):
            raise Refused(
                f"{why}; build --old and --new from a file or a heredoc, since"
                " $(...) drops trailing newlines"
            )
        if why := _unbound(path, saved, mutated) or _dropped_placeholder(
            path, saved, mutated
        ):
            raise Refused(why)
        try:
            _swap(path, saved, mutated)
            run, output = _pytest(args.pytest_args, args.timeout)
            if run is None:
                print(output, end="" if output.endswith("\n") or not output else "\n")
        finally:
            _swap(path, mutated, saved)
        # While the lock is held, so the rerun reads the file as it is.
        unmutated = _refused_unmutated(run, output, args) or _failed_unmutated(
            output, args
        )
    except Refused as why:
        print(f"mutate.py: refused: {why}", file=sys.stderr)
        return REFUSED
    except Changed as why:
        print(f"mutate.py: stopped: {why}", file=sys.stderr)
        return REFUSED
    finally:
        if lock is not None:
            with _held():
                lock.unlink()

    mutant = f"{path}: {args.old!r} -> {args.new!r}"
    if run is None:
        print(f"ERROR  {mutant}  (timed out after {args.timeout:g} s)")
        return REFUSED
    outcome, why = _result(run, output, args.expect)
    if unmutated:
        outcome, why = "REFUSED", unmutated
    elif outcome == OUTCOMES[args.expect][1]:
        why = "; ".join(w for w in (killing_test(output), why) if w)
    verdict = f"{outcome}  {mutant}" + (f"  ({why})" if why else "")
    # Before pytest's output as well as after it: #437's and #463's rounds
    # piped the tool through `grep ... | head -6`, which kept pytest's `E`
    # lines and cut the verdict (#463 retro). The first carries a prefix, so
    # a grep of `^KILLED` counts the mutant once (#702 retro).
    print(f"mutate.py: {verdict}")
    print(output, end="")
    print(verdict)
    if outcome in ("REFUSED", "ERROR"):
        return REFUSED
    return 0 if outcome == EXPECTED[args.expect] else 1


if __name__ == "__main__":
    sys.exit(main())
