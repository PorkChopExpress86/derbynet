"""`server/tools/pytest-postgres.sh` runs pytest on Postgres through the dev
wrapper's `--pg` sibling (#551, D146). Where DERBYNET_DEV_TOOLS says uv is
at hand, in the dev image or on a CI runner, it uses a DATABASE_URL that
names a Postgres as it is, as `tools/dev.sh --pg` and a CI service set it.
Stand-ins for `tools/dev.sh` and `uv` record what the script asks of
them."""

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "pytest-postgres.sh"
# What the dev image and a CI runner with uv set.
DEV_TOOLS = {"DERBYNET_DEV_TOOLS": "1"}

# Each stand-in records its name, its folder, its DATABASE_URL and its
# arguments, one per line, and exits STUB_STATUS.
STUB = """#! /bin/bash
{ echo "$(basename "$0") in $PWD"; echo "url ${DATABASE_URL:-}"
  printf '%s\\n' "$@"; } >> "$STUB_CALLS"
exit "${STUB_STATUS:-0}"
"""


def tree(tmp_path, docker=True):
    """A server/ folder holding the script and a stand-in dev.sh, and a PATH
    whose uv is a stand-in, with docker on it when `docker` is true."""
    tools = tmp_path / "server" / "tools"
    tools.mkdir(parents=True)
    shutil.copy(SCRIPT, tools / "pytest-postgres.sh")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stubs = [
        tools / "dev.sh",
        bin_dir / "uv",
        *([bin_dir / "docker"] if docker else []),
    ]
    for path in stubs:
        path.write_text(STUB)
        path.chmod(0o755)
    for name in ("dirname", "basename", "touch"):
        (bin_dir / name).symlink_to(shutil.which(name))
    return tools / "pytest-postgres.sh", str(bin_dir)


def run(tmp_path, script, path, env):
    calls = tmp_path / "calls"
    result = subprocess.run(
        [shutil.which("bash"), str(script), "-n", "auto", "core/tests"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": path, "STUB_CALLS": str(calls), **env},
    )
    return result, calls.read_text().splitlines() if calls.exists() else []


def test_with_no_database_url_it_runs_itself_under_dev_sh_pg(tmp_path):
    script, path = tree(tmp_path)
    result, calls = run(tmp_path, script, path, {"STUB_STATUS": "3"})

    assert result.returncode == 3, result.stderr
    assert calls[0] == f"dev.sh in {tmp_path / 'server'}"
    assert calls[1] == "url "
    assert calls[2:] == ["--pg", "tools/pytest-postgres.sh", "-n", "auto", "core/tests"]


@pytest.mark.parametrize("scheme", ["postgres", "postgresql"])
def test_a_postgres_database_url_runs_uv_pytest_there(tmp_path, scheme):
    """As `tools/dev.sh --pg` runs it, with the ready file of
    tools/pytest-under-load.sh --postgres."""
    script, path = tree(tmp_path, docker=False)
    url = f"{scheme}://postgres:postgres@pg:5432/derbynet"
    ready = tmp_path / "ready"
    env = {"DATABASE_URL": url, "DERBYNET_PG_READY_FILE": str(ready), **DEV_TOOLS}
    result, calls = run(tmp_path, script, path, env)

    assert result.returncode == 0, result.stderr
    assert calls[0] == f"uv in {tmp_path / 'server'}"
    assert calls[1] == f"url {url}"
    assert calls[2:] == ["run", "pytest", "-n", "auto", "core/tests"]
    assert ready.exists()


def test_with_no_ready_file_it_runs_uv_pytest_all_the_same(tmp_path):
    """As a CI shard runs it, with no load loops waiting."""
    script, path = tree(tmp_path, docker=False)
    env = {"DATABASE_URL": "postgres://postgres:postgres@pg:5432/derbynet", **DEV_TOOLS}
    result, calls = run(tmp_path, script, path, env)

    assert result.returncode == 0, result.stderr
    assert calls[0] == f"uv in {tmp_path / 'server'}"


def test_a_hosts_postgres_database_url_still_runs_under_dev_sh_pg(tmp_path):
    """The host has no uv to run pytest with (PR #559 review, M5)."""
    script, path = tree(tmp_path)
    url = "postgres://postgres:postgres@localhost:5432/derbynet"
    result, calls = run(tmp_path, script, path, {"DATABASE_URL": url})

    assert result.returncode == 0, result.stderr
    assert calls[0] == f"dev.sh in {tmp_path / 'server'}"


def test_a_database_url_of_another_database_is_refused(tmp_path):
    script, path = tree(tmp_path)
    env = {"DATABASE_URL": "sqlite:///x.db", **DEV_TOOLS}
    result, calls = run(tmp_path, script, path, env)

    assert result.returncode == 2
    assert "DATABASE_URL names no Postgres ('sqlite:...')" in result.stderr
    assert calls == []


def test_in_the_dev_image_with_no_database_url_it_says_to_use_pg(tmp_path):
    script, path = tree(tmp_path)
    result, calls = run(tmp_path, script, path, DEV_TOOLS)

    assert result.returncode == 2
    said = "no DATABASE_URL: in the dev image, run it under tools/dev.sh --pg"
    assert said in result.stderr
    assert calls == []


def test_outside_the_image_with_no_docker_it_says_so(tmp_path):
    script, path = tree(tmp_path, docker=False)
    result, calls = run(tmp_path, script, path, {})

    assert result.returncode == 2
    assert "no docker here: outside the dev image" in result.stderr
    assert calls == []
