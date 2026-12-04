"""A run on xdist workers steals work, and any test order suits it (#610).

Under `--dist load` a slow file handed out late kept a worker busy after
the others ran out. `--dist worksteal` lets an idle worker take queued tests
from a busy worker, which can then run a `django_db(transaction=True)` test
and a plain `django_db` test after it, an order pytest-django's sort keeps
out of a `--dist load` run. The flush that ends the transactional test
removed the rows the migrations seeded, and the plain test found no role to
log in as. conftest.py puts those rows back after the flush.

The option is no `addopts` entry: `-p no:xdist` knows no `--dist`, and
pytest then exits on a usage error (tools/mutate.py and
tools/network_changed.py run that way).
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from accounts.defaults import DEFAULT_ROLES

SERVER = Path(__file__).resolve().parents[1]
PROBE = "DERBYNET_WORKSTEAL_PROBE"
probe = pytest.mark.skipif(not os.environ.get(PROBE), reason="run by the tests below")


def run_probes(*args: str) -> subprocess.CompletedProcess:
    # A bound for a hung nested run, not a measure of one.
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-v", "-p", "no:cacheprovider", *args],
        cwd=SERVER / "tests",
        env={**os.environ, PROBE: "1"},
        capture_output=True,
        text=True,
        timeout=240,
    )


@probe
@pytest.mark.django_db(transaction=True, serialized_rollback=True)
def test_probe_flushes_the_database():
    from accounts.models import Role

    Role.objects.all().delete()


@probe
def test_probe_reads_what_the_flush_left(django_db_blocker):
    """It takes no `django_db` mark, so pytest-django sorts it after the
    transactional probe, and it reads the database that probe left."""
    from accounts.models import Role
    from awards.models import AwardType

    with django_db_blocker.unblock():
        names = set(Role.objects.values_list("name", flat=True))
        assert names == {name for name, _, _, _ in DEFAULT_ROLES}
        assert AwardType.objects.exists()


@probe
@pytest.mark.usefixtures("transactional_db")
def test_probe_flushes_with_no_serialized_rollback():
    """As a browser test does."""


def test_a_flush_with_no_serialized_rollback_ends_as_before():
    """Nothing is put back, and the run keeps no copy of the seeded rows
    that could be."""
    this = Path(__file__).name
    run = run_probes(
        "-p", "no:xdist", f"{this}::test_probe_flushes_with_no_serialized_rollback"
    )
    assert run.returncode == 0, run.stdout + run.stderr
    assert "1 passed" in run.stdout


def test_a_test_after_a_transactional_one_meets_the_seeded_rows():
    this = Path(__file__).name
    run = run_probes(
        "-p",
        "no:xdist",
        f"{this}::test_probe_flushes_the_database",
        f"{this}::test_probe_reads_what_the_flush_left",
    )
    assert run.returncode == 0, run.stdout + run.stderr
    flushed = run.stdout.index("test_probe_flushes_the_database PASSED")
    read = run.stdout.index("test_probe_reads_what_the_flush_left PASSED")
    assert flushed < read


@pytest.mark.parametrize(
    ("args", "scheduler"),
    [
        (["-n", "2"], "WorkStealingScheduling"),
        (["-n", "2", "--dist", "load"], "LoadScheduling"),
        (["-n", "2", "--dist", "loadfile"], "LoadFileScheduling"),
    ],
    ids=["default", "load", "loadfile"],
)
def test_workers_steal_work_unless_the_run_names_another_way(args, scheduler):
    run = run_probes(*args, f"{Path(__file__).name}::test_probe_flushes_the_database")
    assert run.returncode == 0, run.stdout + run.stderr
    assert f"scheduling tests via {scheduler}" in run.stdout
