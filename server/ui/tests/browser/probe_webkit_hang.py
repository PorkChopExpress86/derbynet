"""The probes for #702, which no suite collects: pytest takes this file
only when it is named. Each runs a page in WebKit for RUN_S, its cases
taking its arms in turn on every worker, and writes a line a case to
PROBE_LOG (var/probe-702/NAME.log by default).

`test_a_page_with_no_app_code` opens WebKit's mock camera into a `<video>`,
holds it REOPEN_MS and closes it, again and again:

  detach-first  `srcObject = null`, then the tracks stop, as replay.js's
                close_camera() did before #702
  stop-first    the tracks stop, then `srcObject = null`, in one task
  own-clone     the video holds clones of the tracks, which stop, then
                `srcObject = null` while the camera's own tracks are live,
                and those stop as detach-first's do: the video gives up
                stopped tracks of a live camera, as a page that does not
                own its stream can (#723)

It hangs when the page's 100 ms beat stops for STALL_S, or when the test's
own loop stops for WATCHDOG_S, where a thread kills the worker's renderers
so that no Playwright call waits on a hung page for good.

`test_the_replay_page` changes the replay page's camera size CHANGE_MS
after each camera opens, by the replay.js the page is served:

  base  replay.js at BASE, origin/master before #702's change to
        close_camera()
  head  the worktree's

It hangs when the page's 250 ms beat stops for STALL_S, or when the
harness's renderer guard kills its renderer (`Page crashed`).

The hang needs mixed load. Run each from server/ under 16 busy loops, with
the source checks looping in a second container under another prefix:

    while :; do tools/dev.sh tools/source-checks.sh; done
    tools/dev.sh --lock tools/pytest-under-load.sh --loops 16 --browser webkit \\
        -m browser -n 8 --count 480 -p no:cacheprovider \\
        ui/tests/browser/probe_webkit_hang.py::test_a_page_with_no_app_code
    tools/dev.sh --lock tools/pytest-under-load.sh --loops 16 --browser webkit \\
        -m browser -n 8 --count 600 -p no:cacheprovider \\
        ui/tests/browser/probe_webkit_hang.py::test_the_replay_page

and #723's, the no-app-code page's clone against its live give-up:

    tools/dev.sh --lock -e PROBE_ARMS=detach-first,own-clone \\
        -e PROBE_LOG=var/probe-723/clone.log tools/pytest-under-load.sh \\
        --loops 16 --browser webkit -m browser -n 8 --count 600 \\
        -p no:cacheprovider \\
        ui/tests/browser/probe_webkit_hang.py::test_a_page_with_no_app_code

and count a log by arm and by worker, with Fisher's exact test on its
arms, on one side for the first by name:

    tools/dev.sh uv run python ui/tests/browser/probe_webkit_hang.py LOG

`test_the_cost_of_the_clones` measures what #723's clones cost the replay
page, with no load, in each engine:

    tools/dev.sh -e PROBE_LOG=var/probe-723/cost-webkit.log uv run pytest \\
        -m browser --browser webkit -n 2 --count 20 -p no:cacheprovider \\
        ui/tests/browser/probe_webkit_hang.py::test_the_cost_of_the_clones
    tools/dev.sh uv run python ui/tests/browser/probe_webkit_hang.py \\
        --cost var/probe-723/cost-webkit.log
"""

import http.server
import math
import os
import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

import pytest

RUN_S = int(os.environ.get("PROBE_RUN_S", "90"))
STALL_S = int(os.environ.get("PROBE_STALL_S", "10"))
WATCHDOG_S = int(os.environ.get("PROBE_WATCHDOG_S", "30"))
REOPEN_MS = int(os.environ.get("PROBE_REOPEN_MS", "200"))
CHANGE_MS = int(os.environ.get("PROBE_CHANGE_MS", "200"))
BASE = os.environ.get("PROBE_BASE", "a9290876ad2b")
COST_BASE = os.environ.get("PROBE_COST_BASE", "bca7eaf17865")
COST_WARM_S = int(os.environ.get("PROBE_COST_WARM_S", "10"))
COST_S = int(os.environ.get("PROBE_COST_S", "20"))
REPLAY_JS = "ui/static/ui/replay.js"
SERVER = Path(__file__).resolve().parents[3]

PAGE = """<!doctype html><html><body>
<video id=preview muted playsinline autoplay></video><script>
window.__beat = 0; window.__n = 0; window.__err = null;
setInterval(() => { window.__beat++; }, 100);
const ARM = '%(arm)s', W = 640, H = 480, REOPEN_MS = %(reopen)d;
const md = navigator.mediaDevices, preview = document.getElementById('preview');
const step = (n) => console.log('[step] ' + n);
// The video gives its stream up, and the page records which tracks it held
// and the camera's, each [id, readyState], for the probe's own test.
function give_up(s) {
  const tracks = (x) => x.getTracks().map((t) => [t.id, t.readyState]);
  window.__gave_up = {video: tracks(preview.srcObject), camera: tracks(s)};
  preview.srcObject = null;
}
async function cycle() {
  step('enum');
  const d = await md.enumerateDevices();
  const id = d.filter((x) => x.kind == 'videoinput')[0].deviceId;
  step('gum');
  const video = {deviceId: {exact: id}, width: {exact: W}, height: {exact: H}};
  const s = await md.getUserMedia({video: video, audio: false});
  step('opened');
  const held = ARM == 'own-clone'
    ? new MediaStream(s.getTracks().map((t) => t.clone())) : s;
  preview.srcObject = held;
  await new Promise((r) => setTimeout(r, REOPEN_MS));
  step('close');
  if (ARM == 'stop-first') {
    s.getTracks().forEach((t) => t.stop());
    give_up(s);
    return;
  }
  if (ARM == 'own-clone') held.getTracks().forEach((t) => t.stop());
  else if (ARM != 'detach-first') throw new Error('no arm ' + ARM);
  const ended = Promise.resolve();
  give_up(s);
  await ended;
  s.getTracks().forEach((t) => t.stop());
}
(async () => {
  try {
    for (;;) { await cycle(); window.__n++; }
  } catch (e) {
    window.__err = String(e);
    console.log('[err] ' + e);
  }
})();
</script></body></html>"""

STATE = {"browser": None, "tick": 0.0, "armed": False, "fired": []}
CASES = {}


def my_renderers():
    """(resident kB, pid) of each WPEWebProcess under this process."""
    me, found = os.getpid(), []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            if Path(f"/proc/{pid}/comm").read_text().strip() != "WPEWebProcess":
                continue
            status = Path(f"/proc/{pid}/status").read_text()
            rss = int(status.split("VmRSS:")[1].split()[0])
            parent = pid
            while parent not in ("0", "1"):
                parent = (
                    Path(f"/proc/{parent}/status")
                    .read_text()
                    .split("PPid:")[1]
                    .split()[0]
                )
                if int(parent) == me:
                    found.append((rss, int(pid)))
                    break
        except OSError, IndexError:
            continue
    return found


def kill_renderers():
    found = my_renderers()
    for _, pid in found:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return found


def watchdog():
    while True:
        time.sleep(1)
        if STATE["armed"] and time.monotonic() - STATE["tick"] > WATCHDOG_S:
            STATE["fired"].append(kill_renderers())
            STATE["tick"] = time.monotonic()


def write(name, arm, line):
    log = Path(os.environ.get("PROBE_LOG", f"var/probe-702/{name}.log"))
    log.parent.mkdir(parents=True, exist_ok=True)
    worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
    with log.open("a") as f:
        f.write(f"{time.strftime('%H:%M:%S')} {worker} {arm} {line}\n")


def tick():
    STATE["tick"] = time.monotonic()


def next_arm(name, default):
    """This worker's next arm of the probe `name`, from PROBE_ARMS or
    `default`: its cases take them in turn, and workers start on different
    ones, so every arm runs beside the others."""
    arms = os.environ.get("PROBE_ARMS", default).split(",")
    worker = int(os.environ.get("PYTEST_XDIST_WORKER", "gw0")[2:])
    CASES[name] = CASES.get(name, 0) + 1
    return arms[(worker + CASES[name] - 1) % len(arms)]


def test_a_page_with_no_app_code(browser_type, browser_type_launch_args):
    if not any(t.name == "probe-watchdog" for t in threading.enumerate()):
        threading.Thread(target=watchdog, daemon=True, name="probe-watchdog").start()
    arm = next_arm("detach", "detach-first,stop-first")
    body = (PAGE % {"arm": arm, "reopen": REOPEN_MS}).encode()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    result = "ERR no result"
    seen = ["", ""]
    fired = len(STATE["fired"])
    tick()
    STATE["armed"] = True
    context = None
    try:
        if STATE["browser"] is None or not STATE["browser"].is_connected():
            STATE["browser"] = browser_type.launch(**browser_type_launch_args)
            write("detach", arm, "LAUNCH")
        context = STATE["browser"].new_context(permissions=["camera", "microphone"])
        tick()
        page = context.new_page()
        page.on(
            "console",
            lambda m: (
                seen.append(m.text) if m.text.startswith(("[step]", "[err]")) else None
            ),
        )
        tick()
        page.goto(f"http://localhost:{server.server_port}/probe", timeout=20000)
        start = time.monotonic()
        beat = 0
        while time.monotonic() - start < RUN_S:
            tick()
            try:
                page.wait_for_function(
                    f"window.__beat > {beat}", timeout=STALL_S * 1000
                )
            except Exception as e:  # noqa: BLE001
                killed = kill_renderers()
                result = (
                    f"HANG at {seen[-2:]} {time.monotonic() - start:.1f} s "
                    f"({type(e).__name__}); killed {killed}"
                )
                break
            tick()
            # one read: the beat's count, which the next turn waits to pass
            beat, n, err = page.evaluate("[window.__beat, window.__n, window.__err]")
            if err is not None:
                result = f"ERR page {err}"
                break
            tick()
            time.sleep(0.5)
        else:
            result = f"OK {n} cycles in {time.monotonic() - start:.1f} s"
    except Exception as e:  # noqa: BLE001
        result = f"ERR {type(e).__name__}: {str(e).splitlines()[0][:150]}"
    if len(STATE["fired"]) > fired:
        killed = STATE["fired"][fired:]
        result = f"HANG watchdog at {seen[-2:]}; killed {killed}; then {result}"
    try:
        tick()
        if context is not None:
            context.close()
    except Exception as e:  # noqa: BLE001
        write("detach", arm, f"CLOSE-ERR {type(e).__name__}")
    if len(STATE["fired"]) > fired and not result.startswith("HANG"):
        result = f"HANG watchdog in close at {seen[-2:]}; then {result}"
    STATE["armed"] = False
    server.shutdown()
    write("detach", arm, result)
    assert result.startswith("OK"), result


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
def test_the_replay_page(login, event):
    arm = next_arm("replay", "base,head")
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
        write("replay", arm, result)
    assert result.startswith("OK"), result


CLONE_FILES = [
    "ui/static/ui/circular-frame-buffer.js",
    "ui/static/ui/camera-test.js",
    "ui/static/ui/replay.js",
]

# The ring's camera frames and the preview's presented frames a second over
# `ms`, the preview's counted by requestVideoFrameCallback.
RATES = """async (ms) => {
  const preview = document.getElementById('preview');
  let shown = 0;
  let counting = true;
  preview.requestVideoFrameCallback(function on_frame() {
    if (!counting) return;
    shown++;
    preview.requestVideoFrameCallback(on_frame);
  });
  const ring = g_recorder;
  const kept = ring.frames_captured();
  const start = performance.now();
  await new Promise((r) => setTimeout(r, ms));
  counting = false;
  const seconds = (performance.now() - start) / 1000;
  return [(ring.frames_captured() - kept) / seconds, shown / seconds];
}"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_cost_of_the_clones(login, event):
    """#723's cost: the replay page with its camera open, served the three
    files #723 changed from COST_BASE (`base`) or the worktree (`head`). It
    waits COST_WARM_S, then counts COST_S of the ring's and the preview's
    frame rates, and adds up this worker's WebKit renderers' resident
    memory (none in Chromium)."""
    arm = next_arm("cost", "base,head")
    result = "ERR no result"
    try:
        sources = {
            path: (SERVER / path).read_text()
            if arm == "head"
            else subprocess.run(
                ["git", "show", f"{COST_BASE}:server/{path}"],
                cwd=SERVER,
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            for path in CLONE_FILES
        }
        page = login("RaceCoordinator")
        for path, source in sources.items():
            page.route(
                f"**/static/{path.removeprefix('ui/static/')}*",
                lambda route, body=source: route.fulfill(
                    body=body, content_type="text/javascript"
                ),
            )
        page.goto("/replay/")
        page.wait_for_function("window.g_recorder && g_recorder.frames_captured() > 0")
        page.wait_for_timeout(COST_WARM_S * 1000)
        ring, preview = page.evaluate(RATES, COST_S * 1000)
        resident = sum(kb for kb, _ in my_renderers())
        result = (
            f"OK ring {ring:.1f} fps, preview {preview:.1f} fps, "
            f"renderers {resident} kB"
        )
    except Exception as e:  # noqa: BLE001
        result = f"ERR {type(e).__name__}: {str(e).splitlines()[0][:150]}"
    finally:
        write("cost", arm, result)
    assert result.startswith("OK"), result


def costs(text):
    """Each arm's count of cases that did not end OK, and the mean, lowest
    and highest of the figures of those that did."""
    figures, bad = {}, Counter()
    for line in text.splitlines():
        _, _, arm, kind, *rest = line.split(" ", 4) + [""]
        figures.setdefault(arm, [])
        if kind != "OK":
            bad[arm] += 1
            continue
        numbers = [float(word) for word in rest[0].replace(",", "").split()[1::3]]
        figures[arm].append(numbers)
    out = []
    for arm in sorted(figures):
        rows = figures[arm]
        cells = []
        if not rows:
            out.append(f"{arm}: 0 OK, {bad[arm]} not OK")
            continue
        columns = zip(*rows, strict=True)
        for name, column in zip(
            ["ring fps", "preview fps", "renderers kB"], columns, strict=True
        ):
            cells.append(
                f"{name} {sum(column) / len(column):.1f} "
                f"({min(column):.1f} to {max(column):.1f})"
            )
        out.append(f"{arm}: {len(rows)} OK, {bad[arm]} not OK; " + ", ".join(cells))
    return "\n".join(out)


def fisher(a_bad, a_all, b_bad, b_all):
    """Fisher's exact test of the bad cases in arm a against arm b: (p on
    both sides, p that a has as many bad cases or more)."""
    bad, cases = a_bad + b_bad, a_all + b_all

    def chance(k):
        return math.comb(a_all, k) * math.comb(b_all, bad - k) / math.comb(cases, bad)

    possible = range(max(0, bad - b_all), min(bad, a_all) + 1)
    seen = chance(a_bad)
    two = sum(chance(k) for k in possible if chance(k) <= seen * (1 + 1e-9))
    one = sum(chance(k) for k in possible if k >= a_bad)
    return two, one


def worker_order(worker):
    return len(worker), worker


def summarize(text):
    """The report for a probe log: each arm's cases by how they ended, the
    cases that did not end OK by worker, and Fisher's p for a log of two arms."""
    ends, by_worker, arms = Counter(), Counter(), []
    for line in text.splitlines():
        _, worker, arm, kind, *_ = line.split(" ", 4) + [""]
        if kind in ("LAUNCH", "CLOSE-ERR"):
            continue
        if arm not in arms:
            arms.append(arm)
        ends[arm, kind] += 1
        by_worker[arm, worker, kind != "OK"] += 1
    arms.sort()
    out = []
    for arm in arms:
        kinds = {kind: n for (a, kind), n in sorted(ends.items()) if a == arm}
        out.append(f"{arm}: {sum(kinds.values())} cases, {kinds}")
        shares = []
        for worker in sorted(
            {w for (a, w, _) in by_worker if a == arm}, key=worker_order
        ):
            bad, good = by_worker[arm, worker, True], by_worker[arm, worker, False]
            shares.append(f"{worker} {bad}/{bad + good}")
        out.append("  not OK by worker: " + ", ".join(shares))
    if len(arms) == 2:
        counts = []
        for arm in arms:
            cases = sum(n for (a, _), n in ends.items() if a == arm)
            counts += [cases - ends[arm, "OK"], cases]
        two, one = fisher(*counts)
        out.append(
            f"Fisher's exact test, {arms[0]} {counts[0]}/{counts[1]} against "
            f"{arms[1]} {counts[2]}/{counts[3]} not OK: p = {two:.4g} two-sided, "
            f"{one:.4g} one-sided ({arms[0]} more)"
        )
    return "\n".join(out)


def main(argv):
    """The report for the log `argv` names: a cost log's after `--cost`."""
    if argv[0] == "--cost":
        return costs(Path(argv[1]).read_text())
    return summarize(Path(argv[0]).read_text())


if __name__ == "__main__":
    print(main(sys.argv[1:]))
