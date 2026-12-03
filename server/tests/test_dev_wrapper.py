"""`server/tools/dev.sh` (#549, D146) runs a command in the dev image with
the checkout at its host path. A stand-in `docker` records each call, so
these tests read what the wrapper asks Docker for: the names it gives its
network, containers and volumes (D115), the Postgres sibling `--pg` starts,
the mounts of `--lock`, `--gh` and a worktree's `.git`, and what it removes
when it exits, after a signal too."""

import os
import re
import signal
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "server" / "tools" / "dev.sh"
CONTEXT = ROOT / "server" / "docker" / "dev"
CSS_BUILD = ROOT / "server" / "ui" / "css_build.py"
WORKFLOW = ROOT / ".github" / "workflows" / "server.yml"

# Records each call's arguments, each on its own line, then a `--` line.
# An image exists only when STUB_IMAGE_EXISTS is set, a build fails when
# STUB_BUILD_FAILS is, a network when STUB_NETWORK_FAILS is (with docker's
# full-pool error when it is `pools`), a volume
# create when STUB_VOLUME_FAILS is, and the
# Postgres `run -d` when STUB_PG_FAILS_TO_START is; a `--detach` run
# (`run -d --init --cidfile FILE`) writes cid123 to FILE, then fails when
# STUB_DETACH_FAILS is, and fails making nothing, as on a name already
# taken, when STUB_DETACH_CONFLICT is, after STUB_DETACH_SLEEP seconds; the
# foreground `run`
# saves its environment in run-env and waits up to STUB_RUN_SLEEP seconds
# and exits STUB_STATUS, or 137 as soon as an `rm` has run, as `docker rm
# -f` ends a real run; `exec` (pg_isready) fails its first STUB_PG_FAILS
# times; `logs` prints one line; and `rm` and `stop` sleep STUB_RM_SLEEP
# and STUB_STOP_SLEEP seconds after recording themselves.
DOCKER = """#! /bin/bash
{ printf '%s\\n' "$@"; echo --; } >> "$(dirname "$0")/calls"
case "$1" in
  image) [ -n "$STUB_IMAGE_EXISTS" ]; exit ;;
  build) [ -z "$STUB_BUILD_FAILS" ]; exit ;;
  network)
    [ "$2" != create ] || [ -z "$STUB_NETWORK_FAILS" ] && exit
    [ "$STUB_NETWORK_FAILS" != pools ] ||
      echo "Error response from daemon: all predefined address pools" \
        "have been fully subnetted" >&2
    exit 1 ;;
  volume) [ -z "$STUB_VOLUME_FAILS" ]; exit ;;
  run)
    if [ "$2 $3" = "-d --init" ]; then
      sleep "${STUB_DETACH_SLEEP:-0}"
      [ -n "$STUB_DETACH_CONFLICT" ] && exit 125
      echo cid123 > "$5"
      [ -z "$STUB_DETACH_FAILS" ]; exit
    fi
    if [ "$2" = -d ]; then [ -z "$STUB_PG_FAILS_TO_START" ]; exit; fi
    env > "$(dirname "$0")/run-env"
    for _ in $(seq $((${STUB_RUN_SLEEP:-0} * 10))); do
      [ -e "$(dirname "$0")/removed" ] && exit 137
      sleep 0.1
    done
    exit "${STUB_STATUS:-0}" ;;
  exec)
    n=$(cat "$(dirname "$0")/pg-tries" 2>/dev/null || echo 0)
    echo $((n + 1)) > "$(dirname "$0")/pg-tries"
    [ "$n" -ge "${STUB_PG_FAILS:-0}" ]; exit ;;
  logs) echo "stub postgres: the last log line" ;;
  stop)
    sleep "${STUB_STOP_SLEEP:-0}"
    echo stop-done >> "$(dirname "$0")/calls" ;;
  rm)
    sleep "${STUB_RM_SLEEP:-0}"
    echo rm-done >> "$(dirname "$0")/calls"
    touch "$(dirname "$0")/removed" ;;
esac
exit 0
"""

# Logged in as `octo` with token `gho_stub`, unless STUB_GH_LOGGED_OUT; its
# version is STUB_GH_VERSION, 2.105.0 by default.
GH = """#! /bin/bash
echo "gh $*" >> "$(dirname "$0")/calls"
if [ "$1" = --version ]; then
  echo "gh version ${STUB_GH_VERSION-2.105.0} (2026-11-17)"
  exit 0
fi
[ -z "$STUB_GH_LOGGED_OUT" ] || exit 1
case "$1 $2" in
  "auth token") echo gho_stub ;;
  "auth status") echo octo ;;
esac
"""


def checkout(tmp_path, playwright="1.64.0"):
    """A git checkout holding the wrapper, the image's files, css_build.py
    and a uv.lock pinning `playwright`, and a linked worktree of it."""
    clone = tmp_path / "clone"
    (clone / "server" / "tools").mkdir(parents=True)
    (clone / "server" / "docker" / "dev").mkdir(parents=True)
    (clone / "server" / "ui").mkdir(parents=True)
    (clone / "server" / "tools" / "dev.sh").write_text(SCRIPT.read_text())
    (clone / "server" / "ui" / "css_build.py").write_text(CSS_BUILD.read_text())
    for name in ("Dockerfile", "entrypoint.sh"):
        (clone / "server" / "docker" / "dev" / name).write_text(
            (CONTEXT / name).read_text()
        )
    (clone / "server" / "uv.lock").write_text(
        f'[[package]]\nname = "pillow"\nversion = "9.9.9"\n\n'
        f'[[package]]\nname = "playwright"\nversion = "{playwright}"\n'
    )
    env = {**os.environ, "HOME": str(tmp_path)}
    for argv in (
        ["init", "-q", "-b", "main"],
        ["add", "."],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"],
        ["worktree", "add", "-q", str(tmp_path / "wt")],
    ):
        subprocess.run(
            ["git", "-C", str(clone), *argv], check=True, capture_output=True, env=env
        )
    return clone.resolve(), (tmp_path / "wt").resolve()


def stubs(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, text in (("docker", DOCKER), ("gh", GH)):
        if (bin_dir / name).exists():
            continue
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    return bin_dir


def environment(tmp_path, env):
    bin_dir = stubs(tmp_path)
    runtime = tmp_path / "run"
    runtime.mkdir(exist_ok=True)
    return {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "XDG_RUNTIME_DIR": str(runtime),
        "DERBYNET_TEST_PREFIX": "r1",
        **env,
    }


def calls_of(tmp_path):
    """Each docker call as its argument list; each gh call as a string."""
    path = tmp_path / "bin" / "calls"
    found, current = [], []
    for line in path.read_text().splitlines() if path.exists() else []:
        if line == "--":
            found.append(current)
            current = []
        elif line.startswith("gh ") or line in ("rm-done", "stop-done"):
            found.append(line)
        else:
            current.append(line)
    return found


def dev(tmp_path, *args, cwd, env=None):
    """dev.sh from `cwd` with the stand-ins first on PATH: its result and
    the calls it made."""
    here = Path(cwd).resolve()
    (script,) = [
        p / "server" / "tools" / "dev.sh"
        for p in (here, *here.parents)
        if (p / "server" / "tools" / "dev.sh").exists()
    ][:1]
    result = subprocess.run(
        ["bash", str(script), *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=60,
        env=environment(tmp_path, env or {}),
    )
    return result, calls_of(tmp_path)


def the_run(calls):
    """The foreground `docker run` of the command."""
    (run,) = [c for c in calls if c[:2] == ["run", "--rm"]]
    return run


def options(run, flag):
    return [run[i + 1] for i, arg in enumerate(run[:-1]) if arg == flag]


def test_the_command_runs_as_the_host_ids_in_the_folder_with_prefixed_names(tmp_path):
    clone, _ = checkout(tmp_path)
    result, calls = dev(
        tmp_path, "uv", "run", "pytest", "-x", cwd=clone / "server", env={}
    )

    assert result.returncode == 0, result.stderr
    run = the_run(calls)
    pid = re.fullmatch(r"r1-dev-(\d+)", options(run, "--name")[0]).group(1)
    assert options(run, "--network") == [f"r1-dev-{pid}"]
    assert ["network", "create", f"r1-dev-{pid}"] in calls
    assert run[-4:] == ["uv", "run", "pytest", "-x"]
    assert options(run, "-w") == [str(clone / "server")]
    env = options(run, "-e")
    assert f"DEV_UID={os.getuid()}" in env and f"DEV_GID={os.getgid()}" in env
    assert "DERBYNET_TEST_PREFIX=r1" in env
    # tini reaps the zombies of xdist and Chromium; Chromium needs more
    # /dev/shm than docker's 64 MB.
    assert "--init" in run and "--shm-size=2g" in run
    assert sorted(options(run, "-v")) == sorted(
        [f"{clone}:{clone}", "r1-dev-venv:/venv", "r1-dev-cache:/home/dev/.cache"]
    )
    # Every volume is named with the prefix, or the run passes --rm (D115).
    for call in calls:
        if isinstance(call, list) and call[0] == "run":
            assert "--rm" in call


def test_no_option_starts_postgres_or_calls_gh(tmp_path):
    clone, _ = checkout(tmp_path)
    _, calls = dev(tmp_path, "true", cwd=clone)

    assert not any(isinstance(c, str) and c.startswith("gh ") for c in calls)
    assert [c for c in calls if c[:2] == ["run", "-d"]] == []
    assert not any("DATABASE_URL" in e for e in options(the_run(calls), "-e"))


def test_it_exits_with_the_command_status_and_removes_what_it_made(tmp_path):
    clone, _ = checkout(tmp_path)
    result, calls = dev(tmp_path, "--pg", "false", cwd=clone, env={"STUB_STATUS": "3"})

    assert result.returncode == 3
    name = options(the_run(calls), "--name")[0]
    pid = name.rsplit("-", 1)[1]
    assert ["rm", "-f", "-v", name, f"r1-dev-pg-{pid}"] in calls
    assert ["network", "rm", name] in calls


def server_yml_postgres():
    """The pytest job's Postgres image, password and database."""
    job = WORKFLOW.read_text().split("\n  pytest:\n", 1)[1].split("\n  shell:\n")[0]
    image = re.search(r"image: .*&& '([^']+)'", job).group(1)
    password = re.search(r"POSTGRES_PASSWORD: (\S+)", job).group(1)
    database = re.search(r"POSTGRES_DB: (\S+)", job).group(1)
    url = re.search(r"DATABASE_URL: .*'(postgres://[^']+)'", job).group(1)
    return image, password, database, url


def test_pg_starts_the_pytest_job_s_postgres_on_the_run_s_network(tmp_path):
    clone, _ = checkout(tmp_path)
    result, calls = dev(tmp_path, "--pg", "true", cwd=clone)

    assert result.returncode == 0, result.stderr
    image, password, database, url = server_yml_postgres()
    (pg,) = [c for c in calls if c[:2] == ["run", "-d"]]
    name = options(pg, "--name")[0]
    assert "--rm" in pg and pg[-1] == image
    assert options(pg, "--network") == options(the_run(calls), "--network")
    assert sorted(options(pg, "-e")) == sorted(
        [f"POSTGRES_PASSWORD={password}", f"POSTGRES_DB={database}"]
    )
    assert any(c[:2] == ["exec", name] and "pg_isready" in c for c in calls)
    # CI's URL with the sibling's name for localhost.
    assert f"DATABASE_URL={url.replace('localhost', name)}" in options(
        the_run(calls), "-e"
    )


@pytest.mark.parametrize("write", [False, True], ids=["read-only", "git-write"])
def test_a_worktree_mounts_the_main_git_at_its_path(tmp_path, write):
    clone, worktree = checkout(tmp_path)
    args = ["--git-write"] if write else []
    result, calls = dev(tmp_path, *args, "git", "status", cwd=worktree / "server")

    assert result.returncode == 0, result.stderr
    mode = "" if write else ":ro"
    assert sorted(options(the_run(calls), "-v")) == sorted(
        [
            f"{worktree}:{worktree}",
            f"{clone}/.git:{clone}/.git{mode}",
            "r1-dev-venv:/venv",
            "r1-dev-cache:/home/dev/.cache",
        ]
    )


def test_a_linked_worktree_with_no_prefix_is_refused_before_docker(tmp_path):
    """#554's and #555's first runs from their worktrees built and shared the
    derbynet-dev image and volumes (D115, #554 retro)."""
    clone, worktree = checkout(tmp_path)
    result, calls = dev(
        tmp_path, "true", cwd=worktree / "server", env={"DERBYNET_TEST_PREFIX": ""}
    )

    assert result.returncode == 2
    assert "is a linked worktree and DERBYNET_TEST_PREFIX is unset" in result.stderr
    assert "export DERBYNET_TEST_PREFIX=" in result.stderr
    assert calls == []


def test_the_main_clone_with_no_prefix_takes_the_derbynet_names(tmp_path):
    clone, _ = checkout(tmp_path)
    result, calls = dev(tmp_path, "true", cwd=clone, env={"DERBYNET_TEST_PREFIX": ""})

    assert result.returncode == 0, result.stderr
    assert re.fullmatch(r"derbynet-dev-\d+", options(the_run(calls), "--name")[0])


def test_a_detached_worktree_with_no_prefix_takes_the_derbynet_names(tmp_path):
    """The pre-push hook's copy and pr-merge's are detached worktrees, which
    a caller older than the refusal runs with no prefix."""
    clone, worktree = checkout(tmp_path)
    subprocess.run(
        ["git", "-C", str(worktree), "checkout", "-q", "--detach"], check=True
    )
    result, calls = dev(
        tmp_path, "true", cwd=worktree, env={"DERBYNET_TEST_PREFIX": ""}
    )

    assert result.returncode == 0, result.stderr
    assert re.fullmatch(r"derbynet-dev-\d+", options(the_run(calls), "--name")[0])


def test_a_folder_outside_the_checkout_is_refused(tmp_path):
    clone, _ = checkout(tmp_path)
    result = subprocess.run(
        ["bash", str(clone / "server" / "tools" / "dev.sh"), "true"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=60,
        env=environment(tmp_path, {}),
    )

    assert result.returncode == 2
    assert f"inside the checkout {clone}" in result.stderr
    assert calls_of(tmp_path) == []


def test_the_image_is_built_with_the_locked_playwright_and_tagged_by_it(tmp_path):
    clone, _ = checkout(tmp_path / "a", playwright="1.64.0")
    _, calls = dev(tmp_path / "a", "true", cwd=clone)
    (build,) = [c for c in calls if c[0] == "build"]
    assert "PLAYWRIGHT_VERSION=1.64.0" in build
    tag = options(build, "-t")[0]
    assert tag.startswith("r1-dev:") and tag in the_run(calls)

    other, _ = checkout(tmp_path / "b", playwright="1.65.0")
    _, calls = dev(tmp_path / "b", "true", cwd=other)
    (build,) = [c for c in calls if c[0] == "build"]
    assert "PLAYWRIGHT_VERSION=1.65.0" in build
    assert options(build, "-t")[0] != tag


def test_a_changed_dockerfile_entrypoint_or_css_build_takes_a_new_tag(tmp_path):
    """css_build.py pins the Tailwind CLI the image ships (D149, #572)."""
    clone, _ = checkout(tmp_path)
    tags = []
    for name in (
        None,
        "docker/dev/Dockerfile",
        "docker/dev/entrypoint.sh",
        "ui/css_build.py",
    ):
        if name:
            path = clone / "server" / name
            path.write_text(path.read_text() + "# changed\n")
        (tmp_path / "bin" / "calls").unlink(missing_ok=True)
        _, calls = dev(tmp_path, "true", cwd=clone)
        (build,) = [c for c in calls if c[0] == "build"]
        tags.append(options(build, "-t")[0])

    assert len(set(tags)) == 4, tags


def test_the_build_gets_server_ui_as_its_ui_context(tmp_path):
    """The Dockerfile copies css_build.py from the `ui` context (D149)."""
    clone, _ = checkout(tmp_path)
    _, calls = dev(tmp_path, "true", cwd=clone)
    (build,) = [c for c in calls if c[0] == "build"]

    assert options(build, "--build-context") == [f"ui={clone}/server/ui"]
    assert "COPY --from=ui css_build.py " in (CONTEXT / "Dockerfile").read_text()


def test_an_image_already_built_is_not_built_again(tmp_path):
    clone, _ = checkout(tmp_path)
    _, calls = dev(tmp_path, "true", cwd=clone, env={"STUB_IMAGE_EXISTS": "1"})

    assert [c for c in calls if c[0] == "build"] == []


def test_lock_mounts_the_lock_folder_at_its_host_path(tmp_path):
    clone, _ = checkout(tmp_path)
    lock = tmp_path / "locks" / "load.lock"
    env = {"DERBYNET_LOAD_LOCK": str(lock), "DERBYNET_BROWSER_FONT": "X"}
    _, without = dev(tmp_path, "true", cwd=clone, env=env)
    (tmp_path / "bin" / "calls").unlink()
    _, calls = dev(tmp_path, "--lock", "true", cwd=clone, env=env)

    # Without --lock the host's path is not passed on; other variables are.
    assert not any("DERBYNET_LOAD_LOCK" in e for e in options(the_run(without), "-e"))
    assert "DERBYNET_BROWSER_FONT" in options(the_run(without), "-e")
    folder = lock.parent.resolve()
    assert f"{folder}:{folder}" in options(the_run(calls), "-v")
    assert f"DERBYNET_LOAD_LOCK={folder}/load.lock" in options(the_run(calls), "-e")


def test_gh_mounts_a_login_read_only_and_removes_it(tmp_path):
    clone, _ = checkout(tmp_path)
    seen = tmp_path / "seen"
    # The stand-in's run copies the folder it is given, before the exit.
    copy = (
        'for a in "$@"; do case "$a" in *:/run/dev-gh:ro) '
        f'cp -r "${{a%%:*}}" {seen};; esac; done'
    )
    stubs(tmp_path)
    (tmp_path / "bin" / "docker").write_text(
        DOCKER.replace("for _ in $(seq", f"{copy}\n    for _ in $(seq")
    )
    result, calls = dev(tmp_path, "--gh", "true", cwd=clone)

    assert result.returncode == 0, result.stderr
    run = the_run(calls)
    (mount,) = [v for v in options(run, "-v") if v.endswith(":/run/dev-gh:ro")]
    folder = Path(mount.split(":")[0])
    assert folder.parent == tmp_path / "run"
    assert "GH_CONFIG_DIR=/run/dev-gh" in options(run, "-e")
    assert not any("gho_stub" in arg for arg in run)
    assert "gh auth token --hostname github.com" in calls
    assert "gho_stub" not in (tmp_path / "bin" / "run-env").read_text()
    hosts = (seen / "hosts.yml").read_text()
    assert "user: octo" in hosts and "oauth_token: gho_stub" in hosts
    assert not folder.exists()


@pytest.mark.parametrize(
    "version, refused",
    [
        ("2.45.0", True),
        ("2.80.9", True),
        ("", True),
        ("2.81.0", False),
        ("2.100.1", False),
    ],
)
def test_gh_older_than_2_81_is_refused_naming_the_version(tmp_path, version, refused):
    """`gh auth status --json` came in gh 2.81.0 (its release notes);
    Ubuntu's 2.45.0 has no `--json` and failed the login read (#551)."""
    clone, _ = checkout(tmp_path)
    result, calls = dev(
        tmp_path, "--gh", "true", cwd=clone, env={"STUB_GH_VERSION": version}
    )

    if refused:
        assert result.returncode == 2
        assert "--gh needs gh 2.81.0 or newer" in result.stderr
        assert f"this is gh {version or 'of no version it names'}" in result.stderr
        assert not any(c[:2] == ["run", "--rm"] for c in calls if isinstance(c, list))
    else:
        assert result.returncode == 0, result.stderr


def test_gh_with_no_host_login_stops_and_leaves_no_folder(tmp_path):
    clone, _ = checkout(tmp_path)
    result, calls = dev(
        tmp_path, "--gh", "true", cwd=clone, env={"STUB_GH_LOGGED_OUT": "1"}
    )

    assert result.returncode == 2
    assert "not logged in" in result.stderr
    assert list((tmp_path / "run").iterdir()) == []
    assert not any(c[:2] == ["run", "--rm"] for c in calls if isinstance(c, list))


def wait_for(predicate, what):
    for _ in range(200):
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def start(tmp_path, clone, env):
    return subprocess.Popen(
        ["bash", str(clone / "server" / "tools" / "dev.sh"), "--pg", "sleep", "30"],
        cwd=clone,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        env=environment(tmp_path, env),
    )


def running(tmp_path):
    return any(c[:2] == ["run", "--rm"] for c in calls_of(tmp_path))


@pytest.mark.parametrize(
    "sig, code", [(signal.SIGTERM, 143), (signal.SIGINT, 130), (signal.SIGHUP, 129)]
)
def test_a_signal_removes_the_containers_and_network(tmp_path, sig, code):
    clone, _ = checkout(tmp_path)
    proc = start(tmp_path, clone, {"STUB_RUN_SLEEP": "30"})
    wait_for(lambda: running(tmp_path), "the foreground run")
    proc.send_signal(sig)

    assert proc.wait(timeout=30) == code
    calls = calls_of(tmp_path)
    name = options(the_run(calls), "--name")[0]
    assert ["rm", "-f", "-v", name, name.replace("-dev-", "-dev-pg-")] in calls
    assert ["network", "rm", name] in calls


def test_a_signal_stops_the_command_before_removing_it(tmp_path):
    """`docker stop` gives COMMAND a TERM and time to clean up, where a bare
    `docker rm -f` KILLs it: a TERM to dev.sh left tools/mutate.py's mutant
    in #554's drive.py, twice (#554 retro)."""
    clone, _ = checkout(tmp_path)
    proc = start(tmp_path, clone, {"STUB_RUN_SLEEP": "30"})
    wait_for(lambda: running(tmp_path), "the foreground run")
    proc.send_signal(signal.SIGTERM)

    assert proc.wait(timeout=30) == 143
    calls = [c for c in calls_of(tmp_path) if isinstance(c, list)]
    name = options(the_run(calls), "--name")[0]
    stop = calls.index(["stop", "-t", "5", name])
    assert stop < calls.index(
        ["rm", "-f", "-v", name, name.replace("-dev-", "-dev-pg-")]
    )


def test_a_signal_to_a_detach_call_stops_no_container_of_that_name(tmp_path):
    """NAME may be the caller's container from an earlier call, which a
    signal during this one must leave running."""
    clone, _ = checkout(tmp_path)
    proc = subprocess.Popen(
        [
            "bash",
            str(clone / "server" / "tools" / "dev.sh"),
            "--network",
            "net",
            "--detach",
            "v-server",
            "sleep",
            "30",
        ],
        cwd=clone,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=environment(tmp_path, {"STUB_DETACH_SLEEP": "3"}),
    )
    wait_for(
        lambda: any(c[:3] == ["run", "-d", "--init"] for c in calls_of(tmp_path)),
        "the detached run",
    )
    proc.send_signal(signal.SIGTERM)

    assert proc.wait(timeout=60) == 143
    assert not any(c[0] == "stop" for c in calls_of(tmp_path) if isinstance(c, list))


def test_a_run_that_ends_by_itself_stops_nothing(tmp_path):
    clone, _ = checkout(tmp_path)
    _, calls = dev(tmp_path, "true", cwd=clone)

    assert not any(c[0] == "stop" for c in calls if isinstance(c, list))


def test_a_second_signal_during_the_cleanup_does_not_stop_it(tmp_path):
    clone, _ = checkout(tmp_path)
    proc = start(tmp_path, clone, {"STUB_RUN_SLEEP": "30", "STUB_RM_SLEEP": "1"})
    wait_for(lambda: running(tmp_path), "the foreground run")
    proc.send_signal(signal.SIGTERM)
    wait_for(
        lambda: any(c[0] == "rm" for c in calls_of(tmp_path) if isinstance(c, list)),
        "the cleanup's rm",
    )
    proc.send_signal(signal.SIGTERM)

    assert proc.wait(timeout=30) == 143
    calls = calls_of(tmp_path)
    assert "rm-done" in calls
    assert ["network", "rm", options(the_run(calls), "--name")[0]] in calls


def test_a_second_signal_during_the_stop_does_not_stop_the_cleanup(tmp_path):
    """The cleanup's `docker stop` waits up to STOP_WAIT for COMMAND, and a
    second signal then must not leave the containers and network behind
    (AGENT-BRIEF; #554 retro)."""
    clone, _ = checkout(tmp_path)
    proc = start(tmp_path, clone, {"STUB_RUN_SLEEP": "30", "STUB_STOP_SLEEP": "1"})
    wait_for(lambda: running(tmp_path), "the foreground run")
    proc.send_signal(signal.SIGTERM)
    wait_for(
        lambda: any(c[0] == "stop" for c in calls_of(tmp_path) if isinstance(c, list)),
        "the cleanup's stop",
    )
    proc.send_signal(signal.SIGTERM)

    assert proc.wait(timeout=30) == 143
    calls = calls_of(tmp_path)
    assert "stop-done" in calls
    assert "rm-done" in calls
    assert ["network", "rm", options(the_run(calls), "--name")[0]] in calls


def test_the_stop_ends_inside_the_callers_kill_wait():
    """The pre-push hook and pr-merge KILL a run still there KILL_WAIT
    seconds after its TERM, so dev.sh's `docker stop -t STOP_WAIT` and the
    removals after it fit inside the default (#554 retro)."""
    stop_wait = int(re.search(r"^STOP_WAIT=(\d+)$", SCRIPT.read_text(), re.M)[1])
    for path, variable in (
        (ROOT / ".githooks" / "pre-push", "PRE_PUSH_KILL_WAIT"),
        (ROOT / "plan" / "bin" / "pr-merge", "KILL_WAIT"),
    ):
        pattern = rf"^KILL_WAIT=\$\{{{variable}:-(\d+)\}}$"
        kill_wait = int(re.search(pattern, path.read_text(), re.M)[1])
        assert stop_wait < kill_wait, path


def test_after_a_sigkill_the_next_run_takes_names_of_its_own(tmp_path):
    clone, _ = checkout(tmp_path)
    proc = start(tmp_path, clone, {"STUB_RUN_SLEEP": "30"})
    wait_for(lambda: running(tmp_path), "the foreground run")
    proc.kill()
    proc.wait(timeout=30)
    killed = options(the_run(calls_of(tmp_path)), "--name")[0]
    (tmp_path / "bin" / "calls").unlink()

    result, calls = dev(tmp_path, "--pg", "true", cwd=clone)

    assert result.returncode == 0, result.stderr
    name = options(the_run(calls), "--name")[0]
    assert name != killed
    assert ["network", "create", name] in calls


def test_the_command_reads_the_wrapper_s_stdin(tmp_path):
    clone, _ = checkout(tmp_path)
    stubs(tmp_path)
    (tmp_path / "bin" / "docker").write_text(
        DOCKER.replace(
            "for _ in $(seq", 'cat > "$(dirname "$0")/stdin"\n    for _ in $(seq'
        )
    )
    result = subprocess.run(
        ["bash", str(clone / "server" / "tools" / "dev.sh"), "cat"],
        cwd=clone,
        input="from the host\n",
        capture_output=True,
        text=True,
        timeout=60,
        env=environment(tmp_path, {}),
    )

    assert result.returncode == 0, result.stderr
    assert (tmp_path / "bin" / "stdin").read_text() == "from the host\n"


def test_pg_waits_until_postgres_answers_on_tcp(tmp_path):
    clone, _ = checkout(tmp_path)
    result, calls = dev(tmp_path, "--pg", "true", cwd=clone, env={"STUB_PG_FAILS": "2"})

    assert result.returncode == 0, result.stderr
    assert len([c for c in calls if c[0] == "exec"]) == 4
    assert all("-h" in c and "127.0.0.1" in c for c in calls if c[0] == "exec")


def test_pg_that_never_answers_stops_before_the_command(tmp_path):
    clone, _ = checkout(tmp_path)
    result, calls = dev(
        tmp_path,
        "--pg",
        "true",
        cwd=clone,
        env={"STUB_PG_FAILS": "99", "DERBYNET_PG_WAIT": "2"},
    )

    assert result.returncode == 2
    assert "was not ready after 2 s" in result.stderr
    # Its log says why, as tools/pytest-postgres.sh's did (#52 retro).
    pg = options([c for c in calls if c[:2] == ["run", "-d"]][0], "--name")[0]
    assert ["logs", "--tail", "20", pg] in calls
    assert "stub postgres: the last log line" in result.stderr
    assert not any(c[:2] == ["run", "--rm"] for c in calls if isinstance(c, list))
    pg = options([c for c in calls if c[:2] == ["run", "-d"]][0], "--name")[0]
    assert ["rm", "-f", "-v", pg.replace("-dev-pg-", "-dev-"), pg] in calls


@pytest.mark.parametrize("xdg", [False, True])
def test_the_drafts_folder_is_mounted_read_only_at_its_host_path(tmp_path, xdg):
    """A PR body drafted under ~/.cache/derbynet-drafts/N/ is outside the
    checkout, and `pr-evidence N --check` reads it in the image (#551)."""
    clone, _ = checkout(tmp_path)
    cache = tmp_path / ("xdg" if xdg else ".cache")
    (cache / "derbynet-drafts" / "551").mkdir(parents=True)
    env = {"XDG_CACHE_HOME": str(cache)} if xdg else {}
    result, calls = dev(tmp_path, "true", cwd=clone, env=env)

    assert result.returncode == 0, result.stderr
    drafts = cache.resolve() / "derbynet-drafts"
    mounts = options(the_run(calls), "-v")
    assert f"{drafts}:{drafts}:ro" in mounts
    # Where `~/.cache/derbynet-drafts/...`, as a body cites it, names it in
    # the image, whose HOME is /home/dev.
    assert f"{drafts}:/home/dev/.cache/derbynet-drafts:ro" in mounts


def test_no_drafts_folder_mounts_none(tmp_path):
    clone, _ = checkout(tmp_path)
    (tmp_path / "xdg").mkdir()
    _, calls = dev(
        tmp_path, "true", cwd=clone, env={"XDG_CACHE_HOME": str(tmp_path / "xdg")}
    )

    assert not any("derbynet-drafts" in v for v in options(the_run(calls), "-v"))


def test_e_passes_a_variable_and_refuses_one_with_no_value(tmp_path):
    clone, _ = checkout(tmp_path)
    _, calls = dev(tmp_path, "-e", "A=b c", "true", cwd=clone)
    assert "A=b c" in options(the_run(calls), "-e")

    result, _ = dev(tmp_path, "-e", "A", "true", cwd=clone)
    assert result.returncode == 2
    assert "-e takes VAR=VALUE, not 'A'" in result.stderr


@pytest.mark.parametrize(
    "spec", ["/data:/var/lib/derbynet", "/data:/var/lib/derbynet:ro"]
)
def test_v_mounts_a_host_folder(tmp_path, spec):
    clone, _ = checkout(tmp_path)
    result, calls = dev(tmp_path, "-v", spec, "true", cwd=clone)

    assert result.returncode == 0, result.stderr
    assert spec in options(the_run(calls), "-v")


@pytest.mark.parametrize(
    "spec",
    ["data:/var/lib/derbynet", "/data:var", "/data", "/data:/d:rw", "/a:/b:/c"],
    ids=["named-volume", "relative-path", "no-path", "rw", "three-paths"],
)
def test_v_refuses_a_named_volume_or_a_relative_path_before_docker(tmp_path, spec):
    """A named volume's name would carry no prefix (D115, #561)."""
    clone, _ = checkout(tmp_path)
    result, calls = dev(tmp_path, "-v", spec, "true", cwd=clone)

    assert result.returncode == 2
    assert (
        f"-v takes HOST:PATH or HOST:PATH:ro, both absolute, not '{spec}'"
        in result.stderr
    )
    assert calls == []


def test_after_double_dash_a_command_may_start_with_a_dash(tmp_path):
    clone, _ = checkout(tmp_path)
    result, calls = dev(tmp_path, "--", "--pg", "x", cwd=clone)

    assert result.returncode == 0, result.stderr
    assert the_run(calls)[-2:] == ["--pg", "x"]
    assert [c for c in calls if c[:2] == ["run", "-d"]] == []


@pytest.mark.parametrize(
    "args, message",
    [
        ([], "give a COMMAND to run"),
        (["--pg"], "give a COMMAND to run"),
        (["--bogus", "true"], "no such option: --bogus"),
    ],
    ids=["nothing", "options-only", "unknown-option"],
)
def test_a_call_it_cannot_run_stops_with_2_before_docker(tmp_path, args, message):
    clone, _ = checkout(tmp_path)
    result, calls = dev(tmp_path, *args, cwd=clone)

    assert result.returncode == 2
    assert message in result.stderr and "Usage: " in result.stderr
    assert calls == []


def test_help_prints_the_usage_and_calls_no_docker(tmp_path):
    clone, _ = checkout(tmp_path)
    result, calls = dev(tmp_path, "-h", "true", cwd=clone)

    assert result.returncode == 0
    assert result.stdout.startswith("Usage: server/tools/dev.sh [--pg]")
    assert "--gh needs gh 2.81.0 or newer" in result.stdout
    assert calls == []


def test_a_failed_build_stops_before_the_run(tmp_path):
    clone, _ = checkout(tmp_path)
    result, calls = dev(tmp_path, "true", cwd=clone, env={"STUB_BUILD_FAILS": "1"})

    assert result.returncode == 2
    assert "the build of r1-dev:" in result.stderr
    assert not any(c[0] == "run" for c in calls if isinstance(c, list))


def test_a_lock_folder_it_cannot_make_stops_before_the_run(tmp_path):
    clone, _ = checkout(tmp_path)
    (tmp_path / "file").write_text("")
    lock = tmp_path / "file" / "locks" / "load.lock"
    result, calls = dev(
        tmp_path, "--lock", "true", cwd=clone, env={"DERBYNET_LOAD_LOCK": str(lock)}
    )

    assert result.returncode == 2
    assert f"cannot make the load lock's folder {lock.parent}" in result.stderr
    assert not any(c[:2] == ["run", "--rm"] for c in calls if isinstance(c, list))


def test_a_copy_outside_git_stops_with_2(tmp_path):
    clone, _ = checkout(tmp_path)
    copy = tmp_path / "copy"
    (copy / "server").mkdir(parents=True)
    for part in ("tools", "docker", "uv.lock"):
        subprocess.run(
            ["cp", "-r", str(clone / "server" / part), str(copy / "server")],
            check=True,
        )
    result, calls = dev(
        tmp_path, "true", cwd=copy, env={"GIT_CEILING_DIRECTORIES": str(tmp_path)}
    )

    assert result.returncode == 2
    assert f"{copy} is not a git checkout" in result.stderr
    assert not any(c[0] == "run" for c in calls if isinstance(c, list))


@pytest.mark.parametrize(
    "tty,out",
    [(True, True), (False, False), (True, False), (False, True)],
    ids=["terminal", "pipe", "terminal-in-pipe-out", "pipe-in-terminal-out"],
)
def test_a_terminal_gets_a_tty_and_a_pipe_none(tmp_path, tty, out):
    """A tty only when stdin and stdout are both terminals."""
    clone, _ = checkout(tmp_path)
    terminal, pipe = os.openpty(), os.pipe()
    leader, follower = terminal
    io = {"stdin": follower if tty else pipe[0]}
    if out:
        io["stdout"] = follower
    try:
        result = subprocess.run(
            ["bash", str(clone / "server" / "tools" / "dev.sh"), "true"],
            cwd=clone,
            stderr=subprocess.PIPE,
            text=True,
            timeout=60,
            env=environment(tmp_path, {}),
            **({"stdout": subprocess.DEVNULL} | io),
        )
    finally:
        for fd in (*terminal, *pipe):
            os.close(fd)

    assert result.returncode == 0, result.stderr
    assert ("-t" in the_run(calls_of(tmp_path))) is (tty and out)


def test_a_uv_lock_with_no_playwright_stops_before_docker(tmp_path):
    clone, _ = checkout(tmp_path)
    (clone / "server" / "uv.lock").write_text('[[package]]\nname = "pillow"\n')
    result, calls = dev(tmp_path, "true", cwd=clone)

    assert result.returncode == 2
    assert "dev.sh: server/uv.lock pins no playwright version" in result.stderr
    assert not any(c[0] in ("build", "run") for c in calls if isinstance(c, list))


def test_gh_with_no_gh_on_the_host_stops_before_the_run(tmp_path):
    clone, _ = checkout(tmp_path)
    stubs(tmp_path)
    # Every program on PATH but gh, beside the docker stand-in.
    bare = tmp_path / "bare"
    bare.mkdir()
    for folder in os.environ["PATH"].split(":"):
        for path in Path(folder).glob("*") if Path(folder).is_dir() else []:
            if path.name != "gh" and not os.path.lexists(bare / path.name):
                (bare / path.name).symlink_to(path)
    (bare / "docker").unlink(missing_ok=True)
    (bare / "docker").symlink_to(tmp_path / "bin" / "docker")
    result = subprocess.run(
        ["bash", str(clone / "server" / "tools" / "dev.sh"), "--gh", "true"],
        cwd=clone,
        capture_output=True,
        text=True,
        timeout=60,
        env={**environment(tmp_path, {}), "PATH": str(bare)},
    )

    assert result.returncode == 2
    assert "dev.sh: --gh needs gh on the host" in result.stderr
    assert not any(c[:2] == ["run", "--rm"] for c in calls_of(tmp_path))


def test_a_network_it_cannot_create_stops_before_the_run(tmp_path):
    clone, _ = checkout(tmp_path)
    result, calls = dev(tmp_path, "true", cwd=clone, env={"STUB_NETWORK_FAILS": "1"})

    assert result.returncode == 2
    assert "dev.sh: cannot create the network r1-dev-" in result.stderr
    # Two #554 reviewers met docker's error naming its address pools, and
    # one retried for 75 s without knowing why (#554 retro).
    assert "names the address pools, every pool is taken" in result.stderr
    assert not any(c[0] == "run" for c in calls if isinstance(c, list))


def test_a_full_pool_runs_a_command_with_no_postgres_on_the_host_network(tmp_path):
    # #572's, #580's and #573's implementers stalled on full pools, the
    # pre-push hook's plain dev.sh among them (#573 retro).
    clone, _ = checkout(tmp_path)
    result, calls = dev(
        tmp_path, "true", cwd=clone, env={"STUB_NETWORK_FAILS": "pools"}
    )

    assert result.returncode == 0, result.stderr
    assert "fully subnetted" in result.stderr
    assert "joins the host network instead of r1-dev-" in result.stderr
    assert options(the_run(calls), "--network") == ["host"]
    assert not any(c[:2] == ["network", "rm"] for c in calls if isinstance(c, list))


@pytest.mark.parametrize("args", [["--pg"], ["-p", "8000:8000"]], ids=["pg", "publish"])
def test_a_full_pool_stops_a_run_the_host_network_cannot_carry(tmp_path, args):
    # #577's Postgres load run on `host` errored on all 4900 tests, and the
    # host network ignores -p (#577 and #573 retro).
    clone, _ = checkout(tmp_path)
    result, calls = dev(
        tmp_path, *args, "true", cwd=clone, env={"STUB_NETWORK_FAILS": "pools"}
    )

    assert result.returncode == 2
    assert "dev.sh: cannot create the network r1-dev-" in result.stderr
    assert not any(c[0] == "run" for c in calls if isinstance(c, list))


def test_a_postgres_that_does_not_start_stops_before_the_run(tmp_path):
    clone, _ = checkout(tmp_path)
    result, calls = dev(
        tmp_path, "--pg", "true", cwd=clone, env={"STUB_PG_FAILS_TO_START": "1"}
    )

    assert result.returncode == 2
    assert "dev.sh: cannot start postgres:17 as r1-dev-pg-" in result.stderr
    assert not any(c[:2] == ["run", "--rm"] for c in calls if isinstance(c, list))


# The dev-image job's wrapper lines that are no line of the README's block,
# and why.
HARNESS = "tools/dev.sh uv run pytest -v -rs -n auto -m browser"
SHIPPED_TESTS = (
    "tools/dev.sh uv run pytest -v"
    " ui/tests/test_build_css_command.py ui/tests/test_css_build.py"
)
NOT_IN_THE_README = {
    f"{HARNESS} ui/tests/browser/test_harness.py": (
        "a smoke test of the image's Chromium; the server workflow's ui job"
        " runs the whole browser suite"
    ),
    SHIPPED_TESTS: (
        "the tests of what the image ships from server/ui, which the ui job"
        " runs only on the runner, where nothing is shipped (#572 retro)"
    ),
}


def readme_block():
    """The lines of server/README.md's ```sh block under "In the dev image"."""
    text = (ROOT / "server" / "README.md").read_text()
    section = text.split("\n### In the dev image\n", 1)[1]
    return section.split("```sh\n", 1)[1].split("\n```", 1)[0].splitlines()


def test_each_readme_line_runs_through_the_wrapper_on_paths_that_exist():
    """So the block can't drift from the wrapper (#549 retro)."""
    lines = readme_block()
    assert len(lines) >= 8
    for line in lines:
        if line.startswith("(cd .. && "):
            base, words = ROOT, line.removeprefix("(cd .. && ").rstrip(")").split()
            assert words[0] == "server/tools/dev.sh", line
        else:
            base, words = ROOT / "server", line.split()
            assert words[0] == "tools/dev.sh", line
        for word in words[1:]:
            if word.startswith("-"):
                continue
            if "/" in word or word.endswith(".py"):
                assert (base / word).exists(), f"{line}: no {word}"


def test_the_dev_image_job_runs_the_readme_lines():
    job = WORKFLOW.read_text().split("\n  dev-image:\n", 1)[1]
    job = re.split(r"\n  [a-z-]+:\n", job, maxsplit=1)[0]
    ran = [
        line.strip().removeprefix("run: ")
        for line in job.splitlines()
        if "dev.sh" in line and not line.strip().startswith("#")
    ]
    assert ran
    block = readme_block()
    assert [
        line for line in ran if line not in block and line not in NOT_IN_THE_README
    ] == []


def test_it_says_whether_the_host_s_stdout_is_a_pipe(tmp_path):
    """tools/pytest-under-load.sh reads it: in the image its own stdout is
    always docker's pipe."""
    clone, _ = checkout(tmp_path)
    found = {}
    for kind in ("pipe", "file"):
        out = subprocess.PIPE if kind == "pipe" else open(tmp_path / "out", "w")
        subprocess.run(
            ["bash", str(clone / "server" / "tools" / "dev.sh"), "true"],
            cwd=clone,
            stdout=out,
            stderr=subprocess.PIPE,
            timeout=60,
            env=environment(tmp_path, {}),
        )
        found[kind] = options(the_run(calls_of(tmp_path)), "-e")
        (tmp_path / "bin" / "calls").unlink()
    assert "DEV_HOST_STDOUT=pipe" in found["pipe"]
    assert "DEV_HOST_STDOUT=file" in found["file"]
    assert "DEV_HOST_TIMEOUT=1" not in found["file"]


def test_it_says_when_a_timeout_runs_it(tmp_path):
    clone, _ = checkout(tmp_path)
    result = subprocess.run(
        ["timeout", "50", "bash", str(clone / "server" / "tools" / "dev.sh"), "true"],
        cwd=clone,
        capture_output=True,
        text=True,
        timeout=60,
        env=environment(tmp_path, {}),
    )
    assert result.returncode == 0, result.stderr
    assert "DEV_HOST_TIMEOUT=1" in options(the_run(calls_of(tmp_path)), "-e")


def test_it_says_when_a_timeout_is_a_grandparent_of_it(tmp_path):
    """A shell between `timeout` and the wrapper, as a script that runs it
    as one of several commands: the walk up the parents reaches `timeout`."""
    clone, _ = checkout(tmp_path)
    result = subprocess.run(
        [
            "timeout",
            "50",
            "bash",
            "-c",
            'bash "$1" true; :',
            "sh",
            str(clone / "server" / "tools" / "dev.sh"),
        ],
        cwd=clone,
        capture_output=True,
        text=True,
        timeout=60,
        env=environment(tmp_path, {}),
    )
    assert result.returncode == 0, result.stderr
    assert "DEV_HOST_TIMEOUT=1" in options(the_run(calls_of(tmp_path)), "-e")


def detached(calls):
    """The `--detach` run."""
    (run,) = [c for c in calls if c[:3] == ["run", "-d", "--init"]]
    return run


@pytest.mark.parametrize("status", [0, 3])
def test_network_joins_the_caller_s_network_and_leaves_it(tmp_path, status):
    """The verify skill's seed and driver reach its server by name (#552)."""
    clone, _ = checkout(tmp_path)
    result, calls = dev(
        tmp_path,
        "--network",
        "v-net",
        "--pg",
        "true",
        cwd=clone,
        env={"STUB_STATUS": str(status)},
    )

    assert result.returncode == status, result.stderr
    (pg,) = [c for c in calls if c[:2] == ["run", "-d"]]
    assert options(the_run(calls), "--network") == ["v-net"]
    assert options(pg, "--network") == ["v-net"]
    assert not any(c[0] == "network" for c in calls if isinstance(c, list))
    name = options(the_run(calls), "--name")[0]
    assert ["rm", "-f", "-v", name, options(pg, "--name")[0]] in calls


def test_network_survives_a_signal(tmp_path):
    clone, _ = checkout(tmp_path)
    proc = subprocess.Popen(
        [
            "bash",
            str(clone / "server" / "tools" / "dev.sh"),
            "--network",
            "v-net",
            "sleep",
            "30",
        ],
        cwd=clone,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        env=environment(tmp_path, {"STUB_RUN_SLEEP": "30"}),
    )
    wait_for(lambda: running(tmp_path), "the foreground run")
    proc.send_signal(signal.SIGTERM)

    assert proc.wait(timeout=30) == 143
    calls = calls_of(tmp_path)
    assert any(c[0] == "rm" for c in calls if isinstance(c, list))
    assert not any(c[0] == "network" for c in calls if isinstance(c, list))


def test_detach_starts_a_named_container_that_outlives_the_wrapper(tmp_path):
    clone, _ = checkout(tmp_path)
    result, calls = dev(
        tmp_path,
        "--network",
        "v-net",
        "--detach",
        "v-server",
        "-p",
        "127.0.0.1::8000",
        "serve",
        "now",
        cwd=clone,
    )

    assert result.returncode == 0, result.stderr
    run = detached(calls)
    assert "--rm" not in run
    assert options(run, "--name") == ["v-server"]
    assert options(run, "--network") == ["v-net"]
    assert options(run, "-p") == ["127.0.0.1::8000"]
    assert run[-2:] == ["serve", "now"]
    assert sorted(options(run, "-v")) == sorted(
        [f"{clone}:{clone}", "r1-dev-venv:/venv", "r1-dev-cache:/home/dev/.cache"]
    )
    assert f"DEV_UID={os.getuid()}" in options(run, "-e")
    assert not any(
        "v-server" in c for c in calls if isinstance(c, list) and c[0] == "rm"
    )
    assert [c for c in calls if c[:2] == ["run", "--rm"]] == []


def test_a_detached_container_docker_cannot_start_is_removed_by_its_id(tmp_path):
    """As when its -p names a port already taken: docker made it, then
    failed to start it."""
    clone, _ = checkout(tmp_path)
    result, calls = dev(
        tmp_path,
        "--network",
        "v-net",
        "--detach",
        "v-server",
        "-p",
        "127.0.0.1:8090:8000",
        "serve",
        cwd=clone,
        env={"STUB_DETACH_FAILS": "1"},
    )

    assert result.returncode == 2
    assert "docker could not start v-server" in result.stderr
    (rm,) = [c for c in calls if isinstance(c, list) and c[0] == "rm"]
    assert "cid123" in rm and "v-server" not in rm
    cidfile = options(detached(calls), "--cidfile")[0]
    assert not os.path.exists(cidfile)


def test_a_container_already_named_name_is_left_alone(tmp_path):
    """docker refuses a second container of the same name and makes none,
    so there is nothing of this call's to remove (PR #562 review, M1)."""
    clone, _ = checkout(tmp_path)
    result, calls = dev(
        tmp_path,
        "--network",
        "v-net",
        "--detach",
        "v-server",
        "serve",
        cwd=clone,
        env={"STUB_DETACH_CONFLICT": "1"},
    )

    assert result.returncode == 2
    assert not any(
        "v-server" in c or "cid123" in c
        for c in calls
        if isinstance(c, list) and c[0] == "rm"
    )


def test_label_marks_every_object_the_run_makes(tmp_path):
    """So a caller removes its own objects by label (PR #562 review, H1)."""
    clone, _ = checkout(tmp_path)
    result, calls = dev(
        tmp_path,
        "--label",
        "k=v1",
        "--pg",
        "true",
        cwd=clone,
    )

    assert result.returncode == 0, result.stderr
    (pg,) = [c for c in calls if c[:2] == ["run", "-d"]]
    assert options(the_run(calls), "--label") == ["k=v1"]
    assert options(pg, "--label") == ["k=v1"]
    (create,) = [c for c in calls if c[:2] == ["network", "create"]]
    assert options(create, "--label") == ["k=v1"]
    volumes = [c for c in calls if c[:2] == ["volume", "create"]]
    assert volumes == [
        ["volume", "create", "--label", "k=v1", name]
        for name in ("r1-dev-venv", "r1-dev-cache")
    ]

    detached_result, calls = dev(
        tmp_path,
        "--network",
        "n",
        "--label",
        "k=v2",
        "--detach",
        "s",
        "x",
        cwd=clone,
    )
    assert detached_result.returncode == 0, detached_result.stderr
    assert options(detached(calls), "--label") == ["k=v2"]


def test_no_label_creates_no_volume(tmp_path):
    clone, _ = checkout(tmp_path)
    _, calls = dev(tmp_path, "true", cwd=clone)

    assert [c for c in calls if c[:2] == ["volume", "create"]] == []
    assert "--label" not in the_run(calls)


@pytest.mark.parametrize("value", ["", "=v", "nokey"])
def test_a_label_with_no_key_or_value_is_refused(tmp_path, value):
    clone, _ = checkout(tmp_path)
    result, calls = dev(tmp_path, "--label", value, "true", cwd=clone)

    assert result.returncode == 2
    assert "--label takes KEY=VALUE" in result.stderr
    assert calls == []


def test_p_publishes_a_port_of_the_foreground_run_too(tmp_path):
    clone, _ = checkout(tmp_path)
    result, calls = dev(tmp_path, "-p", "127.0.0.1::8000", "true", cwd=clone)

    assert result.returncode == 0, result.stderr
    assert options(the_run(calls), "-p") == ["127.0.0.1::8000"]


@pytest.mark.parametrize(
    "args",
    [["--detach", "v-server"], ["--network", "v-net", "--pg", "--detach", "v-server"]],
    ids=["no-network", "pg"],
)
def test_detach_needs_network_and_takes_no_pg(tmp_path, args):
    clone, _ = checkout(tmp_path)
    result, calls = dev(tmp_path, *args, "true", cwd=clone)

    assert result.returncode == 2
    assert "--detach needs --network and takes no --pg" in result.stderr
    assert calls == []


@pytest.mark.parametrize("network", ["host", "bridge", "none"])
def test_pg_refuses_docker_s_own_networks(tmp_path, network):
    # #577's Postgres load run fell back to --network host when the pools were
    # full, and all 4900 tests errored resolving the Postgres container's name;
    # bridge and none resolve no container name either (PR #599's review).
    clone, _ = checkout(tmp_path)
    result, calls = dev(tmp_path, "--pg", "--network", network, "true", cwd=clone)

    assert result.returncode == 2
    assert f"--pg takes no --network {network}" in result.stderr
    assert calls == []


@pytest.mark.parametrize("option", ["--network", "--detach", "-p"])
@pytest.mark.parametrize("rest", [[], ["--pg", "true"]], ids=["missing", "option"])
def test_an_option_with_no_value_is_refused(tmp_path, option, rest):
    clone, _ = checkout(tmp_path)
    result, calls = dev(tmp_path, option, *rest, cwd=clone)

    assert result.returncode == 2
    assert f"{option} takes a value" in result.stderr
    assert calls == []


def test_a_volume_it_cannot_create_stops_before_the_run(tmp_path):
    clone, _ = checkout(tmp_path)
    result, calls = dev(
        tmp_path, "--label", "k=v", "true", cwd=clone, env={"STUB_VOLUME_FAILS": "1"}
    )

    assert result.returncode == 2
    assert "cannot create the volume r1-dev-venv" in result.stderr
    assert not any(c[:2] == ["run", "--rm"] for c in calls if isinstance(c, list))


def test_the_host_scripts_python_is_the_dev_image_s_base():
    """checks.sh's legacy_folder and the legacy fixtures' build.sh run their
    Python in the image the dev image is built from, by the same tag (#561)."""
    base = re.search(r"^FROM (\S+)", (CONTEXT / "Dockerfile").read_text(), re.M)[1]
    for script in (
        "server/docker/ci/checks.sh",
        "server/transfer/tests/fixtures/legacy/build.sh",
    ):
        images = set(
            re.findall(r"\b(python:\S+) python3 -I", (ROOT / script).read_text())
        )
        assert images == {base}, script
