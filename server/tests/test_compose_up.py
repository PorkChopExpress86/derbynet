"""`server/docker/ci/compose-up.sh`, which starts image.yml's compose stacks
(#773), driven with a stand-in `docker`, `sudo` and `ss`.

image.yml's compose-sqlite, compose-postgres and phone jobs failed at the
stack's `up` with `failed to bind host port 0.0.0.0:443/tcp: address already
in use` on westus2 runners, where #715's guide job logs show a runner service,
outbound-proxy, listening on 127.0.0.2:443 before the job starts anything.
"""

import os
import re
import socket
import subprocess
from pathlib import Path

import pytest

from tests.workflow_steps import steps

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "server" / "docker" / "ci" / "compose-up.sh"
WORKFLOW = ROOT / ".github" / "workflows" / "image.yml"

# The bind error Docker gives on the runner, for a port taken on 0.0.0.0.
BIND_ERROR = (
    "Error response from daemon: failed to set up container networking: driver"
    " failed programming external connectivity on endpoint derbynet-caddy-1"
    " (3ce2): failed to bind host port 0.0.0.0:{port}/tcp: address already in use"
)

# docker: logs each call; `ps` lists STUB_CONTAINERS; `up` fails with
# STUB_UP_ERROR when it is set, and with STUB_UP_BINDS binds the host
# address and port DERBYNET_HTTPS_PORT names, 0.0.0.0 when it names a port
# alone, as Docker does to publish it, and gives Docker's error when the
# bind is refused.
STUB_DOCKER = r"""#!/bin/bash
printf '%s\n' "$*" >> "$STUB_LOG"
case "$1" in
    ps) [ -z "${STUB_CONTAINERS:-}" ] || printf '%s\n' $STUB_CONTAINERS ;;
    compose)
        [[ " $* " == *" up -d --wait "* ]] || exit 0
        [ -z "${STUB_UP_ERROR:-}" ] || { echo "$STUB_UP_ERROR" >&2; exit 1; }
        [ -z "${STUB_UP_BINDS:-}" ] || exec python3 -c '
import os, socket, sys
spec = os.environ["DERBYNET_HTTPS_PORT"]
host, _, port = spec.rpartition(":")
s = socket.socket()
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    s.bind((host or "0.0.0.0", int(port)))
except OSError:
    sys.exit("failed to bind host port %s:%s/tcp: address already in use"
             % (host or "0.0.0.0", port))
s.listen()
' ;;
esac
exit 0
"""
# sudo that runs its command, or refuses as it does when it would ask for a
# password.
STUB_SUDO = r"""#!/bin/bash
[ -z "${STUB_SUDO_REFUSES:-}" ] || { echo "sudo: a password is required" >&2; exit 1; }
[ "$1" != -n ] || shift
exec "$@"
"""
# ss: logs its arguments, and lists STUB_SS_ROWS under its header without -H.
STUB_SS = r"""#!/bin/bash
printf 'ss %s\n' "$*" >> "$STUB_LOG"
[ -z "${STUB_SS_FAILS:-}" ] || exit 1
[[ " $* " == *" -H"* ]] || echo "State Recv-Q Send-Q Local:Port Peer:Port Process"
[ -z "${STUB_SS_ROWS:-}" ] || printf '%s\n' "$STUB_SS_ROWS"
"""
COMPOSE = ["docker", "compose", "-p", "derbynet", "-f", "server/docker/compose.yaml"]


def proxy_row(port: int) -> str:
    """The row the runner's `sudo ss -ltnp` printed for outbound-proxy."""
    return (
        f"LISTEN 0      4096       127.0.0.2:{port}       0.0.0.0:*"
        '    users:(("outbound-proxy",pid=1990,fd=4))'
    )


def run(tmp_path, https_port: str | None = None, **stubs: str):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, text in (("docker", STUB_DOCKER), ("sudo", STUB_SUDO), ("ss", STUB_SS)):
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("STUB_", "DERBYNET_HTTPS_PORT"))
    }
    env |= {
        "PATH": f"{bin_dir}:{env['PATH']}",
        "STUB_LOG": str(tmp_path / "calls.log"),
        **{f"STUB_{key.upper()}": value for key, value in stubs.items()},
    }
    if https_port is not None:
        env["DERBYNET_HTTPS_PORT"] = https_port
    return subprocess.run(
        ["bash", str(SCRIPT), *COMPOSE],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def calls(tmp_path) -> list[str]:
    return (tmp_path / "calls.log").read_text().splitlines()


def report(port: int, when: str, rows: str = "", containers: str = "") -> str:
    """What the script prints for `sudo ss -ltnp 'sport = :<port>'` and
    `docker ps -a`, under its heading."""
    return (
        f"== what listens on host port {port}, and the containers, {when}\n"
        "State Recv-Q Send-Q Local:Port Peer:Port Process\n"
        + "".join(f"{line}\n" for line in (rows, containers) if line)
    )


def test_before_up_it_logs_what_listens_on_443_and_every_container(tmp_path):
    """The ticket's first box: `sudo ss -ltnp 'sport = :443'` and `docker ps
    -a` just before `up`.  An up that starts prints nothing more.  The up
    waits at most 300 s for healthy services, so a hang ends the step and
    not the whole job."""
    done = run(tmp_path, ss_rows=proxy_row(443), containers="derbynet-media-1")
    assert done.returncode == 0, done.stderr
    assert done.stdout == report(443, "before up", proxy_row(443), "derbynet-media-1")
    assert calls(tmp_path) == [
        "ss -ltnp sport = :443",
        r"ps -a --format table {{.Names}}\t{{.Status}}\t{{.Ports}}",
        "compose -p derbynet -f server/docker/compose.yaml up -d --wait"
        " --wait-timeout 300",
    ]


@pytest.mark.parametrize(
    ("https_port", "port"), [("127.0.0.1:443", 443), ("8443", 8443)]
)
def test_the_port_is_the_last_field_of_the_https_port_setting(
    tmp_path, https_port, port
):
    done = run(tmp_path, https_port)
    assert done.returncode == 0, done.stderr
    assert calls(tmp_path)[0] == f"ss -ltnp sport = :{port}"


def test_a_failed_up_logs_again_and_lists_the_port_s_listeners(tmp_path):
    """The ticket's first box asks for the log again when `up` fails.  The
    line after lists 443's listeners and names none of them the cause: on a
    runner with outbound-proxy, it listens whatever made the up fail."""
    done = run(tmp_path, ss_rows=proxy_row(443), up_error=BIND_ERROR.format(port=443))
    assert done.returncode == 1
    assert done.stdout == (
        report(443, "before up", proxy_row(443))
        + report(443, "after up failed", proxy_row(443))
    )
    assert done.stderr == (
        BIND_ERROR.format(port=443)
        + "\ncompose-up.sh: up failed; listeners on host port 443: LISTEN 0 4096"
        ' 127.0.0.2:443 0.0.0.0:* users:(("outbound-proxy",pid=1990,fd=4))\n'
    )
    assert calls(tmp_path)[3:] == [
        "ss -ltnp sport = :443",
        r"ps -a --format table {{.Names}}\t{{.Status}}\t{{.Ports}}",
        "ss -Hltnp sport = :443",
    ]


def test_a_failed_up_with_no_listener_says_so(tmp_path):
    done = run(tmp_path, up_error="Error response from daemon: No such image")
    assert done.returncode == 1
    assert done.stderr.endswith(
        "compose-up.sh: up failed; listeners on host port 443: none\n"
    )


def test_without_sudo_ss_lists_the_listeners_unnamed(tmp_path):
    done = run(tmp_path, ss_rows=proxy_row(443), sudo_refuses="1", up_error="x")
    assert done.returncode == 1
    assert done.stdout.startswith(report(443, "before up", proxy_row(443)))
    assert "listeners on host port 443: LISTEN 0 4096 127.0.0.2:443" in done.stderr


def test_a_failed_up_where_ss_does_not_run_says_so(tmp_path):
    done = run(tmp_path, sudo_refuses="1", ss_fails="1", up_error="x")
    assert done.returncode == 1
    heading = "== what listens on host port 443, and the containers,"
    assert done.stdout == f"{heading} before up\n{heading} after up failed\n"
    assert done.stderr.endswith("host port 443: (ss did not run)\n")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.mark.parametrize(
    ("bind", "started"),
    [("", False), ("0.0.0.0:", False), ("127.0.0.1:", True)],
)
def test_a_listener_on_127_0_0_2_refuses_the_wildcard_and_not_127_0_0_1(
    tmp_path, bind, started
):
    """The forced clash: a socket listening on 127.0.0.2, as the runner's
    outbound-proxy does on 443, before the up.  The stand-in's up binds what
    DERBYNET_HTTPS_PORT names, as Docker publishes it: the wildcard is
    refused, and 127.0.0.1, which image.yml's suite jobs publish on, starts."""
    port = free_port()
    with socket.socket() as holder:
        holder.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        holder.bind(("127.0.0.2", port))
        holder.listen()
        done = run(tmp_path, f"{bind}{port}", up_binds="1", ss_rows=proxy_row(port))
    assert (done.returncode == 0) is started, done.stderr
    if not started:
        assert done.stderr == (
            f"failed to bind host port 0.0.0.0:{port}/tcp: address already in use\n"
            f"compose-up.sh: up failed; listeners on host port {port}: LISTEN 0 4096"
            f' 127.0.0.2:{port} 0.0.0.0:* users:(("outbound-proxy",pid=1990,fd=4))\n'
        )


def test_with_no_listener_on_127_0_0_2_the_wildcard_starts(tmp_path):
    """The case above without its cause: the stand-in's wildcard bind is
    refused only by the listener."""
    done = run(tmp_path, str(free_port()), up_binds="1")
    assert done.returncode == 0, done.stderr


# A start of compose.yaml's stack in a step: the script, or `up`, on a
# command that names compose.yaml, with its continuation lines joined.
STARTS = re.compile(r"compose-up\.sh|\bup\b")
HTTPS_PORT = re.compile(r'\bDERBYNET_HTTPS_PORT=("\$lan:443"|127\.0\.0\.1:443) ')


def compose_starts() -> list[tuple[str, str]]:
    found = []
    for step in steps(WORKFLOW.read_text()):
        if not step.runs:
            continue
        for command in step.script.replace("\\\n", " ").splitlines():
            if "server/docker/compose.yaml" in command and STARTS.search(command):
                found.append((step.job, command))
    return found


def test_each_compose_start_in_image_yml_publishes_https_on_one_address():
    """The suite's compose variants start the stack through one function, and
    the phone job once.  Each goes through compose-up.sh, with
    DERBYNET_HTTPS_PORT on 127.0.0.1 or the LAN address, which the runner's
    outbound-proxy on 127.0.0.2:443 leaves free."""
    starts = compose_starts()
    assert [job for job, _ in starts] == ["suite", "phone"]
    for job, command in starts:
        assert "bash server/docker/ci/compose-up.sh docker compose" in command, job
        assert HTTPS_PORT.search(command), (job, command)
