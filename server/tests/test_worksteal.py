"""A run on xdist workers steals work, and any test order suits it (#610).

Under `--dist load` a slow file handed out late kept a worker busy after
the others ran out. `--dist worksteal` lets an idle worker take queued tests
from a busy worker, which can then run a `django_db(transaction=True)` test
and a plain `django_db` test after it, an order pytest-django's sort keeps
out of a `--dist load` run. The flush that ends the transactional test
removed the rows the migrations seeded, and the plain test found no role to
log in as. conftest.py puts those rows back after the flush.

Each nested run that touches the database gets a database of its own name:
on Postgres its test database would otherwise be the outer run's, or
another worker's.

The option is no `addopts` entry: `-p no:xdist` knows no `--dist`, and
pytest then exits on a usage error (tools/mutate.py and
tools/network_changed.py run that way).
"""

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from accounts.defaults import DEFAULT_ROLES

SERVER = Path(__file__).resolve().parents[1]
THIS = Path(__file__).name
PROBE = "DERBYNET_WORKSTEAL_PROBE"
probe = pytest.mark.skipif(not os.environ.get(PROBE), reason="run by the tests below")


def own_database(url: str, name: str) -> str:
    """`url` with the database `name`, or no URL when there is none, as on
    SQLite, whose test file the settings name by pid."""
    return urlsplit(url)._replace(path=f"/{name}").geturl() if url else ""


def run_probes(*args: str) -> subprocess.CompletedProcess:
    url = own_database(os.environ.get("DATABASE_URL", ""), f"worksteal_{os.getpid()}")
    # A bound for a hung nested run, not a measure of one.
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-v", "-p", "no:cacheprovider", *args],
        cwd=SERVER / "tests",
        env={**os.environ, PROBE: "1", "DATABASE_URL": url},
        capture_output=True,
        text=True,
        timeout=240,
    )


def seeded_roles() -> bool:
    from accounts.models import Role

    names = set(Role.objects.values_list("name", flat=True))
    assert names in (set(), {name for name, _, _, _ in DEFAULT_ROLES})
    return bool(names)


@probe
def test_probe_does_nothing():
    pass


@probe
def test_probe_runs_with_dist_off(pytestconfig):
    assert pytestconfig.option.dist == "no"


@probe
@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_probe_flushes_the_database():
    from accounts.models import Role

    Role.objects.all().delete()


@probe
@pytest.mark.usefixtures("transactional_db")
def test_probe_flushes_with_no_serialized_rollback():
    """As a browser test does."""


@probe
def test_probe_meets_the_seeded_rows(django_db_blocker):
    """It takes no `django_db` mark, so pytest-django sorts it after the
    transactional probes, and it reads the database they left."""
    from awards.models import AwardType

    with django_db_blocker.unblock():
        assert seeded_roles()
        assert AwardType.objects.exists()


@probe
def test_probe_meets_no_seeded_row(django_db_blocker):
    """Sorted last, as the probe above is."""
    with django_db_blocker.unblock():
        assert not seeded_roles()


def test_a_test_after_a_transactional_one_meets_the_seeded_rows():
    run = run_probes(
        "-p",
        "no:xdist",
        f"{THIS}::test_probe_flushes_the_database",
        f"{THIS}::test_probe_meets_the_seeded_rows",
    )
    assert run.returncode == 0, run.stdout + run.stderr
    flushed = run.stdout.index("test_probe_flushes_the_database PASSED")
    read = run.stdout.index("test_probe_meets_the_seeded_rows PASSED")
    assert flushed < read


def test_a_flush_with_no_serialized_rollback_puts_nothing_back():
    """The run holds a copy of the seeded rows, since its first probe asks
    for the rollback, and the flush of the second still leaves them gone."""
    run = run_probes(
        "-p",
        "no:xdist",
        f"{THIS}::test_probe_flushes_the_database",
        f"{THIS}::test_probe_flushes_with_no_serialized_rollback",
        f"{THIS}::test_probe_meets_no_seeded_row",
    )
    assert run.returncode == 0, run.stdout + run.stderr
    flushed = run.stdout.index("test_probe_flushes_with_no_serialized_rollback PASSED")
    read = run.stdout.index("test_probe_meets_no_seeded_row PASSED")
    assert flushed < read


def test_a_nested_run_gets_a_database_of_its_own():
    url = "postgres://u:p@pg:5432/derbynet"
    assert own_database(url, "worksteal_7") == "postgres://u:p@pg:5432/worksteal_7"
    assert own_database("", "worksteal_7") == ""


@pytest.mark.parametrize(
    ("args", "scheduler"),
    [
        (["-n", "2"], "WorkStealingScheduling"),
        (["-n", "2", "--dist", "load"], "LoadScheduling"),
        (["-n", "2", "--dist", "loadfile"], "LoadFileScheduling"),
    ],
    ids=["default", "load", "loadfile"],
)
def test_workers_steal_work_unless_the_run_names_another_scheduler(args, scheduler):
    run = run_probes(*args, f"{THIS}::test_probe_does_nothing")
    assert run.returncode == 0, run.stdout + run.stderr
    assert f"scheduling tests via {scheduler}" in run.stdout


@pytest.mark.parametrize("args", [[], ["-n", "0"]], ids=["no -n", "-n 0"])
def test_a_run_with_no_workers_keeps_dist_off(args):
    """plan/notes/ticket_timeline.py takes any other `dist` for an xdist
    controller, and records no test of such a run (#610 review)."""
    run = run_probes(*args, f"{THIS}::test_probe_runs_with_dist_off")
    assert run.returncode == 0, run.stdout + run.stderr
    assert "1 passed" in run.stdout
