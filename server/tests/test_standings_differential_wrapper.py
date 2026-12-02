"""`tools/standings-differential.sh` (#561): the module's two stages in the
dev image and the PHP containers on the host between them. A copy of the
wrapper runs in a stand-in checkout whose `tools/dev.sh` runs the module
with this Python, and whose `docker` answers each chunk with the engine's
own answers in harness.php's shape (`as_php` of
racing/engine/tests/test_differential_controls.py), so every comparison
agrees unless the stand-in is told to fail (`STUB_FAIL`) or to answer only
the first `STUB_ANSWERS` events of the chunk `STUB_SHORT`, or of every chunk
when `STUB_SHORT` is unset. Its `docker image inspect` finds every image,
and none with `STUB_NO_IMAGE` set, and is not logged."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[1]
SCRIPT = SERVER / "tools" / "standings-differential.sh"

DEV = """#! /bin/bash
# tools/dev.sh uv run python -m tools.standings_differential ...
echo "dev.sh $*" >> "$STUB_LOG"
while [ $# -gt 0 ] && [ "$1" = -v ]; do shift 2; done
exec "$STUB_PYTHON" "${@:4}"
"""

DOCKER = """#! STUB_PYTHON
import json, os, sys, time
from pathlib import Path
args = sys.argv[1:]
if args[:2] == ["image", "inspect"]:
    sys.exit(1 if "STUB_NO_IMAGE" in os.environ else 0)
with open(os.environ["STUB_LOG"], "a") as log:
    log.write("docker " + " ".join(args) + "\\n")
work = next(v.split(":")[0] for v in args if v.endswith(":/work"))
chunk = Path(args[-2]).name.removesuffix(".in.jsonl")
running = Path(os.environ["STUB_RUNNING"])
(running / chunk).touch()
seen = len(list(running.iterdir()))
with open(os.environ["STUB_MOST"], "a") as most:
    most.write(f"{seen}\\n")
time.sleep(0.3)
(running / chunk).unlink()
if chunk == os.environ.get("STUB_FAIL"):
    sys.exit(1)
from racing.engine.tests.test_differential_controls import as_php
answers = Path(work) / f"{chunk}.out.jsonl"
with open(Path(work) / f"{chunk}.in.jsonl") as f:
    lines = f.readlines()
if chunk == os.environ.get("STUB_SHORT", chunk) and "STUB_ANSWERS" in os.environ:
    lines = lines[: int(os.environ["STUB_ANSWERS"])]
with open(answers, "w") as out:
    for line in lines:
        out.write(json.dumps(as_php(json.loads(line))) + "\\n")
"""


@pytest.fixture
def run(tmp_path):
    tools = tmp_path / "server" / "tools"
    tools.mkdir(parents=True)
    shutil.copy(SCRIPT, tools / "standings-differential.sh")
    (tools / "dev.sh").write_text(DEV)
    (tools / "dev.sh").chmod(0o755)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "docker").write_text(DOCKER.replace("STUB_PYTHON", sys.executable))
    (bin_ / "docker").chmod(0o755)
    (tmp_path / "running").mkdir()
    log, most = tmp_path / "log", tmp_path / "most"
    log.touch()
    most.touch()

    def go(*args, **env):
        result = subprocess.run(
            ["bash", str(tools / "standings-differential.sh"), *args],
            capture_output=True,
            text=True,
            env={
                "PATH": f"{bin_}:{os.environ['PATH']}",
                # The module's package from this checkout, run in the stand-in.
                "PYTHONPATH": str(SERVER),
                "DJANGO_SETTINGS_MODULE": "derbynet.settings",
                "STUB_PYTHON": sys.executable,
                "STUB_LOG": str(log),
                "STUB_RUNNING": str(tmp_path / "running"),
                "STUB_MOST": str(most),
                **env,
            },
            timeout=120,
        )
        calls = log.read_text().splitlines()
        return result, calls, [int(n) for n in most.read_text().split()]

    return go


SMALL = ("--events", "8", "--chunk", "2", "--batches")


def test_php_runs_between_the_stages_and_the_comparison_agrees(run, tmp_path):
    result, calls, _ = run("an-image", *SMALL, "--jobs", "2")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "8 events" in result.stdout
    assert [c.split()[0] for c in calls] == ["dev.sh"] + ["docker"] * 4 + ["dev.sh"]
    assert "--stage generate" in calls[0] and "--stage compare" in calls[-1]
    php = calls[1].split()
    assert php[php.index("--entrypoint") + 1 :][:2] == ["php84", "an-image"]
    assert f"{tmp_path}/server/tools/standings_differential:/harness:ro" in php
    # The work folder under server/var/ goes at the end.
    assert list((tmp_path / "server" / "var").iterdir()) == []


def test_no_more_containers_than_jobs_run_at_once(run):
    result, _, most = run("an-image", *SMALL, "--jobs", "2")

    assert result.returncode == 0, result.stderr
    assert max(most) == 2


@pytest.mark.parametrize("chunk", ["random-1", "random-3"], ids=["mid-run", "last"])
def test_a_failed_container_stops_with_1_before_the_comparison(run, chunk):
    """The last of the 4 chunks is waited for after the loop that starts them."""
    result, calls, _ = run("an-image", *SMALL, "--jobs", "1", STUB_FAIL=chunk)

    assert result.returncode == 1
    assert "a PHP container failed" in result.stderr
    assert "--stage compare" not in calls[-1]
    assert [c.split()[0] for c in calls].count("docker") == 4


def test_a_missing_image_stops_with_2_before_php_and_names_how_to_build_one(run):
    """#578 found no `derbynet-local` on the host, and the README did not say
    how to build a PHP image (#578 retro)."""
    result, calls, _ = run("no-such-image", *SMALL, STUB_NO_IMAGE="1")

    assert result.returncode == 2
    assert "no image 'no-such-image'" in result.stderr
    assert "P ../testing/docker/run-suite.sh harness assets server" in result.stderr
    assert [c.split()[0] for c in calls] == ["dev.sh"]


def test_keep_leaves_the_events_and_answers(run, tmp_path):
    keep = tmp_path / "server" / "var" / "kept"
    result, _, _ = run("an-image", *SMALL, "--keep", str(keep))

    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in keep.glob("*.out.jsonl")) == [
        f"random-{i}.out.jsonl" for i in range(4)
    ]


def test_jobs_that_is_no_whole_number_stops_with_2_before_php(run):
    result, calls, _ = run("an-image", *SMALL, "--jobs", "-1")

    assert result.returncode == 2
    assert "--jobs takes a whole number, not '-1'" in result.stderr
    assert not any(c.startswith("docker") for c in calls)


def test_help_prints_the_module_s_options_and_runs_no_php(run):
    result, calls, _ = run("--help")

    assert result.returncode == 0, result.stderr
    assert "--controls" in result.stdout
    # The two the wrapper gives itself are left out.
    assert "--stage" not in result.stdout and "--work" not in result.stdout
    assert calls == ["dev.sh uv run python -m tools.standings_differential --help"]


@pytest.mark.parametrize("form", ["--keep DIR", "--keep=DIR"])
def test_keep_outside_the_checkout_is_mounted_in_the_dev_image(
    run, tmp_path_factory, form
):
    # The stand-in checkout is the run's tmp_path; this folder is beside it.
    keep = tmp_path_factory.mktemp("kept") / "here"
    args = form.replace("DIR", str(keep)).split()
    result, calls, _ = run("an-image", *SMALL, *args)

    assert result.returncode == 0, result.stderr
    dev = [c for c in calls if c.startswith("dev.sh")]
    assert len(dev) == 2
    assert all(c.startswith(f"dev.sh -v {keep}:{keep} uv run ") for c in dev)
    assert (keep / "random-0.out.jsonl").exists()


def test_keep_inside_the_checkout_mounts_nothing(run, tmp_path):
    keep = tmp_path / "server" / "var" / "kept"
    result, calls, _ = run("an-image", *SMALL, "--keep", str(keep))

    assert result.returncode == 0, result.stderr
    assert not any(" -v " in c for c in calls if c.startswith("dev.sh"))


def module_calls(run, keep):
    """What comes before ` uv run ` in the two module calls of a run with
    `--keep keep`, and the --keep each call ends with."""
    result, calls, _ = run("an-image", *SMALL, "--keep", str(keep))
    assert result.returncode == 0, result.stderr
    dev = [c for c in calls if c.startswith("dev.sh")]
    mounts = [c.split(" uv run ")[0] for c in dev]
    return mounts, [c.rsplit(" --keep ", 1)[1] for c in dev]


def test_keep_through_a_symlink_outside_the_checkout_is_mounted_where_it_lies(
    run, tmp_path_factory
):
    """The dev image has no symlink, so the module gets the folder it points
    at, mounted at that same path."""
    real = tmp_path_factory.mktemp("kept").resolve()
    link = tmp_path_factory.mktemp("links") / "kept"
    link.symlink_to(real)
    mounts, keeps = module_calls(run, link / "here")

    assert mounts == [f"dev.sh -v {real}/here:{real}/here"] * 2
    assert keeps == [f"{real}/here"] * 2
    assert (real / "here" / "random-0.out.jsonl").exists()


def test_keep_through_a_symlink_into_the_checkout_mounts_nothing(
    run, tmp_path, tmp_path_factory
):
    """dev.sh mounts the checkout, so the module gets the folder's path in it."""
    link = tmp_path_factory.mktemp("links") / "var"
    link.symlink_to(tmp_path / "server" / "var")
    mounts, keeps = module_calls(run, link / "here")

    assert mounts == ["dev.sh"] * 2
    assert keeps == [f"{(tmp_path / 'server' / 'var').resolve()}/here"] * 2


def test_keep_through_a_symlink_in_the_checkout_to_outside_is_mounted(
    run, tmp_path, tmp_path_factory
):
    real = tmp_path_factory.mktemp("kept").resolve()
    link = tmp_path / "server" / "var" / "out"
    link.parent.mkdir(parents=True)
    link.symlink_to(real)
    mounts, keeps = module_calls(run, link / "here")

    assert mounts == [f"dev.sh -v {real}/here:{real}/here"] * 2
    assert keeps == [f"{real}/here"] * 2


def test_an_abbreviated_option_stops_with_2_before_php(run, tmp_path_factory):
    """The wrapper looks for --keep by its whole name, so the module takes no
    abbreviation such as --kee, which would keep a folder nothing mounts."""
    keep = tmp_path_factory.mktemp("kept") / "here"
    result, calls, _ = run("an-image", *SMALL, "--kee", str(keep))

    assert result.returncode == 2
    assert "unrecognized arguments: --kee" in result.stderr
    assert not any(c.startswith("docker") for c in calls)


def test_php_that_answers_no_events_fails_and_names_each_chunk(run):
    """#578: an empty answer file in every chunk compared nothing."""
    result, _, _ = run("an-image", *SMALL, STUB_ANSWERS="0")

    assert result.returncode == 1, result.stdout
    assert result.stderr.splitlines()[-4:] == [
        f"standings-differential: PHP answered 0 of the 2 events in random-{i}"
        for i in range(4)
    ]
    assert "events;" not in result.stdout


def test_php_that_answers_part_of_a_chunk_fails_and_names_that_chunk(run):
    result, _, _ = run("an-image", *SMALL, STUB_SHORT="random-2", STUB_ANSWERS="1")

    assert result.returncode == 1, result.stdout
    assert result.stderr.splitlines()[-1:] == [
        "standings-differential: PHP answered 1 of the 2 events in random-2"
    ]
    assert "random-0" not in result.stderr and "random-3" not in result.stderr


@pytest.mark.parametrize(
    "form", [("--keep", ""), ("--keep=",)], ids=["--keep ''", "--keep="]
)
def test_an_empty_keep_stops_with_2_and_writes_nothing(run, tmp_path, form):
    """#578: `--keep ""` named the working directory, server/, and left the
    events and php.tsv there."""
    result, calls, _ = run("an-image", *SMALL, *form)

    assert result.returncode == 2
    assert "--keep takes a folder, not ''" in result.stderr
    assert calls == []
    assert sorted(p.name for p in (tmp_path / "server").iterdir()) == ["tools"]
