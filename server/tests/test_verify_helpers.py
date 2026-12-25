"""The verify skill's helpers under `.claude/skills/verify/bin/` run its
Django server in a container of the dev image (#552, D146). They run here
from a copy of the skill in a scratch checkout, with a stand-in `docker` and
`server/tools/dev.sh` that record each call, so these tests read what each
helper asks Docker for and which refusals it makes. `bin/serve`, the loop
in the server's container, runs with a stand-in `uv` and `python`."""

import json
import os
import shlex
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SKILL = ROOT / ".claude" / "skills" / "verify" / "bin"

# Records each call's arguments, one a line, then a `--` line, and answers
# from STUB_ variables: `ps -a --format` lists STUB_NAMES; `ps --filter
# publish=` STUB_PUBLISHER; `ps -aq`, `volume ls -q` and `network ls -q`
# list the names in the file `objects` (lines of KIND NAME LABEL) whose
# label the `--filter label=` names, and `rm`, `volume rm` and `network rm`
# delete a name's line, unless STUB_STUCK is set; `inspect` fails with
# STUB_NO_CONTAINER and prints STUB_STATE
# or STUB_RUNNING; `port` prints STUB_PORT; `exec ... curl` prints
# STUB_CODE, or fails with STUB_CURL_FAILS or on its first
# STUB_CURL_FAILS_FIRST calls; `network create` fails with
# STUB_NETWORK_FAILS; `exec ... kill` exits
# STUB_KILL_STATUS and, with STUB_NEW_PID, writes it to STUB_PIDFILE after
# noting whether the restart file exists.
DOCKER = r"""#! /bin/bash
here=$(dirname "$0")
{ printf '%s\n' "$@"; echo --; } >> "$here/calls"
touch "$here/objects"
# `listed KIND FILTER`: the names of KIND whose label FILTER names.
listed() {
  awk -v k="$1" -v f="$2" '$1 == k && "label=" $3 == f { print $2 }' "$here/objects"
}
# `gone KIND NAME...`: deletes each NAME's line of KIND.
gone() {
  [ -z "${STUB_STUCK:-}" ] || return 0
  local kind=$1; shift
  for name in "$@"; do
    awk -v k="$kind" -v n="$name" '!($1 == k && $2 == n)' "$here/objects" > "$here/o"
    mv "$here/o" "$here/objects"
  done
}
case "$1" in
  ps)
    case "$*" in
      *publish=*) echo "${STUB_PUBLISHER:-}" | sed '/^$/d' ;;
      *-aq*) listed container "$4" ;;
      *) printf '%s\n' ${STUB_NAMES:-} ;;
    esac ;;
  volume)
    case "$2" in
      ls) listed volume "$5" ;;
      rm) shift 2; gone volume "$@" ;;
    esac ;;
  network)
    case "$2" in
      create)
        if [ -n "${STUB_NETWORK_FAILS:-}" ]; then echo "no network"; exit 1; fi ;;
      ls) listed network "$5" ;;
      rm) gone network "$3" ;;
    esac ;;
  images) printf '%s\n' ${STUB_IMAGES:-} ;;
  rm) shift 3; gone container "$@" ;;
  inspect)
    [ -z "${STUB_NO_CONTAINER:-}" ] || exit 1
    case "$*" in
      *State.Running*) echo "${STUB_RUNNING:-true}" ;;
      *) echo "${STUB_STATE:-running verify-v1-dev:abc}" ;;
    esac ;;
  port)
    # With STUB_PORT_AFTER_DEV, no port is published before dev.sh has run.
    [ -z "${STUB_PORT_AFTER_DEV:-}" ] || grep -qx dev.sh "$here/calls" || exit 1
    echo "${STUB_PORT:-127.0.0.1:8090}" ;;
  exec)
    case "$3" in
      curl)
        [ -z "${STUB_CURL_FAILS:-}" ] || { printf '000 '; exit 7; }
        n=$(($(cat "$here/curls" 2>/dev/null || echo 0) + 1))
        echo "$n" > "$here/curls"
        [ "$n" -gt "${STUB_CURL_FAILS_FIRST:-0}" ] || { printf '000 '; exit 7; }
        case "$*" in
          *app.css*) printf '%s' "${STUB_CSS:-200 }" ;;
          *) printf '%s' "${STUB_CODE:-302 http://127.0.0.1:8000/}" ;;
        esac ;;
      kill)
        [ -e "$STUB_RESTART_FILE" ] && echo restart-file >> "$here/calls"
        [ -z "${STUB_NEW_PID:-}" ] || echo "$STUB_NEW_PID" > "$STUB_PIDFILE"
        exit "${STUB_KILL_STATUS:-0}" ;;
    esac ;;
esac
exit 0
"""

# server/tools/dev.sh: records its arguments as one call, prefixed `dev.sh`,
# and exits STUB_DEV_STATUS.
DEV = r"""#! /bin/bash
{ echo dev.sh; printf '%s\n' "$@"; echo --; } >> "$STUB_CALLS"
exit "${STUB_DEV_STATUS:-0}"
"""


@pytest.fixture
def repo(tmp_path):
    """A git checkout holding the skill's helpers and a stand-in dev.sh."""
    repo = tmp_path / "repo"
    shutil.copytree(SKILL, repo / ".claude" / "skills" / "verify" / "bin")
    (repo / "server" / "tools").mkdir(parents=True)
    (repo / "server" / "tools" / "dev.sh").write_text(DEV)
    (repo / "server" / "tools" / "dev.sh").chmod(0o755)
    (repo / ".gitignore").write_text(".claude/verify-evidence/\nserver/var/\n")
    for argv in (
        ["init", "-q", "-b", "main"],
        ["add", "."],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", "x"],
    ):
        subprocess.run(["git", "-C", str(repo), *argv], check=True, capture_output=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(DOCKER)
    (bin_dir / "docker").chmod(0o755)
    return repo.resolve()


def state(repo):
    return repo / "server" / "var" / "verify-v1"


def helper(repo, name, *args, env=None):
    """Runs bin/NAME for run v1 of the django server: its result and calls."""
    bin_dir = repo.parent / "bin"
    full = {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(repo.parent),
        "VERIFY_RUN": "v1",
        "VERIFY_SERVER": "django",
        "VERIFY_WAIT": "2",
        "STUB_CALLS": str(bin_dir / "calls"),
        "STUB_PIDFILE": str(state(repo) / "runserver.pid"),
        "STUB_RESTART_FILE": str(state(repo) / "restart"),
        **(env or {}),
    }
    result = subprocess.run(
        ["bash", str(repo / ".claude" / "skills" / "verify" / "bin" / name), *args],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=60,
        env=full,
    )
    return result, calls_of(repo)


def calls_of(repo):
    path = repo.parent / "bin" / "calls"
    found, current = [], []
    for line in path.read_text().splitlines() if path.exists() else []:
        if line == "--":
            found.append(current)
            current = []
        elif line == "restart-file":
            found.append(line)
        else:
            current.append(line)
    return found


def dev_calls(calls):
    return [c[1:] for c in calls if c[0] == "dev.sh"]


def docker_calls(calls, *start):
    return [c for c in calls if c[: len(start)] == list(start)]


# --- env.sh and launch


@pytest.mark.parametrize("run", ["V1", "a_b", "-x"])
def test_a_run_name_a_host_header_cannot_carry_is_refused(repo, run):
    result, calls = helper(repo, "launch", env={"VERIFY_RUN": run})

    assert result.returncode == 2
    assert "VERIFY_RUN takes lower-case letters, digits and -" in result.stderr
    assert calls == []


def test_a_docker_picked_port_is_refused_for_php(repo):
    result, calls = helper(
        repo, "launch", env={"VERIFY_SERVER": "php", "VERIFY_PORT": "0"}
    )

    assert result.returncode == 2
    assert "VERIFY_PORT=0 applies to VERIFY_SERVER=django" in result.stderr
    assert calls == []


def test_launch_refuses_a_container_the_run_already_has(repo):
    result, calls = helper(repo, "launch", env={"STUB_NAMES": "other verify-v1-server"})

    assert result.returncode == 1
    assert "verify-v1-server already exists; run bin/cleanup first" in result.stderr
    assert dev_calls(calls) == [] and docker_calls(calls, "network") == []


def test_launch_refuses_an_explicit_port_another_container_publishes(repo):
    result, calls = helper(repo, "launch", env={"STUB_PUBLISHER": "verify-v2-server"})

    assert result.returncode == 1
    assert (
        "port 8090 is published by verify-v2-server; set VERIFY_PORT, "
        "or VERIFY_PORT=0 to let Docker pick"
    ) in result.stderr
    assert ["ps", "--filter", "publish=8090", "--format", "{{.Names}}"] in calls
    assert dev_calls(calls) == [] and docker_calls(calls, "network") == []


def test_launch_refuses_a_database_a_run_left(repo):
    (state(repo) / "data").mkdir(parents=True)
    result, calls = helper(repo, "launch")

    assert result.returncode == 1
    assert "exists; run bin/cleanup first" in result.stderr
    assert dev_calls(calls) == []


def test_launch_starts_the_server_detached_on_the_run_s_network(repo):
    began = time.monotonic()
    result, calls = helper(repo, "launch", env={"VERIFY_WAIT": "30"})

    assert result.returncode == 0, result.stderr
    # It stops waiting once the server answers.
    assert time.monotonic() - began < 10
    assert ["network", "create", "--label", V1, "verify-v1-net"] in calls
    serve = str(repo / ".claude" / "skills" / "verify" / "bin" / "serve")
    assert dev_calls(calls) == [
        [
            "--network",
            "verify-v1-net",
            "--label",
            "derbynet.verify.run=v1",
            "-e",
            "VERIFY_RUN=v1",
            "-e",
            "VERIFY_SERVER=django",
            "--detach",
            "verify-v1-server",
            "-p",
            "127.0.0.1:8090:8000",
            serve,
        ]
    ]
    assert (state(repo) / "data").is_dir() and (state(repo) / "config").is_dir()
    assert "doctor: ok" in result.stdout
    assert result.stdout.splitlines()[-1] == "ready http://127.0.0.1:8090"


def test_launch_with_port_0_lets_docker_pick_and_prints_it(repo):
    result, calls = helper(
        repo,
        "launch",
        env={
            "VERIFY_PORT": "0",
            "STUB_PORT": "127.0.0.1:33194",
            "STUB_PORT_AFTER_DEV": "1",
        },
    )

    assert result.returncode == 0, result.stderr
    (dev,) = dev_calls(calls)
    assert dev[dev.index("-p") + 1] == "127.0.0.1::8000"
    assert not any("publish=" in " ".join(c) for c in docker_calls(calls, "ps"))
    assert result.stdout.splitlines()[-1] == "ready http://127.0.0.1:33194"


def test_launch_says_what_to_do_when_docker_cannot_start_the_server(repo):
    result, _ = helper(repo, "launch", env={"STUB_DEV_STATUS": "2"})

    assert result.returncode == 1
    assert (
        "the server did not start on 127.0.0.1:8090:8000; run bin/cleanup"
        in result.stderr
    )


def test_launch_stops_waiting_once_the_server_s_container_stops(repo):
    began = time.monotonic()
    result, _ = helper(
        repo,
        "launch",
        env={"VERIFY_WAIT": "30", "STUB_RUNNING": "false", "STUB_CURL_FAILS": "1"},
    )

    assert result.returncode == 1
    assert time.monotonic() - began < 15
    assert "doctor: FAIL" in result.stdout


def test_launch_gives_up_after_the_wait(repo):
    began = time.monotonic()
    result, _ = helper(repo, "launch", env={"STUB_CURL_FAILS": "1"})

    assert result.returncode == 1
    assert time.monotonic() - began >= 2
    assert "doctor: FAIL" in result.stdout


@pytest.mark.parametrize(
    "tools, kind, base",
    [
        ("1", "django", "http://verify-v1-server:8000"),
        ("", "django", "http://127.0.0.1:8090"),
        ("1", "php", "http://127.0.0.1:8090"),
    ],
)
def test_the_image_reaches_the_django_server_by_its_name(repo, tools, kind, base):
    env_sh = repo / ".claude" / "skills" / "verify" / "bin" / "env.sh"
    result = subprocess.run(
        ["bash", "-c", f'source "{env_sh}"; echo "$BASE"'],
        capture_output=True,
        text=True,
        timeout=30,
        env={
            **os.environ,
            "VERIFY_RUN": "v1",
            "VERIFY_SERVER": kind,
            "DERBYNET_DEV_TOOLS": tools,
        },
    )

    assert result.stdout.strip() == base


# --- doctor


def test_doctor_fails_with_no_container(repo):
    result, _ = helper(repo, "doctor", env={"STUB_NO_CONTAINER": "1"})

    assert result.returncode == 1
    assert "FAIL no container verify-v1-server" in result.stdout


def test_doctor_fails_on_a_stopped_container(repo):
    result, _ = helper(repo, "doctor", env={"STUB_STATE": "exited verify-v1-dev:abc"})

    assert result.returncode == 1
    assert result.stdout.splitlines()[-1] == "doctor: FAIL"


def test_doctor_refuses_a_port_another_run_s_container_publishes(repo):
    result, calls = helper(
        repo,
        "doctor",
        env={"VERIFY_PORT": "8091", "STUB_PUBLISHER": "verify-v2-server"},
    )

    assert result.returncode == 1
    assert "FAIL port 8091 is not this container's; verify-v2-server publishes it" in (
        result.stdout
    )
    assert ["port", "verify-v1-server", "8000/tcp"] in calls


@pytest.mark.parametrize(
    "env", [{"STUB_CSS": "404 "}, {"STUB_CODE": "500 "}], ids=["css", "index"]
)
def test_doctor_fails_on_a_page_that_does_not_answer(repo, env):
    result, _ = helper(repo, "doctor", env=env)

    assert result.returncode == 1
    assert result.stdout.splitlines()[-1] == "doctor: FAIL"


def test_doctor_asks_the_server_in_its_container(repo):
    result, calls = helper(repo, "doctor")

    assert result.returncode == 0, result.stdout
    curls = docker_calls(calls, "exec", "verify-v1-server", "curl")
    assert [c[-1] for c in curls] == [
        "http://127.0.0.1:8000/static/ui/app.css",
        "http://127.0.0.1:8000/index.php",
    ]
    assert "doctor: ok" in result.stdout


# --- restart


def pid(repo, value):
    state(repo).mkdir(parents=True, exist_ok=True)
    (state(repo) / "runserver.pid").write_text(f"{value}\n")


def test_restart_refuses_a_run_with_no_server(repo):
    result, calls = helper(repo, "restart")

    assert result.returncode == 1
    assert "runserver.pid; run bin/launch" in result.stderr
    assert calls == []


def test_restart_asks_serve_to_start_runserver_again(repo):
    pid(repo, 41)
    result, calls = helper(repo, "restart", env={"STUB_NEW_PID": "42"})

    assert result.returncode == 0, result.stderr
    # The request is written before runserver is stopped.
    assert (
        calls.index("restart-file")
        == calls.index(["exec", "verify-v1-server", "kill", "41"]) + 1
    )
    assert docker_calls(calls, "restart") == [] and docker_calls(calls, "stop") == []
    assert result.stdout.splitlines()[-1] == "ready http://127.0.0.1:8090"


def test_restart_says_when_it_cannot_stop_runserver(repo):
    pid(repo, 41)
    result, calls = helper(repo, "restart", env={"STUB_KILL_STATUS": "1"})

    assert result.returncode == 1
    assert "cannot stop runserver 41 in verify-v1-server" in result.stderr
    # serve would take a request left behind for the next crash's restart.
    assert not (state(repo) / "restart").exists()
    assert docker_calls(calls, "exec", "verify-v1-server", "curl") == []


def test_restart_fails_when_no_new_runserver_comes(repo):
    pid(repo, 41)
    result, _ = helper(repo, "restart")

    assert result.returncode == 1
    assert "runserver 41 did not restart in 2 s" in result.stderr


def test_restart_applies_to_django_only(repo):
    result, calls = helper(repo, "restart", env={"VERIFY_SERVER": "php"})

    assert result.returncode == 2
    assert calls == []


# --- cleanup


V1 = "derbynet.verify.run=v1"
# Run v1-2's objects share v1's name prefix, `verify-v1-`.
OBJECTS = f"""container verify-v1-server {V1}
container verify-v1-dev-123 {V1}
volume verify-v1-dev-cache {V1}
network verify-v1-net {V1}
container verify-v1-2-server derbynet.verify.run=v1-2
volume verify-v1-2-dev-cache derbynet.verify.run=v1-2
network verify-v1-2-net derbynet.verify.run=v1-2
"""


def objects(repo, text=OBJECTS):
    (repo.parent / "bin" / "objects").write_text(text)


def test_cleanup_removes_every_object_of_the_run_and_its_database(repo):
    pid(repo, 41)
    objects(repo)
    result, calls = helper(repo, "cleanup", env={"STUB_IMAGES": "verify-v1-dev:abc"})

    assert result.returncode == 0, result.stderr
    assert ["rm", "-f", "-v", "verify-v1-server", "verify-v1-dev-123"] in calls
    assert ["network", "rm", "verify-v1-net"] in calls
    assert ["volume", "rm", "verify-v1-dev-cache"] in calls
    assert ["rmi", "verify-v1-dev:abc"] in calls
    assert not state(repo).exists()
    assert "cleaned verify-v1" in result.stdout


def test_cleanup_leaves_another_run_whose_names_share_the_prefix(repo):
    """Run v1-2's objects are named verify-v1-2-*, which a `^verify-v1-`
    filter matched (PR #562 review, H1)."""
    objects(repo)
    result, _ = helper(repo, "cleanup")

    assert result.returncode == 0, result.stderr
    left = (repo.parent / "bin" / "objects").read_text().splitlines()
    assert left == [line for line in OBJECTS.splitlines() if "v1-2" in line]


def test_cleanup_fails_naming_what_is_left(repo):
    pid(repo, 41)
    objects(repo, f"container c1 {V1}\nnetwork stuck-net {V1}\n")
    result, _ = helper(repo, "cleanup", env={"STUB_STUCK": "1"})

    assert result.returncode == 1
    assert (
        "FAIL left by verify-v1: c1 stuck-net; run bin/cleanup again" in result.stderr
    )


@pytest.mark.parametrize(
    "listing", ["ps -aq", "volume ls", "network ls", "images --format"]
)
def test_cleanup_fails_when_docker_does_not_list_a_kind(repo, listing):
    """A listing that failed read as nothing left, and the cleanup said it
    had cleaned (#833 retro)."""
    pid(repo, 41)
    docker = repo.parent / "bin" / "docker"
    first, rest = docker.read_text().split("\n", 1)
    docker.write_text(f'{first}\n[ "$1 $2" != "{listing}" ] || exit 1\n{rest}')
    result, _ = helper(repo, "cleanup")

    assert result.returncode == 1, result.stdout
    assert "FAIL docker did not list what verify-v1 left" in result.stderr
    assert "cleaned" not in result.stdout


def test_cleanup_turns_off_the_serve_it_started(repo):
    started(repo, 443, both(OTHERS, web(443, BASE)))
    result, _ = helper(repo, "cleanup", env={"VERIFY_SUDO": "env"})

    assert result.returncode == 0, result.stderr
    assert "stopped tailscale serve for https://h.ts.net" in result.stdout
    assert left_served(repo) == OTHERS
    assert not state(repo).exists()


def test_cleanup_keeps_the_serve_record_when_serve_stays_on(repo):
    started(repo, 443, web(443, BASE))
    pid(repo, 41)
    result, _ = helper(
        repo,
        "cleanup",
        env={"VERIFY_SUDO": "env", "STUB_SERVE_FAILS": "--https=443"},
    )

    assert result.returncode == 1
    assert "FAIL tailscale serve for https://h.ts.net is still on" in result.stderr
    assert sorted(p.name for p in state(repo).iterdir()) == ["phone-serve"]


def test_cleanup_turns_the_serve_off_once_the_server_is_gone(repo):
    """Docker names the port of a VERIFY_PORT=0 run no more by then."""
    started(repo, 443, web(443, BASE))
    result, _ = helper(
        repo,
        "cleanup",
        env={"VERIFY_SUDO": "env", "VERIFY_PORT": "0", "STUB_PORT_AFTER_DEV": "1"},
    )

    assert result.returncode == 0, result.stderr
    assert left_served(repo) == {}


@pytest.mark.parametrize("port", [443, 80])
@pytest.mark.parametrize(
    "served, what",
    [
        (lambda port: web(port, "http://127.0.0.1:9999"), "/ http://127.0.0.1:9999"),
        # Another run of the verify skill, which took the port since.
        (lambda port: web(port, "http://127.0.0.1:8091"), "/ http://127.0.0.1:8091"),
        (lambda port: tcp(port), '{"TCPForward": "127.0.0.1:22"}'),
        # Not the serve this run started, which --bg keeps out of Foreground.
        (
            lambda port: {"Foreground": {"a1": web(port, BASE)}},
            "/ http://127.0.0.1:8090",
        ),
    ],
    ids=["program", "run", "tcp", "foreground"],
)
def test_cleanup_leaves_a_serve_the_run_did_not_start(repo, port, served, what):
    """A record tells only what this run once started there."""
    config = served(port)
    started(repo, port, config)
    result, calls = helper(repo, "cleanup", env={"VERIFY_SUDO": "env"})

    assert result.returncode == 0, result.stderr
    assert f"left port {port} alone" in result.stdout
    assert what in result.stdout
    assert "stopped" not in result.stdout
    assert serves(calls) == []
    assert left_served(repo) == config
    assert not state(repo).exists()


def test_cleanup_drops_the_record_of_a_port_it_left_alone(repo):
    """Also when the run's other serve stays on, whose record the next cleanup
    needs."""
    started(repo, 443, both(web(443, "http://127.0.0.1:9999"), web(80, BASE)))
    record(repo, 80)
    result, _ = helper(
        repo,
        "cleanup",
        env={"VERIFY_SUDO": "env", "STUB_SERVE_FAILS": "--http=80"},
    )

    assert result.returncode == 1
    assert "left port 443 alone" in result.stdout
    assert sorted(p.name for p in state(repo).iterdir()) == ["phone-serve-http"]


def test_cleanup_leaves_another_program_s_path_on_the_run_s_port(repo):
    shared = web(443, BASE)
    shared["Web"]["h.ts.net:443"]["Handlers"]["/x"] = {"Proxy": "http://127.0.0.1:9999"}
    started(repo, 443, shared)
    result, _ = helper(repo, "cleanup", env={"VERIFY_SUDO": "env"})

    assert result.returncode == 0, result.stderr
    assert left_served(repo)["Web"]["h.ts.net:443"]["Handlers"] == {
        "/x": {"Proxy": "http://127.0.0.1:9999"}
    }
    assert not state(repo).exists()


def test_cleanup_says_when_the_serve_was_off_already(repo):
    started(repo, 443, OTHERS)
    result, calls = helper(repo, "cleanup", env={"VERIFY_SUDO": "false"})

    assert result.returncode == 0, result.stderr
    assert "tailscale serve for https://h.ts.net was off already" in result.stdout
    assert serves(calls) == []
    assert not state(repo).exists()


@pytest.mark.parametrize(
    "served, sudo",
    [("error: not running", "env"), (None, "false")],
    ids=["no-status", "no-password"],
)
def test_cleanup_keeps_the_record_of_a_serve_it_cannot_check(repo, served, sudo):
    started(repo, 443, served or web(443, BASE))
    result, calls = helper(repo, "cleanup", env={"VERIFY_SUDO": sudo})

    assert result.returncode == 1
    assert "FAIL tailscale serve for https://h.ts.net may be on" in result.stderr
    assert serves(calls) == []
    assert (state(repo) / "phone-serve").exists()


def test_cleanup_keeps_the_record_when_it_cannot_check_the_end(repo):
    """The `off` worked, and the status broke after it."""
    started(repo, 443, web(443, BASE))
    script = (
        """"$@"; [[ "$*" != *off ]] || echo "error: not running" > "$here/served\""""
    )
    result, _ = helper(repo, "cleanup", env={"VERIFY_SUDO": sudo_that(repo, script)})

    assert result.returncode == 1
    assert "FAIL tailscale serve for https://h.ts.net may be on" in result.stderr
    assert "stopped" not in result.stdout
    assert (state(repo) / "phone-serve").exists()


def test_cleanup_leaves_a_serve_that_came_while_sudo_asked(repo):
    started(repo, 443, web(443, BASE))
    taken = web(443, "http://127.0.0.1:9999")
    result, calls = helper(
        repo, "cleanup", env={"VERIFY_SUDO": prompting_sudo(repo, taken)}
    )

    assert result.returncode == 0, result.stderr
    assert "left port 443 alone" in result.stdout
    assert serves(calls) == []
    assert left_served(repo) == taken


# --- phone: tailscale serve for a real phone, over HTTPS and, on request, HTTP

# A stand-in `tailscale`, `curl` and `ss`; `tailscale` and `curl` record each
# call as docker's stub does. `status --json` names the machine h.ts.net.
# `serve status` prints the file `served` with --json, and text without it, and
# exits STUB_STATUS_FAILS. `serve` changes that file as v1.106.6 does
# (`removeWebServe` in its serve_v2.go: `off` takes the path of --set-path away,
# or every path of the port without one, and fails when there is none), or
# fails for an option STUB_SERVE_FAILS names. `curl` answers as this run's
# server, or as STUB_BASE, STUB_HTTPS and STUB_HTTP say for the server's own
# address and its https and http tailnet addresses: `down` gives no answer,
# `cut` breaks off after the code, `other` is another server's page, `no-css`
# lacks the stylesheet, `empty` answers with an empty file, and a number is the
# code of every answer. `ss` prints STUB_SS as `ss -ltn` does: without -n ports
# have names, without -t a column comes first, and without -l none listens.
TAILSCALE = r"""#! /usr/bin/env python3
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
with open(os.environ["STUB_CALLS"], "a") as calls:
    print("tailscale", *args, "--", sep="\n", file=calls)
if args == ["status", "--json"]:
    print('{"Self": {"DNSName": "h.ts.net."}}')
    sys.exit()
file = Path(__file__).with_name("served")
text = file.read_text().strip()
if args == ["serve", "status", "--json"]:
    print(text)
    sys.exit(int(os.environ.get("STUB_STATUS_FAILS", "0")))
config = {} if text == "No serve config" else json.loads(text) or {}
web = config.setdefault("Web", {})
tcp = config.setdefault("TCP", {})
if args == ["serve", "status"]:
    for host, server in web.items():
        print(f"https://{host} (tailnet only)")
        for path, handler in server["Handlers"].items():
            print(f"|-- {path} proxy {handler.get('Proxy')}")
    sys.exit()
option = next(arg for arg in args if arg.startswith("--http"))
if option in os.environ.get("STUB_SERVE_FAILS", "").split():
    sys.exit(f"error: no {option}")
scheme, port = option[2:].split("=")
host = f"h.ts.net:{port}"
if args[-1] == "off":
    handlers = web.get(host, {}).get("Handlers", {})
    paths = [a.partition("=")[2] for a in args if a.startswith("--set-path=")]
    paths = paths or list(handlers)
    if not paths or not handlers.keys() >= set(paths):
        sys.exit("error: failed to remove web serve: handler does not exist")
    for path in paths:
        del handlers[path]
    if not handlers:
        del web[host], tcp[port]
else:
    tcp[port] = {scheme.upper(): True}
    handlers = web.setdefault(host, {}).setdefault("Handlers", {})
    handlers["/"] = {"Proxy": args[-1]}
file.write_text(json.dumps({key: value for key, value in config.items() if value}))
"""
CURL = r"""#! /bin/bash
{ echo curl; printf '%s\n' "$@"; echo --; } >> "$STUB_CALLS"
url=${!#} out=$(printf '%s\n' "$@" | sed -n '/^-o$/{n;p}')
case "$url" in
  http://127.0.0.1:*) as=${STUB_BASE:-} ;;
  https://h.ts.net/*) as=${STUB_HTTPS:-} ;;
  http://h.ts.net/*) as=${STUB_HTTP:-} ;;
esac
code=200 body="this run's $url"
case "$url" in */static/ui/app.css) body="this run's css" ;; esac
case "$as" in
  down) echo "curl: (7) refused" >&2; printf 000; exit 7 ;;
  cut) echo "curl: (18) cut off" >&2; printf 200; exit 18 ;;
  other) body="another server's page" ;;
  no-css) case "$url" in *app.css) code=404 body="not found" ;; esac ;;
  empty) : > "$out"; printf 200; exit 0 ;;
  ?*) code=$as ;;
esac
echo "$body" > "$out"
printf '%s' "$code"
"""
SS = r"""#! /bin/bash
lines=${STUB_SS:-}
[[ $1 = *n* ]] || lines=$(sed -e 's/:443 /:https /' -e 's/:80 /:http /' <<<"$lines")
[[ $1 = *t* ]] || lines=$(sed 's/^/tcp /' <<<"$lines")
[[ $1 = *l* ]] || lines=
printf 'State Recv-Q Send-Q Local Address:Port Peer Address:Port\n%s\n' "$lines"
"""
BASE = "http://127.0.0.1:8090"


def web(port, target):
    """A serve of TARGET on PORT, as `tailscale serve status --json` lists it."""
    return {
        "TCP": {str(port): {"HTTPS": True}},
        "Web": {f"h.ts.net:{port}": {"Handlers": {"/": {"Proxy": target}}}},
    }


def both(*configs):
    return {
        key: {k: v for config in configs for k, v in config[key].items()}
        for key in ("TCP", "Web")
    }


# Serves of other programs, in the shape #821 recorded.
OTHERS = both(
    web(8443, "http://127.0.0.1:9001"),
    web(8444, "http://127.0.0.1:9002"),
)


# bin/doctor and bin/restart, which bin/phone runs, are stood in for.
STEP = '#! /bin/bash\n{ echo %s; echo --; } >> "$STUB_CALLS"\n'


def now_served(repo, served):
    """What `tailscale serve status` prints from now on: text, or a config."""
    text = served if isinstance(served, str) else json.dumps(served, indent=2)
    (repo.parent / "bin" / "served").write_text(text + "\n")


def left_served(repo):
    """The serves the stand-in `tailscale` has now."""
    return json.loads((repo.parent / "bin" / "served").read_text())


def stand_ins(repo, served):
    bin_dir = repo.parent / "bin"
    for name, text in (("tailscale", TAILSCALE), ("curl", CURL), ("ss", SS)):
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    now_served(repo, served)
    state(repo).mkdir(parents=True, exist_ok=True)


def record(repo, port, target=BASE):
    """The record bin/phone keeps of the serve it started on PORT."""
    name, scheme = {443: ("phone-serve", "https"), 80: ("phone-serve-http", "http")}[
        port
    ]
    state(repo).mkdir(parents=True, exist_ok=True)
    (state(repo) / name).write_text(f"{scheme}://h.ts.net {target}\n")


def started(repo, port, served):
    """A run that once started a serve on PORT, with SERVED on now."""
    stand_ins(repo, served)
    record(repo, port)


def sudo_that(repo, script):
    """A stand-in `sudo` that runs SCRIPT, with its command in "$@"."""
    path = repo.parent / "bin" / "sudo"
    path.write_text(f'#! /bin/bash\nhere=$(dirname "$0")\n{script}\n')
    path.chmod(0o755)
    return str(path)


def prompting_sudo(repo, taken):
    """Asks for a password once for each parent process, as sudoers says of
    timestamp_type with no terminal, and TAKEN is served by the time it has
    it."""
    return sudo_that(
        repo,
        f"""[ -e "$here/asked-$PPID" ] || {{
  touch "$here/asked-$PPID"
  echo '{json.dumps(taken)}' > "$here/served"
}}
exec "$@\"""",
    )


def phone(repo, env=None, served="No serve config", doctor="", restart=""):
    """Runs bin/phone; DOCTOR and RESTART are lines its stand-in bin/doctor and
    bin/restart run too."""
    stand_ins(repo, served)
    for name, line in (("doctor", doctor), ("restart", restart)):
        path = repo / ".claude" / "skills" / "verify" / "bin" / name
        path.write_text(STEP % name + line)
    return helper(repo, "phone", env={"VERIFY_SUDO": "env", **(env or {})})


def serves(calls):
    return [
        c[2:] for c in calls if c[:2] == ["tailscale", "serve"] and c[2] != "status"
    ]


def curled(calls):
    return [c[-1] for c in calls if c[0] == "curl"]


def test_phone_serves_https_only_unless_asked(repo):
    result, calls = phone(repo)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["phone https://h.ts.net/"]
    assert serves(calls) == [["--bg", "--https=443", "http://127.0.0.1:8090"]]
    assert (state(repo) / "phone-origin").read_text() == "https://h.ts.net\n"
    assert not (state(repo) / "phone-serve-http").exists()


def test_the_sudo_command_may_carry_options(repo):
    """A desktop's root command can be `sudo -A` (#812 retro)."""
    sudo = {"VERIFY_SUDO": "env STUB_SUDO=1"}
    result, calls = phone(repo, env={"VERIFY_PHONE_HTTP": "1", **sudo})

    assert result.returncode == 0, result.stderr
    assert len(serves(calls)) == 2
    (repo.parent / "bin" / "calls").write_text("")
    result, calls = helper(repo, "cleanup", env=sudo)

    assert result.returncode == 0, result.stderr
    assert serves(calls) == [
        ["--https=443", "--set-path=/", "off"],
        ["--http=80", "--set-path=/", "off"],
    ]


def test_phone_serves_plain_http_too_when_asked(repo):
    result, calls = phone(repo, env={"VERIFY_PHONE_HTTP": "1"})

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "phone https://h.ts.net/",
        "phone-http http://h.ts.net/",
    ]
    assert serves(calls) == [
        ["--bg", "--https=443", "http://127.0.0.1:8090"],
        ["--bg", "--http=80", "http://127.0.0.1:8090"],
    ]
    # Django trusts both origins, so a login posted over either passes CSRF.
    assert (state(repo) / "phone-origin").read_text() == (
        "https://h.ts.net,http://h.ts.net\n"
    )
    assert "http://h.ts.net/static/ui/app.css" in curled(calls)
    # The first answer waits for the serve's certificate.
    asked = [c for c in calls if c[0] == "curl"]
    assert {c[c.index("--max-time") + 1] for c in asked} == {"60"}


def test_phone_adds_plain_http_to_the_serve_it_started(repo):
    record(repo, 443)
    result, calls = phone(
        repo,
        env={"VERIFY_PHONE_HTTP": "1"},
        served=both(OTHERS, web(443, BASE)),
    )

    assert result.returncode == 0, result.stderr
    assert serves(calls) == [["--bg", "--http=80", "http://127.0.0.1:8090"]]


def test_phone_starts_nothing_when_the_run_serves_both_ports(repo):
    record(repo, 443)
    record(repo, 80)
    result, calls = phone(
        repo,
        # A password asked for here would fail the run.
        env={"VERIFY_PHONE_HTTP": "1", "VERIFY_SUDO": "false"},
        served=both(web(443, BASE), web(80, BASE)),
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "phone https://h.ts.net/",
        "phone-http http://h.ts.net/",
    ]
    assert serves(calls) == []


# Where a server whose port Docker picks was before a `docker restart`, which
# gives it another port.
MOVED = "http://127.0.0.1:32768"


def test_phone_serves_anew_a_server_that_docker_moved(repo):
    record(repo, 443, MOVED)
    result, calls = phone(repo, served=web(443, MOVED))

    assert result.returncode == 0, result.stderr
    assert serves(calls) == [HTTPS_ON]
    assert left_served(repo) == web(443, BASE)

    # The old address is no longer this run's: another run may have it now.
    now_served(repo, web(443, MOVED))
    cleaned, _ = helper(repo, "cleanup", env={"VERIFY_SUDO": "env"})
    assert cleaned.returncode == 0, cleaned.stderr
    assert left_served(repo) == web(443, MOVED)


# How the start of a moved server's serve can end, as a stand-in `sudo` and
# what else phone runs with.
CUT_SHORT = pytest.mark.parametrize(
    "script, env",
    [
        ('exec "$@"', {"STUB_SERVE_FAILS": "--https=443"}),
        ('[ "$1" = true ] || { kill -KILL "$PPID"; exit 1; }', {}),
        ('"$@"; [ "$1" = true ] || kill -KILL "$PPID"', {}),
    ],
    ids=["fails", "killed-before", "killed-after"],
)


def cut_short(repo, script, env):
    record(repo, 443, MOVED)
    result, _ = phone(
        repo,
        env={**env, "VERIFY_SUDO": sudo_that(repo, script)},
        served=both(OTHERS, web(443, MOVED)),
    )
    assert result.returncode != 0


@CUT_SHORT
def test_cleanup_knows_a_moved_server_s_serve_after_a_start_cut_short(
    repo, script, env
):
    cut_short(repo, script, env)
    result, _ = helper(repo, "cleanup", env={"VERIFY_SUDO": "env"})

    assert result.returncode == 0, result.stderr
    said = result.stdout.splitlines()
    assert said[0] == "stopped tailscale serve for https://h.ts.net"
    assert said[1].startswith("cleaned verify-v1 ")
    assert left_served(repo) == OTHERS


@CUT_SHORT
def test_phone_knows_a_moved_server_s_serve_after_a_start_cut_short(repo, script, env):
    cut_short(repo, script, env)
    result, _ = phone(repo, served=left_served(repo))

    assert result.returncode == 0, result.stderr
    assert left_served(repo) == both(OTHERS, web(443, BASE))


HTTPS_ON = ["--bg", "--https=443", BASE]
HTTP_ON = ["--bg", "--http=80", BASE]
ASKS_HTTP = {"VERIFY_PHONE_HTTP": "1"}


@pytest.mark.parametrize(
    "env, lines, started",
    [
        ({}, ["phone https://h.ts.net/"], [HTTPS_ON]),
        (
            ASKS_HTTP,
            ["phone https://h.ts.net/", "phone-http http://h.ts.net/"],
            [HTTPS_ON, HTTP_ON],
        ),
    ],
    ids=["https", "http-too"],
)
def test_phone_starts_beside_the_serves_of_other_programs(repo, env, lines, started):
    result, calls = phone(repo, env=env, served=OTHERS)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == lines
    assert serves(calls) == started
    assert "8443" not in str(calls)
    assert "8444" not in str(calls)


@pytest.mark.parametrize("status", ["{}", "null", "No serve config"])
def test_phone_reads_an_empty_status_as_nothing_served(repo, status):
    result, calls = phone(repo, served=status)

    assert result.returncode == 0, result.stderr
    assert serves(calls) == [HTTPS_ON]


def tcp(port):
    return {"TCP": {str(port): {"TCPForward": "127.0.0.1:22"}}}


@pytest.mark.parametrize(
    "served, port, what",
    [
        (web(443, "http://127.0.0.1:9999"), 443, "/ http://127.0.0.1:9999"),
        (web(80, "http://127.0.0.1:9999"), 80, "/ http://127.0.0.1:9999"),
        # This run's own server, with no record that this run serves it.
        (web(443, BASE), 443, f"/ {BASE}"),
        (tcp(443), 443, '{"TCPForward": "127.0.0.1:22"}'),
        ({"Web": web(443, "http://127.0.0.1:9999")["Web"]}, 443, "9999"),
        ({"Web": {"h.ts.net:443": {"Handlers": {}}}}, 443, "nothing"),
        (
            {"Foreground": {"a1": web(443, "http://127.0.0.1:9999")}},
            443,
            "/ http://127.0.0.1:9999",
        ),
        (
            {**OTHERS, "Foreground": {"a1": tcp(80)}},
            80,
            '{"TCPForward": "127.0.0.1:22"}',
        ),
        (
            {"Web": {"h.ts.net:443": {"Handlers": {"/": {"Text": "hello"}}}}},
            443,
            '/ {"Text": "hello"}',
        ),
    ],
    ids=[
        "443",
        "80",
        "443-no-record",
        "tcp",
        "web-alone",
        "web-no-handler",
        "foreground",
        "foreground-tcp-80",
        "text",
    ],
)
def test_phone_leaves_a_serve_it_did_not_start(repo, served, port, what):
    result, calls = phone(repo, env=ASKS_HTTP, served=served)

    assert result.returncode == 1
    assert f"has something on port {port} that this run did not start" in result.stderr
    assert what in result.stderr
    assert result.stdout == ""
    assert serves(calls) == []
    assert ["restart"] not in calls
    assert not (state(repo) / "phone-origin").exists()


def test_phone_names_each_port_it_cannot_have(repo):
    result, calls = phone(
        repo,
        env=ASKS_HTTP,
        served=both(
            web(443, "http://127.0.0.1:9998"), web(80, "http://127.0.0.1:9999")
        ),
    )

    assert result.returncode == 1
    assert "port 443" in result.stderr
    assert "127.0.0.1:9998" in result.stderr
    assert "port 80" in result.stderr
    assert "127.0.0.1:9999" in result.stderr
    assert serves(calls) == []


def served_https_only(repo):
    result, calls = phone(repo, served=web(80, "http://127.0.0.1:9999"))

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["phone https://h.ts.net/"]
    assert serves(calls) == [HTTPS_ON]
    assert (state(repo) / "phone-origin").read_text() == "https://h.ts.net\n"


def test_another_program_on_80_stops_no_run_that_did_not_ask_for_80(repo):
    served_https_only(repo)


def test_another_program_on_the_80_this_run_once_served_stops_no_run(repo):
    record(repo, 80)
    served_https_only(repo)


@pytest.mark.parametrize(
    "served, still_on",
    [
        (web(443, "http://127.0.0.1:80901"), False),
        (
            {
                "Web": {
                    "h.ts.net:443": {
                        "Handlers": {
                            "/": {"Proxy": BASE},
                            "/x": {"Proxy": "http://127.0.0.1:9999"},
                        }
                    }
                }
            },
            True,
        ),
        # A serve started without --bg, which this run's is not.
        ({"Foreground": {"a1": web(443, BASE)}}, False),
    ],
    ids=["longer-port", "second-path", "foreground"],
)
def test_a_record_does_not_make_another_program_s_serve_the_run_s(
    repo, served, still_on
):
    record(repo, 443)
    result, calls = phone(repo, served=served)

    assert result.returncode == 1
    assert "has something on port 443" in result.stderr
    assert ("this run's serve on port 443 is still on" in result.stderr) == still_on
    assert serves(calls) == []


@pytest.mark.parametrize(
    "status, env",
    [
        ("error: not running", {}),
        ("", {}),
        ("[]", {}),
        ('{"Web": {"h.ts.net": {}}}', {}),
        ('{"Web": {"h.ts.net:443": {"Handlers": {"/": {"Proxy": 5}}}}}', {}),
        ("{}", {"STUB_STATUS_FAILS": "1"}),
    ],
    ids=["text", "nothing", "list", "no-port", "number", "command-fails"],
)
def test_phone_starts_nothing_when_it_cannot_read_the_serves(repo, status, env):
    result, calls = phone(repo, env=env, served=status)

    assert result.returncode == 1
    assert "what it serves is unknown" in result.stderr
    assert "Traceback" not in result.stderr
    assert serves(calls) == []
    assert ["restart"] not in calls


def test_phone_starts_nothing_when_a_port_is_taken_during_the_restart(repo):
    """Not the other port either, and it asks for no password."""
    taken = json.dumps(web(80, "http://127.0.0.1:9999"))
    result, calls = phone(
        repo,
        env={**ASKS_HTTP, "VERIFY_SUDO": "false"},
        restart=f'echo \'{taken}\' > "$(dirname "$STUB_CALLS")/served"\n',
    )

    assert result.returncode == 1
    assert "has something on port 80" in result.stderr
    assert "still on" not in result.stderr
    assert ["restart"] in calls
    assert serves(calls) == []


@pytest.mark.parametrize("env", [{}, {"VERIFY_PHONE_HTTP": "1"}], ids=["https", "both"])
def test_phone_leaves_a_serve_that_came_while_sudo_asked(repo, env):
    """The last read comes after the password."""
    taken = web(443, "http://127.0.0.1:9999")
    result, calls = phone(repo, env={**env, "VERIFY_SUDO": prompting_sudo(repo, taken)})

    assert result.returncode == 1
    assert "has something on port 443" in result.stderr
    assert serves(calls) == []
    assert left_served(repo) == taken


def test_phone_starts_nothing_without_the_password(repo):
    result, calls = phone(repo, env={"VERIFY_SUDO": "false"})

    assert result.returncode == 1
    assert "VERIFY_SUDO (false) grants no root" in result.stderr
    assert result.stdout == ""
    assert serves(calls) == []
    assert not (state(repo) / "phone-serve").exists()


def test_sudo_asks_for_its_password_once_a_command(repo):
    """It asks again for a command of another parent process, such as a
    subshell's, and a serve that came by then would be replaced."""
    sudo = {"VERIFY_SUDO": sudo_that(repo, 'touch "$here/asked-$PPID"; exec "$@"')}
    result, _ = phone(repo, env={**ASKS_HTTP, **sudo})
    assert result.returncode == 0, result.stderr
    asked = list((repo.parent / "bin").glob("asked-*"))
    assert len(asked) == 1
    asked[0].unlink()

    result, _ = helper(repo, "cleanup", env=sudo)
    assert result.returncode == 0, result.stderr
    assert len(list((repo.parent / "bin").glob("asked-*"))) == 1


def cleaned_by(repo, stderr):
    """Runs the clean-up command a message of bin/phone gives."""
    [line] = [line for line in stderr.splitlines() if "is still on" in line]
    *variables, path = shlex.split(line.partition(" turn it off with: ")[2])
    assert path == str(repo / ".claude" / "skills" / "verify" / "bin" / "cleanup")
    env = dict(variable.split("=", 1) for variable in variables)
    assert env.pop("VERIFY_PORT") == "8090"
    assert env.keys() == {"VERIFY_RUN", "VERIFY_SERVER", "VERIFY_SUDO"}
    result, _ = helper(repo, "cleanup", env=env)
    return result


def then_served(repo, text):
    """A VERIFY_SUDO with a space in it, by the end of whose https serve `serve
    status --json` prints TEXT."""
    script = f"""[[ "$*" = *--bg*--https=443* ]] && echo '{text}' > "$here/served"
exit 0"""
    return "env " + sudo_that(repo, f'"$@" || exit\n{script}')


def test_phone_says_its_https_is_on_when_another_program_takes_80(repo):
    other = web(80, "http://127.0.0.1:9999")
    sudo = then_served(repo, json.dumps(both(web(443, BASE), other)))
    result, calls = phone(repo, env={**ASKS_HTTP, "VERIFY_SUDO": sudo})

    assert result.returncode == 1
    assert "has something on port 80" in result.stderr
    assert result.stdout == ""
    assert serves(calls) == [HTTPS_ON]
    cleaned = cleaned_by(repo, result.stderr)
    assert cleaned.returncode == 0, cleaned.stderr
    assert left_served(repo) == other


def test_phone_says_its_https_is_on_when_http_does_not_start(repo):
    result, calls = phone(repo, env={**ASKS_HTTP, "STUB_SERVE_FAILS": "--http=80"})

    assert result.returncode == 1
    assert "error: no --http=80" in result.stderr
    assert result.stdout == ""
    assert serves(calls)[-1] == HTTP_ON
    cleaned = cleaned_by(repo, result.stderr)
    assert cleaned.returncode == 0, cleaned.stderr
    assert left_served(repo) == {}


def test_phone_says_its_https_is_on_when_the_status_breaks(repo):
    sudo = then_served(repo, "error: not running")
    result, calls = phone(repo, env={**ASKS_HTTP, "VERIFY_SUDO": sudo})

    assert result.returncode == 1
    assert "what it serves is unknown" in result.stderr
    assert serves(calls) == [HTTPS_ON]
    now_served(repo, web(443, BASE))
    cleaned = cleaned_by(repo, result.stderr)
    assert cleaned.returncode == 0, cleaned.stderr
    assert left_served(repo) == {}


def test_phone_starts_over_a_record_that_a_kill_left_empty(repo):
    state(repo).mkdir(parents=True)
    (state(repo) / "phone-serve").write_text("")
    result, calls = phone(repo)

    assert result.returncode == 0, result.stderr
    assert serves(calls) == [HTTPS_ON]


def test_cleanup_takes_nothing_for_the_run_s_by_an_empty_record(repo):
    started(repo, 443, OTHERS)
    (state(repo) / "phone-serve").write_text("")
    result, calls = helper(repo, "cleanup", env={"VERIFY_SUDO": "false"})

    assert result.returncode == 0, result.stderr
    assert "tailscale serve for port 443 was off already" in result.stdout
    assert serves(calls) == []


@pytest.mark.parametrize(
    "fails, what",
    [
        ({"doctor": "exit 1\n"}, "doctor fails"),
        ({"restart": "echo no server; exit 1\n"}, "no server"),
        ({"env": {"STUB_BASE": "502"}}, f"FAIL {BASE}/login/ answered 502"),
        ({"env": {"STUB_BASE": "no-css"}}, f"FAIL {BASE}/static/ui/app.css"),
    ],
    ids=["doctor", "restart", "login", "css"],
)
def test_phone_says_an_earlier_serve_is_on_when_the_server_fails(repo, fails, what):
    record(repo, 443)
    record(repo, 80)
    served = both(OTHERS, web(443, BASE), web(80, BASE))
    result, calls = phone(repo, served=served, **fails)

    assert result.returncode == 1
    assert what in result.stderr
    assert "this run's serve on port 443 80 is still on" in result.stderr
    assert result.stdout == ""
    assert serves(calls) == []
    cleaned = cleaned_by(repo, result.stderr)
    assert cleaned.returncode == 0, cleaned.stderr
    assert left_served(repo) == OTHERS


def test_phone_says_its_http_is_on_beside_another_program_s_path(repo):
    """A run that asks for https alone does not stop for port 80, and Django
    trusts that origin no more."""
    record(repo, 80)
    shared = web(80, BASE)
    shared["Web"]["h.ts.net:80"]["Handlers"]["/x"] = {"Proxy": "http://127.0.0.1:9999"}
    result, _ = phone(repo, served=shared)

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == ["phone https://h.ts.net/"]
    assert "this run's serve on port 80 is still on" in result.stderr


def test_phone_knows_the_serve_it_was_killed_after(repo):
    """The record is written first, so a kill right after the start leaves no
    serve the run does not know."""
    sudo = sudo_that(repo, '"$@"; [ "$1" = true ] || kill -KILL "$PPID"')
    killed, _ = phone(repo, env={"VERIFY_SUDO": sudo})
    assert killed.returncode == -9
    now = left_served(repo)
    assert now == web(443, BASE)

    result, calls = phone(repo, env={"VERIFY_SUDO": "false"}, served=now)
    assert result.returncode == 0, result.stderr
    cleaned, _ = helper(repo, "cleanup", env={"VERIFY_SUDO": "env"})
    assert cleaned.returncode == 0, cleaned.stderr
    assert left_served(repo) == {}


@pytest.mark.parametrize(
    "base, line",
    [
        ("no-css", f"FAIL {BASE}/static/ui/app.css answered 404"),
        ("502", f"FAIL {BASE}/login/ answered 502"),
        ("down", f"FAIL {BASE}/login/ did not answer: curl: (7) refused"),
    ],
)
def test_phone_starts_no_serve_for_a_server_that_does_not_answer(repo, base, line):
    result, calls = phone(repo, env={**ASKS_HTTP, "STUB_BASE": base})

    assert result.returncode == 1
    assert line in result.stderr.splitlines()
    assert serves(calls) == []
    assert calls.index(["restart"]) < [c[0] for c in calls].index("curl")


def test_phone_fails_when_tailscale_does_not_start_the_serve(repo):
    result, calls = phone(repo, env={"STUB_SERVE_FAILS": "--https=443"})

    assert result.returncode == 1
    assert result.stdout == ""
    assert serves(calls) == [HTTPS_ON]
    assert "error: no --https=443" in result.stderr
    assert "still on" not in result.stderr


LISTENS = "LISTEN 0 4096 {}:{} 0.0.0.0:*"


@pytest.mark.parametrize(
    "answer, why",
    [
        ("other", "static/ui/app.css is not this run's"),
        ("empty", "static/ui/app.css is not this run's"),
        ("no-css", "static/ui/app.css answered 404"),
        ("502", "login/ answered 502"),
        ("down", "login/ did not answer: curl: (7) refused"),
        ("cut", "login/ did not answer: curl: (18) cut off"),
    ],
)
@pytest.mark.parametrize(
    "var, good, bad, port, record",
    [
        (
            "STUB_HTTPS",
            "phone-http http://h.ts.net/",
            "phone-unchecked https://h.ts.net/",
            443,
            "phone-serve",
        ),
        (
            "STUB_HTTP",
            "phone https://h.ts.net/",
            "phone-http-unchecked http://h.ts.net/",
            80,
            "phone-serve-http",
        ),
    ],
    ids=["https", "http"],
)
def test_phone_leaves_a_serve_on_that_it_cannot_check(
    repo, var, good, bad, port, record, answer, why
):
    result, calls = phone(
        repo, env={**ASKS_HTTP, var: answer, "STUB_PUBLISHER": "nginx"}, served=OTHERS
    )

    assert result.returncode == 3, result.stderr
    unchecked = f"{bad} ({why}; container nginx publishes port {port} of this computer)"
    lines = result.stdout.splitlines()
    assert len(lines) == 2
    assert good in lines
    assert unchecked in lines
    # The serves this run started, and no command that turns them off.
    assert len(serves(calls)) == 2
    assert HTTPS_ON in serves(calls)
    assert HTTP_ON in serves(calls)
    assert (state(repo) / record).exists()
    assert docker_calls(calls, "ps", "--filter", f"publish={port}")


@pytest.mark.parametrize(
    "listening, listener",
    [
        (["0.0.0.0"], "a program that is no container listens on 0.0.0.0:443"),
        (["*"], "a program that is no container listens on *:443"),
        (["[::]"], "a program that is no container listens on [::]:443"),
        (["0.0.0.0", "[::]"], "listens on 0.0.0.0:443 [::]:443 of this computer"),
        (["100.64.0.1%tailscale0"], "found nothing else that listens on port 443"),
        (["127.0.0.1", "[::1]"], "found nothing else that listens on port 443"),
        ([], "found nothing else that listens on port 443"),
    ],
)
def test_phone_unchecked_names_the_address_a_program_listens_on(
    repo, listening, listener
):
    """tailscale's own listener is on the tailnet address, so only a listener
    on every address counts, and only on the serve's port."""
    lines = [LISTENS.format(address, 443) for address in listening]
    lines += [LISTENS.format("0.0.0.0", port) for port in (80, 4430, 8443)]
    result, _ = phone(repo, env={"STUB_HTTPS": "502", "STUB_SS": "\n".join(lines)})

    assert result.returncode == 3, result.stderr
    assert result.stdout.startswith("phone-unchecked https://h.ts.net/ ")
    assert listener in result.stdout
    assert ":80" not in result.stdout


@pytest.mark.parametrize(
    "program, publisher, listener",
    [
        ("docker", "", "docker ps failed, so what is on port 443 is unknown"),
        ("ss", "", "ss failed, so what is on port 443 is unknown"),
        ("ss", "nginx", "container nginx publishes port 443 of this computer"),
    ],
    ids=["docker", "ss", "ss-behind-a-container"],
)
def test_phone_unchecked_says_when_it_cannot_list_what_listens(
    repo, program, publisher, listener
):
    """A listing that failed does not say that nothing listens there."""
    failing = repo.parent / "failing"
    failing.mkdir()
    (failing / program).write_text("#! /bin/bash\nexit 1\n")
    (failing / program).chmod(0o755)
    result, _ = phone(
        repo,
        env={
            "PATH": f"{failing}:{repo.parent / 'bin'}:{os.environ['PATH']}",
            "STUB_HTTPS": "502",
            "STUB_PUBLISHER": publisher,
        },
    )

    assert result.returncode == 3, result.stderr
    assert result.stdout.splitlines() == [
        f"phone-unchecked https://h.ts.net/ (login/ answered 502; {listener})"
    ]


def test_phone_keeps_trusting_a_plain_http_serve_it_left_on(repo):
    phone(repo, env={"VERIFY_PHONE_HTTP": "1"})
    (repo.parent / "bin" / "calls").write_text("")
    result, calls = phone(repo, served=both(web(443, BASE), web(80, BASE)))

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "phone-http http://h.ts.net/"
    assert serves(calls) == []
    assert (state(repo) / "phone-origin").read_text() == (
        "https://h.ts.net,http://h.ts.net\n"
    )


def test_cleanup_turns_off_the_plain_http_serve_too(repo):
    """And only those two, beside the serves of other programs (#821)."""
    phone(repo, env={"VERIFY_PHONE_HTTP": "1"}, served=OTHERS)
    (repo.parent / "bin" / "calls").write_text("")
    result, calls = helper(repo, "cleanup", env={"VERIFY_SUDO": "env"})

    assert result.returncode == 0, result.stderr
    assert serves(calls) == [
        ["--https=443", "--set-path=/", "off"],
        ["--http=80", "--set-path=/", "off"],
    ]
    assert "stopped tailscale serve for http://h.ts.net" in result.stdout
    assert not state(repo).exists()


def test_cleanup_keeps_the_plain_http_record_when_that_serve_stays_on(repo):
    phone(repo, env={"VERIFY_PHONE_HTTP": "1"})
    pid(repo, 41)
    result, _ = helper(
        repo,
        "cleanup",
        env={"VERIFY_SUDO": "env", "STUB_SERVE_FAILS": "--https=443 --http=80"},
    )

    assert result.returncode == 1
    assert "FAIL tailscale serve for http://h.ts.net is still on" in result.stderr
    assert sorted(p.name for p in state(repo).iterdir()) == [
        "phone-serve",
        "phone-serve-http",
    ]


# --- seed and drive hand themselves to the image


def test_seed_on_the_host_runs_in_the_image_on_the_run_s_network(repo):
    result, calls = helper(repo, "seed", "--intermission", env={"STUB_DEV_STATUS": "3"})

    assert result.returncode == 3
    seed = str(repo / ".claude" / "skills" / "verify" / "bin" / "seed")
    assert dev_calls(calls) == [
        [
            "--network",
            "verify-v1-net",
            "--label",
            "derbynet.verify.run=v1",
            "-e",
            "VERIFY_RUN=v1",
            "-e",
            "VERIFY_SERVER=django",
            seed,
            "--intermission",
        ]
    ]


@pytest.mark.parametrize(
    "args, env, message",
    [
        (["s.py"], {"VERIFY_SERVER": "php"}, "drive applies to VERIFY_SERVER=django"),
        ([], {}, "usage: drive [--kiosk] SCRIPT"),
        (["--kiosk"], {}, "usage: drive [--kiosk] SCRIPT"),
        (["a.py", "b.py"], {}, "usage: drive [--kiosk] SCRIPT"),
    ],
    ids=["php", "no-script", "kiosk-no-script", "two-scripts"],
)
def test_drive_refusals(repo, args, env, message):
    result, calls = helper(repo, "drive", *args, env=env)

    assert result.returncode == 2
    assert message in result.stderr
    assert calls == []


@pytest.mark.parametrize("dirty", [False, True])
def test_drive_on_the_host_runs_in_the_image_naming_the_head(repo, dirty):
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True
    ).stdout.strip()
    (repo / "notes.py").write_text("")
    if not dirty:
        subprocess.run(["git", "-C", str(repo), "add", "notes.py"], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@t",
                "commit",
                "-q",
                "-m",
                "y",
            ],
            check=True,
        )
        head = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
        ).stdout.strip()
    result, calls = helper(repo, "drive", "notes.py", env={"STUB_DEV_STATUS": "4"})

    assert result.returncode == 4
    named = head + (" with uncommitted changes" if dirty else "")
    drive = str(repo / ".claude" / "skills" / "verify" / "bin" / "drive")
    assert dev_calls(calls) == [
        [
            "--network",
            "verify-v1-net",
            "--label",
            "derbynet.verify.run=v1",
            "-e",
            "VERIFY_RUN=v1",
            "-e",
            "VERIFY_SERVER=django",
            "-e",
            f"VERIFY_HEAD={named}",
            drive,
            str(repo / "notes.py"),
        ]
    ]


def test_drive_kiosk_on_the_host_hands_kiosk_to_the_image(repo):
    result, calls = helper(repo, "drive", "--kiosk", "s.py")

    assert result.returncode == 0, result.stderr
    drive = str(repo / ".claude" / "skills" / "verify" / "bin" / "drive")
    *_, image_drive, kiosk, script = dev_calls(calls)[0]
    assert image_drive == drive
    assert kiosk == "--kiosk"
    assert script == str(repo / "s.py")


@pytest.mark.parametrize("kiosk", [[], ["--kiosk"]], ids=["sizes", "kiosk"])
def test_drive_in_the_image_runs_the_driver_against_the_server_s_name(repo, kiosk):
    bin_dir = repo.parent / "bin"
    (bin_dir / "uv").write_text(
        '#! /bin/bash\nprintf "%s\\n" "$@" > "$STUB_CALLS.uv"\n'
    )
    (bin_dir / "uv").chmod(0o755)
    result, _ = helper(
        repo,
        "drive",
        *kiosk,
        "s.py",
        env={"DERBYNET_DEV_TOOLS": "1", "VERIFY_HEAD": "abc"},
    )

    assert result.returncode == 0, result.stderr
    skill = repo / ".claude" / "skills" / "verify" / "bin"
    argv = [
        "run",
        "--directory",
        str(repo / "server"),
        "python",
        str(skill / "drive.py"),
        "--base",
        "http://verify-v1-server:8000",
        "--evidence",
        str(repo / ".claude" / "verify-evidence" / "v1"),
        "--head",
        "abc",
        *kiosk,
        str(repo / "s.py"),
    ]
    assert (bin_dir / "calls.uv").read_text().splitlines() == argv


# --- serve, in the server's container

# `python manage.py migrate` exits STUB_MIGRATE; `runserver` records its
# arguments and environment, and on the run STUB_RESTARTS names, writes the
# restart file and exits 143, as when bin/restart stops it; otherwise it
# exits STUB_RUNSERVER.
PYTHON = r"""#! /bin/bash
here=$(dirname "$0")
echo "python $*" >> "$here/serve-calls"
[ "$2" = migrate ] && exit "${STUB_MIGRATE:-0}"
n=$(grep -c runserver "$here/serve-calls")
env > "$here/runserver-env.$n"
if [ "$n" = "${STUB_RESTARTS:-}" ]; then
  touch var/verify-v1/restart
  exit 143
fi
exit "${STUB_RUNSERVER:-0}"
"""
UV = r"""#! /bin/bash
echo "uv $*" >> "$(dirname "$0")/serve-calls"
exit "${STUB_UV:-0}"
"""


def serve(repo, env=None):
    bin_dir = repo.parent / "bin"
    for name, text in (("python", PYTHON), ("uv", UV)):
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    state(repo).mkdir(parents=True, exist_ok=True)
    result, _ = helper(repo, "serve", env={"DERBYNET_DEV_TOOLS": "1", **(env or {})})
    return result, (bin_dir / "serve-calls").read_text().splitlines()


RUNSERVER = "python manage.py runserver 0.0.0.0:8000 --noreload --insecure"


def test_a_crashed_runserver_ends_serve_without_a_restart(repo):
    result, calls = serve(repo, {"STUB_RUNSERVER": "3"})

    assert result.returncode == 3
    once = ["uv sync --locked -q", "python manage.py migrate -v 0", RUNSERVER]
    assert calls == once
    assert (
        "serve: runserver exited 3"
        in (repo / ".claude" / "verify-evidence" / "v1" / "server.log").read_text()
    )


def test_a_restart_request_starts_runserver_again_on_the_same_database(repo):
    result, calls = serve(repo, {"STUB_RESTARTS": "1"})

    assert result.returncode == 0
    twice = [
        "uv sync --locked -q",
        "python manage.py migrate -v 0",
        RUNSERVER,
        "python manage.py migrate -v 0",
        RUNSERVER,
    ]
    assert calls == twice
    assert not (state(repo) / "restart").exists()
    assert (state(repo) / "runserver.pid").read_text().strip().isdigit()
    for n in (1, 2):
        env = (repo.parent / "bin" / f"runserver-env.{n}").read_text().splitlines()
        assert f"DERBYNET_DATA_DIR={state(repo)}/data" in env
        assert f"DERBYNET_CONFIG_DIR={state(repo)}/config" in env


@pytest.mark.parametrize(
    "env, ran",
    [
        ({"STUB_UV": "1"}, ["uv sync --locked -q"]),
        (
            {"STUB_MIGRATE": "1"},
            ["uv sync --locked -q", "python manage.py migrate -v 0"],
        ),
    ],
    ids=["sync", "migrate"],
)
def test_a_failed_step_ends_serve_before_runserver(repo, env, ran):
    result, calls = serve(repo, env)

    assert result.returncode == 1
    assert calls == ran


def test_serve_trusts_the_phone_s_origin(repo):
    state(repo).mkdir(parents=True, exist_ok=True)
    (state(repo) / "phone-origin").write_text("https://h.ts.net\n")
    result, _ = serve(repo)

    assert result.returncode == 0
    env = (repo.parent / "bin" / "runserver-env.1").read_text().splitlines()
    assert "DERBYNET_CSRF_TRUSTED_ORIGINS=https://h.ts.net" in env


def test_launch_stops_when_the_network_cannot_be_made(repo):
    result, calls = helper(repo, "launch", env={"STUB_NETWORK_FAILS": "1"})

    assert result.returncode == 1
    assert "no network" in result.stderr
    assert dev_calls(calls) == []


def php_stubs(repo, ss="", suite_status=0):
    """A run-suite.sh, ss and curl for the PHP launch, which stays on the
    host."""
    suite = repo / "testing" / "docker" / "run-suite.sh"
    suite.parent.mkdir(parents=True)
    suite.write_text(
        f'#! /bin/bash\necho "run-suite $*" >> "$STUB_CALLS.php"\n'
        f'echo "suite said why"\nexit {suite_status}\n'
    )
    suite.chmod(0o755)
    bin_dir = repo.parent / "bin"
    for name, text in (
        ("ss", f"#! /bin/bash\necho '{ss}'\n"),
        ("curl", '#! /bin/bash\necho "curl $*" >> "$STUB_CALLS.curl"\nprintf "200 "\n'),
    ):
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    return bin_dir / "calls.php"


def test_php_launch_builds_the_php_server_on_the_host(repo):
    php = php_stubs(repo)
    result, calls = helper(repo, "launch", env={"VERIFY_SERVER": "php"})

    assert result.returncode == 0, result.stderr
    assert php.read_text().splitlines() == ["run-suite harness assets server"]
    assert dev_calls(calls) == [] and docker_calls(calls, "network") == []
    assert ["port", "verify-v1-server", "80/tcp"] in calls
    # PHP's server is asked from the host, not inside its container.
    assert docker_calls(calls, "exec") == []
    assert (repo.parent / "bin" / "calls.curl").read_text().count("index.php") == 1
    assert result.stdout.splitlines()[-1] == "ready http://127.0.0.1:8090"


def test_php_launch_refuses_a_port_taken_on_the_host(repo):
    php = php_stubs(repo, ss="LISTEN 0 4096 127.0.0.1:8090 0.0.0.0:*")
    result, _ = helper(repo, "launch", env={"VERIFY_SERVER": "php"})

    assert result.returncode == 1
    assert "port 8090 is taken; set VERIFY_PORT" in result.stderr
    assert not php.exists()


def test_php_launch_shows_why_the_build_failed(repo):
    php_stubs(repo, suite_status=1)
    result, _ = helper(repo, "launch", env={"VERIFY_SERVER": "php"})

    assert result.returncode == 1
    assert "suite said why" in result.stderr
    assert "ready" not in result.stdout


def test_restart_waits_for_the_new_runserver_to_answer(repo):
    """The new pid comes at once and the server answers on the third ask:
    restart waits for the answer, and no longer than that."""
    pid(repo, 41)
    began = time.monotonic()
    result, _ = helper(
        repo,
        "restart",
        env={"STUB_NEW_PID": "42", "STUB_CURL_FAILS_FIRST": "2", "VERIFY_WAIT": "30"},
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "doctor: ok" in result.stdout
    assert time.monotonic() - began < 10


def test_restart_fails_when_the_new_runserver_does_not_answer(repo):
    pid(repo, 41)
    result, _ = helper(
        repo, "restart", env={"STUB_NEW_PID": "42", "STUB_CURL_FAILS": "1"}
    )

    assert result.returncode == 1
    assert "doctor: FAIL" in result.stdout
    assert "ready" not in result.stdout


def uv_stub(repo):
    path = repo.parent / "bin" / "uv"
    path.write_text('#! /bin/bash\necho "uv $*" >> "$STUB_CALLS.uv"\n')
    path.chmod(0o755)
    return repo.parent / "bin" / "calls.uv"


def test_seed_and_drive_on_the_host_stop_after_the_image_s_run(repo):
    """dev.sh's run did the work; nothing runs again on the host."""
    uv = uv_stub(repo)
    php_stubs(repo)  # a curl on the host would answer, and record the call
    seed, _ = helper(repo, "seed")
    drive, _ = helper(repo, "drive", "s.py")

    assert seed.returncode == 0, seed.stderr
    assert "seeded" not in seed.stdout
    assert drive.returncode == 0, drive.stderr
    assert not uv.exists()
    assert not (repo.parent / "bin" / "calls.curl").exists()


def test_seed_in_the_image_or_on_php_seeds_where_it_runs(repo):
    for env in ({"DERBYNET_DEV_TOOLS": "1"}, {"VERIFY_SERVER": "php"}):
        result, calls = helper(repo, "seed", env=env)

        assert dev_calls(calls) == []
        assert "seed failed: setup.php: no answer from http://" in result.stderr


def test_serve_trusts_no_origin_without_a_phone(repo):
    result, _ = serve(repo)

    assert result.returncode == 0
    env = (repo.parent / "bin" / "runserver-env.1").read_text()
    assert "DERBYNET_CSRF_TRUSTED_ORIGINS" not in env


def test_restart_stops_waiting_once_the_container_stops(repo):
    """A new runserver that does not import ends serve and the container
    (PR #562 review, M2)."""
    pid(repo, 41)
    began = time.monotonic()
    result, _ = helper(
        repo,
        "restart",
        env={"VERIFY_WAIT": "30", "STUB_RUNNING": "false", "STUB_CURL_FAILS": "1"},
    )

    assert result.returncode == 1
    assert time.monotonic() - began < 15
