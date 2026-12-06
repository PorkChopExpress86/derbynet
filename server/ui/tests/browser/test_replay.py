"""The replay page and the remote camera in a browser (#53), with
Chromium's two fake cameras, or WebKit's two mock ones (`CAMERAS`).

- The setup's camera, resolution and frame rate survive a reload (D9).
- A heat driven through the legacy API, `heat.select` and the timer's
  STARTED and FINISHED, replays: the page records the post-roll, plays a
  clip cut to the longest-clip setting (D18), posts `replay-started` and
  `replay-ended` to the kiosk frame, and uploads the first showing.
- The parity boxes of `replay.php` and `camera.php`, the remote camera over
  WebRTC with no ICE server, and with only ICE URLs Chromium refuses
  stored, which the server drops (#259), and C32's websocket flush.
- The screenshots of the setup screen and the camera page at both sizes.
- Now racing inside the replay page holds its board through a replay and
  lingers after it (#52); through a replay it pauses no animation, applies
  a poll reply still out, and after it lands the rows page's places again
  while the columnar page takes the next lineup at once (#494, D137).
"""

import re

import pytest
from playwright.sync_api import expect

from core.models import RaceSettings
from racing.services import replay
from ui.tests.browser.conftest import (
    PLAIN_HTTP_HOST,
    assert_accessible,
    close_tab,
    shoot,
)
from ui.tests.browser.helpers import post_message
from ui.tests.browser.tab_closing import after_the_stop, at_the_server
from ui.tests.race import race_setup, run_heat, scheduled

# Each frame records the messages posted to it, so a test can read what the
# replay page told the kiosk frame.
RECORD_MESSAGES = """window.__messages = [];
window.addEventListener('message', (e) => window.__messages.push(e.data));"""


@pytest.fixture
def videos(event, tmp_path):
    folder = tmp_path / "videos"
    folder.mkdir()
    RaceSettings.objects.filter(event=event).update(video_directory=str(folder))
    return folder


def stream_info(page):
    return page.locator("#recording-stream-size")


def open_replay(page, url="/replay/"):
    page.goto(url)
    expect(stream_info(page)).to_have_text(re.compile(r"^\d+x\d+, \d+ fps$"))


def replay_state(page):
    return page.locator("#replay")


def proceed(page):
    page.get_by_label("Change to fullscreen").uncheck()
    page.get_by_role("button", name="Proceed").click()
    expect(page.locator("#interior")).to_be_visible()
    expect(replay_state(page)).to_have_attribute("data-replay-state", "watching")


def kiosk_frame(page):
    expect(page.frame_locator("#interior").locator("body")).to_be_visible()
    return page.locator("#interior").element_handle().content_frame()


def fast_replays(event, **fields):
    RaceSettings.objects.filter(event=event).update(
        replay_num_showings=1, replay_rate=100, **fields
    )


def track_settings(page) -> dict:
    return page.evaluate(
        "() => { const t = document.getElementById('preview').srcObject"
        ".getVideoTracks()[0]; const s = t.getSettings();"
        " return {label: t.label, width: s.width, height: s.height,"
        " frameRate: Math.round(s.frameRate)}; }"
    )


# Each engine's two cameras, by label: Chromium's fake ones
# (--use-fake-device-for-media-stream) and WebKit's mock ones, which
# `engine_options` grants (#553).
CAMERAS = {
    "chromium": ("fake_device_0", "fake_device_1"),
    "webkit": ("Mock video device 1", "Mock video device 2"),
}


def cameras(page) -> tuple[str, str]:
    return CAMERAS[page.context.browser.browser_type.name]


# ----- the setup screen ------------------------------------------------------------


def test_the_camera_resolution_and_frame_rate_survive_a_reload(login, event):
    """Acceptance (D9): chosen on the setup screen, asked for as exact
    constraints, remembered by this browser."""
    page = login("RaceCoordinator")
    first, second = cameras(page)
    open_replay(page)
    assert_accessible(page)
    shoot(page, "replay-setup")

    page.get_by_label("Camera", exact=True).select_option(label=second)
    expect(stream_info(page)).to_have_text(re.compile(r"^\d+x\d+, \d+ fps$"))
    page.get_by_label("Resolution").select_option("1280x720")
    expect(stream_info(page)).to_have_text(re.compile(r"^1280x720, "))
    page.get_by_label("Frame rate").select_option("15")
    expect(stream_info(page)).to_have_text("1280x720, 15 fps")

    page.reload()

    expect(stream_info(page)).to_have_text("1280x720, 15 fps")
    camera = page.get_by_label("Camera", exact=True)
    expect(camera.locator("option:checked")).to_have_text(second)
    expect(page.get_by_label("Resolution")).to_have_value("1280x720")
    expect(page.get_by_label("Frame rate")).to_have_value("15")
    assert track_settings(page) == {
        "label": second,
        "width": 1280,
        "height": 720,
        "frameRate": 15,
    }


def test_a_quick_change_of_camera_and_size_opens_the_last_choice(login, event):
    """A camera still opening at its old size made the next request, for a
    new size, fail as overconstrained (3 runs in 5 before the requests were
    queued, found by the verify run)."""
    page = login("RaceCoordinator")
    first, second = cameras(page)
    open_replay(page)

    page.get_by_label("Camera", exact=True).select_option(label=second)
    page.get_by_label("Resolution").select_option("1280x720")

    expect(stream_info(page)).to_have_text(re.compile(r"^1280x720, "))
    expect(page.locator("#camera-error")).to_be_hidden()
    assert track_settings(page)["label"] == second


def test_a_size_the_camera_cannot_give_says_so_and_opens_its_own(login, event):
    page = login("RaceCoordinator")
    first, second = cameras(page)
    page.evaluate(
        "localStorage.setItem('derbynet.replay.camera', JSON.stringify("
        "{deviceId: 'gone', label: 'unplugged', width: 1280, height: 720,"
        " frameRate: 15}))"
    )
    open_replay(page)
    # An unknown camera falls back to the first, at its own size.
    expect(page.locator("#device-picker option:checked")).to_have_text(first)

    page.evaluate(
        "(label) => localStorage.setItem('derbynet.replay.camera', JSON.stringify("
        "{deviceId: 'stale', label, width: 1280, height: 720, frameRate: 200}))",
        first,
    )
    page.reload()

    expect(page.locator("#camera-error")).to_contain_text(
        "This camera cannot record at 1280 × 720, 200 fps"
    )
    expect(stream_info(page)).to_have_text(re.compile(r"^\d+x\d+, \d+ fps$"))
    # A failed open, such as a busy camera, keeps the operator's choice.
    assert saved_choice(page) == {
        "deviceId": "stale",
        "label": first,
        "width": 1280,
        "height": 720,
        "frameRate": 200,
    }


def saved_choice(page) -> dict:
    return page.evaluate("JSON.parse(localStorage.getItem('derbynet.replay.camera'))")


def test_an_unplugged_camera_stays_remembered(login, event):
    """The page opens another camera meanwhile, and keeps the choice for
    when the camera is back, until the operator chooses again."""
    page = login("RaceCoordinator")
    first, second = cameras(page)
    gone = {
        "deviceId": "gone",
        "label": "unplugged",
        "width": 1280,
        "height": 720,
        "frameRate": 15,
    }
    page.evaluate(
        "(c) => localStorage.setItem('derbynet.replay.camera', JSON.stringify(c))",
        gone,
    )
    open_replay(page)
    expect(page.locator("#device-picker option:checked")).to_have_text(first)
    assert saved_choice(page) == gone

    page.get_by_label("Frame rate").select_option("15")
    expect(stream_info(page)).to_have_text(re.compile(r", 15 fps$"))
    assert saved_choice(page)["label"] == first


def test_the_setup_shows_the_replay_settings(login, event):
    RaceSettings.objects.filter(event=event).update(
        replay_skipback_ms=4000, replay_post_roll_ms=2000, replay_max_clip_ms=5000
    )
    page = login("RaceCoordinator")
    page.goto("/replay.php?address=Lane%20cam")
    page.wait_for_url(re.compile(r"/replay/\?address=Lane%20cam$"))
    settings = page.locator("[data-replay-settings]")
    expect(settings.locator('[data-setting="clip"]')).to_have_text("5 s")
    expect(settings.get_by_role("link", name="Change in Settings")).to_have_attribute(
        "href", "/settings/#replay"
    )
    expect(page.get_by_label("URL")).to_have_value(
        re.compile(r"^//[^/]+/kiosk\.php\?address=Lane cam$")
    )


def test_a_browser_without_media_recorder_is_told(login, event):
    page = login("RaceCoordinator")
    page.add_init_script("delete window.MediaRecorder")
    page.goto("/replay/")
    warning = page.locator("#recorder-warning")
    expect(warning).to_contain_text("This browser does not support MediaRecorder.")
    expect(warning).to_contain_text("Mozilla")


@pytest.mark.chromium_only(
    reason=(
        "Chromium's --host-resolver-rules, which resolves PLAIN_HTTP_HOST to the live "
        "server; a real Safari's insecure-context camera path is #569's"
    )
)
@pytest.mark.parametrize("path", ["/replay/", "/replay/camera/"])
def test_plain_http_away_from_localhost_links_to_https(
    login, live_server, page_errors, path
):
    page = login("anonymous")
    port = live_server.url.rsplit(":", 1)[1]
    page.goto(f"http://{PLAIN_HTTP_HOST}:{port}/login/?all")
    page.locator('button[data-role="RaceCoordinator"]').click()
    page.get_by_label("Password").fill("doyourbest")
    page.get_by_label("Password").press("Enter")
    page.wait_for_url(re.compile(r"/$"))
    page.goto(f"http://{PLAIN_HTTP_HOST}:{port}{path}")
    warning = page.locator("#no-camera-warning")
    expect(warning).to_contain_text("Access to cameras is blocked.")
    # The host name alone, with no port, as replay.php and camera.php build
    # it from window.location.hostname.
    expect(warning.get_by_role("link")).to_have_attribute(
        "href", f"https://{PLAIN_HTTP_HOST}{path}"
    )


def test_debug_shows_the_log_on_both_pages(login, event):
    page = login("RaceCoordinator")
    # The first page to poll gets HELLO; a second within 10 s does not.
    open_replay(page, "/replay/?debug")
    expect(page.locator("#log")).to_contain_text("HELLO")
    page.goto("/replay/")
    expect(page.locator("#debug")).to_be_hidden()
    page.goto("/replay/camera/?debug")
    expect(page.locator("#log")).to_be_visible()


# ----- a heat replays --------------------------------------------------------------


def post(page, **form):
    reply = page.request.post("/action.php", form=form)
    assert reply.ok and "success" in reply.text(), reply.text()
    return reply


def timer(page, message, **fields):
    return post(page, action="timer-message", message=message, **fields)


@pytest.mark.parametrize(
    "upload",
    [
        pytest.param(
            True,
            id="uploads",
            marks=pytest.mark.chromium_only(
                reason=(
                    "MediaRecorder, which uploads the clip: Playwright's WebKit "
                    "build has none (ReferenceError: Can't find variable: "
                    "MediaRecorder); a real Safari's upload is #569's"
                )
            ),
        ),
        pytest.param(False, id="no-upload"),
    ],
)
@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_heat_replays_with_the_clip_window_and_uploads(login, event, videos, upload):
    """Acceptance (D18): with a post-roll of 2 s, a skipback of 4 s and a
    longest clip of 5 s, the clip runs 5 s and ends 2 s after the finish.
    The kiosk frame hears `replay-started` and `replay-ended`, and its page,
    no now-racing page, does not pause (D140). With uploads on, the first
    showing is uploaded under the START name; with them off, nothing is."""
    fast_replays(
        event,
        replay_skipback_ms=4000,
        replay_post_roll_ms=2000,
        replay_max_clip_ms=5000,
        upload_videos=upload,
    )
    wolves = scheduled(race_setup(event, groups=(("Wolves", 4),))["Wolves"], race=False)
    page = login("RaceCoordinator")
    page.context.add_init_script(RECORD_MESSAGES)
    open_replay(page)
    proceed(page)
    frame = kiosk_frame(page)
    # More than the 5 s clip in the ring before the finish.
    page.wait_for_timeout(3500)

    post(page, action="heat.select", roundid=str(wolves.pk), heat="1", now_racing="1")
    timer(page, "HELLO")
    timer(page, "IDENTIFIED", lane_count="4", timer="Test", human="Test Timer")
    timer(page, "STARTED")
    page.wait_for_timeout(1000)
    timer(page, "FINISHED", lane1="2.1", lane2="2.2", lane3="2.3", lane4="2.4")

    expect(replay_state(page)).to_have_attribute(
        "data-replay-state", "playing", timeout=5000
    )
    expect(page.locator("#playback-background")).to_be_visible()
    assert frame.evaluate("window.__messages") == ["replay-started"]
    # The frame's page is no now-racing page, so it does not pause (D140).
    assert frame.evaluate("window.Kiosk.paused") is False
    clip = page.evaluate("g_last_clip")
    assert clip["root"] == "Wolves_Round1_Heat01"
    assert clip["end"] - clip["finish"] == 2000
    # A fake camera frame comes every 50 ms, and a loaded machine skips some.
    assert 0 <= clip["end"] - clip["last"] < 250, clip
    assert 4750 <= clip["last"] - clip["first"] <= 5000, clip
    assert clip["first"] >= clip["start"]

    expect(replay_state(page)).to_have_attribute(
        "data-replay-state", "watching", timeout=10000
    )
    expect(page.locator("#playback-background")).to_be_hidden()
    assert frame.evaluate("window.__messages") == ["replay-started", "replay-ended"]
    assert frame.evaluate("window.Kiosk.paused") is False
    if not upload:
        # one read: with uploads off `start_playback` records nothing
        # (replay.js:193), so no upload can come later.
        assert list(videos.iterdir()) == []
        return
    for _ in range(100):
        if list(videos.iterdir()):
            break
        page.wait_for_timeout(100)
    [video] = list(videos.iterdir())
    assert video.name == "Wolves_Round1_Heat01.mkv"
    assert video.stat().st_size > 0


# The now-racing frame logs, on its own clock, each replay message, a
# snapshot of every animation's name and play state once kiosk-now-racing.js
# has heard the message, each animation that starts, each change of its
# banner title's text, each place that lands, with how many places show a
# number then, and each lane that takes the winner's glow.
# A place lands, and a lane glows, when it takes the class it lacked, so a
# landing is logged once however often the poll writes it again. Its
# `query=poll` requests are read from the frame's resource timings on the
# same clock.
RECORD_NOW_RACING = """window.__log = [];
performance.setResourceTimingBufferSize(10000);
window.addEventListener('message', (e) => {
  window.__log.push({at: performance.now(), message: e.data});
  setTimeout(() => window.__log.push({after: e.data,
    animations: document.getAnimations().map((a) =>
      ({name: a.animationName || '', state: a.playState}))}), 0);
});
document.addEventListener('animationstart', (e) =>
  window.__log.push({at: performance.now(), start: e.animationName}), true);
document.addEventListener('DOMContentLoaded', () => {
  const title = document.querySelector('[data-banner-title]');
  if (!title) return;
  let shown = title.textContent;
  new MutationObserver(() => {
    if (title.textContent === shown) return;
    shown = title.textContent;
    window.__log.push({at: performance.now(), title: shown});
  }).observe(title, {childList: true, characterData: true, subtree: true});
  const took = (c, name) => c.target.classList.contains(name)
    && !(c.oldValue || '').split(' ').includes(name);
  new MutationObserver((changes) => changes.forEach((c) => {
    if (c.target.matches('[data-place]') && took(c, 'k-shown'))
      window.__log.push({at: performance.now(), landed: c.target.textContent,
        shown: [...document.querySelectorAll('[data-place]')]
          .filter((p) => p.textContent).length});
    if (took(c, 'k-p1'))
      window.__log.push({at: performance.now(), glow: c.target.dataset.lane});
  })).observe(document.body,
    {attributes: true, attributeFilter: ['class'], attributeOldValue: true,
     subtree: true});
});"""

READ_NOW_RACING = """() => ({
  log: window.__log,
  polls: performance.getEntriesByType('resource')
    .filter((r) => r.name.includes('query=poll&')).map((r) => r.startTime),
})"""

SKIPBACK_MS = 4000
POST_ROLL_MS = 500
RING_FILL_MS = 5000
REPLAY_LINGER_MS = 3000
# kiosk-now-racing.js `results()` starts the landing's linger after the
# last place's wait.
PLACE_WAIT_MS = 400
# The entry animations of kiosk.css: a lane's slide-in, a time's and a
# speed's fade, a column's rise.
ENTRY_ANIMATIONS = {"k-slide-in", "k-fade", "k-rise"}
HELD_POLL_MS = 5000
HELD_POLL_STEP_MS = 50


def replay_inside_the_linger(login, event, kiosk) -> dict:
    """`kiosk` inside the replay page: heat 1's places land and start their
    own linger, a right-click replay starts inside that linger, and the
    linger ends while the replay plays, both asserted. Returns the frame's
    log, read once the board shows heat 2.

    The bounds, each with its slack:
    - The ring fills for `RING_FILL_MS` before the heat, and the clip takes
      the last `SKIPBACK_MS` before the right-click: slack
      `RING_FILL_MS - SKIPBACK_MS`, plus the time heat 1 takes to land.
    - The replay starts `POST_ROLL_MS` after the right-click, plus the
      click's latency, and must start before `landed + REPLAY_LINGER_MS`:
      slack `REPLAY_LINGER_MS - POST_ROLL_MS - latency`.
    - The replay ends `POST_ROLL_MS + SKIPBACK_MS + POST_ROLL_MS` after the
      right-click (the post-roll, then the clip at `fast_replays`' rate), and the
      landing's linger ends at `landed + PLACE_WAIT_MS + REPLAY_LINGER_MS`,
      which must come first: slack `2 * POST_ROLL_MS + SKIPBACK_MS -
      PLACE_WAIT_MS - REPLAY_LINGER_MS`, plus the click's latency.
    - Heat 2 is awaited `2 * REPLAY_LINGER_MS + 5000` ms from the replay
      page's `watching`: on the rows page it comes `PLACE_WAIT_MS +
      REPLAY_LINGER_MS` after the last place lands again, the places
      `PLACE_WAIT_MS` apart, which the first poll after `replay-ended`
      starts (kiosk.js `queue()`), then at the next poll and its reply:
      slack `5000 + REPLAY_LINGER_MS - 4 * PLACE_WAIT_MS`, less the polls
      and replies in between."""
    fast_replays(
        event,
        replay_skipback_ms=SKIPBACK_MS,
        replay_post_roll_ms=POST_ROLL_MS,
        replay_max_clip_ms=5000,
        now_racing_linger_ms=REPLAY_LINGER_MS,
    )
    lions = scheduled(race_setup(event, groups=(("Lions", 4),))["Lions"], race=False)
    page = login("RaceCoordinator")
    post(page, action="heat.select", roundid=str(lions.pk), heat="1", now_racing="1")
    page.context.add_init_script(RECORD_NOW_RACING)
    open_replay(page)
    page.locator("#inner_url").fill(f"/kiosk.php?page=kiosks/{kiosk}.kiosk")
    proceed(page)
    board = page.frame_locator("#interior")
    title = board.locator("[data-banner-title]")
    expect(title).to_have_text("Heat 1 of 4")
    page.wait_for_timeout(RING_FILL_MS)

    run_heat(event)
    expect(board.locator(".k-shown[data-place]")).to_have_count(4, timeout=10_000)
    page.locator("#click-shield").click(button="right")
    expect(replay_state(page)).to_have_attribute(
        "data-replay-state", "playing", timeout=5000
    )
    expect(replay_state(page)).to_have_attribute(
        "data-replay-state", "watching", timeout=15_000
    )
    expect(title).to_have_text("Heat 2 of 4", timeout=2 * REPLAY_LINGER_MS + 5000)

    # one read: the whole run, logged by the frame as it happened.
    seen = kiosk_frame(page).evaluate(READ_NOW_RACING)
    log = seen["log"]
    [started] = [e["at"] for e in log if e.get("message") == "replay-started"]
    [ended] = [e["at"] for e in log if e.get("message") == "replay-ended"]
    first = [e["at"] for e in log if "landed" in e][:4]
    landed = max(first)
    assert [e["title"] for e in log if "title" in e] == ["Heat 1 of 4", "Heat 2 of 4"]
    # The replay starts inside the landing's linger, which ends during it.
    assert landed < started < landed + REPLAY_LINGER_MS, (landed, started)
    assert landed + PLACE_WAIT_MS + REPLAY_LINGER_MS < ended, (landed, ended)
    assert [t for t in seen["polls"] if started < t < ended] == []
    [heat_2] = [e["at"] for e in log if e.get("title") == "Heat 2 of 4"]
    return {
        "log": log,
        "polls": seen["polls"],
        "started": started,
        "ended": ended,
        "heat_2": heat_2,
    }


def snapshot(log, message) -> list:
    [found] = [e["animations"] for e in log if e.get("after") == message]
    return found


def assert_no_animation_paused_or_restarted(seen, entry, again):
    """D137: no animation pauses during a replay, every animation is
    finished when it ends, and from `replay-started` to the next lineup
    only `again` starts. The snapshot after `replay-started` holds `entry`,
    the page's entry animations, so the checks below are not run on an
    empty page."""
    during = snapshot(seen["log"], "replay-started")
    assert ENTRY_ANIMATIONS & {a["name"] for a in during} == entry, during
    assert "paused" not in {a["state"] for a in during}, during
    after = snapshot(seen["log"], "replay-ended")
    assert {a["state"] for a in after} == {"finished"}, after
    restarted = [
        e["start"]
        for e in seen["log"]
        if "start" in e and seen["started"] < e["at"] < seen["heat_2"]
    ]
    assert sorted(restarted) == again, restarted


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_stopped_ring_replaced_leaves_one_video(login, event):
    """A ring stopped, as a replay stops it, and then replaced by a camera
    change leaves one ring video in the page, not one per camera opened
    (#553 review)."""
    page = login("RaceCoordinator")
    open_replay(page)
    for size in ("640x480", "1280x720", "640x480"):
        page.evaluate("g_recorder.stop_recording()")
        page.get_by_label("Resolution").select_option(size)
        expect(stream_info(page)).to_have_text(re.compile(f"^{size}, "))
    # one read: each change has opened its camera, whose ring is the last.
    assert page.evaluate("document.querySelectorAll('video[aria-hidden]').length") == 1


# Gives the ring's video an empty stream the first time, so it stays at
# readyState 0 with no frame, as WebKit left it now and then under load
# while the preview played the camera (#653).
STALL_THE_FIRST_RING_VIDEO = """(() => {
  const media = HTMLMediaElement.prototype;
  const srcObject = Object.getOwnPropertyDescriptor(media, 'srcObject');
  let stalled = false;
  Object.defineProperty(media, 'srcObject', {
    configurable: true,
    get() { return srcObject.get.call(this); },
    set(stream) {
      if (!stalled && this.getAttribute('aria-hidden') === 'true') {
        stalled = true;
        stream = new MediaStream();
      }
      srcObject.set.call(this, stream);
    },
  });
})()"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_video_with_no_frames_gets_its_stream_again(login, event):
    """A ring whose video gives no frame gets its stream again, so a replay
    plays the camera's frames rather than none (#653)."""
    fast_replays(event, replay_skipback_ms=1000, replay_post_roll_ms=500)
    page = login("RaceCoordinator")
    page.add_init_script(STALL_THE_FIRST_RING_VIDEO)
    open_replay(page)
    page.wait_for_function(
        "document.querySelector('video[aria-hidden]').readyState >= 2"
    )
    proceed(page)
    page.locator("#click-shield").click(button="right")
    page.wait_for_function("g_last_clip !== null && g_last_clip.frames !== undefined")
    # one read: the clip's frame count is set once, as its playback starts.
    assert page.evaluate("g_last_clip.frames") > 0


# Counts the streams the ring's video is given, in `window.ring_streams`.
COUNT_RING_STREAMS = """(() => {
  const media = HTMLMediaElement.prototype;
  const srcObject = Object.getOwnPropertyDescriptor(media, 'srcObject');
  window.ring_streams = 0;
  Object.defineProperty(media, 'srcObject', {
    configurable: true,
    get() { return srcObject.get.call(this); },
    set(stream) {
      if (stream && this.getAttribute('aria-hidden') === 'true') window.ring_streams++;
      srcObject.set.call(this, stream);
    },
  });
})()"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_video_with_frames_keeps_its_stream(login, event):
    """A ring whose video gives frames never gets its stream again, which
    would cut the recording (#653). The 3000 ms watch starts once the
    video has a frame, which is after the ring got its stream, so it ends
    more than `stall_ms` (2000 ms, circular-frame-buffer.js) after it: a
    ring that took a frame for none would start its video again inside it,
    with 1000 ms to spare."""
    page = login("RaceCoordinator")
    page.add_init_script(COUNT_RING_STREAMS)
    open_replay(page)
    page.wait_for_function(
        "document.querySelector('video[aria-hidden]').readyState >= 2"
    )
    # one read: the count as the video has its frame, the watch's start.
    streams = page.evaluate("window.ring_streams")
    page.wait_for_timeout(3000)
    # one read: no stream came in the watch, which a retrying wait would end early.
    assert page.evaluate("window.ring_streams") == streams


def test_now_racing_lingers_through_a_replay_and_lands_again_after_it(login, event):
    """#52, #494: now-racing inside the replay page stops polling on
    `replay-started` and keeps heat 1 on the board; no animation pauses
    and none of the finished entry animations starts again after it
    (D137). On `replay-ended` it polls again, and the first poll's heat 1
    results land the places again, 1 to 4, from blank places, each with
    its pop, as PHP hides its places and its flyers fly again
    (now-racing.js:15 `enable_flyers()`, now-racing.js:225
    `should_animate`, now-racing.js:319-321). The winner's lane takes
    `k-p1` again with its place, since kiosk-now-racing.js `results()` adds
    it as the place lands. The next lineup waits `now-racing-linger-ms`
    after the last place lands again, PLACE_WAIT_MS after it
    (now-racing.js:333 `start_display_linger`).

    `heat_2 - again >= PLACE_WAIT_MS + REPLAY_LINGER_MS` has no slack: the
    frame logs the place as it lands, and `results()` starts the linger
    after the place's wait."""
    seen = replay_inside_the_linger(login, event, "now-racing")
    log, ended, heat_2 = seen["log"], seen["ended"], seen["heat_2"]
    # Only the landing again starts an animation: the lane's glow and
    # each place's pop.
    assert_no_animation_paused_or_restarted(
        seen, {"k-slide-in", "k-fade"}, ["k-glow"] + ["k-pop"] * 4
    )
    landings = [e for e in log if "landed" in e]
    assert [e["landed"] for e in landings] == ["1", "2", "3", "4"] * 2
    # Each landing starts from blank places, and each place pops again.
    assert [e["shown"] for e in landings] == [1, 2, 3, 4] * 2
    again = [e["at"] for e in landings[4:]]
    assert ended < min(again)
    # The places land again on the first poll after the replay.
    assert len([t for t in seen["polls"] if ended < t < min(again)]) == 1
    glows = [e["at"] for e in log if "glow" in e]
    assert len(glows) == 2 and glows[0] < seen["started"] and ended < glows[1]
    assert heat_2 - max(again) >= PLACE_WAIT_MS + REPLAY_LINGER_MS, (again, heat_2)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_now_racing_columns_take_the_next_lineup_at_the_first_poll_after_a_replay(
    login, event
):
    """#494: the columnar page inside the replay page keeps heat 1 through
    the replay, and on `replay-ended` neither lingers again nor lands the
    places again (D137; now-racing-columnar.js:5-12 only suspends the
    poller, and `results_written` keeps `onHeatResults` from running
    again), so the first poll after `replay-ended` shows heat 2. No
    animation pauses during the replay, and none starts again before heat
    2's lineup."""
    seen = replay_inside_the_linger(login, event, "now-racing-columnar")
    log, ended, heat_2 = seen["log"], seen["ended"], seen["heat_2"]
    assert_no_animation_paused_or_restarted(seen, {"k-rise", "k-fade"}, [])
    landings = [e for e in log if "landed" in e]
    assert [e["landed"] for e in landings] == ["1", "2", "3", "4"]
    assert [e["shown"] for e in landings] == [1, 2, 3, 4]
    assert len([t for t in seen["polls"] if ended < t < heat_2]) == 1


@pytest.mark.sizes("desktop", reason="the kiosk is a TV")
def test_a_poll_reply_that_lands_during_a_replay_is_applied(login, event):
    """#494: a `query=poll` reply still out when `replay-started` comes is
    applied, so heat 2's lineup shows during the replay, since PHP's
    suspended poller stops only the next poll (now-racing-poller.js:47)
    and `Lineup.hold()` sets a flag `ok_to_change()` never reads
    (now-racing.js:36, now-racing.js:53; D137). The poll is held at the
    route until the page has paused. On `replay-ended` the board lingers
    `now-racing-linger-ms` before heat 3 (now-racing.js:12).

    The bounds, each with its slack:
    - The held poll is awaited `HELD_POLL_MS` from heat 1's title: the
      page sends it a poll's wait after the reply before it (kiosk.js
      `queue()`), so the slack is `HELD_POLL_MS` less that wait and that
      reply.
    - Heat 3 is awaited `REPLAY_LINGER_MS + 5000` ms from `replay-ended`:
      it comes at the first poll after the linger, sent at most a poll's
      wait after it (kiosk.js `queue()`), and that poll's reply: slack
      `5000` less that wait and that reply.
    - `heat_3 - ended >= REPLAY_LINGER_MS` has no slack: the page's
      listener logs `replay-ended` before kiosk-now-racing.js's listener
      starts the linger."""
    RaceSettings.objects.filter(event=event).update(
        now_racing_linger_ms=REPLAY_LINGER_MS
    )
    lions = scheduled(race_setup(event, groups=(("Lions", 4),))["Lions"], race=False)
    page = login("RaceCoordinator")
    post(page, action="heat.select", roundid=str(lions.pk), heat="1", now_racing="1")
    held = []

    def hold_one_poll(route):
        if page_ready and not held:
            held.append(route)
        else:
            route.continue_()

    page_ready = False
    page.add_init_script(RECORD_NOW_RACING)
    page.route(lambda url: "query=poll&" in url, hold_one_poll)
    page.goto("/kiosk.php?page=kiosks/now-racing.kiosk")
    title = page.locator("[data-banner-title]")
    expect(title).to_have_text("Heat 1 of 4")
    page_ready = True
    # `held` is the route handler's list, which no `expect` reads: the
    # loop runs Playwright's events until the handler has the poll.
    for _ in range(HELD_POLL_MS // HELD_POLL_STEP_MS):
        if held:
            break
        page.wait_for_timeout(HELD_POLL_STEP_MS)
    assert len(held) == 1
    post(page, action="heat.select", roundid=str(lions.pk), heat="2", now_racing="1")
    page.evaluate("() => window.postMessage('replay-started', '*')")
    page.wait_for_function("window.Kiosk.paused === true")
    held[0].continue_()
    expect(title).to_have_text("Heat 2 of 4")
    # one read: heat 2 shows while the page is still paused, and nothing
    # resumes it before the test posts `replay-ended`.
    assert page.evaluate("window.Kiosk.paused") is True

    post(page, action="heat.select", roundid=str(lions.pk), heat="3", now_racing="1")
    page.evaluate("() => window.postMessage('replay-ended', '*')")
    expect(title).to_have_text("Heat 3 of 4", timeout=REPLAY_LINGER_MS + 5000)
    # one read: the whole run, logged by the page as it happened.
    log = page.evaluate(READ_NOW_RACING)["log"]
    [started] = [e["at"] for e in log if e.get("message") == "replay-started"]
    [ended] = [e["at"] for e in log if e.get("message") == "replay-ended"]
    titles = [e for e in log if "title" in e]
    assert [e["title"] for e in titles] == ["Heat 1 of 4", "Heat 2 of 4", "Heat 3 of 4"]
    assert started < titles[1]["at"] < ended
    assert titles[2]["at"] - ended >= REPLAY_LINGER_MS, (ended, titles[2])


@pytest.mark.sizes("desktop", reason="the kiosk is a TV")
def test_now_racing_stays_paused_through_another_message(login, event):
    """A message other than `replay-ended` during a replay leaves now racing
    paused, since PHP's on_message() resumes only on `replay-ended`
    (now-racing.js:10). `post_message` returns once the page has handled
    each message."""
    lions = scheduled(race_setup(event, groups=(("Lions", 4),))["Lions"], race=False)
    page = login("RaceCoordinator")
    post(page, action="heat.select", roundid=str(lions.pk), heat="1", now_racing="1")
    page.goto("/kiosk.php?page=kiosks/now-racing.kiosk")
    expect(page.locator("[data-banner-title]")).to_have_text("Heat 1 of 4")
    post_message(page, "replay-started")
    page.wait_for_function("window.Kiosk.paused === true")
    post_message(page, "another")
    # one read: the point is that the handled message changed nothing.
    assert page.evaluate("window.Kiosk.paused") is True


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize("hold_ms", [0, 900], ids=["no_hold", "held_900ms"])
def test_race_starts_times_out_and_the_late_replay_is_ignored(login, event, hold_ms):
    """RACE_STARTS replays `skipback` ms after the gate opens, and a REPLAY
    after that is ignored until the next START (replay.php:111-158).

    The page starts its timer inside the RACE_STARTS call (replay.js
    `handle_replay_message`), so the 1000 ms bound counts from a time taken
    just before the call. A time taken after it returns is late by however
    long the page was busy in between: CI once read 999.4 ms (#236). With
    `hold_ms` the page stays busy that long after the call, and the clip
    comes less than 1000 ms after the call returns. The hold is 900 ms
    because that bound gives a late timer as much slack as the hold, and a
    hold under 1000 ms still ends before the timer is due."""
    fast_replays(event, replay_skipback_ms=1000, replay_post_roll_ms=500)
    page = login("RaceCoordinator")
    open_replay(page)
    before, returned = page.evaluate(
        "(hold) => { handle_replay_message('START Wolves_Round1_Heat02');"
        " const before = performance.now();"
        " handle_replay_message('RACE_STARTS 1000 1 100');"
        " const until = performance.now() + hold;"
        " while (performance.now() < until) {}"
        " return [before, performance.now()]; }",
        hold_ms,
    )
    page.wait_for_function("g_last_clip !== null")
    timed_out = page.evaluate("g_last_clip")
    assert timed_out["root"] == "Wolves_Round1_Heat02"
    assert timed_out["finish"] - before >= 1000, (before, returned, timed_out)
    if hold_ms:
        # Only a timer that started before the hold can end this soon after it.
        assert timed_out["finish"] - returned < 1000, (before, returned, timed_out)
    expect(replay_state(page)).to_have_attribute(
        "data-replay-state", "setup", timeout=5000
    )

    # Each command is read at once, so the state after it is its answer.
    after = (
        "(cmd) => { handle_replay_message(cmd);"
        " return [document.getElementById('replay').dataset.replayState,"
        " g_last_clip.root]; }"
    )
    assert page.evaluate(after, "REPLAY 1000 1 100") == [
        "setup",
        "Wolves_Round1_Heat02",
    ]
    page.evaluate("handle_replay_message('START Wolves_Round1_Heat03')")
    assert page.evaluate(after, "REPLAY 1000 1 100") == [
        "post-roll",
        "Wolves_Round1_Heat03",
    ]


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_cancel_stops_the_race_starts_timeout(login, event):
    fast_replays(event, replay_skipback_ms=500, replay_post_roll_ms=500)
    page = login("RaceCoordinator")
    open_replay(page)
    page.evaluate("handle_replay_message('RACE_STARTS 500 1 100')")
    page.evaluate("handle_replay_message('CANCEL')")
    page.wait_for_timeout(1000)
    expect(replay_state(page)).to_have_attribute("data-replay-state", "setup")
    assert page.evaluate("g_last_clip") is None


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_delay_right_click_and_resize(login, event, page_errors):
    """The operator's delay holds the playback after the finish; a
    right-click on the kiosk replays now; a click or a window resize
    returns to the setup."""
    # Proceed loads the kiosk frame again, as replay.php's does, which cuts
    # off the kiosk poll it had out.
    page_errors.allow(
        r"request failed: \S*/action\.php\?query=poll\.kiosk\S* net::ERR_ABORTED$"
    )
    fast_replays(event, replay_skipback_ms=1000, replay_post_roll_ms=500)
    page = login("RaceCoordinator")
    open_replay(page)
    page.get_by_label("Delay playback by").fill("1.5")
    proceed(page)
    page.wait_for_timeout(1500)

    page.evaluate("handle_replay_message('START Wolves_Round1_Heat07')")
    page.locator("#click-shield").click(button="right")
    page.wait_for_function("g_last_clip !== null")
    # C53: PHP's right-click passes no name and uploads undefined.mkv.
    assert page.evaluate("g_last_clip.root") == "Wolves_Round1_Heat07"
    started = page.evaluate("g_last_clip.finish")
    page.wait_for_function(
        "document.getElementById('replay').dataset.replayState == 'playing'",
        polling="raf",
    )
    assert page.evaluate("performance.now()") - started >= 1500
    expect(replay_state(page)).to_have_attribute(
        "data-replay-state", "watching", timeout=5000
    )

    page.locator("#click-shield").click()
    expect(page.locator("[data-replay-setup]")).to_be_visible()
    expect(page.locator("#interior")).to_be_hidden()

    proceed(page)
    page.set_viewport_size({"width": 1100, "height": 700})
    expect(page.locator("[data-replay-setup]")).to_be_visible()


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_fullscreen_switch_does_not_bring_the_setup_back(login, event):
    page = login("RaceCoordinator")
    open_replay(page)
    expect(page.get_by_label("Change to fullscreen")).to_be_checked()
    page.get_by_role("button", name="Proceed").click()
    expect(page.locator("#interior")).to_be_visible()
    page.wait_for_function("document.fullscreenElement !== null")
    # Going full screen resized the window, and the setup stays away.
    page.wait_for_timeout(1000)
    expect(page.locator("[data-replay-setup]")).to_be_hidden()
    expect(replay_state(page)).to_have_attribute("data-replay-state", "watching")


# Why the remote camera's tests skip under WebKit (#553).
REMOTE_STREAM = (
    "a remote WebRTC stream's size: in Playwright's WebKit the replay page's "
    "stream from the camera tab never gets one (-1x-1), and a plain "
    "RTCPeerConnection loopback there decodes frames but reports getSettings() "
    "frameRate 0 and leaves a <video> at 0x0 (#553 review), so the gap is the "
    "engine build's, not replay.js's; a real Safari's stream is #569's"
)


# ----- the remote camera -----------------------------------------------------------


def test_the_camera_page(login, event):
    page = login("RaceCoordinator")
    first, second = cameras(page)
    page.goto("/replay/camera/")
    expect(page.locator("[data-stream-size]")).to_have_text(re.compile(r"^\d+ × \d+$"))
    expect(page.locator("#log")).to_be_hidden()
    assert_accessible(page)
    shoot(page, "replay-camera")

    page.get_by_label("Camera", exact=True).select_option(label=second)
    expect(page.locator("#preview")).to_be_visible()
    page.get_by_label("Show preview").uncheck()
    expect(page.locator("#preview")).to_be_hidden()
    page.reload()
    expect(page.locator("#device-picker option:checked")).to_have_text(second)


@pytest.mark.chromium_only(reason=REMOTE_STREAM)
@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_remote_camera_streams_to_the_replay_page_with_no_ice_server(login, event):
    """With `replay_ice_servers` empty, host candidates connect the camera
    and the replay page, as on a LAN with no internet, and the camera asks
    for the size the replay page solicited."""
    RaceSettings.objects.filter(event=event).update(replay_ice_servers="")
    page = login("RaceCoordinator")
    camera = page.context.new_page()
    camera.goto("/replay/camera/?debug")
    expect(camera.locator("[data-stream-size]")).to_have_text(re.compile(r" × "))

    open_replay(page, "/replay/?debug")
    page.get_by_label("Resolution").select_option("640x480")
    expect(stream_info(page)).to_have_text("640x480, 20 fps")
    page.get_by_label("Camera", exact=True).select_option("remote")
    expect(page.locator("#waiting-for-remote")).to_be_visible()
    page.get_by_label("Resolution").select_option("1280x720")

    expect(page.locator("#waiting-for-remote")).to_be_hidden(timeout=20000)
    # WebRTC may send a smaller picture at first and grow it, so the replay
    # page's size is whatever has come through so far.
    expect(stream_info(page)).to_have_text(re.compile(r"^[1-9]\d*x[1-9]\d*$"))
    expect(page.locator("#log")).to_contain_text("ontrack")
    # The camera asks its own camera for the largest size solicited, as
    # ideal values; Chromium's fake camera keeps its own 640 x 480.
    camera.wait_for_function(
        "() => { const v = document.getElementById('preview').srcObject;"
        " const c = v && v.getVideoTracks()[0].getConstraints();"
        # Chromium gives an ideal value back bare.
        " return c && c.width == 1280 && c.height == 720; }"
    )
    close_tab(page, camera)


# Keeps each RTCPeerConnection the page makes, in order, so a test can read
# the viewer's connections.
KEEP_CONNECTIONS = """(() => {
  const Original = window.RTCPeerConnection;
  window.__connections = [];
  window.RTCPeerConnection = class extends Original {
    constructor(config) { super(config); window.__connections.push(this); }
  };
})();"""

# The replay page shows a track of its second connection.
SHOWS_THE_SECOND_CONNECTION = """() => {
  const second = window.__connections[1];
  const stream = document.getElementById('preview').srcObject;
  return second && second.connectionState == 'connected' && stream &&
    stream.getVideoTracks()[0] === second.getReceivers()[0].track;
}"""


@pytest.mark.chromium_only(reason=REMOTE_STREAM)
@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_viewer_that_lost_its_connection_gets_a_new_offer(login, event):
    """#64 C54: the camera offers again to a viewer it knows whose
    connection is lost (`convey_offer` from `on_message`), where PHP's
    camera logged the viewer's nag as unrecognized. The viewer's connection
    reports `disconnected`, so its own nag closes it and solicits again
    under the same viewer id; the camera's side of it then loses its ICE
    consent. The replay page connects again on a second connection and
    shows its track.

    The nag that closes the connection comes within 5 s of the forced
    state, against a bound of 20 s: 15 s of slack. The second connection's
    bound, from that nag, is 40 s: in three runs of a probe made for #642,
    not committed, the camera's side reported `disconnected` 6.2 to 6.4 s
    after it (7 s here), the next nag comes within 5 s, and the connection
    took under 1 s, 7 + 5 + 1 = 13 s, which leaves 27 s of slack."""
    RaceSettings.objects.filter(event=event).update(replay_ice_servers="")
    page = login("RaceCoordinator")
    camera = page.context.new_page()
    camera.goto("/replay/camera/?debug")
    expect(camera.locator("[data-stream-size]")).to_have_text(re.compile(r" × "))
    page.add_init_script(KEEP_CONNECTIONS)
    open_replay(page, "/replay/?debug")
    page.get_by_label("Camera", exact=True).select_option("remote")
    expect(page.locator("#waiting-for-remote")).to_be_hidden(timeout=20000)

    page.evaluate(
        "Object.defineProperty(window.__connections[0], 'connectionState',"
        " {get: () => 'disconnected'})"
    )
    expect(page.locator("#log")).to_contain_text(
        "solicitation (nag) disconnected", timeout=20000
    )
    page.wait_for_function(SHOWS_THE_SECOND_CONNECTION, timeout=40000)
    close_tab(page, camera)


# Holds the camera page's every getUserMedia until the test calls
# `__open_the_camera()`, so the camera has no stream until then.
HOLD_THE_CAMERA = """(() => {
  let open;
  const opened = new Promise((resolve) => { open = resolve; });
  window.__open_the_camera = open;
  const media = navigator.mediaDevices;
  const getUserMedia = media.getUserMedia.bind(media);
  media.getUserMedia = (constraints) => opened.then(() => getUserMedia(constraints));
})();"""

# Drops the replay page's 5 s nag, so its first solicitation is the only one
# the camera gets: each nag to a camera with no connection asks for an offer
# too (`on_message`), which would hide a camera that never offers itself.
# Counts the nags it drops in `__dropped_nags`.
NO_NAG = """(() => {
  const setInterval = window.setInterval;
  window.__dropped_nags = 0;
  window.setInterval = (callback, ...rest) => {
    if (!String(callback).includes('solicitation (nag)')) {
      return setInterval(callback, ...rest);
    }
    window.__dropped_nags++;
    return 0;
  };
})();"""


@pytest.mark.chromium_only(reason=REMOTE_STREAM)
@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_camera_with_no_stream_offers_and_streams_once_it_opens(login, event):
    """A camera still opening its own camera, such as a phone asking for
    permission, has no tracks to ask for an offer, so it offers to a new
    viewer itself (`convey_offer` from `on_solicitation`). The viewer
    answers that offer, and once the camera opens, the camera offers its
    track on the same connection and the replay page connects. The replay
    page sends no nag, so no offer comes from `on_message`: the test
    checks that its one nag was dropped."""
    RaceSettings.objects.filter(event=event).update(replay_ice_servers="")
    page = login("RaceCoordinator")
    camera = page.context.new_page()
    camera.add_init_script(KEEP_CONNECTIONS)
    camera.add_init_script(HOLD_THE_CAMERA)
    camera.goto("/replay/camera/?debug")
    page.add_init_script(NO_NAG)
    open_replay(page, "/replay/?debug")
    page.get_by_label("Camera", exact=True).select_option("remote")

    # The viewer's answer to the offer with no track is the camera's remote
    # description.
    camera.wait_for_function(
        "() => { const c = window.__connections[0];"
        " return c && c.signalingState == 'stable' && c.currentRemoteDescription"
        " && c.getSenders().length == 0; }"
    )
    expect(page.locator("#waiting-for-remote")).to_be_visible()
    camera.evaluate("window.__open_the_camera()")
    expect(page.locator("#waiting-for-remote")).to_be_hidden(timeout=20000)
    expect(stream_info(page)).to_have_text(re.compile(r"^[1-9]\d*x[1-9]\d*$"))
    camera.wait_for_function(
        "() => window.__connections.length == 1"
        " && window.__connections[0].connectionState == 'connected'"
    )
    # one read: the viewer set its nag up before it solicited, so the count is final
    assert page.evaluate("window.__dropped_nags") == 1
    close_tab(page, camera)


@pytest.mark.chromium_only(reason=REMOTE_STREAM)
@pytest.mark.parametrize(
    "stored",
    [
        # Chromium: "Both username and credential are required when the URL
        # scheme is "turn" or "turns"".
        "turn:b.example",
        # Chromium throws on each of these (`URLS` in
        # test_settings_ice_servers.py).
        "stun: stun:a.example:99999 stun:a.example?transport=udp",
    ],
    ids=["turn", "malformed"],
)
def test_the_remote_camera_streams_with_an_ice_url_chromium_refuses_stored(
    login, event, stored
):
    """#259: a value the settings field refuses (#241) can still be stored
    through `race_settings.write` or a snapshot import. Sent as it is,
    `new RTCPeerConnection` throws on the replay page and the camera never
    gets an offer. The server drops each such URL (`replay.ice_servers`),
    so the camera connects on host candidates, at both sizes."""
    RaceSettings.objects.filter(event=event).update(replay_ice_servers=stored)
    page = login("RaceCoordinator")
    camera = page.context.new_page()
    camera.goto("/replay/camera/?debug")
    expect(camera.locator("[data-stream-size]")).to_have_text(re.compile(r" × "))

    open_replay(page, "/replay/?debug")
    page.get_by_label("Camera", exact=True).select_option("remote")

    expect(page.locator("#waiting-for-remote")).to_be_hidden(timeout=20000)
    expect(stream_info(page)).to_have_text(re.compile(r"^[1-9]\d*x[1-9]\d*$"))
    expect(page.locator("#log")).to_contain_text("ontrack")
    close_tab(page, camera)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_closing_the_camera_tab_waits_for_its_post(login, event):
    """The camera tab's message poll is held, then answered as the tab is
    closed: plain camera.close() left the POST in flight at teardown, 3 runs
    in 3 (PR #205's ui (postgres) failure)."""
    page = login("RaceCoordinator")
    camera = page.context.new_page()
    camera.goto("/replay/camera/")
    expect(camera.locator("[data-stream-size]")).to_have_text(re.compile(r" × "))
    held = []
    camera.route("**/action.php", lambda route: held.append(route))
    for _ in range(40):
        if held:
            break
        camera.wait_for_timeout(100)
    assert held
    held[0].continue_()
    close_tab(page, camera)


# The camera posts an ICE candidate through its own `post_action`, and posts
# it again on each reply, as its message handlers post on no timer.
POST_ON_EACH_REPLY = """() => {
  const post = () => post_action({action: 'message.send', message: {
      recipient: 'viewer-409', type: 'ice-candidate', from: 'camera-replay'}})
    .catch(() => {})
    .then(post);
  post();
}"""


def is_a_post_to_action_php(environ):
    return environ["REQUEST_METHOD"] == "POST" and environ["PATH_INFO"] == "/action.php"


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_closing_the_camera_tab_waits_for_a_post_sent_as_its_timers_stop(login, event):
    """The camera's WebRTC callbacks post `message.send` on no timer, an ICE
    candidate or a renegotiation offer, so a POST can leave in the task
    after `close_tab` stops the tab's timers, and another on its reply. Its
    `request` event then reached Python inside `tab.close()`, with the POST
    out, and the harness failed the test (#409). Here the camera posts in
    that task, and again on each reply. When `close_tab` returns, the
    server has no POST in hand, and none arrives after."""
    page = login("RaceCoordinator")
    camera = page.context.new_page()
    camera.goto("/replay/camera/")
    expect(camera.locator("[data-stream-size]")).to_have_text(re.compile(r" × "))
    sent = []
    camera.on("request", lambda r: sent.append(r.post_data or ""))
    after_the_stop(camera, POST_ON_EACH_REPLY)
    with at_the_server(is_a_post_to_action_php) as server:
        close_tab(page, camera)
        assert server.after_close(page) == (0, 0)
    assert server.started, "the server counted no POST of the camera's"
    assert page.in_flight.closed_with == []
    assert [body for body in sent if "viewer-409" in body]


def test_a_message_sent_before_the_websocket_opens_is_sent_once_it_does(login, event):
    """C32: PHP flushed the queue with the undefined `wc.send`, so the
    viewer's first solicitation was lost on the websocket path (#56)."""
    page = login("RaceCoordinator")
    page.goto("/replay/camera/")
    sent = page.evaluate(
        """() => {
      class FakeSocket {
        constructor(url) { this.url = url; this.readyState = 0; this.sent = [];
                           FakeSocket.last = this; }
        send(text) { this.sent.push(JSON.parse(text)); }
        close() {}
      }
      FakeSocket.CONNECTING = 0; FakeSocket.OPEN = 1;
      window.WebSocket = FakeSocket;
      window.g_websocket_url = 'ws://relay.test/';
      const poller = new MessagePoller('viewer-test', () => {});
      poller.send_message({recipient: 'camera-replay', type: 'solicitation'});
      const socket = FakeSocket.last;
      socket.readyState = 1;
      socket.onopen({});
      return socket.sent;
    }"""
    )
    assert sent == [
        {"subscriber": "viewer-test", "topics": []},
        {"recipient": "camera-replay", "type": "solicitation"},
    ]


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize(
    ("skipback", "post_roll", "longest"),
    [(4000, 2000, 10000), (4000, 2000, 5000), (9000, 3000, 10000), (500, 0, 300)],
)
def test_the_page_cuts_a_clip_as_the_service_does(
    login, event, skipback, post_roll, longest
):
    """D18's clip length is computed in racing.services.replay and in
    replay.js; the two agree."""
    RaceSettings.objects.filter(event=event).update(
        replay_skipback_ms=skipback,
        replay_post_roll_ms=post_roll,
        replay_max_clip_ms=longest,
    )
    page = login("RaceCoordinator")
    page.goto("/replay/")
    settings = RaceSettings.objects.get(event=event)
    assert page.evaluate("clip_length_ms()") == replay.clip_length_ms(settings)
    # A command's skipback replaces the setting's, in both.
    settings.replay_skipback_ms = 1500
    page.evaluate("parse_replay_options('REPLAY 1500 1 100')")
    assert page.evaluate("clip_length_ms()") == replay.clip_length_ms(settings)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_delay_counts_after_the_post_roll(login, event):
    """replay.php:300-307 waits the operator's delay after it stops
    recording; recording now stops at the end of the post-roll (D18), so a
    delay shorter than the post-roll still delays the playback."""
    fast_replays(event, replay_skipback_ms=1000, replay_post_roll_ms=500)
    page = login("RaceCoordinator")
    open_replay(page)
    page.get_by_label("Delay playback by").fill("0.3")
    page.evaluate("handle_replay_message('TEST 1000 1 100')")
    page.wait_for_function("g_last_clip && g_last_clip.played_at")
    clip = page.evaluate("g_last_clip")
    assert clip["played_at"] - clip["finish"] >= 800, clip


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_race_starts_names_the_clip_when_it_arrives(login, event):
    """replay.php:127 and :152-158: the RACE_STARTS timeout replays under the
    START name it heard with, and an earlier timeout still fires and clears
    the later one, as on_replay clears g_replay_timeout (replay.php:282-295)."""
    fast_replays(event, replay_skipback_ms=500, replay_post_roll_ms=200)
    page = login("RaceCoordinator")
    open_replay(page)
    sent = page.evaluate(
        "() => { handle_replay_message('START Wolves_Round1_Heat04');"
        " handle_replay_message('RACE_STARTS 500 1 100');"
        " handle_replay_message('START Wolves_Round1_Heat05');"
        " handle_replay_message('RACE_STARTS 2000 1 100');"
        " return performance.now(); }"
    )
    page.wait_for_function("g_last_clip !== null")
    clip = page.evaluate("g_last_clip")
    assert clip["root"] == "Wolves_Round1_Heat04"
    assert clip["finish"] - sent < 1500, clip
    page.wait_for_timeout(2500)
    assert page.evaluate("g_last_clip.finish") == clip["finish"]


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_finish_during_a_clip_replays_again(login, event):
    """replay.php:282-310 has no guard: a second finish stops recording and
    plays again."""
    fast_replays(event, replay_skipback_ms=1000, replay_post_roll_ms=500)
    page = login("RaceCoordinator")
    open_replay(page)
    page.evaluate("handle_replay_message('TEST 1000 1 100')")
    first = page.evaluate("g_last_clip.finish")
    page.evaluate("handle_replay_message('START Wolves_Round1_Heat06')")
    page.evaluate("handle_replay_message('TEST 1000 1 100')")
    assert page.evaluate("g_last_clip.finish") > first
    assert page.evaluate("g_last_clip.root") == "Wolves_Round1_Heat06"
