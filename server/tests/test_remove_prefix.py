"""`server/tools/remove-prefix.sh` removes what `server/tools/dev.sh` made
under a prefix, by the names dev.sh gives it (D115). A stand-in `docker`
lists the objects these tests give it and records each call, so they read
what the tool removes and what it leaves: #709's implementer matched
`^t709` and removed a sibling prefix's volume and image (#709 retro)."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "server" / "tools" / "remove-prefix.sh"

# Lists the lines of the file its subcommand names (ps: running, ps -a: all,
# network ls: networks, volume ls: volumes, images: images), records every
# other call on a line of its own, and fails one that names STUB_FAIL, or the
# list STUB_LIST_FAILS names.
DOCKER = """#! /bin/bash
here="$(dirname "$0")"
case "$1 $2" in
  "ps --format") list=running ;;
  "ps -a") list=all ;;
  "network ls") list=networks ;;
  "volume ls") list=volumes ;;
  "images --format") list=images ;;
esac
if [ -n "${list:-}" ]; then
  [ "$list" != "${STUB_LIST_FAILS:-}" ] || exit 1
  cat "$here/$list" 2>/dev/null
  exit 0
fi
echo "$*" >> "$here/calls"
for word in "$@"; do [ "$word" != "${STUB_FAIL:-}" ] || exit 1; done
"""

# dev.sh's names for the prefix t1, and for its neighbours.
T1 = {
    "all": ["t1-dev-41", "t1-dev-pg-41", "t1-dev-7"],
    "networks": ["t1-dev-41", "t1-dev-7"],
    "volumes": ["t1-dev-cache"],
    "images": ["t1-dev:332089f309ac", "t1-dev:0a1b2c3d4e5f"],
}
NEIGHBOURS = {
    "all": [
        "t1x-dev-41",
        "t10-dev-pg-5",
        "t1-x-dev-9",
        "t1-dev-dev-3",
        "derbynet-dev-8",
        "t1-dev-41b",
        "t1-server",
    ],
    "networks": ["t1x-dev-41", "t10-dev-5", "derbynet-dev-8", "t1-net", "bridge"],
    "volumes": [
        "t1x-dev-cache",
        "t10-dev-cache",
        "t1-x-dev-cache",
        "t1-dev-dev-cache",
        "derbynet-dev-cache",
    ],
    "images": [
        "t1x-dev:332089f309ac",
        "t10-dev:abc",
        "t1-x-dev:abc",
        "t1-dev-dev:abc",
        "derbynet-dev:abc",
        "t1-server:latest",
        "t1-dev:<none>",
    ],
}


def stub(tmp_path, lists, running=()):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(DOCKER)
    docker.chmod(0o755)
    for name, lines in lists.items():
        (bin_dir / name).write_text("".join(f"{line}\n" for line in lines))
    (bin_dir / "running").write_text("".join(f"{line}\n" for line in running))
    runtime = tmp_path / "run"
    runtime.mkdir()
    return bin_dir, runtime


def run(tmp_path, args=(), prefix="t1", **env):
    bin_dir, runtime = tmp_path / "bin", tmp_path / "run"
    environ = dict(
        PATH=f"{bin_dir}:{os.environ['PATH']}", XDG_RUNTIME_DIR=str(runtime), **env
    )
    if prefix is not None:
        environ["DERBYNET_TEST_PREFIX"] = prefix
    return subprocess.run(
        [str(SCRIPT), *args], capture_output=True, text=True, env=environ, timeout=60
    )


def calls(tmp_path):
    path = tmp_path / "bin" / "calls"
    return path.read_text().splitlines() if path.exists() else []


def both():
    return {name: T1[name] + NEIGHBOURS[name] for name in T1}


def test_it_removes_each_object_dev_sh_named_for_the_prefix_and_prints_it(tmp_path):
    stub(tmp_path, both())
    result = run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert calls(tmp_path) == [
        "rm -f -v t1-dev-41",
        "rm -f -v t1-dev-pg-41",
        "rm -f -v t1-dev-7",
        "network rm t1-dev-41",
        "network rm t1-dev-7",
        "volume rm t1-dev-cache",
        "rmi t1-dev:332089f309ac",
        "rmi t1-dev:0a1b2c3d4e5f",
    ]
    assert result.stdout.splitlines() == [
        "removed container t1-dev-41",
        "removed container t1-dev-pg-41",
        "removed container t1-dev-7",
        "removed network t1-dev-41",
        "removed network t1-dev-7",
        "removed volume t1-dev-cache",
        "removed image t1-dev:332089f309ac",
        "removed image t1-dev:0a1b2c3d4e5f",
    ]


def test_it_leaves_every_sibling_prefix_and_the_unprefixed_derbynet(tmp_path):
    """t1x and t10 start with t1, t1-x and t1-dev with `t1-`, and the
    unprefixed run's names with `derbynet-dev`."""
    stub(tmp_path, NEIGHBOURS)
    result = run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert calls(tmp_path) == []
    assert result.stdout == "nothing of t1 to remove\n"


@pytest.mark.parametrize("prefix", ["t1x", "t10", "t1-x", "t1-dev"])
def test_a_sibling_prefix_leaves_t1(tmp_path, prefix):
    stub(tmp_path, T1)
    result = run(tmp_path, prefix=prefix)
    assert result.returncode == 0, result.stderr
    assert calls(tmp_path) == []


def test_it_removes_the_files_a_sigkill_left_and_no_sibling_s(tmp_path):
    stub(tmp_path, {})
    runtime = tmp_path / "run"
    for name in [
        "t1-dev-gh.Ab12Cd",
        "t1x-dev-gh.Ab12Cd",
        "t1-dev-gh-x",
        "t1-x-dev-gh.Ab12Cd",
    ]:
        (runtime / name).mkdir()
        (runtime / name / "hosts.yml").write_text("token\n")
    for name in ["t1-dev-cid.Zz9yX8", "t10-dev-cid.Zz9yX8"]:
        (runtime / name).write_text("cid123\n")
    result = run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert sorted(p.name for p in runtime.iterdir()) == [
        "t1-dev-gh-x",
        "t1-x-dev-gh.Ab12Cd",
        "t10-dev-cid.Zz9yX8",
        "t1x-dev-gh.Ab12Cd",
    ]
    assert result.stdout == (
        f"removed file {runtime}/t1-dev-gh.Ab12Cd\n"
        f"removed file {runtime}/t1-dev-cid.Zz9yX8\n"
    )


def test_an_argument_names_the_prefix_over_the_environment(tmp_path):
    stub(tmp_path, both())
    result = run(tmp_path, args=["t1x"], prefix="t1")
    assert result.returncode == 0, result.stderr
    assert calls(tmp_path) == [
        "rm -f -v t1x-dev-41",
        "network rm t1x-dev-41",
        "volume rm t1x-dev-cache",
        "rmi t1x-dev:332089f309ac",
    ]


@pytest.mark.parametrize(
    ("args", "prefix", "message"),
    [
        ((), None, "give a PREFIX"),
        ((), "", "give a PREFIX"),
        (("",), "t1", "give a PREFIX"),
        ((), "derbynet", "derbynet is the default"),
        (("t1*",), None, "no prefix dev.sh can tag"),
        (("T1",), None, "no prefix dev.sh can tag"),
        (("-t1",), None, "no prefix dev.sh can tag"),
        (("t1.",), None, "no prefix dev.sh can tag"),
        (("t1..x",), None, "no prefix dev.sh can tag"),
        (("t1._b",), None, "no prefix dev.sh can tag"),
        (("t1", "t2"), None, "takes one PREFIX"),
    ],
)
def test_a_call_with_no_prefix_of_its_own_is_refused_before_docker(
    tmp_path, args, prefix, message
):
    stub(tmp_path, both())
    result = run(tmp_path, args=args, prefix=prefix)
    assert result.returncode == 2
    assert message in result.stderr
    assert calls(tmp_path) == []
    assert result.stdout == ""


def test_a_running_container_of_the_prefix_stops_it_before_any_removal(tmp_path):
    stub(tmp_path, both(), running=["t1x-dev-41", "t1-dev-7"])
    result = run(tmp_path)
    assert result.returncode == 1
    assert "nothing was removed: t1-dev-7\n" in result.stderr
    assert calls(tmp_path) == []


def test_a_running_container_of_a_sibling_stops_nothing(tmp_path):
    stub(tmp_path, T1, running=["t1x-dev-41", "t10-dev-pg-5", "derbynet-dev-8"])
    result = run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert len(calls(tmp_path)) == len(
        T1["all"] + T1["networks"] + T1["volumes"] + T1["images"]
    )


def test_a_failed_removal_is_named_and_the_rest_still_go(tmp_path):
    stub(tmp_path, T1)
    result = run(tmp_path, STUB_FAIL="t1-dev-cache")
    assert result.returncode == 1
    assert result.stderr == "remove-prefix.sh: cannot remove volume t1-dev-cache\n"
    assert "removed image t1-dev:0a1b2c3d4e5f" in result.stdout
    assert "removed volume" not in result.stdout


@pytest.mark.parametrize(
    ("which", "command"),
    [
        ("running", "docker ps --format {{.Names}}"),
        ("all", "docker ps -a --format {{.Names}}"),
        ("networks", "docker network ls --format {{.Name}}"),
        ("volumes", "docker volume ls -q"),
        ("images", "docker images"),
    ],
)
def test_each_list_docker_cannot_give_stops_it_with_2(tmp_path, which, command):
    stub(tmp_path, T1)
    result = run(tmp_path, STUB_LIST_FAILS=which)
    assert result.returncode == 2
    assert result.stderr == f"remove-prefix.sh: cannot list: {command}\n"
    assert calls(tmp_path) == []


def test_a_dot_in_the_prefix_matches_only_a_dot(tmp_path):
    """`.` is a regex metacharacter: t.1 must leave tx1's objects."""
    stub(
        tmp_path,
        {
            "all": ["t.1-dev-5", "tx1-dev-5", "tx1-dev-pg-5"],
            "networks": ["t.1-dev-5", "tx1-dev-5"],
            "volumes": ["tx1-dev-cache", "t.1-dev-cache"],
            "images": ["tx1-dev:abc", "t.1-dev:abc"],
        },
    )
    (tmp_path / "run" / "tx1-dev-gh.Ab12Cd").mkdir()
    result = run(tmp_path, prefix="t.1")
    assert result.returncode == 0, result.stderr
    assert calls(tmp_path) == [
        "rm -f -v t.1-dev-5",
        "network rm t.1-dev-5",
        "volume rm t.1-dev-cache",
        "rmi t.1-dev:abc",
    ]
    assert (tmp_path / "run" / "tx1-dev-gh.Ab12Cd").exists()
