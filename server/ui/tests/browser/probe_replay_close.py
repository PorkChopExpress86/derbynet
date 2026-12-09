"""A probe for #702, which no suite collects: pytest takes this file only
when it is named. The replay page in WebKit, its camera's size changed
CHANGE_MS after each camera opens, for RUN_S. Each worker's cases take the
arms in turn, by the replay.js the page is served:

  base  replay.js at BASE, origin/master before #702's change to
        close_camera()
  head  the worktree's

The page beats to the console every 250 ms. A case hangs when no beat
comes for STALL_S, or when the harness's renderer guard kills its renderer
(`Page crashed`). Each case writes a line to PROBE_LOG
(var/probe-702/replay.log by default).

Run it from server/ under the load probe_webkit_detach.py names, and count
its log with that file's command:

    tools/dev.sh --lock tools/pytest-under-load.sh --loops 16 --browser webkit \\
        -m browser -n 8 --count 200 -p no:cacheprovider \\
        ui/tests/browser/probe_replay_close.py
"""

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from ui.tests.browser.probe_webkit_detach import my_renderers, next_arm, write

RUN_S = int(os.environ.get("PROBE_RUN_S", "90"))
STALL_S = int(os.environ.get("PROBE_STALL_S", "10"))
CHANGE_MS = int(os.environ.get("PROBE_CHANGE_MS", "200"))
ARMS = os.environ.get("PROBE_ARMS", "base,head").split(",")
LOG = Path(os.environ.get("PROBE_LOG", "var/probe-702/replay.log"))
BASE = os.environ.get("PROBE_BASE", "a9290876ad2b")
REPLAY_JS = "ui/static/ui/replay.js"
SERVER = Path(__file__).resolve().parents[3]

DRIVE = """(() => {
  if (location.pathname != '/replay/') return;
  let n = 0, opened_at = 0, i = 0;
  const sizes = ['1280x720', '640x480'];
  setInterval(() => console.log('[beat] ' + n), 250);
  setInterval(() => {
    const info = document.getElementById('recording-stream-size');
    const picker = document.getElementById('resolution-picker');
    if (!info || !picker || !info.textContent) { opened_at = 0; return; }
    if (!opened_at) { opened_at = performance.now(); return; }
    if (performance.now() - opened_at < CHANGE_MS) return;
    picker.value = sizes[i++ % 2];
    picker.dispatchEvent(new Event('change', {bubbles: true}));
    opened_at = 0;
    n++;
  }, 50);
})()""".replace("CHANGE_MS", str(CHANGE_MS))

STATE = {"cases": 0}


def replay_js(arm):
    if arm == "head":
        return (SERVER / REPLAY_JS).read_text()
    assert arm == "base", arm
    return subprocess.run(
        ["git", "show", f"{BASE}:server/{REPLAY_JS}"],
        cwd=SERVER,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_probe(login, event):
    arm = next_arm(ARMS, STATE)
    result = "ERR no result"
    try:
        source = replay_js(arm)
        page = login("RaceCoordinator")
        page.route(
            "**/static/ui/replay.js*",
            lambda route: route.fulfill(body=source, content_type="text/javascript"),
        )
        beats = []
        page.on(
            "console",
            lambda m: (
                beats.append((time.monotonic(), m.text))
                if m.text.startswith("[beat]")
                else None
            ),
        )
        page.add_init_script(DRIVE)
        page.goto("/replay/")
        start = time.monotonic()
        beats.append((start, "[beat] 0"))
        while time.monotonic() - start < RUN_S:
            page.wait_for_timeout(250)
            at, last = beats[-1]
            if time.monotonic() - at > STALL_S:
                killed = [pid for _, pid in my_renderers()]
                for pid in killed:
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except OSError:
                        pass
                result = f"HANG at {last!r} {at - start:.1f} s; killed {killed}"
                break
        else:
            changes = beats[-1][1].split()[1]
            result = f"OK {changes} changes in {time.monotonic() - start:.1f} s"
    except Exception as e:  # noqa: BLE001
        result = f"ERR {type(e).__name__}: {str(e).splitlines()[0][:150]}"
    finally:
        write(LOG, arm, result)
    assert result.startswith("OK"), result
