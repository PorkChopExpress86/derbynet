import os
import sys

import pytest

# Each browser test, fixtures included, fails after this many seconds, so a
# hang ends the run. #247's probe awaited axe on a paused Playwright clock;
# `page.evaluate` has no timeout, and the run sat for about 10 hours. The
# slowest browser test took 31 s with 8 workers (test_smoke.py, phone), so
# this leaves about ten times that for CI's smaller runners and
# tools/pytest-under-load.sh. `--timeout N` or PYTEST_TIMEOUT sets every
# test's bound instead, and `--timeout 0` turns it off (#247 retro).
BROWSER_TIMEOUT = 300


def pytest_report_header(config):
    """The folder and the commit atop every log: #324's hand-off logs named
    neither, and the set ran again (tests/test_report_header.py). The
    commit is the rootdir's, wherever pytest started (#340 review). A file
    under the rootdir that git neither tracks nor ignores counts as a
    change: #702's untracked probe in ui/tests/browser/ ran under a clean
    head line, and a commit message quoted its count (#702 retro)."""
    import subprocess

    def git(*args):
        try:
            found = subprocess.run(
                ["git", *args], cwd=config.rootpath, capture_output=True, text=True
            )
        except OSError:  # no git, as in an image without it
            return None, False
        return (found.stdout.strip() if found.returncode == 0 else None), True

    head, has_git = git("rev-parse", "HEAD")
    if head is None:
        head = "unknown (not a git checkout)" if has_git else "unknown (no git)"
    elif git("status", "--porcelain", "--untracked-files=no")[0]:
        head += " with uncommitted changes"
    elif untracked := git("ls-files", "--others", "--exclude-standard")[0]:
        head += f" with {len(untracked.splitlines())} untracked file(s)"
    return [f"cwd: {os.getcwd()}", f"head: {head}", *_load_run_lines(config)]


def _load_run_lines(config):
    """A line naming the run that holds tools/pytest-under-load.sh's lock,
    or none. #316's hand-off ran beside #317's 25-count run at a load
    average of 35, failed a test that passes alone, and ran again (#316
    retro). The script's own pytest, which carries DERBYNET_LOAD_LOCK_HELD,
    names nothing. It only probes: it never waits for, keeps or creates the
    lock (tests/test_report_header.py). A run that runs no test
    (`--collect-only`, `--setup-plan`, `--setup-only`) names nothing: the
    holder's arguments can hold node ids, and tests read `--collect-only
    -q` output for lines with `::` in them (#354 review)."""
    import fcntl

    if os.environ.get("DERBYNET_LOAD_LOCK_HELD"):
        return []
    option = getattr(config, "option", None)
    if any(
        getattr(option, name, False)
        for name in ("collectonly", "setuponly")  # --setup-plan sets setuponly
    ):
        return []
    path = os.environ.get("DERBYNET_LOAD_LOCK")
    if not path:
        home = os.environ.get("HOME")
        if not home:
            return []
        cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(home, ".cache")
        path = os.path.join(cache, "derbynet", "load-run.lock")
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:  # no load run has run here, as on CI
        return []
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            lines = os.read(fd, 4096).decode(errors="replace").splitlines()
            holder = "; ".join(lines) or "no details yet"
            return [
                f"load run: tools/pytest-under-load.sh holds {path} ({holder}); "
                "results beside it are not clean"
            ]
        return []
    finally:
        os.close(fd)  # which drops the probe's own shared lock


def pytest_terminal_summary(terminalreporter, config):
    """The holder again at the end, since a load run may start mid-run."""
    for line in _load_run_lines(config):
        terminalreporter.write_line(line, yellow=True, bold=True)


@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config):
    """A run with xdist workers (`-n`) steals work unless it names another
    scheduler with `--dist`, so a slow file handed out late holds no worker
    past the others (#610, tests/test_worksteal.py). xdist would pick `load`
    here. It is set before xdist reads it, and not in `addopts`, which
    `-p no:xdist` would refuse. A run with no workers keeps `--dist no`,
    which plan/notes/ticket_timeline.py reads to tell it from a controller."""
    option = config.option
    if getattr(option, "numprocesses", None) and option.dist == "no":
        option.dist = "worksteal"


def _restore_seeded_rows_after_a_flush():
    """A `django_db(transaction=True, serialized_rollback=True)` test ends
    with the rows the migrations seeded back in place. Django puts them back
    only at the start of the next such test, so a plain `django_db` test
    that a worker runs after it met no role and no award type (#610,
    tests/test_worksteal.py). A flush with no `serialized_rollback`, as the
    browser tests', is left as it was: a run of such tests alone keeps no
    copy of the seeded rows to put back."""
    from django.db import connections
    from django.test import TransactionTestCase

    flush = TransactionTestCase._fixture_teardown

    def flush_and_restore(self):
        flush(self)
        if not self.serialized_rollback:
            return
        for name in self._databases_names(include_mirrors=False):
            connection = connections[name]
            connection.creation.deserialize_db_from_string(
                connection._test_serialized_contents
            )

    TransactionTestCase._fixture_teardown = flush_and_restore


class FailedIds:
    """Appends each failed test's node id to a file as its report comes in,
    so a run stopped before its summary and junit still names them:
    #653's stopped load run kept its F and E results with no names (#556
    retro). Under xdist the controller gets every worker's reports. A file
    it cannot write changes nothing in the run: it names the error once on
    stderr and writes no more (PR 704's review)."""

    def __init__(self, path):
        self.path = path
        self.broken = False

    def pytest_runtest_logreport(self, report):
        if report.failed and not self.broken:
            kind = "FAILED" if report.when == "call" else f"ERROR at {report.when}"
            try:
                with open(self.path, "a") as f:
                    f.write(f"{kind} {report.nodeid}\n")
            except OSError as e:
                self.broken = True
                sys.stderr.write(f"FailedIds cannot write {self.path}: {e}\n")


def pytest_configure(config):
    """SIGINT and SIGQUIT get a terminal run's handling, though pytest may
    have started ignoring them, as a `&` job of a non-interactive bash does
    under pytest-under-load.sh and hold-load-lock.sh: the commands a test
    starts inherit an ignore, and bash cannot trap one (#311, #407;
    tests/test_signals_at_default.py).

    DERBYNET_FAILED_IDS_FILE, which pytest-under-load.sh sets, turns on
    FailedIds. It is taken out of the environment here, before xdist starts
    its workers, so only this process writes, and no pytest a test starts
    writes its own failures there."""
    import signal

    failed_ids = os.environ.pop("DERBYNET_FAILED_IDS_FILE", None)
    if failed_ids:
        config.pluginmanager.register(FailedIds(failed_ids), "derbynet-failed-ids")

    signal.signal(signal.SIGINT, signal.default_int_handler)
    signal.signal(signal.SIGQUIT, signal.SIG_DFL)

    from django.conf import settings

    settings.LEGACY_SESSION_WRITES_RAISE = True
    # A browser test's re-seed gives the roles new salts, so its login and
    # its first page hashed again with PBKDF2, slowly enough under load to
    # time the login out (#430, accounts/tests/test_login_cost.py).
    settings.PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]
    _restore_seeded_rows_after_a_flush()


@pytest.fixture(autouse=True)
def _data_dir(settings, tmp_path_factory):
    """Each test's data folder (event folders, photo locks) is its own, never
    `server/var/data`. A full run wrote some 250 folders and files there,
    which every xdist worker and a dev server shared: in #212 a file
    comparison saw another worker's upload (#212 retro). A test that needs
    the folder at a known path sets `settings.DATA_DIR` itself. It sits
    beside `tmp_path`, not in it, so a test that lists or fills `tmp_path`
    finds only its own files."""
    settings.DATA_DIR = tmp_path_factory.mktemp("derbynet-data")


ID_OFFSET_STEP = 1000


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup, django_db_blocker):
    """Each table's ids start at their own multiple of ID_OFFSET_STEP, never
    at 1, on SQLite as on Postgres. In a fresh SQLite test database a row's
    id equalled its position, so an export that wrote a database id where
    the importer reads a position passed every SQLite test and failed only
    on Postgres (#221's RaceInfo ids, #221 retro). A start of its own per
    table also fails a test that passes one table's id as another's."""
    from django.apps import apps
    from django.db import connection, models

    tables = sorted(
        (model._meta.db_table, model._meta.pk.column)
        for model in apps.get_models(include_auto_created=True)
        if model._meta.managed and isinstance(model._meta.pk, models.AutoField)
    )
    with django_db_blocker.unblock(), connection.cursor() as cursor:
        for n, (table, column) in enumerate(tables, start=1):
            start = n * ID_OFFSET_STEP
            if connection.vendor == "sqlite":
                cursor.execute("DELETE FROM sqlite_sequence WHERE name = %s", [table])
                cursor.execute(
                    "INSERT INTO sqlite_sequence (name, seq) VALUES (%s, %s)",
                    [table, start],
                )
            else:
                cursor.execute(
                    "SELECT setval(pg_get_serial_sequence(%s, %s), %s)",
                    [table, column, start],
                )


def pytest_collection_modifyitems(items):
    from racing.engine.tests.golden import reads_golden_fixtures

    golden = {}
    for item in items:
        module = getattr(item, "module", None)
        if module is None:
            continue
        if module.__name__ not in golden:
            golden[module.__name__] = reads_golden_fixtures(module)
        if golden[module.__name__]:
            item.add_marker(pytest.mark.golden)


def unselected_node_ids(config, collected):
    """Each node id the command line names (`path::name`) that selects no
    test in `collected`, (path, the node id past the path) pairs, since a
    `-k` or `-m` beside it deselected each test it names: #744's `-k "delay
    or ..."` beside named regression tests left two of them out, and its "7
    passed" read as covering them (#744 retro). A `-k` that keeps some
    cases of a named parametrized test passes."""
    unselected = []
    for arg in config.args:
        path, _, name = arg.partition("::")
        if not name:
            continue
        path = (config.invocation_params.dir / path).resolve()
        if not any(
            at == path and (rest == name or rest.startswith((name + "::", name + "[")))
            for at, rest in collected
        ):
            unselected.append(arg)
    return unselected


def refuse_unselected_node_ids(config, collected):
    unselected = unselected_node_ids(config, collected)
    if unselected:
        pytest.exit(
            f"-k or -m deselected every test {' '.join(unselected)} names: drop "
            "the -k, or run the node ids in a run of their own (#744 retro)",
            returncode=pytest.ExitCode.USAGE_ERROR,
        )


@pytest.hookimpl(optionalhook=True)
def pytest_xdist_node_collection_finished(node, ids):
    """xdist's controller collects nothing: it reads each worker's node ids."""
    root = node.config.rootpath
    refuse_unselected_node_ids(
        node.config,
        [
            ((root / at).resolve(), rest)
            for at, _, rest in (i.partition("::") for i in ids)
        ],
    )


def pytest_collection_finish(session):
    """After every conftest's pytest_collection_modifyitems, so the browser
    marker that ui/tests/browser/conftest.py adds is on."""
    refuse_unselected_node_ids(
        session.config,
        [(item.path, item.nodeid.partition("::")[2]) for item in session.items],
    )
    if (
        session.config.getoption("timeout") is not None
        or "PYTEST_TIMEOUT" in os.environ
    ):
        return
    for item in session.items:
        bounded = item.get_closest_marker("timeout")
        if item.get_closest_marker("browser") and not bounded:
            item.add_marker(pytest.mark.timeout(BROWSER_TIMEOUT))
