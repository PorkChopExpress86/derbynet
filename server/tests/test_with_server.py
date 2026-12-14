"""`tools/with-server.sh` (#561): a command beside a Django server, both in
the dev image. A copy of the script runs in a stand-in checkout whose `uv`
logs each call and, for `runserver`, serves /health/ on the port the test
names, and whose `tools/dev.sh` logs its arguments."""

import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "tools" / "with-server.sh"

UV = """#! /bin/bash
echo "uv $*" >> "$STUB_LOG"
case "$*" in
  *runserver*)
    [ -z "${STUB_NO_SERVER:-}" ] || exit 1
    exec python3 -c '
import http.server, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/health/" else 404)
        self.end_headers()
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
' "${5#127.0.0.1:}" ;;
esac
"""

DEV = """#! /bin/bash
echo "dev.sh $*" >> "$STUB_LOG"
"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def run(tmp_path):
    tools = tmp_path / "server" / "tools"
    tools.mkdir(parents=True)
    shutil.copy(SCRIPT, tools / "with-server.sh")
    (tools / "dev.sh").write_text(DEV)
    (tools / "dev.sh").chmod(0o755)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "uv").write_text(UV)
    (bin_ / "uv").chmod(0o755)
    log = tmp_path / "log"
    log.touch()
    port = free_port()

    def go(*command, dev_tools="1", **env):
        result = subprocess.run(
            ["bash", str(tools / "with-server.sh"), *command],
            capture_output=True,
            text=True,
            cwd=tmp_path,
            env={
                "PATH": f"{bin_}:{os.environ['PATH']}",
                "STUB_LOG": str(log),
                "DERBYNET_DEV_TOOLS": dev_tools,
                "DERBYNET_WITH_SERVER_PORT": str(port),
                **env,
            },
            timeout=60,
        )
        return result, log.read_text().splitlines(), port

    return go


def test_the_command_runs_beside_the_server_and_gives_its_status(run, tmp_path):
    result, calls, port = run(
        "bash",
        "-c",
        'curl -sf "$SERVER_URL/health/"'
        ' && echo "pid $SERVER_PID url $SERVER_URL" > seen; exit 3',
    )

    assert result.returncode == 3, result.stderr
    seen = (tmp_path / "seen").read_text().split()
    assert seen[3] == f"http://127.0.0.1:{port}"
    pid = int(seen[1])
    # The server is stopped when the command ends: its port refuses within
    # 5 s (the TERM lands at once; the 5 s are the reaping's slack).
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
        except ConnectionRefusedError:
            break
        except ConnectionResetError:
            # The closing listener reset the connect: try until it refuses.
            # CI's pytest (sqlite) failed on it once (#773 retro).
            pass
        time.sleep(0.1)
    else:
        pytest.fail(f"the server, pid {pid}, still answers")
    assert len(calls) == 3
    assert calls[0] == "uv run python manage.py migrate --verbosity 0"
    assert calls[1] == "uv run python manage.py create_test_event"
    assert calls[2] == f"uv run python manage.py runserver 127.0.0.1:{port} --noreload"


def test_a_server_that_never_answers_stops_with_2_before_the_command(run, tmp_path):
    result, calls, port = run("touch", "ran", STUB_NO_SERVER="1")

    assert result.returncode == 2
    assert f"the server never answered at http://127.0.0.1:{port}" in result.stderr
    assert not (tmp_path / "ran").exists()


def test_no_command_stops_with_2_before_the_server(run):
    result, calls, _ = run()

    assert result.returncode == 2
    assert "give a COMMAND to run" in result.stderr
    assert calls == []


def test_outside_the_dev_image_it_runs_itself_through_dev_sh(run, tmp_path):
    result, calls, _ = run("testing/x.sh", "a b", dev_tools="")

    assert result.returncode == 0, result.stderr
    script = tmp_path / "server" / "tools" / "with-server.sh"
    assert calls == [f"dev.sh {script} testing/x.sh a b"]
