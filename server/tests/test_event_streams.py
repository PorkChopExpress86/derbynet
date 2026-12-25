"""checks.sh's client of `/events`, `docker/ci/event_streams.py` (#819), against
a stand-in server that breaks in one way at a time.

checks.sh events takes the client's word that the image streams, so each way
the image can fail has to fail it too, with a line that says which."""

import importlib.util
import json
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parents[2]
CLIENT = ROOT / "server" / "docker" / "ci" / "event_streams.py"


@pytest.fixture
def client(monkeypatch):
    """The client, with a limit that is quick to reach."""
    spec = importlib.util.spec_from_file_location("event_streams", CLIENT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "MAX_STREAMS", 4)
    return module


@dataclass
class Server:
    """How the stand-in behaves, a path prefix for each way in."""

    limit: int = 4
    status: int = 200
    login: str = "success"
    page_after: float = 0
    # Per way in: how late a notice comes, the topic it names, and when the
    # stream ends or whether it says nothing from the start.
    late: dict[str, float] = field(default_factory=dict)
    topic: str = "kiosk"
    ends_after: dict[str, float] = field(default_factory=dict)
    silent: tuple[str, ...] = ()
    open: int = 0
    applied: list[float] = field(default_factory=list)
    names: list[str] = field(default_factory=list)


@pytest.fixture
def serve():
    """`serve(server)`: runs the stand-in, and returns its address."""
    running = []

    def start(server: Server) -> str:
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, status, body=b""):
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                size = int(self.headers["Content-Length"])
                sent = parse_qs(self.rfile.read(size).decode())
                summary = "success"
                if sent["action"] == ["scene.apply"]:
                    server.names += sent["name"]
                    server.applied.append(time.monotonic())
                else:
                    summary = server.login
                self.answer(200, json.dumps({"outcome": {"summary": summary}}).encode())

            def do_GET(self):
                url = urlsplit(self.path)
                if url.path.endswith("/events"):
                    self.stream(url.path.removesuffix("/events"))
                elif url.path.endswith("/index.php"):
                    time.sleep(server.page_after)
                    self.answer(200)
                else:
                    scenes = [{"name": "Racing"}, {"name": "Awards"}]
                    self.answer(200, json.dumps({"scenes": scenes}).encode())

            def stream(self, way):
                if way in server.silent:
                    time.sleep(2)
                if server.status != 200 or server.open >= server.limit:
                    self.answer(503 if server.status == 200 else server.status)
                    return
                server.open += 1
                self.send_response(200)
                self.end_headers()
                began, sent = time.monotonic(), 0
                self.wfile.write(b": alive\nevent: kiosk\ndata: 0\n\n")
                while time.monotonic() < began + server.ends_after.get(way, 30):
                    due = [t + server.late.get(way, 0) for t in server.applied]
                    if sent < len(due) and time.monotonic() >= due[sent]:
                        sent += 1
                        event = f"event: {server.topic}\ndata: {sent}\n\n"
                        self.wfile.write(event.encode())
                    time.sleep(0.01)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        # A client that left is no news here.
        httpd.handle_error = lambda *args: None
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        running.append(httpd)
        return f"http://127.0.0.1:{httpd.server_address[1]}"

    yield start
    for httpd in running:
        httpd.shutdown()


def run(client, monkeypatch, base: str, *options: str) -> int:
    ways = [f"one={base}", f"two={base}/two"]
    monkeypatch.setattr(sys, "argv", ["event_streams.py", *options, *ways])
    return client.main()


def test_a_server_that_streams_passes(client, serve, monkeypatch, capsys):
    server = Server()
    began = time.monotonic()

    assert run(client, monkeypatch, serve(server), "--fill", "2") == 0

    assert time.monotonic() - began >= 2
    assert server.names == ["Racing", "Awards", "Racing", "Awards"]
    out, err = capsys.readouterr()
    assert err == ""
    lines = out.splitlines()
    assert lines[0] == "streams open: one, two"
    assert [n for n, line in enumerate(lines) if line.startswith("scene.apply ")] == [
        1,
        2,
        3,
        7,
    ]
    assert " s (one), " in lines[1]
    assert lines[1].endswith(" s (two)")
    assert lines[4].startswith("with 4 streams open, /index.php: 200 in ")
    assert lines[5].startswith("one stream more: 503 in ")


def test_without_fill_it_opens_one_stream_by_each_way(client, serve, monkeypatch):
    server = Server()

    assert run(client, monkeypatch, serve(server), "0") == 0

    assert server.open == 2


@pytest.mark.parametrize(
    ("broken", "line"),
    [
        ({"status": 204}, "one: /events answered 204, not a stream"),
        ({"silent": ("/two",)}, "two: /events sent nothing in 1 s"),
        ({"late": {"/two": 1.3}}, "two: no kiosk notice in 1.0 s"),
        ({"topic": "race"}, "one, two: no kiosk notice in 1.0 s"),
        ({"ends_after": {"/two": 0.5}}, "two: the stream ended after 0.5 s"),
        ({"login": "failure"}, "role.login failed: {'summary': 'failure'}"),
        ({"page_after": 1.3}, "/index.php took 1.3"),
        ({"limit": 3}, "one: /events answered 503, not a stream"),
        ({"limit": 5}, "stream 5 answered 200, not 503"),
    ],
)
def test_each_way_to_fail_ends_it_with_a_line(
    client, serve, monkeypatch, capsys, broken, line
):
    if "silent" in broken:
        monkeypatch.setattr(client, "SILENCE", 1)

    assert run(client, monkeypatch, serve(Server(**broken)), "--fill", "1") == 1

    err = capsys.readouterr().err
    assert err.startswith(line), err
    assert err.count("\n") == 1


def test_the_script_exits_as_the_check_does():
    """checks.sh runs it as a script and reads its exit status. Nothing listens
    on this port."""
    ran = subprocess.run(
        [sys.executable, "-I", str(CLIENT), "0", "one=http://127.0.0.1:9"],
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert ran.returncode == 1
    assert ran.stderr.startswith("one: /events gave no answer (ConnectionRefused")
    assert ran.stderr.count("\n") == 1
