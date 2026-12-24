"""The verify skill's helpers under `.claude/skills/verify/bin/` run its
Django server in a container of the dev image (#552, D146). They run here
from a copy of the skill in a scratch checkout, with a stand-in `docker` and
`server/tools/dev.sh` that record each call, so these tests read what each
helper asks Docker for and which refusals it makes. `bin/serve`, the loop
in the server's container, runs with a stand-in `uv` and `python`."""

import os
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


def tailscale(repo, status):
    path = repo.parent / "bin" / "tailscale"
    path.write_text(
        f'#! /bin/bash\necho "tailscale $*" >> "$STUB_CALLS"\nexit {status}\n'
    )
    path.chmod(0o755)
    state(repo).mkdir(parents=True, exist_ok=True)
    (state(repo) / "phone-serve").write_text("https://h.ts.net\n")


def test_cleanup_turns_off_the_serve_it_started(repo):
    tailscale(repo, 0)
    result, _ = helper(repo, "cleanup", env={"VERIFY_SUDO": "env"})

    assert result.returncode == 0, result.stderr
    assert "stopped tailscale serve for https://h.ts.net" in result.stdout
    assert not state(repo).exists()


def test_cleanup_keeps_the_serve_record_when_serve_stays_on(repo):
    tailscale(repo, 1)
    pid(repo, 41)
    result, _ = helper(repo, "cleanup", env={"VERIFY_SUDO": "env"})

    assert result.returncode == 1
    assert "FAIL tailscale serve is still on" in result.stderr
    assert sorted(p.name for p in state(repo).iterdir()) == ["phone-serve"]


# --- phone: tailscale serve for a real phone, over HTTPS and, on request, HTTP

# A stand-in `tailscale` and `curl`, recording each call as docker's stub
# does. `status --json` names the machine h.ts.net, `serve status` prints
# STUB_SERVED, and `serve` exits STUB_SERVE_STATUS. `curl` answers 200,
# or STUB_PLAIN_CODE for a plain-HTTP URL.
TAILSCALE = r"""#! /bin/bash
{ echo tailscale; printf '%s\n' "$@"; echo --; } >> "$STUB_CALLS"
case "$1 $2" in
  "status --json") echo '{"Self": {"DNSName": "h.ts.net."}}' ;;
  "serve status") echo "${STUB_SERVED:-No serve config}" ;;
  *) exit "${STUB_SERVE_STATUS:-0}" ;;
esac
"""
CURL = r"""#! /bin/bash
{ echo curl; printf '%s\n' "$@"; echo --; } >> "$STUB_CALLS"
case "$*" in
  *http://h.ts.net*) printf '%s' "${STUB_PLAIN_CODE:-200}" ;;
  *) printf 200 ;;
esac
"""
# bin/doctor and bin/restart, which bin/phone runs, are stood in for.
STEP = '#! /bin/bash\n{ echo %s; echo --; } >> "$STUB_CALLS"\n'


def phone(repo, env=None, served=None):
    bin_dir = repo.parent / "bin"
    for name, text in (("tailscale", TAILSCALE), ("curl", CURL)):
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    for name in ("doctor", "restart"):
        path = repo / ".claude" / "skills" / "verify" / "bin" / name
        path.write_text(STEP % name)
    state(repo).mkdir(parents=True, exist_ok=True)
    return helper(
        repo,
        "phone",
        env={
            "VERIFY_SUDO": "env",
            **({"STUB_SERVED": served} if served else {}),
            **(env or {}),
        },
    )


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
    assert serves(calls) == [["--https=443", "off"], ["--http=80", "off"]]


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
    assert (state(repo) / "phone-serve-http").read_text() == "http://h.ts.net\n"
    assert "http://h.ts.net/static/ui/app.css" in curled(calls)


def test_phone_adds_plain_http_to_the_serve_it_started(repo):
    state(repo).mkdir(parents=True, exist_ok=True)
    (state(repo) / "phone-serve").write_text("https://h.ts.net\n")
    result, calls = phone(
        repo,
        env={"VERIFY_PHONE_HTTP": "1"},
        served="https://h.ts.net (tailnet only)\n|-- / proxy http://127.0.0.1:8090",
    )

    assert result.returncode == 0, result.stderr
    assert serves(calls) == [["--bg", "--http=80", "http://127.0.0.1:8090"]]


def test_phone_leaves_a_serve_it_did_not_start(repo):
    result, calls = phone(
        repo,
        env={"VERIFY_PHONE_HTTP": "1"},
        served="https://h.ts.net\n|-- / proxy http://127.0.0.1:9999",
    )

    assert result.returncode == 1
    assert "leaving it alone" in result.stderr
    assert serves(calls) == []


def test_phone_fails_when_the_plain_http_page_does_not_answer(repo):
    result, _ = phone(repo, env={"VERIFY_PHONE_HTTP": "1", "STUB_PLAIN_CODE": "502"})

    assert result.returncode == 1
    assert "FAIL http://h.ts.net/login/ answered 502" in result.stderr


def test_phone_keeps_trusting_a_plain_http_serve_it_left_on(repo):
    phone(repo, env={"VERIFY_PHONE_HTTP": "1"})
    (repo.parent / "bin" / "calls").write_text("")
    result, calls = phone(
        repo, served="https://h.ts.net\n|-- / proxy http://127.0.0.1:8090"
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines()[-1] == "phone-http http://h.ts.net/"
    assert serves(calls) == []
    assert (state(repo) / "phone-origin").read_text() == (
        "https://h.ts.net,http://h.ts.net\n"
    )


def test_cleanup_turns_off_the_plain_http_serve_too(repo):
    phone(repo, env={"VERIFY_PHONE_HTTP": "1"})
    (repo.parent / "bin" / "calls").write_text("")
    result, calls = helper(repo, "cleanup", env={"VERIFY_SUDO": "env"})

    assert result.returncode == 0, result.stderr
    assert serves(calls) == [["--https=443", "off"], ["--http=80", "off"]]
    assert "stopped tailscale serve for http://h.ts.net" in result.stdout
    assert not state(repo).exists()


def test_cleanup_keeps_the_plain_http_record_when_that_serve_stays_on(repo):
    phone(repo, env={"VERIFY_PHONE_HTTP": "1"})
    pid(repo, 41)
    result, _ = helper(
        repo, "cleanup", env={"VERIFY_SUDO": "env", "STUB_SERVE_STATUS": "1"}
    )

    assert result.returncode == 1
    assert "FAIL tailscale serve is still on" in result.stderr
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
