"""`tools/kiosk_demo.py` (#812 retro) against a real server with a database of
its own: what the kiosk pages have to show, and the race beside a command."""

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from tools import kiosk_demo

SERVER = Path(__file__).resolve().parents[1]

needs_suite_tools = pytest.mark.skipif(
    any(shutil.which(tool) is None for tool in ("bash", "curl", "jq", "xmllint")),
    reason="testing/import-roster.sh needs bash, curl, jq and xmllint",
)

# Run beside the race: saves what the event holds, then waits for a heat and
# an award's reveal.
PROBE = """
import json, sys, time
from tools.kiosk_demo import Session
crew = Session(sys.argv[1], "RaceCoordinator")
def heats():
    return sum(r["heats_run"] for r in crew.query("poll.coordinator")["rounds"])
seen = {name: crew.query(name) for name in ("racer.list", "award.list")}
seen["rounds"] = crew.query("poll.coordinator")["rounds"]
before, shown = heats(), False
for _ in range(80):
    shown = shown or crew.query("award.current").get("current", {}).get("reveal", False)
    if shown and heats() > before:
        break
    time.sleep(0.5)
seen["raced"], seen["shown"] = heats() - before, shown
json.dump(seen, open(sys.argv[2], "w"))
sys.exit(7)
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@needs_suite_tools
def test_the_demo_fills_the_event_and_races_beside_the_command(tmp_path):
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in ("DATABASE_URL", "DERBYNET_POSTGRES_HOST")
    }
    seen = tmp_path / "seen.json"
    demo = f"{sys.executable} tools/kiosk_demo.py"
    result = subprocess.run(
        [
            *("tools/with-server.sh", "bash", "-c"),
            f'{demo} "$SERVER_URL" {sys.executable} -c "$PROBE" "$SERVER_URL" "$SEEN"',
        ],
        cwd=SERVER,
        env={
            **env,
            "PYTHONPATH": str(SERVER),
            "PROBE": PROBE,
            "SEEN": str(seen),
            "DERBYNET_DEV_TOOLS": "1",
            "DERBYNET_DATA_DIR": str(tmp_path / "data"),
            "DERBYNET_WITH_SERVER_PORT": str(free_port()),
        },
        capture_output=True,
        text=True,
        timeout=180,
    )
    # The command's own status, through the demo and with-server.sh.
    assert result.returncode == 7, result.stderr
    found = json.loads(seen.read_text())
    racers = found["racer.list"]["racers"]
    assert len(racers) == 82
    assert all(racer["headshot"] and racer["car_photo"] for racer in racers)
    assert sum(not racer["passed"] for racer in racers) == len(racers[::6])
    assert len(found["award.list"]["awards"]) == len(kiosk_demo.AWARDS)
    data = tmp_path / "data" / "events" / "test-event"
    assert len(list((data / "slides").glob("slide*.png"))) == 3
    raced = [r for r in found["rounds"] if r["heats_run"] == r["heats_scheduled"]]
    assert len(raced) == kiosk_demo.ROUNDS_RACED
    assert all(r["heats_scheduled"] for r in found["rounds"])
    assert found["raced"] >= 1
    assert found["shown"] is True


def test_a_reply_that_is_no_success_stops_the_demo():
    replies = iter(
        ['{"outcome": {"summary": "success"}}', "<success/>", '{"summary": "failure"}']
    )

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(next(replies).encode())

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        session = kiosk_demo.Session(f"http://127.0.0.1:{server.server_port}", "Timer")
        session.post(action="timer-message")
        with pytest.raises(SystemExit, match="award.present.*failure"):
            session.post(action="award.present")
    finally:
        server.shutdown()
        server.server_close()


@needs_suite_tools
def test_a_server_that_does_not_answer_stops_the_demo():
    with pytest.raises(SystemExit, match="^reset-database.sh: "):
        kiosk_demo.fill(f"http://127.0.0.1:{free_port()}")


def test_an_error_beside_the_command_fails_a_run_whose_command_passed(
    monkeypatch, capfd
):
    def fails(base, over):
        raise SystemExit("no heat")

    monkeypatch.setattr(kiosk_demo, "fill", lambda base: None)
    monkeypatch.setattr(kiosk_demo, "heats", lambda base, over: None)
    monkeypatch.setattr(kiosk_demo, "awards", lambda base, over: None)
    assert kiosk_demo.main(["http://x", "true"]) == 0
    monkeypatch.setattr(kiosk_demo, "heats", fails)
    with pytest.raises(SystemExit, match="no heat"):
        kiosk_demo.main(["http://x", "sh", "-c", "sleep 1; echo ended >&2"])
    # Said while the command ran, not once it ended.
    assert capfd.readouterr().err.splitlines() == [
        "kiosk_demo: fails stopped: no heat",
        "ended",
    ]


def test_the_demo_needs_a_command(capsys):
    with pytest.raises(SystemExit):
        kiosk_demo.main(["http://x"])
    assert "give a COMMAND" in capsys.readouterr().err


@pytest.mark.parametrize("events", [0, 1, 2])
def test_the_slides_go_to_the_only_event(tmp_path, monkeypatch, events):
    monkeypatch.setenv("DERBYNET_DATA_DIR", str(tmp_path))
    for i in range(events):
        (tmp_path / "events" / f"event-{i}").mkdir(parents=True)
    found = kiosk_demo.slides_folder()
    assert found == (tmp_path / "events/event-0/slides" if events == 1 else None)
