"""#52's kiosk laptop check, run by the verify driver in a kiosk laptop's
full-screen Chromium (D147, #554):

    VERIFY_RUN=k1 VERIFY_SERVER=django .claude/skills/verify/bin/drive --kiosk \\
        .claude/skills/verify/checks/kiosk_laptop.py

after `launch` and `seed` of that run. The kiosk opens `kiosk.php` with an
address and no login, as `extras/scripts/kiosk.sh` does. A coordinator,
through the legacy API in a session of its own, finds it in
`poll.kiosk.all`, applies the Welcome scene and names the kiosk Main, which
takes the Welcome page as a new name takes the current scene's page
(`kiosks.services.assign`), then applies the Racing scene, which gives Main
the Now Racing page, and asks for a reload. The log shows each step and the
window's size on each page.

The kiosk asks `poll.kiosk` every POLL_MS = 5000 ms (kiosk.js), and loads
the new page when the answer names one (or a reload). So each change shows
within POLL_MS + SLACK_MS = 5000 + 1000 ms of the reply that made it: one
poll, plus the 1000 ms test_kiosk_pages.py's
test_a_scene_reaches_the_kiosk_within_one_poll_with_no_stream gives the page
to load and draw (its 6000 ms against the same poll). The log prints that
second part, from the poll's reply to the new page's load: in this headed
Chromium under Xvfb it took 21 to 78 ms over 12 runs, idle and beside
tools/pytest-under-load.sh's 8 busy loops (#554), so the slack holds it
about 12 times over."""

import http.cookiejar
import json
import time
import urllib.parse
import urllib.request

from drive import PASSWORDS

# A new address each run, so the kiosk registers anew on a database that
# keeps an earlier run's kiosk on the page that run left it.
ADDRESS = f"kiosk-laptop-{int(time.time())}"
POLL_MS = 5000
SLACK_MS = 1000
# The window and the page against the screen; a scrollbar takes its width
# or height out of the client size.
WINDOW = """() => ({
  innerWidth, innerHeight,
  screenWidth: screen.width, screenHeight: screen.height,
  clientWidth: document.documentElement.clientWidth,
  clientHeight: document.documentElement.clientHeight,
  scrollWidth: document.documentElement.scrollWidth,
  scrollHeight: document.documentElement.scrollHeight,
})"""


class Coordinator:
    """The legacy API in a session of its own, logged in as RaceCoordinator."""

    def __init__(self, base):
        self.base = base
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )
        self.post(
            action="role.login",
            name="RaceCoordinator",
            password=PASSWORDS["RaceCoordinator"],
        )

    def _answer(self, request):
        request.add_header("Accept", "application/json")
        with self.opener.open(request, timeout=15) as reply:
            return json.load(reply)

    def post(self, **fields):
        data = urllib.parse.urlencode(fields).encode()
        answer = self._answer(urllib.request.Request(f"{self.base}/action.php", data))
        assert answer["outcome"]["summary"] == "success", answer
        return answer

    def query(self, name):
        query = urllib.parse.urlencode({"query": name})
        return self._answer(urllib.request.Request(f"{self.base}/action.php?{query}"))


def fills_the_screen(page, label):
    window = page.evaluate(WINDOW)
    print(f"window on {label}: {json.dumps(window)}")
    assert (window["screenWidth"], window["screenHeight"]) == (1920, 1080), window
    assert (window["innerWidth"], window["innerHeight"]) == (1920, 1080), window
    # No scrollbar: the client box is the whole window, and nothing overflows it.
    assert window["clientWidth"] == window["innerWidth"], window
    assert window["clientHeight"] == window["innerHeight"], window
    assert window["scrollWidth"] <= window["clientWidth"], window
    assert window["scrollHeight"] <= window["clientHeight"], window


def since_poll(loads, polls):
    """ms from the last `poll.kiosk` reply before the latest load to that
    load: the time the page took to act on the reply and load again."""
    reply = max(t for t in polls if t <= loads[-1])
    return round((loads[-1] - reply) * 1000)


def drive(page, shot):
    loads = []
    polls = []
    page.on("load", lambda: loads.append(time.monotonic()))
    page.on(
        "response",
        lambda r: "query=poll.kiosk&" in r.url and polls.append(time.monotonic()),
    )
    page.goto(f"/kiosk.php?address={ADDRESS}")
    page.wait_for_function("document.body.dataset.page === 'kiosks/identify.kiosk'")
    print(f"load 1 shows {page.evaluate('document.body.dataset.page')}")
    base = "{0.scheme}://{0.netloc}".format(urllib.parse.urlsplit(page.url))
    coordinator = Coordinator(base)

    listed = [
        k
        for k in coordinator.query("poll.kiosk.all")["kiosks"]
        if k["address"] == ADDRESS
    ]
    print(f"poll.kiosk.all lists {json.dumps(listed)}")
    assert len(listed) == 1, listed
    bound = POLL_MS + SLACK_MS
    # A kiosk is added with no name, and a scene moves kiosks by name.
    coordinator.post(action="scene.apply", name="Welcome")
    coordinator.post(action="kiosk.assign", address=ADDRESS, name="Main")
    page.wait_for_function(
        "document.body.dataset.page === 'kiosks/welcome.kiosk'", timeout=bound
    )
    page.wait_for_load_state("load")
    print(f"named Main under Welcome: load {len(loads)} shows kiosks/welcome.kiosk")
    fills_the_screen(page, "kiosks/welcome.kiosk")
    shot("kiosk-before-scene")

    count = len(loads)
    coordinator.post(action="scene.apply", name="Racing")
    applied = time.monotonic()
    page.wait_for_function(
        "document.body.dataset.page === 'kiosks/now-racing.kiosk'", timeout=bound
    )
    page.wait_for_load_state("load")
    seen = round((time.monotonic() - applied) * 1000)
    print(
        f"scene.apply Racing: kiosks/now-racing.kiosk after {seen} ms"
        f" (bound {POLL_MS} + {SLACK_MS} ms), load {len(loads)}"
        f" {since_poll(loads, polls)} ms after the poll reply"
    )
    assert len(loads) == count + 1, loads
    assert seen <= bound, seen
    fills_the_screen(page, "kiosks/now-racing.kiosk")
    shot("kiosk-after-scene")

    count = len(loads)
    coordinator.post(action="kiosk.reload", address=ADDRESS)
    asked = time.monotonic()
    deadline = asked + bound / 1000
    while len(loads) == count and time.monotonic() < deadline:
        page.wait_for_timeout(100)
    seen = round((time.monotonic() - asked) * 1000)
    print(
        f"kiosk.reload: load {len(loads)} after {seen} ms"
        f" (bound {POLL_MS} + {SLACK_MS} ms),"
        f" {since_poll(loads, polls)} ms after the poll reply,"
        f" shows {page.evaluate('document.body.dataset.page')}"
    )
    assert len(loads) == count + 1, loads
    assert seen <= bound, seen
    assert page.evaluate("document.body.dataset.page") == "kiosks/now-racing.kiosk"
    fills_the_screen(page, "kiosks/now-racing.kiosk after the reload")
