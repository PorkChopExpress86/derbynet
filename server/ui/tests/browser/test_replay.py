"""The replay page and the remote camera in a browser (#53), with
Chromium's two fake cameras, or WebKit's two mock ones (`CAMERAS`).

- The setup's camera, resolution and frame rate survive a reload (D9).
- A heat driven through the legacy API, `heat.select` and the timer's
  STARTED and FINISHED, replays: the page records the post-roll, plays a
  clip from the pre-roll before RACE_STARTS (D159), posts
  `replay-started` and `replay-ended` to the kiosk frame, and uploads the
  first showing. With the longest clip at 5 s, a 9.999 s heat plays its
  last 5 s, ending at the post-roll; a REPLAY with no RACE_STARTS plays
  from `skipback` before the finish (D18), as does one after START, CANCEL
  or the replay that took the heat's RACE_STARTS, and a right-click.
  RACE_STARTS with no finish replays 10 s plus the post-roll after it
  (D159).
- An upload records at the ring's bitrate or less, to keep its clip, shown
  at the replay rate, under the upload limit (D159).
- The ring follows its stream's size with one encoder, drops a late codec
  answer, says when no codec takes the size, drops frames while its encode
  queue is full, and closes its encoder; a clip that fails to decode, or
  has no frame, ends its replay (#665).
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
import time

import pytest
from django.utils import timezone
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
from ui.tests.browser.tab_closing import at_the_server, at_the_stop
from ui.tests.race import race_setup, run_heat, scheduled

# Each frame records the messages posted to it, so a test can read what the
# replay page told the kiosk frame.
RECORD_MESSAGES = """window.__messages = [];
window.addEventListener('message', (e) => window.__messages.push(e.data));"""

# Keeps the options of each MediaRecorder the page makes.
RECORD_RECORDER_OPTIONS = """window.__recorder_options = [];
if (window.MediaRecorder) {
  window.MediaRecorder = class extends window.MediaRecorder {
    constructor(stream, options) {
      super(stream, options);
      window.__recorder_options.push(options);
    }
  };
}"""

# Browsers can fire a setTimeout up to 1 ms early (#845, #887).
TIMER_EARLY_MS = 1


@pytest.fixture
def videos(event, tmp_path):
    folder = tmp_path / "videos"
    folder.mkdir()
    RaceSettings.objects.filter(event=event).update(video_directory=str(folder))
    return folder


def stream_info(page):
    return page.locator("#recording-stream-size")


def open_replay(page, url="/replay/"):
    """Opens the replay page and waits for the reply to its first poll and
    for its camera. The server queues a command only for a page that has
    polled (`replay.send`), so a test may drive a heat from here on: one
    whose STARTED came before the first poll lost its RACE_STARTS (#665)."""
    with page.expect_response(
        lambda r: "replay.message" in (r.request.post_data or "")
    ):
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


def test_a_camera_stops_while_its_videos_still_hold_it(login, event):
    """A camera the operator changes, by its size and then by its device,
    stops its track while the preview and the ring's video each still hold
    a stream, so neither gave up a stream whose track was live: Playwright's
    WebKit hung for good, now and then under load, when a video did
    (#702)."""
    page = login("RaceCoordinator")
    first, second = cameras(page)
    # Keeps, at each stop of a camera's track, whether each video in the
    # page holds a stream: the preview, then the ring's video. The clones
    # the ring's video holds (#723) are not the camera's.
    page.add_init_script("""(() => {
      const stop = MediaStreamTrack.prototype.stop;
      const clone = MediaStreamTrack.prototype.clone;
      const clones = new WeakSet();
      window.__holding_at_stop = [];
      MediaStreamTrack.prototype.clone = function () {
        const copy = clone.call(this);
        clones.add(copy);
        return copy;
      };
      MediaStreamTrack.prototype.stop = function () {
        if (!clones.has(this)) {
          const videos = document.querySelectorAll('video');
          const held = Array.from(videos, (v) => v.srcObject !== null);
          window.__holding_at_stop.push(held);
        }
        return stop.call(this);
      };
    })()""")
    open_replay(page)

    page.get_by_label("Resolution").select_option("1280x720")
    expect(stream_info(page)).to_have_text(re.compile(r"^1280x720, "))
    page.get_by_label("Camera", exact=True).select_option(label=second)
    expect(stream_info(page)).to_have_text(re.compile(r"^\d+x\d+, \d+ fps$"))
    expect(page.locator("#device-picker option:checked")).to_have_text(second)

    # one read: a camera opens once the one before it has stopped, and each
    # change above has opened its camera.
    stops = page.evaluate("window.__holding_at_stop")
    assert stops[-2:] == [[True, True], [True, True]]


def test_a_closed_camera_leaves_the_preview_with_no_stream(login, event):
    page = login("RaceCoordinator")
    open_replay(page)

    page.evaluate(
        "() => { window.__old = document.getElementById('preview').srcObject;"
        " close_camera(); }"
    )

    page.wait_for_function("__old.getTracks().every((t) => t.readyState == 'ended')")
    # one read: the preview gives the stream up in the task that stops its
    # tracks, which the wait above came after.
    assert page.evaluate("document.getElementById('preview').srcObject === null")


def test_a_preview_given_another_stream_keeps_it_when_the_last_camera_stops(
    login, event
):
    """A stream the preview takes while the camera before it is still
    closing, as a Remote Camera's could before #733, stays in the preview
    once that camera has closed, and through the 60 s of the page's clock
    after it, where a clear put off on a timer would come. The test stops the
    camera's track itself first, so the preview gives up no stream whose
    track is live (#702)."""
    page = login("RaceCoordinator")
    page.clock.install()
    open_replay(page)

    page.evaluate(
        "() => { const preview = document.getElementById('preview');"
        " window.__old = preview.srcObject; window.__next = __old.clone();"
        " __old.getTracks().forEach((track) => track.stop());"
        " close_camera(); preview.srcObject = __next; }"
    )

    # The closed camera's ring takes its video out of the page.
    expect(page.locator("video")).to_have_count(1)
    page.clock.fast_forward(60_000)
    # one read: the clock has run each timer due in those 60 s.
    assert page.evaluate("document.getElementById('preview').srcObject === __next")


def record_live_give_ups(page):
    """Keeps each give-up of a stream whose tracks were live in
    `window.live_give_ups`, by the video that gave it up: its id, or
    `unnamed` for the ring's video and the camera test's. Playwright's
    WebKit hung for good, now and then under load, when a video did (#702,
    #723)."""
    page.add_init_script(
        """(() => {
  const media = HTMLMediaElement.prototype;
  const srcObject = Object.getOwnPropertyDescriptor(media, 'srcObject');
  window.live_give_ups = [];
  Object.defineProperty(media, 'srcObject', {
    configurable: true,
    get() { return srcObject.get.call(this); },
    set(stream) {
      const old = srcObject.get.call(this);
      const live = old && old.getTracks().some((t) => t.readyState == 'live');
      if (live && old !== stream) {
        window.live_give_ups.push(this.id || 'unnamed');
      }
      srcObject.set.call(this, stream);
    },
  });
})()"""
    )


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_live_give_ups_counts_a_live_stream_given_up_and_no_other(login, event):
    """`record_live_give_ups()` counts a video that gives up live tracks,
    and not one given the stream it holds again or one that gives up
    stopped tracks."""
    page = login("RaceCoordinator")
    record_live_give_ups(page)
    open_replay(page)

    # one read: the page function makes each give-up itself, in one task
    gave_up = page.evaluate(
        """() => {
          const video = document.createElement('video');
          video.id = 'checked';
          const live = copy_of(g_stream);
          video.srcObject = live;
          video.srcObject = live;
          video.srcObject = null;
          const stopped = copy_of(g_stream);
          video.srcObject = stopped;
          stop_copy(video, stopped);
          live.getTracks().forEach((t) => t.stop());
          return window.live_give_ups;
        }"""
    )
    assert gave_up == ["checked"]


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_camera_test_gives_up_no_live_track(login, event):
    """Test this setting measures the open camera in a video of its own,
    which it gives up at the end while the camera stays open for the
    preview and the ring. That video holds clones of the camera's tracks,
    which the test stops before it gives them up (#723)."""
    page = login("RaceCoordinator")
    record_live_give_ups(page)
    open_replay(page)

    page.get_by_role("button", name="Test this setting").click()
    expect(page.locator("[data-camera-test-status]")).to_have_text(
        re.compile(
            r"^This setting "
            r"(passed every check|failed a check; the table says which)\.$"
        ),
        timeout=30000,
    )
    # one read: the measurement gives its video up before its result shows
    assert page.evaluate("window.live_give_ups") == []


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


def tracks_say(rate: str) -> str:
    """A script that has every track's `getSettings()` give `rate`, a
    JavaScript number, as its frame rate."""
    return f"""(() => {{
      const real = MediaStreamTrack.prototype.getSettings;
      MediaStreamTrack.prototype.getSettings = function () {{
        return Object.assign({{}}, real.call(this), {{frameRate: {rate}}});
      }};
    }})()"""


def replay_plays(page):
    """Waits for the ring to hold a frame, replays, and waits until a clip
    that has frames has played to its end, when the page lets go of its
    ring."""
    page.wait_for_function("g_recorder !== null && g_recorder.oldest() !== null")
    page.evaluate("handle_replay_message('TEST 1000 1 100')")
    page.wait_for_function(
        "g_last_clip !== null && g_last_clip.frames > 0 && g_last_clip.ring === null"
    )
    expect(replay_state(page)).to_have_attribute("data-replay-state", "setup")
    # one read: the clip has played, and the canvas keeps its last frame
    assert page.evaluate(
        "() => { const c = document.getElementById('playback');"
        " return c.getContext('2d')"
        ".getImageData(c.width / 2, c.height / 2, 1, 1).data[3]; }"
    ), "the replay drew nothing"


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize("rate", ["Infinity", "90000"])
def test_a_camera_whose_rate_no_camera_has_records_and_replays(login, event, rate):
    """Acceptance (#853): a camera whose track says an infinite frame rate,
    or 90000, records and shows a replay with no page error. The page takes
    the rate as a missing one, so it shows and remembers 0, a number, and
    shows no "Infinity" or "NaN"."""
    fast_replays(event, replay_post_roll_ms=500)
    page = login("RaceCoordinator")
    errors = []
    page.on("pageerror", lambda error: errors.append(error.message))
    page.add_init_script(tracks_say(rate))
    page.goto("/replay/")
    # The first camera opened becomes the browser's choice, so it is saved.
    page.wait_for_function("localStorage.getItem('derbynet.replay.camera') !== null")
    # one read: the page saves the choice in the task that opens the camera,
    # the one that makes the ring
    assert page.evaluate("[g_recorder !== null, g_choice.frameRate]") == [True, 0]
    # one read: saved once, as the first camera opens
    assert saved_choice(page)["frameRate"] == 0
    expect(stream_info(page)).to_have_text(re.compile(r"^\d+x\d+, 0 fps$"))
    replay_plays(page)
    expect(page.locator("#replay")).not_to_contain_text(re.compile("Infinity|NaN"))
    assert errors == []


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_remembered_choice_with_no_rate_opens_its_camera(login, event):
    """#853: a visit before the fix saved an infinite rate as null. The page
    asks the camera for no rate then, opens it with no camera error, and
    replays."""
    fast_replays(event, replay_post_roll_ms=500)
    page = login("RaceCoordinator")
    first, _ = cameras(page)
    page.evaluate(
        "(label) => localStorage.setItem('derbynet.replay.camera', JSON.stringify("
        "{deviceId: 'stale', label, width: 1280, height: 720, frameRate: null}))",
        first,
    )
    open_replay(page)
    expect(page.locator("#device-picker option:checked")).to_have_text(first)
    expect(stream_info(page)).to_have_text(re.compile(r"^1280x720, [1-9]\d* fps$"))
    expect(page.locator("#camera-error")).to_be_hidden()
    replay_plays(page)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_remembered_rate_no_camera_has_is_replaced_by_the_next_choice(login, event):
    """#853: a visit before the fix saved 90000 as it came. No camera opens
    at it, so the page says so, opens the camera at its own rate and
    replays, and the operator's next choice is saved with a rate the camera
    has."""
    fast_replays(event, replay_post_roll_ms=500)
    page = login("RaceCoordinator")
    first, _ = cameras(page)
    page.evaluate(
        "(label) => localStorage.setItem('derbynet.replay.camera', JSON.stringify("
        "{deviceId: 'stale', label, width: 640, height: 480, frameRate: 90000}))",
        first,
    )
    open_replay(page)
    expect(page.locator("#camera-error")).to_contain_text(
        "This camera cannot record at 640 × 480, 90000 fps"
    )
    replay_plays(page)
    page.get_by_label("Frame rate").select_option("15")
    expect(stream_info(page)).to_have_text(re.compile(r"^\d+x\d+, 15 fps$"))
    expect(page.locator("#camera-error")).to_be_hidden()
    page.wait_for_function(
        "JSON.parse(localStorage.getItem('derbynet.replay.camera')).frameRate === 15"
    )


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
        replay_skipback_ms=4000,
        replay_pre_roll_ms=1500,
        replay_post_roll_ms=2000,
        replay_max_clip_ms=5000,
    )
    page = login("RaceCoordinator")
    page.goto("/replay.php?address=Lane%20cam")
    page.wait_for_url(re.compile(r"/replay/\?address=Lane%20cam$"))
    settings = page.locator("[data-replay-settings]")
    # D159: the pre-roll beside the post-roll and the longest clip.
    expect(settings.locator("dd")).to_have_text(
        ["50%", "2", "1.5 s", "4 s", "2 s", "5 s"]
    )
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
@pytest.mark.parametrize(
    ("https_port", "suffix"), [(None, ""), (8443, ":8443")], ids=["unset", "8443"]
)
def test_plain_http_away_from_localhost_links_to_https(
    settings, login, live_server, page_errors, path, https_port, suffix
):
    if https_port:
        settings.HTTPS_PORT = https_port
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
    # The host name alone, as replay.php and camera.php build it from
    # window.location.hostname (replay.php:245, camera.php:66), then the port
    # .env names for HTTPS, if it names one (#873).
    expect(warning.get_by_role("link")).to_have_attribute(
        "href", f"https://{PLAIN_HTTP_HOST}{suffix}{path}"
    )


def test_debug_shows_the_log_on_both_pages(login, event):
    """The camera page's log has no box until its first line, the size of
    the stream its camera opened, so the wait is for the camera: a loaded
    machine took up to 6.9 s, past the 5 s default (#724), and 15 s leaves
    `15 - 6.9 = 8.1 s` past that."""
    page = login("RaceCoordinator")
    # The first page to poll gets HELLO; a second within 10 s does not.
    open_replay(page, "/replay/?debug")
    expect(page.locator("#log")).to_contain_text("HELLO")
    page.goto("/replay/")
    expect(page.locator("#debug")).to_be_hidden()
    page.goto("/replay/camera/?debug")
    expect(page.locator("#log")).to_contain_text("Video stream is", timeout=15000)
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
    """Acceptance (D18, changed by D159): with a pre-roll of 1 s and a
    post-roll of 2 s, the clip starts 1 s before RACE_STARTS arrived, which
    STARTED sent, and ends 2 s after the finish. The longest clip is
    D159's default 12 s, which cuts the start only when the page hears the
    finish more than `12 - 2 - 1 = 9 s` after RACE_STARTS: the timer sends
    FINISHED 1 s after STARTED, and a loaded machine's page heard it 2.3 s
    after, which a 5 s longest clip cut (#724).
    The kiosk frame hears `replay-started` and `replay-ended`, and its page,
    no now-racing page, does not pause (D140). With uploads on, the first
    showing is uploaded under the START name; with them off, nothing is."""
    fast_replays(
        event,
        replay_skipback_ms=4000,
        replay_pre_roll_ms=1000,
        replay_post_roll_ms=2000,
        replay_max_clip_ms=12000,
        upload_videos=upload,
    )
    wolves = scheduled(race_setup(event, groups=(("Wolves", 4),))["Wolves"], race=False)
    page = login("RaceCoordinator")
    page.context.add_init_script(RECORD_MESSAGES)
    # Each value the frame's page gives `Kiosk.paused`, in `window.__pauses`.
    page.context.add_init_script(
        """window.__pauses = [];
Object.defineProperty(window, 'Kiosk', {configurable: true, set(kiosk) {
  let paused = kiosk.paused;
  Object.defineProperty(kiosk, 'paused', {get: () => paused,
    set: (value) => { paused = value; window.__pauses.push(value); }});
  Object.defineProperty(window, 'Kiosk', {value: kiosk, writable: true});
}});"""
    )
    page.add_init_script(RECORD_RECORDER_OPTIONS)
    open_replay(page)
    proceed(page)
    frame = kiosk_frame(page)
    # More than the 1 s pre-roll in the ring before RACE_STARTS.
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
    # postMessage reaches the frame in a task of its own, which can come
    # after the page has drawn its state (#724).
    frame.wait_for_function("window.__messages.join() === 'replay-started'")
    # one read: its window is set at the finish and its frames in the task
    # that drew `playing`
    clip = page.evaluate("g_last_clip")
    assert clip["root"] == "Wolves_Round1_Heat01"
    assert clip["end"] - clip["finish"] == 2000
    # D159: the 1 s pre-roll before RACE_STARTS, about 1 s before the
    # finish, so the clip runs about 4 s, under the longest.
    assert clip["start"] == clip["race_start"] - 1000, clip
    # A loaded machine skips some fake camera frames.
    assert 0 <= clip["end"] - clip["last"] < 250, clip
    assert 0 <= clip["first"] - clip["start"] < 250, clip

    expect(replay_state(page)).to_have_attribute(
        "data-replay-state", "watching", timeout=10000
    )
    expect(page.locator("#playback-background")).to_be_hidden()
    # The ring records again from `replay-ended`, so once it holds 1 s the
    # page has had 1 s to post more, and the test's message, posted from the
    # page then, reaches the frame after each the page posted before it.
    page.wait_for_function(
        "g_recorder.oldest() !== null"
        " && performance.now() - g_recorder.oldest() >= 1000"
    )
    page.evaluate(
        "document.getElementById('interior').contentWindow.postMessage('read', '*')"
    )
    frame.wait_for_function("window.__messages.includes('read')")
    # one read: what the frame recorded from its load to the test's message,
    # and its `Kiosk.paused` then. Its page is no now-racing page, so it
    # starts unpaused and never pauses (D140).
    assert frame.evaluate(
        "[window.__messages, window.__pauses, window.Kiosk.paused]"
    ) == [["replay-started", "replay-ended", "read"], [], False]
    if not upload:
        # one read: with uploads off `start_playback` records nothing
        # (its `on_precanvas`), so no upload can come later.
        assert list(videos.iterdir()) == []
        return
    for _ in range(100):
        if list(videos.iterdir()):
            break
        page.wait_for_timeout(100)
    [video] = list(videos.iterdir())
    assert video.name == "Wolves_Round1_Heat01.mkv"
    assert video.stat().st_size > 0
    # #665: the upload records at the ring's bitrate, 0.1 bits per pixel per
    # frame of the stream (REPLAY_BITS_PER_PIXEL, D158).
    size = track_settings(page)
    # one read: the ring is set for this stream; its bitrate changes only
    # with the stream's size
    bitrate = page.evaluate("g_recorder.bitrate()")
    assert bitrate == round(0.1 * size["width"] * size["height"] * size["frameRate"])
    # one read: the upload has finished, so no recorder comes later
    assert page.evaluate("window.__recorder_options") == [
        {"videoBitsPerSecond": bitrate}
    ]


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize(
    ("rate", "bitrate"), [(100, 12441600), (50, 12441600), (10, 6000000)]
)
def test_an_upload_keeps_its_clip_under_the_upload_limit(login, event, rate, bitrate):
    """D159: an upload records at the ring's bitrate, 12441600 at 1920x1080
    and 60 fps, lowered only as far as keeps a 12 s clip, shown at the
    replay rate, under the 100 MB upload limit less a tenth for the
    container. At 50% and up it is the ring's; at 10% the clip shows for
    120 s, so 6000000 bits a second, 90 MB."""
    page = login("RaceCoordinator")
    open_replay(page)
    # one read: the page's config is fixed once it loads
    assert page.evaluate("g_replay_config.upload_max_bytes") == 100_000_000
    # one read: upload_bitrate() reads only its arguments and that config
    got = page.evaluate(f"upload_bitrate(12441600, 12000, {rate})")
    assert got == bitrate
    assert got * 12 * 100 / rate / 8 <= 0.9 * 100_000_000


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.chromium_only(
    reason="MediaRecorder, which uploads the clip: Playwright's WebKit build has none"
)
def test_a_slow_upload_fits_the_upload_limit(settings, login, event, videos):
    """D159: with a 1 MB upload limit, a 2 s clip shown at 10% records for
    20 s, under 360000 bits a second, where the ring's bitrate is higher,
    and its file arrives under the limit."""
    settings.VIDEO_UPLOAD_MAX_BYTES = 1_000_000
    fast_replays(
        event,
        upload_videos=True,
        replay_pre_roll_ms=0,
        replay_post_roll_ms=0,
        replay_max_clip_ms=2000,
    )
    page = login("RaceCoordinator")
    page.add_init_script(RECORD_RECORDER_OPTIONS)
    open_replay(page)
    page.wait_for_timeout(2500)
    page.evaluate(
        "handle_replay_message('START Wolves_Round1_Heat01');"
        " handle_replay_message('REPLAY 2000 1 10')"
    )
    for _ in range(400):
        if list(videos.iterdir()):
            break
        page.wait_for_timeout(100)
    [video] = list(videos.iterdir())
    # one read: the upload has finished, so no recorder comes later
    [options] = page.evaluate("window.__recorder_options")
    # one read: the ring is set for this stream
    assert page.evaluate("g_recorder.bitrate()") > 360000
    assert options["videoBitsPerSecond"] <= 360000, options
    assert 0 < video.stat().st_size < 1_000_000


# Holds the fetches a page makes as it loads, so its first poll comes long
# after its camera.
HOLD_THE_FIRST_POLLS = """(() => {
  const fetch = window.fetch;
  window.fetch = (...args) => performance.now() >= 1500 ? fetch(...args)
    : new Promise((resolve) => setTimeout(resolve, 1500 - performance.now()))
      .then(() => fetch(...args));
})()"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_open_replay_returns_a_page_the_server_sends_commands_to(login, event):
    """#665: with the page's first poll held until long after its camera,
    `open_replay` still returns a page that has polled, so the server queues
    the commands of a heat driven next."""
    page = login("RaceCoordinator")
    page.add_init_script(HOLD_THE_FIRST_POLLS)
    open_replay(page)
    assert replay.connected(event.id, timezone.now())


# A heat the timer stops at 9.999 s (D159).
HEAT_MS = 9999


def race_a_heat(page, event, ms):
    """Selects a heat, then sends the timer's STARTED and, `ms` after it,
    FINISHED through the legacy API, and returns the clip the page plays
    once its playback has started."""
    wolves = scheduled(race_setup(event, groups=(("Wolves", 4),))["Wolves"], race=False)
    post(page, action="heat.select", roundid=str(wolves.pk), heat="1", now_racing="1")
    timer(page, "HELLO")
    timer(page, "IDENTIFIED", lane_count="4", timer="Test", human="Test Timer")
    started = time.monotonic()
    timer(page, "STARTED")
    page.wait_for_timeout(max(0, ms - (time.monotonic() - started) * 1000))
    timer(page, "FINISHED", lane1="2.1", lane2="2.2", lane3="2.3", lane4="2.4")
    page.wait_for_function(
        "g_last_clip !== null && g_last_clip.frames !== undefined", timeout=10000
    )
    return page.evaluate("g_last_clip")


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_long_heat_cut_to_the_longest_clip_plays_its_last_seconds(login, event):
    """Acceptance (D159): with `replay-max-clip-ms` 5000, a 9.999 s heat
    plays the last 5 s, ending at the post-roll. The RACE_STARTS timeout
    waits 10 s plus the post-roll, so the finish replays, not the timeout,
    whose clip would finish 12 s or more after RACE_STARTS with the 2 s
    post-roll here. The page hears each command at a poll after the server
    has taken it, which a loaded machine delayed by up to 1.5 s, so the
    finish came from 1.14 s early to 0.9 s late against the 9.999 s heat
    (#724). The bound gives it 2 s either way. The 2 s post-roll leaves
    `12000 - 9999 = 2001 ms` for the finish to be heard later than
    RACE_STARTS was, where the 1 s default left 1001 ms. The finish must
    come more than `9999 - 2000 = 7999 ms` after RACE_STARTS, which the
    earliest one passed by `2000 - 1136 = 864 ms`, so a RACE_STARTS time
    taken 3 s late, or a heat of 6 s, fails. The longest clip cuts the
    start only when the finish comes more than
    `5000 - 1000 - 2000 = 2000 ms` after RACE_STARTS, which
    `start == end - 5000` reads. A loaded machine skips some fake camera
    frames: 250 ms of slack at each end."""
    fast_replays(
        event,
        replay_pre_roll_ms=1000,
        replay_post_roll_ms=2000,
        replay_max_clip_ms=5000,
    )
    page = login("RaceCoordinator")
    open_replay(page)
    clip = race_a_heat(page, event, HEAT_MS)
    assert HEAT_MS - 2000 < clip["finish"] - clip["race_start"] < 10000 + 2000, clip
    assert clip["end"] - clip["finish"] == 2000, clip
    assert clip["start"] == clip["end"] - 5000, clip
    assert 0 <= clip["first"] - clip["start"] < 250, clip
    assert 0 <= clip["end"] - clip["last"] < 250, clip


# Counts the streams the ring's video is given, in `window.ring_streams`,
# and gives it an empty one the first `%d` times, so it stays at readyState
# 0 with no frame, as WebKit left it now and then under load while the
# preview played the camera (#653).
STALL_RING_STREAMS = """(() => {
  const media = HTMLMediaElement.prototype;
  const srcObject = Object.getOwnPropertyDescriptor(media, 'srcObject');
  window.ring_streams = 0;
  Object.defineProperty(media, 'srcObject', {
    configurable: true,
    get() { return srcObject.get.call(this); },
    set(stream) {
      if (stream && this.getAttribute('aria-hidden') === 'true') {
        if (window.ring_streams < %d) stream = new MediaStream();
        window.ring_streams++;
      }
      srcObject.set.call(this, stream);
    },
  });
})()"""
# Leaves the ring's video with no frame through its first two streams, as
# WebKit's ring video went without a frame now and then (#692), so its first
# frame comes at least `2 * STALL_MS` after the ring was made. Two, not one,
# so that frame comes after 4.5 s of page time, where a wait that took a
# ring with no frame for a full one would trigger on an empty ring. A ring
# that reads its track with a MediaStreamTrackProcessor takes no frame from
# its video, so the script takes that away, as in WebKit's page.
STALLED_RING = (STALL_RING_STREAMS % 2, "delete window.MediaStreamTrackProcessor;")


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize(
    ("init_scripts", "ring_streams", "skipback_ms", "post_roll_ms", "max_clip_ms"),
    [
        ((), None, 3000, 1000, 12000),
        (STALLED_RING, 3, 3000, 1000, 12000),
        ((), None, 4000, 2000, 5000),
    ],
    ids=["ring", "stalled-ring", "cut"],
)
def test_a_replay_with_no_race_starts_plays_from_skipback_before_the_finish(
    login, event, init_scripts, ring_streams, skipback_ms, post_roll_ms, max_clip_ms
):
    """Acceptance (D18, kept by D159): `replay.trigger` sends a REPLAY with
    no RACE_STARTS, so the clip runs from `skipback` before the finish to
    the post-roll after it. The trigger waits until the ring's oldest frame
    is 4500 ms old, not a fixed 4500 ms after the page opens: a ring whose
    video got no frame keeps its first one `STALL_MS` (2000 ms,
    circular-frame-buffer.js) later for each stream it gave again (#692),
    and `stalled-ring` gives it two such streams. The clip's start, 3000 ms
    before the finish, then falls `slack = 4500 - 3000 = 1500 ms` or more
    after the oldest frame. The wait allows
    `15000 - (2 * STALL_MS + 4500) = 6500 ms` for the camera and the
    encoder's setup. The frames get the slack of
    `test_a_long_heat_cut_to_the_longest_clip_plays_its_last_seconds`.
    `cut` takes #53's acceptance (D18): with a skipback of 4 s, a post-roll
    of 2 s and a longest clip of 5 s, the clip runs 5 s and ends 2 s after
    the finish, so the longest clip cuts its start to the same 3000 ms
    before the finish."""
    fast_replays(
        event,
        replay_skipback_ms=skipback_ms,
        replay_pre_roll_ms=1000,
        replay_post_roll_ms=post_roll_ms,
        replay_max_clip_ms=max_clip_ms,
    )
    page = login("RaceCoordinator")
    for script in init_scripts:
        page.add_init_script(script)
    open_replay(page)
    page.wait_for_function(
        "g_recorder.oldest() !== null"
        " && performance.now() - g_recorder.oldest() >= 4500",
        timeout=15000,
    )
    post(page, action="replay.trigger")
    page.wait_for_function(
        "g_last_clip !== null && g_last_clip.frames !== undefined", timeout=10000
    )
    # one read: the clip's window and frames are set once, as it starts
    clip = page.evaluate("g_last_clip")
    assert clip["race_start"] is None, clip
    assert clip["start"] == clip["finish"] - 3000, clip
    assert clip["end"] == clip["finish"] + post_roll_ms, clip
    assert 0 <= clip["first"] - clip["start"] < 250, clip
    assert 0 <= clip["end"] - clip["last"] < 250, clip
    # one read: the stalled ring got two empty streams, then the camera's
    assert page.evaluate("window.ring_streams ?? null") == ring_streams


# Sends each command, or right-clicks the shield, in one call, and returns
# the window of the last clip.
CLIP_WINDOW = """(commands) => {
  for (const c of commands) {
    if (c == 'right-click') on_replay(); else handle_replay_message(c);
  }
  return {start: g_last_clip.start, finish: g_last_clip.finish,
          race_start: g_last_clip.race_start};
}"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize(
    ("commands", "from_race_start"),
    [
        (["RACE_STARTS 3000 1 100", "REPLAY 3000 1 100"], True),
        (
            [
                "RACE_STARTS 3000 1 100",
                "START Wolves_Round1_Heat02",
                "REPLAY 3000 1 100",
            ],
            False,
        ),
        (["RACE_STARTS 3000 1 100", "CANCEL", "REPLAY 3000 1 100"], False),
        (["RACE_STARTS 3000 1 100", "right-click"], False),
        (["RACE_STARTS 3000 1 100", "REPLAY 3000 1 100", "REPLAY 3000 1 100"], False),
    ],
    ids=["race-starts", "after-start", "after-cancel", "right-click", "taken"],
)
def test_a_clip_starts_from_race_starts_only_for_its_heat(
    login, event, commands, from_race_start
):
    """D159: a REPLAY starts its clip the pre-roll before the heat's
    RACE_STARTS. START names the next heat and CANCEL drops the heat, so a
    REPLAY after either has no RACE_STARTS, and starts the command's
    `skipback`, not the stored one, before the finish (D18); so do a manual
    replay, the right-click, and a second REPLAY after the one that took it."""
    fast_replays(
        event,
        replay_skipback_ms=2500,
        replay_pre_roll_ms=1000,
        replay_post_roll_ms=1000,
        replay_max_clip_ms=12000,
    )
    page = login("RaceCoordinator")
    open_replay(page)
    # one read: the commands run in one call, before any timer can fire
    clip = page.evaluate(CLIP_WINDOW, commands)
    if from_race_start:
        assert clip["start"] == clip["race_start"] - 1000, clip
    else:
        assert clip["race_start"] is None, clip
        assert clip["start"] == clip["finish"] - 3000, clip


def offer_a_livestream(event, settings, delay_ms):
    """Sets a livestream key and a media service, so the picker lists
    Livestream (#736), with its delay at `delay_ms` (#744). No media service
    answers: the test picks another camera."""
    settings.LIVESTREAM_MEDIA_URL = "http://127.0.0.1:9"
    settings.LIVESTREAM_MEDIA_SECRET = "media-s3cr3t"
    RaceSettings.objects.filter(event=event).update(
        replay_livestream_key="gate-cam-k3y-0001",
        replay_livestream_delay_ms=delay_ms,
    )


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize("delay_ms", [0, 2000], ids=["no-delay", "livestream-delay"])
def test_a_local_cameras_clip_window_ignores_the_livestream_delay(
    settings, login, event, delay_ms
):
    """Acceptance (#744): with the page's own camera, and the livestream
    offered with its delay at 2 s, a heat raced through STARTED and
    FINISHED replays the window it replays with the delay at 0: from the
    pre-roll before RACE_STARTS to the post-roll after the finish, and
    recording stops the post-roll after the finish.

    Slack: the window's ends are sums of the clip's own times, so they are
    asserted exactly. Recording stops at the page's timer, which can fire up
    to `TIMER_EARLY_MS` (1 ms) early, and the bound gives it `slack_ms`
    (1000 ms) late, as `test_race_starts_times_out_and_the_late_replay_is_ignored`
    gives its timer; a stop that waited the 2000 ms delay overruns it."""
    slack_ms = 1000
    fast_replays(
        event,
        replay_pre_roll_ms=1000,
        replay_post_roll_ms=1000,
        replay_max_clip_ms=12000,
    )
    offer_a_livestream(event, settings, delay_ms)
    page = login("RaceCoordinator")
    open_replay(page)
    camera = page.get_by_label("Camera", exact=True)
    expect(camera.locator("option[value=livestream]")).to_have_count(1)
    expect(camera).not_to_have_value("livestream")
    expect(camera).not_to_have_value("remote")
    clip = race_a_heat(page, event, 1000)
    assert clip["race_start"] is not None, clip
    assert clip["start"] == clip["race_start"] - 1000, clip
    assert clip["end"] == clip["finish"] + 1000, clip
    assert (
        1000 - TIMER_EARLY_MS <= clip["stopped_at"] - clip["finish"] < 1000 + slack_ms
    ), clip


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_local_cameras_race_starts_timeout_ignores_the_livestream_delay(
    settings, login, event
):
    """Scope (#744): with the page's own camera and the livestream's delay
    at 2 s, the replay RACE_STARTS sets when no finish comes waits
    `LONGEST_HEAT_MS` plus the post-roll alone, as with the delay at 0.

    `LONGEST_HEAT_MS` is cut to 2000 ms, so the replay comes
    `2000 + 500 = 2500 ms` after the RACE_STARTS call. Slack: the page's
    timer can fire up to `TIMER_EARLY_MS` (1 ms) early, and the bound gives it
    `slack_ms` (1000 ms) late, as
    `test_race_starts_times_out_and_the_late_replay_is_ignored` gives its
    own; a wait that added the 2000 ms delay overruns it."""
    slack_ms = 1000
    fast_replays(
        event,
        replay_skipback_ms=3000,
        replay_pre_roll_ms=2000,
        replay_post_roll_ms=500,
        replay_max_clip_ms=3000,
    )
    offer_a_livestream(event, settings, 2000)
    page = login("RaceCoordinator")
    open_replay(page)
    expect(page.get_by_label("Camera", exact=True)).not_to_have_value("livestream")
    page.wait_for_function("g_recorder !== null && g_recorder.oldest() !== null")
    # one read: the time taken just before the RACE_STARTS call, in the call
    # that makes it
    before = page.evaluate(
        "() => { LONGEST_HEAT_MS = 2000;"
        " handle_replay_message('START Wolves_Round1_Heat02');"
        " const before = performance.now();"
        " handle_replay_message('RACE_STARTS 3000 1 100');"
        " return before; }"
    )
    page.wait_for_function("g_last_clip !== null", timeout=10000)
    # one read: the window is set once, as the timeout's replay starts
    clip = page.evaluate("({finish: g_last_clip.finish, end: g_last_clip.end})")
    assert (
        2000 + 500 - TIMER_EARLY_MS <= clip["finish"] - before < 2000 + 500 + slack_ms
    ), clip
    assert clip["end"] == clip["finish"] + 500, clip


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_browser_without_video_encoder_is_told_and_does_not_replay(login, event):
    """#665: the ring encodes with WebCodecs, so a browser with no
    VideoEncoder sees a warning beside the MediaRecorder one, and a REPLAY
    says in the log that replay cannot record."""
    page = login("RaceCoordinator")
    page.add_init_script("delete window.VideoEncoder")
    page.add_init_script(
        "window.__rejections = [];"
        " addEventListener('unhandledrejection',"
        " (e) => window.__rejections.push(String(e.reason)));"
    )
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    open_replay(page, "/replay/?debug")
    warning = page.locator("#encoder-warning")
    expect(warning).to_be_visible()
    expect(warning).to_contain_text("This browser does not support VideoEncoder.")
    expect(warning).to_contain_text("Replay cannot record in this browser.")
    page.evaluate("handle_replay_message('REPLAY 1000 1 100')")
    expect(page.locator("#log")).to_contain_text(
        "This browser cannot record, so no replay"
    )
    # one read: the REPLAY was handled at once, and set no clip
    assert page.evaluate("g_last_clip") is None
    # The ring, which cannot record, tries no frame of a second of them.
    page.wait_for_timeout(1000)
    assert errors == []
    # one read: the second has passed
    assert page.evaluate("window.__rejections") == []


# Keeps each VideoEncoder the page makes, in `window.__encoders`.
RECORD_ENCODERS = """(() => {
  const Real = window.VideoEncoder;
  window.__encoders = [];
  window.VideoEncoder = class extends Real {
    constructor(init) { super(init); window.__encoders.push(this); }
  };
  window.VideoEncoder.isConfigSupported = (c) => Real.isConfigSupported(c);
})()"""


# The camera is a 640x480 canvas, `window.__camera`, that changes colour as
# it streams at 30 fps: a test resizes it, and its stream's frames take the
# new size at once.
CANVAS_CAMERA = """(() => {
  const canvas = document.createElement('canvas');
  canvas.width = 640;
  canvas.height = 480;
  window.__camera = canvas;
  const context = canvas.getContext('2d');
  let n = 0;
  setInterval(() => {
    context.fillStyle = `hsl(${n++ % 360} 80% 50%)`;
    context.fillRect(0, 0, canvas.width, canvas.height);
  }, 33);
  navigator.mediaDevices.getUserMedia = async () => canvas.captureStream(30);
})()"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.chromium_only(reason="a canvas camera, which WebKit was not run with")
@pytest.mark.parametrize(
    ("width", "height"), [(480, 480), (640, 360)], ids=["narrower", "shorter"]
)
def test_a_stream_that_narrows_or_shortens_takes_its_new_size(
    login, event, width, height
):
    """#665: the ring follows its stream's size (`fit_to_stream()`) and logs
    each change once, and sets its one encoder up again at the new size, so
    it encodes at 0.1 bits per pixel per frame of it (D158). The 640x480
    camera narrows, or shortens, alone."""
    page = login("RaceCoordinator")
    page.add_init_script(CANVAS_CAMERA)
    page.add_init_script(RECORD_ENCODERS)
    open_replay(page, "/replay/?debug")
    page.wait_for_function(f"g_recorder.bitrate() == {round(0.1 * 640 * 480 * 30)}")
    page.evaluate(
        "([w, h]) => { window.__camera.width = w; window.__camera.height = h; }",
        [width, height],
    )
    log = page.locator("#log")
    expect(log).to_contain_text(f"Stream resized to {width}x{height}")
    page.wait_for_function(
        f"g_recorder.bitrate() == {round(0.1 * width * height * 30)}"
    )
    # A second of frames at the new size, each of which would log a resize
    # the ring took again.
    page.wait_for_timeout(1000)
    # one read: the second has passed
    assert log.inner_text().count("Stream resized to") == 1
    # one read: the ring set its encoder up again a second ago
    assert page.evaluate("window.__encoders.length") == 1


# The encoder's answer for a 480-wide config comes 3 s late.
DELAY_THE_480_WIDE_ANSWER = """(() => {
  const real = VideoEncoder.isConfigSupported.bind(VideoEncoder);
  VideoEncoder.isConfigSupported = (c) => c.width == 480
    ? new Promise((r) => setTimeout(r, 3000)).then(() => real(c)) : real(c);
})()"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.chromium_only(reason="a canvas camera, which WebKit was not run with")
def test_a_codec_answer_for_a_size_the_stream_left_is_dropped(login, event):
    """#665: the ring asks the encoder for a config at each new size, and
    keeps no frame while it waits. A stream that narrows to 480 wide and
    widens back before that size's answer comes keeps recording at the size
    it went back to: the late answer is dropped."""
    page = login("RaceCoordinator")
    page.add_init_script(CANVAS_CAMERA)
    page.add_init_script(DELAY_THE_480_WIDE_ANSWER)
    open_replay(page, "/replay/?debug")
    page.wait_for_function("g_recorder.frames_captured() > 0")
    log = page.locator("#log")
    page.evaluate("window.__camera.width = 480")
    expect(log).to_contain_text("Stream resized to 480x480")
    # one read: the 480-wide answer is 3 s off
    waiting = page.evaluate("g_recorder.frames_captured()")
    page.wait_for_timeout(1000)
    # one read: a second later, the answer still 2 s off
    assert page.evaluate("g_recorder.frames_captured()") == waiting
    page.evaluate("window.__camera.width = 640")
    expect(log).to_contain_text("Stream resized to 640x480")
    # Past the late answer.
    page.wait_for_timeout(3500)
    # one read: a count the next wait must pass
    captured = page.evaluate("g_recorder.frames_captured()")
    page.wait_for_function(f"g_recorder.frames_captured() > {captured}", timeout=3000)
    # No frame went to an encoder set up for another size, which would stop it.
    expect(page.locator("#camera-error")).to_be_hidden()


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_size_no_codec_takes_says_so_in_the_camera_error_line(login, event):
    """#665: when the encoder takes neither H.264 nor VP8 at the stream's
    size, the camera error line says so, and the ring keeps no frame."""
    page = login("RaceCoordinator")
    page.add_init_script(
        "VideoEncoder.isConfigSupported = () => Promise.resolve({supported: false});"
    )
    open_replay(page)
    expect(page.locator("#camera-error")).to_have_text(
        re.compile(r"^This browser cannot encode \d+ × \d+ for replay\.$")
    )
    # one read: no config came, so the ring has no encoder to add a chunk
    assert page.evaluate("g_recorder.frames_captured()") == 0


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_an_encoder_with_a_full_queue_is_given_no_frame(login, event):
    """#665: a frame that comes while ENCODE_QUEUE_MAX frames wait for the
    encoder is dropped, so a slow encoder lowers the rate the ring records
    rather than holding frames without end."""
    page = login("RaceCoordinator")
    page.add_init_script(
        "Object.defineProperty(VideoEncoder.prototype, 'encodeQueueSize',"
        " {get() { return ENCODE_QUEUE_MAX; }});"
    )
    open_replay(page)
    page.wait_for_timeout(1000)
    # one read: a second of frames has come, each with the queue full
    assert page.evaluate("g_recorder.frames_captured()") == 0


# A VideoDecoder's eleventh chunk reaches it late, as bytes it fails to
# decode; the frames of the others are shown meanwhile.
CORRUPT_THE_CHUNKS = """(() => {
  const decode = VideoDecoder.prototype.decode;
  VideoDecoder.prototype.decode = function (chunk) {
    this.chunks = (this.chunks || 0) + 1;
    if (this.chunks != 11) return decode.call(this, chunk);
    const bad = new EncodedVideoChunk(
      {type: 'key', timestamp: chunk.timestamp, data: new Uint8Array(4)});
    setTimeout(() => decode.call(this, bad), 300);
  };
})()"""


# Holds back the encoder's config 5000 ms, so the ring keeps its first
# chunk that much later: a ring slow to fill under load, which #695 traced
# its WebKit failures to. Sets `window.encoder_config_held` once it has
# held a config back.
SLOW_ENCODER_CONFIG = """(() => {
  const real = VideoEncoder.isConfigSupported.bind(VideoEncoder);
  VideoEncoder.isConfigSupported = (config) => {
    window.encoder_config_held = true;
    return new Promise((resolve) => setTimeout(resolve, 5000))
      .then(() => real(config));
  };
})()"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize(
    ("init_scripts", "config_held"),
    [((), None), ((SLOW_ENCODER_CONFIG,), True)],
    ids=["ring", "slow-encoder"],
)
def test_a_clip_that_fails_to_decode_ends_its_replay(
    login, event, init_scripts, config_held
):
    """#665: a decoder that fails partway through a clip ends the showing,
    so the replay ends and the setup comes back.

    The TEST waits until the ring's oldest chunk is 4500 ms old, not a
    fixed time after the page opens: WebKit's ring under load kept its
    first chunk late, and a clip from an empty ring has no frame (#695).
    `slow-encoder` keeps it 5000 ms late, past 4500 ms of page time, so a
    wait that took an empty ring for an old one would send the TEST to an
    empty ring. The clip's start, 3000 ms before the TEST, then falls
    `slack = 4500 - 3000 = 1500 ms` or more after the oldest chunk. The wait
    allows `15000 - (5000 + 4500) = 5500 ms` for the camera and the
    encoder's setup. The 3000 ms clip holds the eleventh
    chunk, the one CORRUPT_THE_CHUNKS spoils, at any ring rate above
    `11 / (3000 - 300) ms = 4.1 fps`, so its decode, 300 ms late, comes
    before the showing ends."""
    fast_replays(event, replay_post_roll_ms=0)
    page = login("RaceCoordinator")
    page.add_init_script(CORRUPT_THE_CHUNKS)
    for script in init_scripts:
        page.add_init_script(script)
    failures = []
    page.on(
        "console",
        lambda message: (
            failures.append(message.text)
            if message.text.startswith("Playback decode failed")
            else None
        ),
    )
    open_replay(page)
    page.wait_for_function(
        "g_recorder.oldest() !== null"
        " && performance.now() - g_recorder.oldest() >= 4500",
        timeout=15000,
    )
    page.evaluate("handle_replay_message('TEST 3000 1 100')")
    page.wait_for_function("g_last_clip !== null && g_last_clip.frames > 0")
    expect(replay_state(page)).to_have_attribute(
        "data-replay-state", "setup", timeout=5000
    )
    assert len(failures) == 1, failures
    # one read: the script has held its config back by now, or never will
    assert page.evaluate("window.encoder_config_held ?? null") == config_held


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize(("fps", "encoded_fps"), [(120, 60), (None, 30), (15, 15)])
def test_the_ring_encodes_at_its_rate_capped_at_60_fps(login, event, fps, encoded_fps):
    """#665: the ring encodes at 0.1 bits per pixel per frame of its rate
    (REPLAY_BITS_PER_PIXEL, D158), which it caps at REPLAY_MAX_FPS, 60, as
    it caps the frames it keeps, and takes as 30 when the page gives
    none."""
    page = login("RaceCoordinator")
    open_replay(page)
    page.evaluate(
        "(fps) => { const stream = document.getElementById('preview').srcObject;"
        " g_recorder.release();"
        " g_recorder = new CircularFrameBuffer(stream, 6000,"
        " fps === null ? undefined : fps);"
        " g_recorder.start_recording(); }",
        fps,
    )
    page.wait_for_function("g_recorder.frames_captured() > 0")
    size = track_settings(page)
    # one read: the encoder is set once the ring kept a chunk
    assert page.evaluate("g_recorder.bitrate()") == round(
        0.1 * size["width"] * size["height"] * encoded_fps
    )


# The ring's encoder fails at its first frame, as a hardware encoder may
# refuse a size isConfigSupported took (#665).
FAIL_THE_ENCODER = """(() => {
  const Real = window.VideoEncoder;
  window.VideoEncoder = class extends Real {
    constructor(init) { super(init); this.init = init; }
    encode(frame) { this.init.error(new DOMException('refused', 'EncodingError')); }
  };
  window.VideoEncoder.isConfigSupported = (c) => Real.isConfigSupported(c);
})()"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_an_encoder_that_fails_says_so_in_the_camera_error_line(login, event):
    """#665's risk: the ring says so in the camera error line and keeps no
    frame, so the camera test's ring rate fails, and gives no frame to the
    encoder it dropped. A replay of no frames ends at once."""
    fast_replays(event, replay_post_roll_ms=0)
    page = login("RaceCoordinator")
    page.add_init_script(FAIL_THE_ENCODER)
    caught = []
    page.on(
        "console",
        lambda message: (
            caught.append(message.text) if "caught error" in message.text else None
        ),
    )
    open_replay(page)
    expect(page.locator("#camera-error")).to_have_text(
        re.compile(r"^The replay encoder stopped at \d+ × \d+ \(refused\)\.$")
    )
    page.wait_for_timeout(1000)
    # one read: the ring dropped its encoder, so nothing can add a chunk
    assert page.evaluate("g_recorder.frames_captured()") == 0
    assert caught == []
    page.evaluate("handle_replay_message('TEST 1000 1 100')")
    page.wait_for_function("g_last_clip !== null && g_last_clip.frames === 0")
    expect(replay_state(page)).to_have_attribute("data-replay-state", "setup")


# The now-racing frame logs, on its own clock, each replay message, a
# snapshot of every animation's name and play state once kiosk-now-racing.js
# has heard the message, each change of its banner title's text, each place
# that lands, with how many places show a number then, each lane that takes
# the winner's glow, and each animation the page makes, when it makes it:
# the frame looks for new animations after each change to the page, not
# for `animationstart` events, which WebKit sent seconds late under load,
# past `replay-started` (#693). An animation the page cancels before the
# frame's next task never runs, and is left out: kiosk-now-racing.js `results()`
# takes `k-p1` off the winner's lane and puts it back in one task as the
# places land again, which makes the lane's `k-new` slide-in for that
# moment.
# A place lands, and a lane glows, when it takes the class it lacked, so a
# landing is logged once however often the poll writes it again. Its
# `query=poll` requests are read from the frame's resource timings on the
# same clock.
RECORD_NOW_RACING = """window.__log = [];
performance.setResourceTimingBufferSize(10000);
const made = new WeakSet();
const note = () => {
  const at = performance.now();
  const fresh = document.getAnimations().filter((a) => !made.has(a));
  fresh.forEach((a) => made.add(a));
  setTimeout(() => fresh.forEach((a) => {
    if (a.playState !== 'idle') window.__log.push({at, made: a.animationName || ''});
  }), 0);
};
window.addEventListener('message', (e) => {
  window.__log.push({at: performance.now(), message: e.data});
  setTimeout(() => window.__log.push({after: e.data,
    animations: document.getAnimations().map((a) =>
      ({name: a.animationName || '', state: a.playState}))}), 0);
});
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
  new MutationObserver(note).observe(document.body,
    {attributes: true, childList: true, subtree: true});
});"""

# Right-clicks the replay page's click shield from inside the kiosk frame
# in the task where heat 1's fourth place lands, so the replay starts the
# post-roll after the landing (#662): Playwright's own right-click, sent
# once it saw the places, came seconds late under load, past the linger.
RIGHT_CLICK_AS_HEAT_1_LANDS = """document.addEventListener('DOMContentLoaded', () => {
  let clicked = false;
  new MutationObserver(() => {
    if (clicked || document.querySelectorAll('.k-shown[data-place]').length < 4) return;
    clicked = true;
    window.parent.document.getElementById('click-shield').dispatchEvent(
      new MouseEvent('contextmenu', {bubbles: true, cancelable: true, button: 2}));
  }).observe(document.body,
    {attributes: true, attributeFilter: ['class'], subtree: true});
});"""

READ_NOW_RACING = """() => ({
  log: window.__log,
  polls: performance.getEntriesByType('resource')
    .filter((r) => r.name.includes('query=poll&')).map((r) => r.startTime),
})"""

SKIPBACK_MS = 4000
POST_ROLL_MS = 500
RING_FILL_MS = 5000
REPLAY_LINGER_MS = 4000
# A choice of PHP's (coordinator.php:240-246), slow enough that the replay
# outlasts the landing's linger when the ring kept only part of the clip
# under load (#662).
REPLAY_RATE = 25
# The clip's showing: its recording at `REPLAY_RATE` percent of real time.
SHOWING_MS = (SKIPBACK_MS + POST_ROLL_MS) * 100 // REPLAY_RATE
PLAYING_WAIT_MS = 15_000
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
    own linger, a right-click replay, sent from the frame as the fourth
    place lands (`RIGHT_CLICK_AS_HEAT_1_LANDS`), starts inside that linger,
    and the linger ends while the replay plays, both asserted. Returns the
    frame's log, read once the board shows heat 2.

    The bounds, each with its slack:
    - The ring fills for `RING_FILL_MS` before the heat, and the clip takes
      the last `SKIPBACK_MS` before the right-click: slack
      `RING_FILL_MS - SKIPBACK_MS`, plus the time heat 1 takes to land.
    - The replay starts `POST_ROLL_MS` after the right-click, which comes
      as the last place lands, and must start before `landed +
      REPLAY_LINGER_MS`: slack `REPLAY_LINGER_MS - POST_ROLL_MS`, less the
      page's timer lateness.
    - The replay ends after the post-roll and the clip, `SKIPBACK_MS +
      POST_ROLL_MS` of recording shown at `REPLAY_RATE` percent of real
      time, and the landing's linger ends at `landed + PLACE_WAIT_MS +
      REPLAY_LINGER_MS`, which must come first: slack the post-roll and
      the clip's showing less `PLACE_WAIT_MS + REPLAY_LINGER_MS`, less the
      part of the clip the ring did not keep, as it is shown.
    - The replay is awaited `PLAYING_WAIT_MS` after heat 1's result, which
      the next poll lands, its places `PLACE_WAIT_MS` apart, then the
      post-roll: slack `PLAYING_WAIT_MS - POST_ROLL_MS`, less the poll,
      its reply and the places' waits.
    - `watching` is awaited `2 * SHOWING_MS` from `playing`, the showing
      taking at most `SHOWING_MS`: slack `SHOWING_MS`, less the lag of
      the frames drawn last.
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
    RaceSettings.objects.filter(event=event).update(replay_rate=REPLAY_RATE)
    lions = scheduled(race_setup(event, groups=(("Lions", 4),))["Lions"], race=False)
    page = login("RaceCoordinator")
    post(page, action="heat.select", roundid=str(lions.pk), heat="1", now_racing="1")
    page.context.add_init_script(RECORD_NOW_RACING)
    page.context.add_init_script(RIGHT_CLICK_AS_HEAT_1_LANDS)
    open_replay(page)
    page.locator("#inner_url").fill(f"/kiosk.php?page=kiosks/{kiosk}.kiosk")
    proceed(page)
    board = page.frame_locator("#interior")
    title = board.locator("[data-banner-title]")
    expect(title).to_have_text("Heat 1 of 4")
    page.wait_for_timeout(RING_FILL_MS)

    run_heat(event)
    expect(replay_state(page)).to_have_attribute(
        "data-replay-state", "playing", timeout=PLAYING_WAIT_MS
    )
    expect(replay_state(page)).to_have_attribute(
        "data-replay-state", "watching", timeout=2 * SHOWING_MS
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
    the page makes only `again`, counted by when the page made each
    animation (`RECORD_NOW_RACING`). The snapshot after `replay-started`
    holds `entry`, the page's entry animations, so the checks below are
    not run on an empty page."""
    during = snapshot(seen["log"], "replay-started")
    assert ENTRY_ANIMATIONS & {a["name"] for a in during} == entry, during
    assert "paused" not in {a["state"] for a in during}, during
    after = snapshot(seen["log"], "replay-ended")
    assert {a["state"] for a in after} == {"finished"}, after
    restarted = [
        e["made"]
        for e in seen["log"]
        if "made" in e and seen["started"] < e["at"] < seen["heat_2"]
    ]
    assert sorted(restarted) == again, restarted


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_stopped_ring_replaced_leaves_one_video(login, event):
    """A ring stopped, as a replay stops it, and then replaced by a camera
    change leaves one ring video in the page, not one per camera opened
    (#553 review), and closes its encoder (#665)."""
    page = login("RaceCoordinator")
    page.add_init_script(RECORD_ENCODERS)
    open_replay(page)
    for size in ("640x480", "1280x720", "640x480"):
        # The ring has set its encoder up once it keeps a frame.
        page.wait_for_function("g_recorder.frames_captured() > 0")
        page.evaluate("g_recorder.stop_recording()")
        page.get_by_label("Resolution").select_option(size)
        expect(stream_info(page)).to_have_text(re.compile(f"^{size}, "))
    # one read: each change has opened its camera, whose ring is the last.
    assert page.evaluate("document.querySelectorAll('video[aria-hidden]').length") == 1
    # one read: as above
    states = page.evaluate("window.__encoders.map((e) => e.state)")
    assert states[:3] == ["closed"] * 3, states


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_video_with_no_frames_gets_its_stream_again(login, event):
    """A ring whose video gives no frame gets its stream again, once, and
    keeps it while it gives frames, so a replay plays the camera's frames
    rather than none (#653). The 3000 ms watch starts once the video has a
    frame, after the ring gave it the stream again, so it ends more than
    `STALL_MS` (2000 ms, circular-frame-buffer.js) after that: a ring that
    took a frame for none would start its video again inside it, with
    `slack = 3000 - STALL_MS = 1000 ms` to spare."""
    fast_replays(event, replay_skipback_ms=1000, replay_post_roll_ms=500)
    page = login("RaceCoordinator")
    page.add_init_script(STALL_RING_STREAMS % 1)
    # As in WebKit's page: a ring that reads its track with a
    # MediaStreamTrackProcessor takes no frame from its video.
    page.add_init_script("delete window.MediaStreamTrackProcessor;")
    open_replay(page)
    page.wait_for_function(
        "document.querySelector('video[aria-hidden]').readyState >= 2"
    )
    page.wait_for_timeout(3000)
    # one read: the empty stream, then the camera's, and no stream in the
    # watch, which a retrying wait would end early.
    assert page.evaluate("window.ring_streams") == 2
    proceed(page)
    page.locator("#click-shield").click(button="right")
    page.wait_for_function("g_last_clip !== null && g_last_clip.frames !== undefined")
    # one read: the clip's frame count is set once, as its playback starts.
    assert page.evaluate("g_last_clip.frames") > 0


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_video_given_its_stream_again_gives_up_no_live_track(login, event):
    """A ring whose video has no frame for `STALL_MS` gives it its stream
    again (#653) while the camera stays open for the preview, so the video
    holds clones of the camera's tracks, which the ring stops before the
    video gives them up (#723)."""
    page = login("RaceCoordinator")
    record_live_give_ups(page)
    # The ring's video shows no frame (readyState 0) until the ring gives
    # it a stream a second time, and counts those streams in
    # `window.ring_streams`.
    page.add_init_script("""(() => {
      const media = HTMLMediaElement.prototype;
      const srcObject = Object.getOwnPropertyDescriptor(media, 'srcObject');
      const readyState = Object.getOwnPropertyDescriptor(media, 'readyState');
      const ring = (video) => video.getAttribute('aria-hidden') === 'true';
      window.ring_streams = 0;
      Object.defineProperty(media, 'srcObject', {
        configurable: true,
        get() { return srcObject.get.call(this); },
        set(stream) {
          if (stream && ring(this)) window.ring_streams++;
          srcObject.set.call(this, stream);
        },
      });
      Object.defineProperty(media, 'readyState', {
        configurable: true,
        get() {
          return ring(this) && window.ring_streams < 2 ? 0 : readyState.get.call(this);
        },
      });
    })()""")
    # As in WebKit's page: a ring that reads its track with a
    # MediaStreamTrackProcessor takes no frame from its video.
    page.add_init_script("delete window.MediaStreamTrackProcessor;")
    open_replay(page)

    page.wait_for_function("window.ring_streams == 2")
    # one read: the ring gives its video up and the stream again in one task
    assert page.evaluate("window.live_give_ups") == []


@pytest.mark.usefixtures("no_stream")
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
@pytest.mark.usefixtures("no_stream")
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
@pytest.mark.usefixtures("no_stream")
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
    """RACE_STARTS replays 10 s, the timer's longest heat, plus the
    post-roll after the gate opens, here 10500 ms, not its 3000 ms skipback
    nor the 1000 ms of the longest clip less the pre-roll (D159), and a
    REPLAY after that is ignored until the next START
    (replay.php:111-158).

    The page starts its timer inside the RACE_STARTS call (replay.js
    `handle_replay_message`), so the 10500 ms bound counts from a time
    taken just before the call. A time taken after it returns is late by
    however long the page was busy in between: CI once read 999.4 ms for a
    1000 ms timer (#236). With `hold_ms` the page stays busy that long
    after the call, and the clip comes less than 10500 ms after the call
    returns. The hold is 900 ms because that bound gives a late timer as
    much slack as the hold, and a hold under 10500 ms still ends before the
    timer is due. The lower bound allows `TIMER_EARLY_MS` (1 ms) early, and
    the upper bound, 1000 ms past the timer, is the slack #236's version
    gave.

    The showing is then awaited a step at a time, as the heat replay test
    above awaits its own: `playing` 5000 ms from the clip, after the 500 ms
    post-roll, so slack `5000 - 500 = 4500 ms`; then `setup` 10000 ms from
    `playing`, the showing taking the 3000 ms clip at 100%, so slack
    `10000 - 3000 = 7000 ms`. A single 5000 ms wait for `setup` left
    `5000 - (500 + 3000) = 1500 ms` for the post-roll's timer, the decoder's
    start and its lag together, and under load a WebKit showing ran longer
    than its clip (#694)."""
    fast_replays(
        event,
        replay_skipback_ms=3000,
        replay_pre_roll_ms=2000,
        replay_post_roll_ms=500,
        replay_max_clip_ms=3000,
    )
    page = login("RaceCoordinator")
    open_replay(page)
    before, returned = page.evaluate(
        "(hold) => { handle_replay_message('START Wolves_Round1_Heat02');"
        " const before = performance.now();"
        " handle_replay_message('RACE_STARTS 3000 1 100');"
        " const until = performance.now() + hold;"
        " while (performance.now() < until) {}"
        " return [before, performance.now()]; }",
        hold_ms,
    )
    page.wait_for_function("g_last_clip !== null")
    timed_out = page.evaluate("g_last_clip")
    assert timed_out["root"] == "Wolves_Round1_Heat02"
    # The clip is cut to the 3000 ms longest clip from its end, the post-roll
    # after the timeout, so the 2000 ms pre-roll is lost.
    assert timed_out["start"] == timed_out["end"] - 3000, timed_out
    assert timed_out["start"] > timed_out["race_start"] - 2000, timed_out
    assert 10500 - TIMER_EARLY_MS <= timed_out["finish"] - before < 11500, (
        before,
        returned,
        timed_out,
    )
    if hold_ms:
        # Only a timer that started before the hold can end this soon after it.
        assert timed_out["finish"] - returned < 10500, (before, returned, timed_out)
    expect(replay_state(page)).to_have_attribute(
        "data-replay-state", "playing", timeout=5000
    )
    expect(replay_state(page)).to_have_attribute(
        "data-replay-state", "setup", timeout=10000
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
    """The RACE_STARTS timeout waits 10 s plus the post-roll, here 10000 ms
    (D159), so 1000 ms past it no replay has come."""
    fast_replays(event, replay_skipback_ms=500, replay_post_roll_ms=0)
    page = login("RaceCoordinator")
    open_replay(page)
    page.evaluate("handle_replay_message('RACE_STARTS 500 1 100')")
    page.evaluate("handle_replay_message('CANCEL')")
    # The point is that nothing comes, so no state can be waited for.
    page.wait_for_timeout(10000 + 1000)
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


@pytest.mark.chromium_only(reason=REMOTE_STREAM)
@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_remote_cameras_clip_window_ignores_the_livestream_delay(
    settings, login, event
):
    """Scope (#744): with the Remote Camera as the source and the
    livestream's delay at 2 s, a REPLAY after RACE_STARTS replays from the
    pre-roll before RACE_STARTS to the post-roll after the finish, as with
    the delay at 0, and recording stops the post-roll after the finish.

    Slack: the window's ends are sums of the clip's own times, so they are
    asserted exactly. Recording stops at the page's timer, which can fire up
    to `TIMER_EARLY_MS` (1 ms) early, and the bound gives it `slack_ms`
    (1000 ms) late, as `test_race_starts_times_out_and_the_late_replay_is_ignored`
    gives its timer; a stop that waited the 2000 ms delay overruns it."""
    slack_ms = 1000
    fast_replays(
        event,
        replay_skipback_ms=2500,
        replay_pre_roll_ms=1000,
        replay_post_roll_ms=1000,
        replay_max_clip_ms=12000,
    )
    offer_a_livestream(event, settings, 2000)
    RaceSettings.objects.filter(event=event).update(replay_ice_servers="")
    page = login("RaceCoordinator")
    camera = page.context.new_page()
    camera.goto("/replay/camera/")
    expect(camera.locator("[data-stream-size]")).to_have_text(re.compile(r" × "))
    open_replay(page)
    page.get_by_label("Camera", exact=True).select_option("remote")
    expect(page.locator("#waiting-for-remote")).to_be_hidden(timeout=20000)
    page.wait_for_function("g_recorder !== null && g_recorder.oldest() !== null")
    # one read: the window is set in the call that handles the commands
    clip = page.evaluate(
        "() => { handle_replay_message('RACE_STARTS 3000 1 100');"
        " handle_replay_message('REPLAY 3000 1 100');"
        " return {race_start: g_last_clip.race_start, finish: g_last_clip.finish,"
        " start: g_last_clip.start, end: g_last_clip.end}; }"
    )
    assert clip["start"] == clip["race_start"] - 1000, clip
    assert clip["end"] == clip["finish"] + 1000, clip
    page.wait_for_function("g_last_clip.stopped_at !== undefined", timeout=10000)
    # one read: the stop is set once
    stopped = page.evaluate("g_last_clip.stopped_at - g_last_clip.finish")
    assert 1000 - TIMER_EARLY_MS <= stopped < 1000 + slack_ms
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
  const shown = document.getElementById('preview').srcObject;
  return second && second.connectionState == 'connected' && g_stream &&
    g_stream.getVideoTracks()[0] === second.getReceivers()[0].track &&
    shown && shown.getVideoTracks()[0].readyState == 'live';
}"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_remote_cameras_second_stream_gives_up_no_live_track(login, event):
    """The camera reopens its own camera at the size the replay page asks
    for, and its connection brings the replay page a second stream while
    the first one's track is live: a track the connection holds, which the
    page does not stop. The preview holds clones of each stream's tracks
    and the ring's video clones too, and each is stopped before its video
    gives it up (#723)."""
    RaceSettings.objects.filter(event=event).update(replay_ice_servers="")
    page = login("RaceCoordinator")
    camera = page.context.new_page()
    camera.goto("/replay/camera/?debug")
    expect(camera.locator("[data-stream-size]")).to_have_text(re.compile(r" × "))
    record_live_give_ups(page)
    open_replay(page, "/replay/?debug")
    page.get_by_label("Camera", exact=True).select_option("remote")

    page.wait_for_function(
        "document.getElementById('log').textContent.split('ontrack').length > 2",
        timeout=20000,
    )
    # one read: the page takes each stream in the task that brings it
    assert page.evaluate("window.live_give_ups") == []
    close_tab(page, camera)


# Holds the end of the open camera's ring, which closing that camera waits
# for before it stops the camera's tracks, until the test calls
# `end_held_ring()`: a ring whose reader waits for a slow camera's frame
# ends once that frame comes or `runs_with_no_frame()` gives up
# (circular-frame-buffer.js).
HOLD_THE_RING_END = """() => {
  const ring = g_recorder;
  const end = ring.end_stream;
  ring.end_stream = () => {
    ring.end_stream = end;
    return new Promise((ended) => { window.end_held_ring = () => ended(end()); });
  };
}"""


def choose_the_remote_camera_while_the_ring_ends(page, event):
    """Opens the replay page on a local camera, holds that camera's ring
    from ending, and chooses the Remote Camera, whose camera tab is open
    and connects at once. Returns once the Remote Camera's stream has
    come, while the local camera's tracks are still live."""
    RaceSettings.objects.filter(event=event).update(replay_ice_servers="")
    camera = page.context.new_page()
    camera.goto("/replay/camera/?debug")
    expect(camera.locator("[data-stream-size]")).to_have_text(re.compile(r" × "))
    record_live_give_ups(page)
    open_replay(page, "/replay/?debug")
    page.evaluate(HOLD_THE_RING_END)
    page.evaluate("window.__local = document.getElementById('preview').srcObject")
    page.get_by_label("Camera", exact=True).select_option("remote")
    expect(page.locator("#log")).to_contain_text("ontrack", timeout=20000)
    assert page.evaluate("__local.getTracks().every((t) => t.readyState == 'live')"), (
        "the local camera stopped before the Remote Camera's stream came"
    )
    return camera


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_remote_camera_chosen_while_the_local_one_closes_gives_up_no_live_track(
    login, event
):
    """The operator changes from a local camera to the Remote Camera, and
    the Remote Camera's stream comes while the local camera's ring is
    still ending, so the local camera's tracks are still live. The preview
    keeps the local stream until those tracks have stopped, and then shows
    the Remote Camera's (#733): Playwright's WebKit hung for good, now and
    then under load, when a video gave up a stream whose tracks were live
    (#702)."""
    page = login("RaceCoordinator")
    camera = choose_the_remote_camera_while_the_ring_ends(page, event)

    # one read: a stream the page takes at once it takes in the task that
    # logged it
    assert page.evaluate("window.live_give_ups") == []
    expect(page.locator("#waiting-for-remote")).to_be_visible()

    page.evaluate("end_held_ring()")
    expect(page.locator("#waiting-for-remote")).to_be_hidden()
    expect(stream_info(page)).to_have_text(re.compile(r"^(-1x-1|[1-9]\d*x[1-9]\d*)$"))
    # one read: the preview took the Remote Camera's stream, which the wait
    # above saw, in the task that gave the local one up
    assert page.evaluate("window.live_give_ups") == []
    close_tab(page, camera)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_remote_stream_that_waited_for_a_camera_changed_since_is_not_shown(
    login, event
):
    """A Remote Camera's stream that waits for the local camera before it
    to close (#733) is not taken once the operator has chosen a local
    camera again meanwhile: the preview shows that camera's track and no
    other, and the page raises no error. The Remote Camera's connection
    has closed by then, and in Chromium a ring made on its ended track
    raises one (MediaStreamTrackProcessor)."""
    page = login("RaceCoordinator")
    first, _ = cameras(page)
    camera = choose_the_remote_camera_while_the_ring_ends(page, event)
    page.get_by_label("Camera", exact=True).select_option(label=first)
    errors = []
    page.on("pageerror", lambda error: errors.append(error.message))
    page.evaluate(
        """() => {
          window.__shown = [];
          const media = Object.getOwnPropertyDescriptor(
            HTMLMediaElement.prototype, 'srcObject');
          Object.defineProperty(document.getElementById('preview'), 'srcObject', {
            get() { return media.get.call(this); },
            set(stream) {
              __shown.push(stream?.getVideoTracks()[0].label ?? null);
              media.set.call(this, stream);
            },
          });
        }"""
    )

    page.evaluate("end_held_ring()")
    expect(stream_info(page)).to_have_text(re.compile(r"^\d+x\d+, \d+ fps$"))
    # one read: the Remote Camera's stream waited for the close that the
    # local camera's open came after
    assert page.evaluate("__shown.filter(Boolean)") == [first]
    assert errors == []
    close_tab(page, camera)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_closed_remote_camera_leaves_the_preview_with_no_stream(login, event):
    """The preview holds clones of a Remote Camera's track (#723), which
    stop with the camera, and then the preview gives them up."""
    RaceSettings.objects.filter(event=event).update(replay_ice_servers="")
    page = login("RaceCoordinator")
    camera = page.context.new_page()
    camera.goto("/replay/camera/?debug")
    expect(camera.locator("[data-stream-size]")).to_have_text(re.compile(r" × "))
    open_replay(page, "/replay/?debug")
    page.get_by_label("Camera", exact=True).select_option("remote")
    expect(page.locator("#waiting-for-remote")).to_be_hidden(timeout=20000)

    page.evaluate(
        "() => { window.__old = document.getElementById('preview').srcObject;"
        " close_camera(); }"
    )
    page.wait_for_function("__old.getTracks().every((t) => t.readyState == 'ended')")
    # one read: the preview gives its clones up in the task that stops them
    assert page.evaluate("document.getElementById('preview').srcObject === null")
    close_tab(page, camera)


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
@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_candidate_sent_after_its_offer_comes_after_it(login, event):
    """#670: each side sends its ICE candidates after the offer or answer
    that carries their media line, and the other side can add a candidate
    only once it has that description: a candidate read before it fails
    `addIceCandidate` and is gone. `hold` keeps each offer and answer from
    the server for `hold_ms`, as a loaded server stored a candidate first.
    The poller sends each message once the server has stored the one
    before it, so the camera that opens late still streams. Each page holds
    its 2 descriptions: the camera its offer with no track and the offer
    with it, the viewer its answer to each. The frame size gets the 5 s the
    test above gives it, plus the `hold_ms` its answer waits."""
    hold_ms = 1000
    hold = f"""(() => {{
      const fetch = window.fetch;
      window.__held = 0;
      window.fetch = (url, init) => {{
        const body = String((init && init.body) || '');
        const sdp = /message%5Btype%5D=(offer|answer)(&|$)/.test(body);
        if (!sdp) return fetch(url, init);
        window.__held++;
        return new Promise((resolve) => setTimeout(resolve, {hold_ms}))
          .then(() => fetch(url, init));
      }};
    }})();"""
    RaceSettings.objects.filter(event=event).update(replay_ice_servers="")
    page = login("RaceCoordinator")
    camera = page.context.new_page()
    camera.add_init_script(KEEP_CONNECTIONS)
    camera.add_init_script(HOLD_THE_CAMERA)
    camera.add_init_script(hold)
    camera.goto("/replay/camera/?debug")
    page.add_init_script(NO_NAG)
    page.add_init_script(hold)
    open_replay(page, "/replay/?debug")
    page.get_by_label("Camera", exact=True).select_option("remote")

    camera.wait_for_function(
        "() => { const c = window.__connections[0];"
        " return c && c.signalingState == 'stable' && c.currentRemoteDescription"
        " && c.getSenders().length == 0; }"
    )
    camera.evaluate("window.__open_the_camera()")
    expect(page.locator("#waiting-for-remote")).to_be_hidden(timeout=20000)
    expect(stream_info(page)).to_have_text(
        re.compile(r"^[1-9]\d*x[1-9]\d*$"), timeout=5000 + hold_ms
    )
    camera.wait_for_function(
        "() => window.__connections.length == 1"
        " && window.__connections[0].connectionState == 'connected'"
    )
    # one read: the page is connected, so each side has sent its last description
    assert camera.evaluate("window.__held") == 2
    # one read: as above
    assert page.evaluate("window.__held") == 2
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
    candidate or a renegotiation offer, so a POST can leave as `close_tab`
    stops the tab's timers, and another on its reply. Its `request` event
    then reached Python inside `tab.close()`, with the POST out, and the
    harness failed the test (#409). Here the camera posts in the task that
    stops its timers, and again on each reply: posted in the task after,
    it could run after the settle's barrier had stopped fetch, and never
    leave (#661). When `close_tab` returns, the server has no POST in hand,
    and none arrives after."""
    page = login("RaceCoordinator")
    camera = page.context.new_page()
    camera.goto("/replay/camera/")
    expect(camera.locator("[data-stream-size]")).to_have_text(re.compile(r" × "))
    sent = []
    camera.on("request", lambda r: sent.append(r.post_data or ""))
    at_the_stop(camera, POST_ON_EACH_REPLY)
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
    the later one, as on_replay clears g_replay_timeout (replay.php:282-295).
    Each waits 10 s plus the post-roll, here 10200 ms (D159), so the first
    comes under 1500 ms past that, and the second's would have come by
    2500 ms after the first."""
    fast_replays(
        event, replay_pre_roll_ms=500, replay_post_roll_ms=200, replay_max_clip_ms=1000
    )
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
    assert clip["finish"] - sent < 10200 + 1500, clip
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
