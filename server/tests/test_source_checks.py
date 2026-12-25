"""A test module that reads the source is in `tools/source-checks.sh`, which
the pre-push hook runs (#238 retro).

#238's slideshow test took `settings` after `page`.
`ui/tests/test_browser_fixture_order.py` reads only the source and fails that
in a third of a second, but source-checks did not list it, so the push went
through and only the full suite found it; ten more such guards were missing
too. A module that imports `ast` or walks a tree with `rglob` is how a guard
is usually written, so each one is listed in source-checks or in `EXEMPT`
with the reason it is not. A guard that reads its files another way, such as
`test_settings_bounds.py`, is added to source-checks by hand.
"""

import os
import re
import shutil
import signal
import subprocess
from pathlib import Path

import pytest

from tests import file_kinds
from tests.file_kinds import server_tests

SERVER = Path(__file__).resolve().parents[1]
SCRIPT = SERVER / "tools" / "source-checks.sh"
SIGN = re.compile(r"^import ast\b|\.rglob\(", re.M)
LISTED = re.compile(r"^\s+([\w/]+\.py)(?:::\w+)?\s*\\$", re.M)

# Each module that carries the sign but needs a database (its tests, or the
# module-wide `django_db` mark, set one up), walks a folder a test wrote, or
# parses only the text its own tests write.
EXEMPT = {
    "legacy_api/tests/test_junk_parameters.py": "django_db; fuzzes handler constants",
    "legacy_api/tests/test_read_only_event.py": "django_db; walks an event's folder",
    "legacy_api/tests/test_snapshot.py": "django_db; walks the event folders",
    "media/tests/test_photo_races.py": "django_db; walks the photo folders",
    "media/tests/test_photo_routes.py": "django_db; walks the photo folders",
    "racing/engine/tests/test_speed_awards_parity.py": "a golden parity replay",
    "transfer/tests/test_crash_safety.py": "django_db; walks the data folder",
    "transfer/tests/test_fixtures.py": "django_db; walks the data folder",
    "transfer/tests/test_import_rules.py": "django_db; walks the data folder",
    "transfer/tests/test_migrate_from_php.py": "django_db; walks the data folder",
    "ui/tests/test_every_view.py": "django_db; reads view constants to fuzz",
    # Its test_every_fetched_url_is_measured reads only templates, but the
    # module's django_db mark sets up a database: 3.4 s alone, against 0.3 s
    # for a module with no mark (#238 retro). The same goes for the next two.
    "ui/tests/test_query_growth.py": "django_db module",
    "ui/tests/test_timer_pages.py": "django_db module",
    "ui/tests/test_undo_links.py": "django_db module",
}


def listed() -> set[str]:
    return set(LISTED.findall(SCRIPT.read_text()))


def test_the_scan_reads_the_script_s_list():
    assert "tests/test_php_claims.py" in listed()
    assert "ui/tests/test_htmx.py" in listed(), "a node id names its module"


def test_every_listed_test_exists():
    assert sorted(p for p in listed() if not (SERVER / p).is_file()) == []


def test_the_tests_listed_leave_out_the_packages_installed_there(tmp_path, monkeypatch):
    """CI's runner has server/.venv, whose packages carry tests of their own."""
    for name in ("app/tests", ".venv/lib", "node_modules/x"):
        (tmp_path / "server" / name).mkdir(parents=True)
        (tmp_path / "server" / name / "test_a.py").touch()
    monkeypatch.setattr(file_kinds, "ROOT", tmp_path)
    assert server_tests() == [tmp_path / "server/app/tests/test_a.py"]


def test_every_module_that_reads_the_source_is_run_or_exempt():
    signed = {
        str(path.relative_to(SERVER))
        for path in server_tests()
        if "browser" not in path.relative_to(SERVER).parts
        and SIGN.search(path.read_text())
    }
    missing = signed - listed() - set(EXEMPT)
    assert sorted(missing) == [], (
        f"add each to tools/source-checks.sh, or to EXEMPT with the reason: "
        f"{sorted(missing)}"
    )
    assert sorted(set(EXEMPT) - signed) == [], "an exemption with no sign left"
    assert sorted(set(EXEMPT) & listed()) == [], "listed and exempt"


def test_the_sign_finds_a_guard():
    assert SIGN.search('"""A guard."""\n\nimport ast\n')
    assert SIGN.search("SOURCES = sorted(UI.rglob('*.py'))\n")
    assert not SIGN.search("import asterisk\nfiles = folder.glob('*')\n")


@pytest.mark.skipif(
    not (shutil.which("timeout") and shutil.which("ps")), reason="no timeout or ps"
)
def test_source_checks_refuses_a_timeout():
    """Under `timeout`, the under-load script's tests are refused and fail,
    which cost #282 a rerun (#282 retro)."""
    result = subprocess.run(
        ["timeout", "50", str(SCRIPT)],
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 2, result.stderr
    assert "it runs under timeout" in result.stderr
    assert result.stdout == ""


def test_through_dev_sh_a_host_timeout_is_refused(tmp_path):
    """The pre-push hook runs the script in the image, where a host
    `timeout` is no parent and tools/dev.sh sets DEV_HOST_TIMEOUT: #665's
    `timeout ... git push` ran it whole, and 102 tests of
    tests/test_pytest_under_load.py failed (#665 retro)."""
    script, stubs = _copy_with_plan_tests(tmp_path, "test_one.py")
    for name in ("python3", "uv"):
        (stubs / name).write_text("#! /bin/sh\nexit 0\n")
        (stubs / name).chmod(0o755)
    result = subprocess.run(
        [str(script)],
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
        env={
            **os.environ,
            "PATH": f"{stubs}:{os.environ['PATH']}",
            "DEV_HOST_TIMEOUT": "1",
        },
    )
    assert result.returncode == 2, result.stderr
    assert "it runs under timeout" in result.stderr
    assert result.stdout == ""


@pytest.mark.parametrize(
    ("plan_status", "pytest_status", "status"),
    [(0, 0, 0), (1, 0, 1), (0, 3, 3), (1, 4, 4)],
)
def test_both_halves_run_whatever_the_first_says(
    tmp_path, plan_status, pytest_status, status
):
    """A failing plan test leaves the pytest half to run, and the script exits
    with the pytest half's failure, or else the plan test's: #312 stopped at
    the plan test and took a second scratch merge to learn the pytest half
    passed (#312 retro)."""
    script = tmp_path / "server" / "tools" / "source-checks.sh"
    script.parent.mkdir(parents=True)
    shutil.copy(SCRIPT, script)
    (tmp_path / "plan/tests").mkdir(parents=True)
    (tmp_path / "plan/tests/test_one.py").write_text("")
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name, code in (("python3", plan_status), ("uv", pytest_status)):
        stub = stubs / name
        stub.write_text(f'#! /bin/sh\necho {name} >> "$RAN"\nexit {code}\n')
        stub.chmod(0o755)
    ran = tmp_path / "ran"
    result = subprocess.run(
        [str(script)],
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
        env={**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "RAN": str(ran)},
    )
    assert sorted(ran.read_text().split()) == ["python3", "uv"], result.stderr
    assert result.returncode == status, result.stderr


def _copy_with_plan_tests(tmp_path, *names):
    """A copy of the script beside a plan/tests of empty files, and the
    folder of its stand-ins, which holds an `nproc` that counts 2 cores."""
    script = tmp_path / "server" / "tools" / "source-checks.sh"
    script.parent.mkdir(parents=True)
    shutil.copy(SCRIPT, script)
    for name in names:
        path = tmp_path / "plan/tests" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
    stubs = tmp_path / "bin"
    stubs.mkdir()
    (stubs / "nproc").write_text("#! /bin/sh\necho 2\n")
    return script, stubs


def _run_with(script, stubs, tmp_path, **options):
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    return subprocess.run(
        [str(script)],
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
        env={
            **os.environ,
            "PATH": f"{stubs}:{os.environ['PATH']}",
            "RAN": str(tmp_path / "ran"),
        },
        **options,
    )


def test_the_whole_run_puts_the_pytest_half_on_xdist(tmp_path):
    """The whole run spreads its pytest half over xdist as --quick does, and
    keeps the under-load script's tests in it (#609)."""
    script, stubs = _copy_with_plan_tests(tmp_path, "test_one.py")
    (stubs / "python3").write_text("#! /bin/sh\n")
    (stubs / "uv").write_text('#! /bin/sh\necho uv "$@" >> "$RAN"\n')
    result = _run_with(script, stubs, tmp_path)
    assert result.returncode == 0, result.stderr
    [line] = (tmp_path / "ran").read_text().splitlines()
    words = line.split()
    assert words[4:10] == [
        "-q",
        "-p",
        "no:cacheprovider",
        "-n",
        "auto",
        "tests/test_php_claims.py",
    ]
    assert "tests/test_pytest_under_load.py" in words
    assert "--deselect" not in words


@pytest.mark.parametrize(("failing", "status"), [(None, 0), ("test_b.py", 1)])
def test_the_whole_run_gives_each_plan_test_file_a_run_of_its_own(
    tmp_path, failing, status
):
    """Each file `unittest discover` would find gets one unittest run, a name
    once though a package holds a file of that name too, and a helper none.
    A passing file prints its count and its slowest test, a failing one all
    it printed (#609, #833 retro)."""
    script, stubs = _copy_with_plan_tests(
        tmp_path,
        "test_a.py",
        "test_b.py",
        "helper.py",
        "sub/test_a.py",
        "sub/test_c.py",
    )
    (stubs / "python3").write_text(
        '#! /bin/sh\necho python3 "$@" >> "$RAN"\n'
        'echo "noise from $8"\n'
        'echo "105.237s   test_a_b (test_c.CommentDraft.test_a_b)" >&2\n'
        'echo "Ran 3 tests in 0.1s" >&2\n'
        f'case "$*" in *" {failing} "*) exit 5 ;; esac\n'
    )
    (stubs / "uv").write_text("#! /bin/sh\n")
    result = _run_with(script, stubs, tmp_path)
    assert result.returncode == status, result.stderr
    assert sorted((tmp_path / "ran").read_text().splitlines()) == [
        f"python3 -I -m unittest discover -s ../plan/tests -p {name} --durations 1"
        for name in ("test_a.py", "test_b.py", "test_c.py")
    ]
    lines = result.stderr.splitlines()
    for name in {"test_a.py", "test_b.py", "test_c.py"} - {failing}:
        slowest = "slowest 105.237s test_c.CommentDraft.test_a_b"
        assert f"plan/tests/{name}: Ran 3 tests in 0.1s, {slowest}" in lines
        assert f"noise from {name}" not in lines
    if failing:
        at = lines.index(f"plan/tests/{failing} failed:")
        assert lines[at + 1] == f"noise from {failing}"
        assert lines[at + 3] == "Ran 3 tests in 0.1s"
    assert result.stdout == ""


@pytest.mark.parametrize("block", [100, 100000], ids=["fits", "fills"])
def test_a_file_that_prints_while_another_prints_waits_for_its_block(tmp_path, block):
    """Bash writes its stdout a line at a time, so test_a.py's count could
    land among the lines of a failing file's block: test_b.py's case above
    failed so in CI (#774). Here test_a.py prints while test_b.py's block
    waits on a full pipe, or after a block that fits in the pipe."""
    # test_b.py prints its lines and fails; test_a.py passes once test_b.py
    # has printed, and the stand-in uv returns once test_a.py has, so the
    # pipe that holds plan/tests' output fills while a block too big for it
    # is still being written.
    wait_for = (
        'for _ in $(seq 100); do [ -e "$RAN.{}" ] && break; sleep 0.1; done\n'
        "sleep 0.5\n"
    )
    script, stubs = _copy_with_plan_tests(tmp_path, "test_a.py", "test_b.py")
    (stubs / "python3").write_text(
        "#! /bin/sh\n"
        f'case "$*" in *test_b.py*) seq {block}; touch "$RAN.b"; exit 5 ;; esac\n'
        + wait_for.format("b")
        + 'touch "$RAN.a"\necho "Ran 3 tests in 0.1s" >&2\n'
    )
    (stubs / "uv").write_text("#! /bin/sh\n" + wait_for.format("a"))
    result = _run_with(script, stubs, tmp_path)
    assert result.returncode == 1, result.stderr
    lines = result.stderr.splitlines()
    assert "plan/tests/test_a.py: Ran 3 tests in 0.1s" in lines
    at = lines.index("plan/tests/test_b.py failed:")
    assert lines[at + 1 : at + 1 + block] == [str(n) for n in range(1, block + 1)]


def test_a_plan_tests_folder_with_no_test_fails_the_whole_run(tmp_path):
    """As `unittest discover` fails a folder where it ran no test."""
    script, stubs = _copy_with_plan_tests(tmp_path, "helper.py")
    (stubs / "python3").write_text('#! /bin/sh\necho "NO TESTS RAN" >&2\nexit 5\n')
    (stubs / "uv").write_text("#! /bin/sh\n")
    result = _run_with(script, stubs, tmp_path)
    assert result.returncode == 1, result.stderr
    assert "NO TESTS RAN" in result.stderr


# A stand-in for python3 and for uv that leaves its mark, then waits up to
# 10 s for all three marks, and fails without them.
MEETS = """#! /bin/sh
case "$*" in *test_a.py) me=a ;; *test_b.py) me=b ;; *) me=uv ;; esac
touch "$RAN.$me"
for _ in $(seq 100); do
  [ -e "$RAN.a" ] && [ -e "$RAN.b" ] && [ -e "$RAN.uv" ] && exit 0
  sleep 0.1
done
exit 1
"""


def test_the_whole_run_runs_two_plan_test_files_and_the_pytest_half_at_once(tmp_path):
    """Each of the three ends only once all have started: plan/tests runs a
    file to a core, here 2, beside the pytest half (#609)."""
    script, stubs = _copy_with_plan_tests(tmp_path, "test_a.py", "test_b.py")
    (stubs / "python3").write_text(MEETS.replace(".py)", ".py*)"))
    (stubs / "uv").write_text(MEETS)
    result = _run_with(script, stubs, tmp_path)
    assert result.returncode == 0, result.stderr


def test_the_plan_tests_run_with_sigint_at_its_default(tmp_path):
    """A plan test's Ctrl-C trap needs SIGINT, which bash ignores in an
    asynchronous command such as the process substitution plan/tests runs
    in: the runner's bash 5.2.21 did, and pr-merge's test of it failed in
    PR #647's CI. Here the script starts with SIGINT ignored, as that bash
    leaves the substitution, and plan/tests still gets it back."""
    script, stubs = _copy_with_plan_tests(tmp_path, "test_one.py")
    (stubs / "python3").write_text(
        "#! /bin/sh\nawk '/^SigIgn:/ { print $2 }' /proc/$$/status >> \"$RAN\"\n"
    )
    (stubs / "uv").write_text("#! /bin/sh\n")
    result = _run_with(
        script,
        stubs,
        tmp_path,
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_IGN),
    )
    assert result.returncode == 0, result.stderr
    [mask] = (tmp_path / "ran").read_text().split()
    assert not int(mask, 16) & 1 << (signal.SIGINT - 1), mask


@pytest.mark.parametrize("args", [[], ["-x"]])
def test_quick_runs_the_pytest_half_alone_on_xdist(tmp_path, args):
    """--quick leaves out plan/tests but test_doc_commands.py and
    test_stub_loops.py, and the under-load script's tests, and spreads the
    rest over xdist: #373's hook found a made-up path read as a cite late in
    its run, a push round later (#373 retro)."""
    script = tmp_path / "server" / "tools" / "source-checks.sh"
    script.parent.mkdir(parents=True)
    shutil.copy(SCRIPT, script)
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name in ("python3", "uv"):
        stub = stubs / name
        stub.write_text(f'#! /bin/sh\necho {name} "$@" >> "$RAN"\n')
        stub.chmod(0o755)
    ran = tmp_path / "ran"
    result = subprocess.run(
        [str(script), "--quick", *args],
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
        env={**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "RAN": str(ran)},
    )
    assert result.returncode == 0, result.stderr
    [line] = ran.read_text().splitlines()
    words = line.split()
    assert words[:8] == [
        "uv",
        "run",
        "--locked",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-n",
    ]
    assert words[8:11] == ["auto", "--deselect", "tests/test_pytest_under_load.py"]
    assert words[-1 - len(args) :] == [
        "legacy_api/tests/test_testing_scripts.py",
        *args,
    ]
    assert "--quick" not in words
    [notice] = result.stderr.splitlines()
    assert (
        "skips plan/tests (but test_doc_commands.py and test_stub_loops.py)" in notice
    )
    assert "tests/test_pytest_under_load.py" in notice
    assert "pre-push hook runs the whole script" in notice


QUICK_PLAN_TESTS = ("test_doc_commands.py", "test_stub_loops.py")


@pytest.mark.parametrize(
    ("failing", "status"),
    [(None, 0), ("test_doc_commands.py", 1), ("test_stub_loops.py", 1)],
)
def test_quick_runs_the_plan_tests_that_read_the_source(tmp_path, failing, status):
    """--quick runs plan/tests/test_doc_commands.py and test_stub_loops.py,
    then the pytest half whatever they say: #555's prose "through `uv run
    --with`" failed the first only in the hook's whole run (#555 retro), and
    #561's unbounded stand-in loop the second (#561 retro)."""
    script = tmp_path / "server" / "tools" / "source-checks.sh"
    script.parent.mkdir(parents=True)
    shutil.copy(SCRIPT, script)
    (tmp_path / "plan/tests").mkdir(parents=True)
    for name in QUICK_PLAN_TESTS:
        assert (SERVER.parent / "plan/tests" / name).is_file()
        (tmp_path / "plan/tests" / name).write_text("")
    stubs = tmp_path / "bin"
    stubs.mkdir()
    (stubs / "python3").write_text(
        '#! /bin/sh\necho python3 "$@" >> "$RAN"\n'
        f'case "$*" in *" {failing}") exit 1 ;; esac\n'
    )
    (stubs / "uv").write_text('#! /bin/sh\necho uv "$@" >> "$RAN"\n')
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    ran = tmp_path / "ran"
    result = subprocess.run(
        [str(script), "--quick"],
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
        env={**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "RAN": str(ran)},
    )
    assert result.returncode == status, result.stderr
    *plan_half, pytest_half = ran.read_text().splitlines()
    assert plan_half == [
        f"python3 -I -m unittest discover -s ../plan/tests -p {name}"
        for name in QUICK_PLAN_TESTS
    ]
    assert pytest_half.startswith("uv run --locked pytest")


def _repo_with_script(tmp_path):
    """A scratch work tree holding a copy of the script, its stubs and the
    git environment to call it with."""
    # Under a hook's GIT_DIR, `git init` here would set core.bare in the
    # pushing clone (memory note git-dir-in-hooks), so every GIT_ var goes.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    repo = tmp_path / "repo"
    script = repo / "server" / "tools" / "source-checks.sh"
    script.parent.mkdir(parents=True)
    shutil.copy(SCRIPT, script)
    subprocess.run(["git", "init", "-q", str(repo)], env=env, check=True)
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name in ("python3", "uv"):
        stub = stubs / name
        stub.write_text(f'#! /bin/sh\necho {name} >> "$RAN"\n')
        stub.chmod(0o755)
    env.update(PATH=f"{stubs}:{os.environ['PATH']}", RAN=str(tmp_path / "ran"))
    return repo, script, env


def _run(script, env, *args):
    return subprocess.run(
        [str(script), *args],
        capture_output=True,
        text=True,
        timeout=60,
        stdin=subprocess.DEVNULL,
        env=env,
    )


def test_quick_refuses_an_untracked_file(tmp_path, monkeypatch):
    """The checks that read `git ls-files` skip an untracked file: #414's
    --quick passed with a new script untracked, and the hook's run refused
    three of its pipes 19 min later (#414 retro)."""
    # As under the pre-push hook, which runs these tests too.
    hook_git_dir = tmp_path / "pushing.git"
    monkeypatch.setenv("GIT_DIR", str(hook_git_dir))
    repo, script, env = _repo_with_script(tmp_path)
    subprocess.run(["git", "add", "server"], cwd=repo, env=env, check=True)
    new = repo / "testing" / "new tool"
    new.parent.mkdir(parents=True)
    new.write_text("#! /bin/bash\n")
    result = _run(script, env, "--quick")
    assert result.returncode == 2, result.stderr
    assert "these files are untracked" in result.stderr
    assert "\n  testing/new tool\n" in result.stderr
    assert not (tmp_path / "ran").exists(), "no check ran"

    subprocess.run(["git", "add", "testing"], cwd=repo, env=env, check=True)
    result = _run(script, env, "--quick")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "ran").read_text() == "uv\n"
    assert not hook_git_dir.exists()


def test_quick_runs_beside_an_ignored_file(tmp_path):
    repo, script, env = _repo_with_script(tmp_path)
    (repo / ".gitignore").write_text("scratch/\n")
    (repo / "scratch").mkdir()
    (repo / "scratch" / "probe.log").write_text("x\n")
    subprocess.run(["git", "add", "."], cwd=repo, env=env, check=True)
    result = _run(script, env, "--quick")
    assert result.returncode == 0, result.stderr
    assert (tmp_path / "ran").read_text() == "uv\n"


def test_the_whole_script_runs_beside_an_untracked_file(tmp_path):
    """The pre-push hook runs the whole script on a commit already made; an
    untracked scratch file there is no part of the push."""
    repo, script, env = _repo_with_script(tmp_path)
    (repo / "notes.txt").write_text("x\n")
    (repo / "plan/tests").mkdir(parents=True)
    (repo / "plan/tests/test_one.py").write_text("")
    result = _run(script, env)
    assert result.returncode == 0, result.stderr
    assert sorted((tmp_path / "ran").read_text().split()) == ["python3", "uv"]
