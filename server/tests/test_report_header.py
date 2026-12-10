"""Every pytest log names the tree it ran on: its folder and its commit.

#324's first hand-off logs held pytest's output alone, and the head lived in
a summary file another agent's run shared, so nothing tied them to the
worktree and commit, and the lead asked for the set again (#324 retro).
pytest's own header prints `rootdir`, which names the worktree but not the
commit."""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_the_header_names_the_folder_the_commit_and_uncommitted_changes(request):
    config = request.config
    lines = [
        line
        for found in config.hook.pytest_report_header(
            config=config, start_path=Path.cwd()
        )
        for line in ([found] if isinstance(found, str) else found)
    ]
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    untracked = subprocess.run(
        ["git", "ls-files", "--others", "--exclude-standard"],
        cwd=config.rootpath,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    if dirty:
        head += " with uncommitted changes"
    elif untracked:
        head += f" with {len(untracked)} untracked file(s)"
    assert f"cwd: {os.getcwd()}" in lines
    assert f"head: {head}" in lines


def test_an_untracked_file_under_the_rootdir_is_named(request, tmp_path):
    """#702's probe ran from an untracked file in ui/tests/browser/ under a
    clean head line, and a commit message quoted its 8 of 240 (#702 retro).
    A file git ignores is no change, and nor is one outside the rootdir."""
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    root = tmp_path / "server"
    root.mkdir()
    (root / ".gitignore").write_text("var/\n")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run([*git, "add", "."], cwd=tmp_path, check=True)
    subprocess.run([*git, "commit", "-qm", "base"], cwd=tmp_path, check=True)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True, text=True
    ).stdout.strip()
    (root / "var").mkdir()
    (root / "var" / "run.log").write_text("x\n")
    (tmp_path / "notes.txt").write_text("x\n")
    hook = _hook(request.config)
    assert f"head: {head}" in hook(SimpleNamespace(rootpath=root))
    (root / "probe_x.py").write_text("x = 1\n")
    (root / "ui" / "tests" / "browser").mkdir(parents=True)
    (root / "ui" / "tests" / "browser" / "probe_y.py").write_text("y = 1\n")
    lines = hook(SimpleNamespace(rootpath=root))
    assert f"head: {head} with 2 untracked file(s)" in lines


def _hook(config):
    """The root conftest's `pytest_report_header`, as pytest registered it."""
    conftest = str(Path(__file__).resolve().parents[1] / "conftest.py")
    for plugin in config.pluginmanager.get_plugins():
        if getattr(plugin, "__file__", None) == conftest:
            return plugin.pytest_report_header
    raise AssertionError("the root conftest is registered")


def test_the_commit_is_the_rootdir_s_from_any_folder(request, tmp_path, monkeypatch):
    """pytest started from another folder, with paths, still names the
    commit of the tree it runs (#340 review)."""
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    monkeypatch.chdir(tmp_path)
    lines = _hook(request.config)(request.config)
    assert any(line.startswith(f"head: {head}") for line in lines), lines


def test_a_tree_outside_git_is_named_so(request, tmp_path):
    lines = _hook(request.config)(SimpleNamespace(rootpath=tmp_path))
    assert "head: unknown (not a git checkout)" in lines


def test_no_git_on_the_path_is_named_so(request, monkeypatch):
    monkeypatch.setenv("PATH", "")
    lines = _hook(request.config)(request.config)
    assert "head: unknown (no git)" in lines


def _held(path, holder="pid 42, since now\ncwd /there\n"):
    """`path` locked as tools/pytest-under-load.sh locks it, with its lines."""
    import fcntl

    path.write_text(holder)
    fd = os.open(path, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


@pytest.mark.timeout(60)
def test_a_load_run_holding_its_lock_is_named(request, tmp_path, monkeypatch):
    """#316's hand-off ran beside #317's load run and failed a test that
    passes alone (#316 retro). The probe of a held lock returns, rather than
    waiting for it, within the test's bound."""
    lock = tmp_path / "load.lock"
    monkeypatch.setenv("DERBYNET_LOAD_LOCK", str(lock))
    monkeypatch.delenv("DERBYNET_LOAD_LOCK_HELD", raising=False)
    named = (
        f"load run: tools/pytest-under-load.sh holds {lock} "
        "(pid 42, since now; cwd /there); results beside it are not clean"
    )
    assert named not in _hook(request.config)(request.config)  # no file yet
    assert not lock.exists()  # and the probe made none
    fd = _held(lock)
    try:
        assert named in _hook(request.config)(request.config)
        written = []
        conftest = _hook(request.config).__globals__
        conftest["pytest_terminal_summary"](
            SimpleNamespace(write_line=lambda line, **_: written.append(line)),
            SimpleNamespace(),
        )
        assert written == [named]
    finally:
        os.close(fd)
    assert named not in _hook(request.config)(request.config)  # released
    assert lock.read_text() == "pid 42, since now\ncwd /there\n"  # only read
    fd = _held(lock, holder="")  # taken, its lines not yet written
    try:
        assert (
            f"load run: tools/pytest-under-load.sh holds {lock} (no details yet); "
            "results beside it are not clean"
        ) in _hook(request.config)(request.config)
    finally:
        os.close(fd)


def test_no_home_and_no_lock_named_reads_nothing(request, monkeypatch):
    """As in a container that sets no HOME: no lock to read, and no error."""
    monkeypatch.delenv("DERBYNET_LOAD_LOCK", raising=False)
    monkeypatch.delenv("DERBYNET_LOAD_LOCK_HELD", raising=False)
    monkeypatch.delenv("HOME")
    lines = _hook(request.config)(request.config)
    assert not [line for line in lines if line.startswith("load run:")]


def test_the_load_run_s_own_pytest_names_nothing(request, tmp_path, monkeypatch):
    lock = tmp_path / "load.lock"
    monkeypatch.setenv("DERBYNET_LOAD_LOCK", str(lock))
    monkeypatch.setenv("DERBYNET_LOAD_LOCK_HELD", str(lock))
    fd = _held(lock)
    try:
        lines = _hook(request.config)(request.config)
        assert not [line for line in lines if line.startswith("load run:")]
    finally:
        os.close(fd)


def test_the_default_lock_is_the_script_s(request, tmp_path, monkeypatch):
    """Without DERBYNET_LOAD_LOCK both read ~/.cache/derbynet/load-run.lock,
    as the script's `Load lock:` line names it."""
    monkeypatch.delenv("DERBYNET_LOAD_LOCK", raising=False)
    monkeypatch.delenv("DERBYNET_LOAD_LOCK_HELD", raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    script = Path(__file__).resolve().parents[1] / "tools" / "pytest-under-load.sh"
    out = tmp_path / "out"
    with out.open("w") as stdout:
        subprocess.run(
            [str(script), "--loops", "0", "--collect-only", "-q", str(tmp_path)],
            stdout=stdout,
            stderr=subprocess.STDOUT,
            env={**os.environ, "DERBYNET_LOAD_RUN_DIR": str(tmp_path / "run")},
            timeout=120,
        )
    lock = tmp_path / ".cache" / "derbynet" / "load-run.lock"
    assert f"Load lock: {lock}\n" in out.read_text()
    fd = _held(lock)
    try:
        lines = _hook(request.config)(request.config)
        assert any(
            line.startswith(f"load run: tools/pytest-under-load.sh holds {lock} ")
            for line in lines
        )
    finally:
        os.close(fd)


def test_the_probe_keeps_no_lock(request, tmp_path, monkeypatch):
    """A probe that kept its shared lock would queue every load run behind
    every pytest session."""
    import fcntl

    lock = tmp_path / "load.lock"
    lock.write_text("pid 42, since then\n")  # a load run that has ended
    monkeypatch.setenv("DERBYNET_LOAD_LOCK", str(lock))
    monkeypatch.delenv("DERBYNET_LOAD_LOCK_HELD", raising=False)
    lines = _hook(request.config)(request.config)
    assert not [line for line in lines if line.startswith("load run:")]
    fd = os.open(lock, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the next load run's
    finally:
        os.close(fd)


SERVER = Path(__file__).resolve().parents[1]
NODE = "tests/test_report_header.py::test_a_tree_outside_git_is_named_so"


def _pytest_beside(lock, *args):
    """A real pytest run in server/ while `lock` is held as a load run holds
    it, with node ids in its arguments, as #354's review held it."""
    env = {k: v for k, v in os.environ.items() if k != "DERBYNET_LOAD_LOCK_HELD"}
    env.pop("PYTEST_ADDOPTS", None)
    fd = _held(
        lock,
        holder=f"pid 1, since x\ncwd /x\nhead abc\nargs -m browser {NODE}\n",
    )
    try:
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", *args],
            cwd=SERVER,
            env={**env, "DERBYNET_LOAD_LOCK": str(lock)},
            capture_output=True,
            text=True,
            timeout=300,
        )
    finally:
        os.close(fd)


@pytest.mark.parametrize(
    "mode",
    [
        ("--collect-only", "-q"),
        ("--collect-only",),
        ("--setup-plan",),
        ("--setup-only",),
    ],
    ids=["collect-only-q", "collect-only", "setup-plan", "setup-only"],
)
def test_a_run_that_runs_no_test_names_no_load_run(tmp_path, mode):
    """tests/test_parity_golden_selection.py reads `--collect-only -q` for
    lines with `::`, and the holder's arguments held one, so it failed
    beside a load run (#354 review)."""
    done = _pytest_beside(tmp_path / "load.lock", *mode, "-n", "0", NODE)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "load run:" not in done.stdout + done.stderr
    if mode == ("--collect-only", "-q"):
        assert [line for line in done.stdout.splitlines() if "::" in line] == [NODE]


def test_under_xdist_the_controller_names_it_once_per_section(tmp_path):
    done = _pytest_beside(tmp_path / "load.lock", "-n", "2", NODE)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = done.stdout.splitlines()
    named = [i for i, line in enumerate(lines) if line.startswith("load run:")]
    assert len(named) == 2, done.stdout
    # The header, before xdist starts its workers; the summary, after them.
    workers = next(i for i, line in enumerate(lines) if line.startswith("created:"))
    assert named[0] < workers < named[1], done.stdout
