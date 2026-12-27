"""The replay camera test (#664) in a browser, with Chromium's fake cameras
at 30 fps, as the owner's webcam gives at most.

- `recommend` names each check that fails alone, and an all-passing ladder
  gives its first setting.
- The ring keeps camera frames, not animation frames: each frame of the
  track, in pairs faster than the display shows too, closing each one it
  reads; with no MediaStreamTrackProcessor, each frame its video presents
  when they come in bursts. A camera closed as the page is held up leaves
  no frame open, and one whose frames come slowly closes with no read
  waiting. A measurement's window, its wait for the size and its rates
  hold under stubbed timing.
- Find the best setting with a local camera fills the table, keeps the
  first setting that passes, if any, and remembers it; with the Remote
  Camera it shows the link's and the camera's figures, and a later,
  smaller setting comes at its own size. The camera answers `stats` with
  only what the table shows, and overlapping requests share its answer.
  Whether a given setting passes depends on the machine's load, so the
  tests assert the rule, not the setting kept.
- The camera ranks VP9 ahead of VP8, where a browser that ranks H.264
  first keeps it first, and sends with `maintain-framerate` and 0.06 bits
  per pixel per frame in VP9 (D160), again when it reopens at a new size;
  a viewer that says bye, even before its solicitation arrives, whose
  connection fails, or that never connects, no longer counts toward the
  camera's size, and its connection closes (D157).
- A second click, Proceed or a REPLAY stops a test, and the replay plays,
  between a Remote Camera's settings too; a camera chosen during that
  replay stands, and the played clip no longer holds its ring.
"""

import re

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import expect

from core.models import RaceSettings
from ui.tests.browser.conftest import assert_accessible, close_tab, shoot
from ui.tests.browser.test_replay import (
    fast_replays,
    open_replay,
    replay_state,
    saved_choice,
    stream_info,
)

pytestmark = pytest.mark.chromium_only(
    reason="Chromium's fake camera at 30 fps (--use-fake-device-for-media-stream"
    "=fps=30); WebKit's mock cameras take no frame rate; a real Safari's camera"
    " test (its 1 px on-page video, the loadeddata fallback) is #569's"
)

# The default fake camera's rate is too low, so no setting of the
# ladder (30 and 60 fps) opens; at 30 fps it gives 1280x720 and 1920x1080
# at 30 and refuses 60, as the owner's webcam does (#664).
FAKE_CAMERA = "--use-fake-device-for-media-stream=device-count=2"


@pytest.fixture(scope="module")
def browser(browser_type, browser_type_launch_args):
    args = [
        f"{arg},fps=30" if arg == FAKE_CAMERA else arg
        for arg in browser_type_launch_args.get("args", [])
    ]
    assert f"{FAKE_CAMERA},fps=30" in args
    browser = browser_type.launch(**{**browser_type_launch_args, "args": args})
    yield browser
    browser.close()


def find_button(page):
    return page.get_by_role("button", name="Find the best setting")


def results(page):
    return page.locator("[data-camera-test]")


def row(page, setting):
    return results(page).locator(f'tr[data-setting="{setting}"]')


def status(page):
    return page.locator("[data-camera-test-status]")


RECOMMEND = """(cases) => {
  function passing(s) {
    return {width: s.width, height: s.height, frame_rate: s.frameRate,
            frame_rate_measured: true, ring_rate: s.frameRate, ring_bytes: 0,
            exposure_control: false,
            link: {bitrate: 1e6, frames_dropped: 0,
                   frames_decoded: 1000, packets_lost: 0, packets_received: 1000,
                   round_trip_ms: 1},
            camera: null};
  }
  const out = {};
  for (const [name, change] of Object.entries(cases)) {
    const results = CAMERA_LADDER.map((s) => ({setting: s, measurement: passing(s)}));
    new Function('m', 's', change)(results[0].measurement, results[0].setting);
    const found = recommend(results);
    out[name] = {chosen: found.chosen, first: found.rows[0].failures,
                 result: result_text(found.rows[0])};
  }
  const unmeasured = CAMERA_LADDER.map((s) => (
    {setting: s, measurement: {...passing(s), frame_rate_measured: false}}));
  out.unmeasured = recommend(unmeasured).chosen;
  return out;
}"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_recommend_names_each_check_that_fails_alone(login, event):
    """#664's cases, but its memory check, which #665 dropped, each fail
    one check of the first setting, so the second is chosen; each has a
    near miss that passes."""
    page = login("RaceCoordinator")
    open_replay(page)
    # one read: recommend() is a pure function of the cases sent
    found = page.evaluate(
        RECOMMEND,
        {
            "all pass": "",
            "smaller size": "m.width = 1280; m.height = 720;",
            "rate under 90 percent": "m.frame_rate = 0.9 * s.frameRate - 0.1;",
            "rate at 90 percent": "m.frame_rate = 0.9 * s.frameRate;",
            "ring under 90 percent": "m.ring_rate = 0.9 * s.frameRate - 0.1;",
            "ring at 90 percent": "m.ring_rate = 0.9 * s.frameRate;",
            "loss at 1 percent": "m.link.packets_lost = 10;",
            "loss under 1 percent": "m.link.packets_lost = 9;",
            "dropped at 2 percent": "m.link.frames_dropped = 20;",
            "dropped under 2 percent": "m.link.frames_dropped = 19;",
            "no link": "m.link = null;",
            "missed its size": "m.settle_waited = true; m.settle_ms = null;",
            "reached its size late": "m.settle_waited = true; m.settle_ms = 39900;",
            "short of CPU": "m.frame_rate = 1; m.camera = {limit: 'cpu'};",
            "short of bandwidth": "m.frame_rate = 1; m.camera = {limit: 'bandwidth'};",
            # 1920x1080 at 60 fps sends up to 12441600 bits a second (D158).
            "still raising its bitrate": "m.frame_rate = 1;"
            " m.camera = {limit: 'bandwidth', available_bitrate: 12441600};",
            "link under the bitrate": "m.frame_rate = 1;"
            " m.camera = {limit: 'bandwidth', available_bitrate: 12441599};",
            # In VP9, 0.06 bits per pixel per frame: 7464960 (D160).
            "still raising its VP9 bitrate": "m.frame_rate = 1;"
            " m.link.codec = 'video/VP9';"
            " m.camera = {limit: 'bandwidth', available_bitrate: 7464960};",
            "held back by nothing": "m.frame_rate = 1; m.camera = {limit: 'none'};",
        },
    )
    first = {"width": 1920, "height": 1080, "frameRate": 60}
    second = {"width": 1280, "height": 720, "frameRate": 60}
    failing = {
        "smaller size": "size",
        "rate under 90 percent": "frame rate",
        "ring under 90 percent": "ring rate",
        "loss at 1 percent": "loss",
        "dropped at 2 percent": "dropped frames",
    }
    for name, check in failing.items():
        assert {k: found[name][k] for k in ("chosen", "first")} == {
            "chosen": second,
            "first": [check],
        }, name
    for name in [
        "all pass",
        "rate at 90 percent",
        "ring at 90 percent",
        "loss under 1 percent",
        "dropped under 2 percent",
        "no link",
        "reached its size late",
    ]:
        assert found[name] == {
            "chosen": first,
            "first": [],
            "result": "Passed every check.",
        }, name
    assert found["missed its size"] == {
        "chosen": second,
        "first": ["size"],
        "result": "The camera did not reach this size within 40 s.",
    }
    assert found["smaller size"]["result"] == "The camera sent a different size."
    rate = "The camera sent under 90 percent of the frame rate."
    assert found["short of CPU"]["result"] == (
        f"{rate} The camera's encoder was short of CPU."
    )
    assert found["short of bandwidth"]["result"] == (
        f"{rate} The link was short of bandwidth."
    )
    figures = (
        "the camera estimated the link could carry 12.4 Mbps, and this"
        " setting sends up to 12.4 Mbps."
    )
    assert found["still raising its bitrate"]["result"] == (
        f"{rate} The camera was still raising its bitrate when the wait ended:"
        f" {figures}"
    )
    assert found["link under the bitrate"]["result"] == (
        f"{rate} The link was short of bandwidth: {figures}"
    )
    assert found["still raising its VP9 bitrate"]["result"] == (
        f"{rate} The camera was still raising its bitrate when the wait ended:"
        " the camera estimated the link could carry 7.5 Mbps, and this"
        " setting sends up to 7.5 Mbps."
    )
    assert found["held back by nothing"]["result"] == rate
    assert found["unmeasured"] == {"width": 1920, "height": 1080, "frameRate": 30}


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_keeps_camera_frames_not_animation_frames(login, event):
    """A 60 fps ring of the 30 fps camera keeps each camera frame once: its
    rate is the camera's, not the display's 60 animation frames a second,
    which it kept before with copies of each frame."""
    page = login("RaceCoordinator")
    open_replay(page)
    expect(stream_info(page)).to_have_text("640x480, 30 fps")
    # one read: the ring counts over its own 3 s
    rate = page.evaluate(
        """async () => {
          const stream = document.getElementById('preview').srcObject;
          g_recorder.release();
          g_recorder = new CircularFrameBuffer(stream, 6000, 60);
          g_recorder.start_recording();
          const wait = (ms) => new Promise((r) => setTimeout(r, ms));
          await wait(500);
          const start = g_recorder.frames_captured();
          const t0 = performance.now();
          await wait(3000);
          const seconds = (performance.now() - t0) / 1000;
          return (g_recorder.frames_captured() - start) / seconds;
        }"""
    )
    assert 0 < rate < 33, rate


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_keeps_camera_frames_that_come_in_bursts(login, event):
    """A browser with no MediaStreamTrackProcessor keeps each frame its
    video presents. A remote camera's frames come in bursts. Here 30 a
    second come three at a time, 17 ms apart, so the video presents each on
    its own display frame, one after another; the ring keeps each one the
    page sees, where keeping one each other display frame kept 20 of the
    30. The count to match is the frames a second video of the stream
    shows the page's callbacks, not the video's presented frames: a loaded
    machine's main thread misses display frames that the compositor still
    presents."""
    page = login("RaceCoordinator")
    page.add_init_script("delete window.MediaStreamTrackProcessor;")
    open_replay(page)
    # one read: the counts settle once
    counts = page.evaluate(
        """async () => {
          const canvas = document.createElement('canvas');
          canvas.width = 320;
          canvas.height = 240;
          const context = canvas.getContext('2d');
          const stream = canvas.captureStream(0);
          const track = stream.getVideoTracks()[0];
          let n = 0;
          function draw() {
            context.fillStyle = ++n % 2 ? 'red' : 'blue';
            context.fillRect(0, 0, 320, 240);
            track.requestFrame();
          }
          const bursts = setInterval(() => {
            draw();
            setTimeout(draw, 17);
            setTimeout(draw, 34);
          }, 100);
          g_recorder.release();
          g_recorder = new CircularFrameBuffer(stream, 6000, 30);
          g_recorder.start_recording();
          const video = document.createElement('video');
          video.muted = true;
          video.style.cssText =
            'position:fixed;left:0;top:0;width:1px;height:1px;opacity:0';
          document.body.appendChild(video);
          video.srcObject = stream;
          video.play();
          const wait = (ms) => new Promise((r) => setTimeout(r, ms));
          await wait(1000);
          let seen = 0;
          let counting = true;
          const kept_before = g_recorder.frames_captured();
          video.requestVideoFrameCallback(function on_frame() {
            if (!counting) return;
            ++seen;
            video.requestVideoFrameCallback(on_frame);
          });
          await wait(3000);
          counting = false;
          const kept = g_recorder.frames_captured() - kept_before;
          clearInterval(bursts);
          video.remove();
          return {seen, kept};
        }"""
    )
    assert counts["seen"] > 30, counts
    assert abs(counts["kept"] - counts["seen"]) <= 0.1 * counts["seen"], counts


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_keeps_frames_that_come_faster_than_the_display_shows(login, event):
    """The owner's remote camera sent its frames in pairs, which a video
    presents within one rendering step, so its callbacks, and the ring
    with them, saw one of each pair. Here 30 a second come two at a time,
    5 ms apart, and the ring keeps what a MediaStreamTrackProcessor on
    the same track reads in the same 3 s."""
    page = login("RaceCoordinator")
    open_replay(page)
    # one read: the counts settle once
    counts = page.evaluate(
        """async () => {
          const canvas = document.createElement('canvas');
          canvas.width = 320;
          canvas.height = 240;
          const context = canvas.getContext('2d');
          const stream = canvas.captureStream(0);
          const track = stream.getVideoTracks()[0];
          let n = 0;
          function draw() {
            context.fillStyle = ++n % 2 ? 'red' : 'blue';
            context.fillRect(0, 0, 320, 240);
            track.requestFrame();
          }
          const pairs = setInterval(() => {
            draw();
            setTimeout(draw, 5);
          }, 66);
          g_recorder.release();
          g_recorder = new CircularFrameBuffer(stream, 6000, 30);
          g_recorder.start_recording();
          const reader = new MediaStreamTrackProcessor({track}).readable.getReader();
          let read = 0;
          let counting = false;
          (async () => {
            for (;;) {
              const {done, value} = await reader.read();
              if (done) return;
              value.close();
              if (counting) ++read;
            }
          })();
          const wait = (ms) => new Promise((r) => setTimeout(r, ms));
          await wait(1000);
          const kept_before = g_recorder.frames_captured();
          counting = true;
          await wait(3000);
          counting = false;
          const kept = g_recorder.frames_captured() - kept_before;
          clearInterval(pairs);
          await reader.cancel();
          return {read, kept, counts: g_recorder.counts_camera_frames()};
        }"""
    )
    assert counts["counts"] is True
    assert counts["read"] > 45, counts
    assert counts["kept"] >= 0.9 * counts["read"], counts


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_closes_each_frame_it_reads(login, event):
    """A VideoFrame holds its camera buffer until it is closed. A 10 fps
    ring of the 30 fps camera closes each frame it reads, the two of three
    it skips too, and a released ring leaves none open. Only the frames
    read count, not the frame the ring stamps for its encoder (#665)."""
    page = login("RaceCoordinator")
    page.add_init_script(
        """(() => {
          window.frames_read = 0;
          window.frames_closed = 0;
          const read_frames = new WeakSet();
          const read = ReadableStreamDefaultReader.prototype.read;
          ReadableStreamDefaultReader.prototype.read = function () {
            return read.call(this).then((result) => {
              if (result.value instanceof VideoFrame) {
                ++frames_read;
                read_frames.add(result.value);
              }
              return result;
            });
          };
          const close = VideoFrame.prototype.close;
          VideoFrame.prototype.close = function () {
            if (read_frames.delete(this)) ++frames_closed;
            return close.call(this);
          };
        })();"""
    )
    open_replay(page)
    # one read: the counts settle once the ring is released
    counts = page.evaluate(
        """async () => {
          const stream = document.getElementById('preview').srcObject;
          g_recorder.release();
          const ring = g_recorder = new CircularFrameBuffer(stream, 6000, 10);
          ring.start_recording();
          const wait = (ms) => new Promise((r) => setTimeout(r, ms));
          await wait(3000);
          const kept = ring.frames_captured();
          ring.release();
          await wait(500);
          return {kept, read: frames_read, closed: frames_closed};
        }"""
    )
    assert counts["read"] > 30, counts
    assert 0 < counts["kept"] < 0.6 * counts["read"], counts
    assert counts["closed"] == counts["read"], counts


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_camera_closed_as_the_page_is_held_up_leaves_no_frame_open(login, event):
    """A page held up for 400 ms as its camera closes, as a loaded station
    holds it, runs the ring's 250 ms wait for its reader out before the
    frame that reader waits for. The tracks stop only once the page has run
    with no frame, so Chromium drops none unclosed: it logs an error for
    each one it collects, which fails this test as it ends."""
    page = login("RaceCoordinator")
    open_replay(page)
    for size in ["1280x720", "640x480"] * 5:
        page.wait_for_function("g_recorder && g_recorder.frames_captured() > 5")
        page.evaluate(
            """(size) => {
              const picker = document.getElementById('resolution-picker');
              picker.value = size;
              picker.dispatchEvent(new Event('change'));
              const until = performance.now() + 400;
              while (performance.now() < until) {}
            }""",
            size,
        )
        expect(stream_info(page)).to_have_text(f"{size}, 30 fps")
    page.context.new_cdp_session(page).send("HeapProfiler.collectGarbage")
    page.wait_for_timeout(500)


SLOW_FRAMES_MS = 400

# A camera whose frames come SLOW_FRAMES_MS apart, and a count of its
# tracks stopped, and of those stopped while a read of any stream waited.
# The clones a video holds (#723) are not the camera's.
SLOW_FRAMES_CAMERA = """(() => {
  window.tracks_stopped = 0;
  window.stopped_under_a_read = 0;
  const cameras = new WeakSet();
  let waiting = 0;
  const read = ReadableStreamDefaultReader.prototype.read;
  ReadableStreamDefaultReader.prototype.read = function () {
    ++waiting;
    return read.call(this).finally(() => { --waiting; });
  };
  const stop = MediaStreamTrack.prototype.stop;
  MediaStreamTrack.prototype.stop = function () {
    if (cameras.has(this)) {
      ++tracks_stopped;
      if (waiting) ++stopped_under_a_read;
    }
    return stop.call(this);
  };
  navigator.mediaDevices.getUserMedia = async () => {
    const canvas = document.createElement('canvas');
    canvas.width = 320;
    canvas.height = 240;
    const context = canvas.getContext('2d');
    const stream = canvas.captureStream(0);
    const track = stream.getVideoTracks()[0];
    cameras.add(track);
    const drawing = setInterval(() => {
      if (track.readyState == 'ended') return clearInterval(drawing);
      context.fillRect(0, 0, Math.random() * 320, 1);
      track.requestFrame();
    }, SLOW_FRAMES_MS);
    return stream;
  };
})();""".replace("SLOW_FRAMES_MS", str(SLOW_FRAMES_MS))


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_camera_with_slow_frames_closes_with_no_read_waiting(login, event):
    """A Remote Camera on a loaded machine sends a frame or two a second.
    The ring's reader waits longer than 250 ms for a frame of such a
    stream, so the tracks stop after the read that waited has had its
    frame: Chromium drops a frame unclosed when a track stops under a
    waiting read (#664, CI load run 47753020044)."""
    page = login("RaceCoordinator")
    page.add_init_script(SLOW_FRAMES_CAMERA)
    open_replay(page)
    for size in ["1280x720", "640x480"] * 2:
        page.wait_for_function(
            """(size) => {
              if (!window.g_recorder || g_recorder === window.ring_seen ||
                  g_recorder.frames_captured() < 3) {
                return false;
              }
              window.ring_seen = g_recorder;
              const picker = document.getElementById('resolution-picker');
              picker.value = size;
              picker.dispatchEvent(new Event('change'));
              return true;
            }""",
            arg=size,
            polling="raf",
        )
    page.wait_for_function("g_recorder && g_recorder !== window.ring_seen")
    # one read: four cameras have closed, so their counts are fixed
    counts = page.evaluate("[tracks_stopped, stopped_under_a_read]")
    assert counts[0] >= 4 and counts[1] == 0, counts


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_slow_camera_changed_twice_in_one_task_stops_once_with_no_read_waiting(
    login, event
):
    """An operator who picks a size and then another before the page has
    run closes the camera twice while its ring's read waits for a frame.
    The camera's track stops once, after that read has had its frame: a
    close stops no track that another close is still ending (#664, #702)."""
    page = login("RaceCoordinator")
    page.add_init_script(SLOW_FRAMES_CAMERA)
    open_replay(page)
    cameras = 3
    for _ in range(cameras):
        page.wait_for_function(
            """() => {
              if (!window.g_recorder || g_recorder === window.ring_seen ||
                  g_recorder.frames_captured() < 3) {
                return false;
              }
              window.ring_seen = g_recorder;
              const picker = document.getElementById('resolution-picker');
              for (const size of ['1280x720', '640x480']) {
                picker.value = size;
                picker.dispatchEvent(new Event('change'));
              }
              return true;
            }""",
            polling="raf",
        )
    page.wait_for_function("g_recorder && g_recorder !== window.ring_seen")
    # one read: a camera opens once the one before it has stopped, so the
    # counts of the cameras closed above are fixed
    stopped, under_a_read = page.evaluate("[tracks_stopped, stopped_under_a_read]")
    assert under_a_read == 0
    assert stopped == cameras


MEASURE = """async ({setting, frames, no_rvfc, delay, settle_ms}) => {
  const canvas = document.createElement('canvas');
  canvas.width = 320;
  canvas.height = 240;
  const context = canvas.getContext('2d');
  const drawing = setInterval(() => context.fillRect(0, 0, Math.random() * 320, 1), 30);
  const stream = canvas.captureStream(30);
  // The measurement's video holds clones of the stream's track (#723).
  const track = stream.getVideoTracks()[0];
  const copies = new WeakSet();
  const clone = MediaStreamTrack.prototype.clone;
  MediaStreamTrack.prototype.clone = function () {
    const copy = clone.call(this);
    if (this === track) copies.add(copy);
    return copy;
  };
  const measured = (video) => !!video.srcObject &&
    video.srcObject.getVideoTracks().some((t) => t === track || copies.has(t));
  const proto = HTMLVideoElement.prototype;
  const real = proto.requestVideoFrameCallback;
  const property = Object.getOwnPropertyDescriptor(proto, 'requestVideoFrameCallback');
  let given = 0;
  if (no_rvfc) {
    Object.defineProperty(proto, 'requestVideoFrameCallback', {configurable: true,
      get() { return measured(this) ? undefined : real; }});
  }
  if (frames !== undefined) {
    proto.requestVideoFrameCallback = function (cb) {
      if (!measured(this)) return real.call(this, cb);
      if (given++ < frames) {
        const meta = {presentedFrames: given, width: 320, height: 240};
        setTimeout(() => cb(performance.now(), meta), 50);
      }
      return 0;
    };
  }
  const saved_settle = CAMERA_SETTLE_MS;
  if (settle_ms) CAMERA_SETTLE_MS = settle_ms;
  const connection = {getStats: () => {
    const t = performance.now();
    const report = new Map([['v', {type: 'inbound-rtp', kind: 'video', timestamp: t,
                                   bytesReceived: t * 125, packetsReceived: 0}]]);
    return new Promise((r) => setTimeout(() => r(report), delay || 0));
  }};
  const ring = {frames_captured: () => Math.floor(performance.now() * 0.05),
                bytes_held: () => 0, counts_camera_frames: () => true};
  try {
    const m = await Promise.race([
      measure_camera(stream, connection, 2000, {ring, setting}),
      new Promise((r) => setTimeout(() => r(null), 8000)),
    ]);
    const reached = CAMERA_COLUMNS.find((c) => c.field == 'settle_ms');
    return m && {...m, reached: reached.text(m)};
  } finally {
    clearInterval(drawing);
    MediaStreamTrack.prototype.clone = clone;
    Object.defineProperty(proto, 'requestVideoFrameCallback', property);
    CAMERA_SETTLE_MS = saved_settle;
    stream.getTracks().forEach((t) => t.stop());
  }
}"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_remote_measurement_ends_its_size_wait_and_times_its_window(login, event):
    """The size wait ends CAMERA_SETTLE_MS after the first frame though no
    frame comes after it; a browser with no requestVideoFrameCallback does
    not wait, and its Reached size says so; and the ring's and the link's
    rates are over the window itself, not the first getStats()'s 200 ms."""
    page = login("RaceCoordinator")
    open_replay(page)
    big = {"width": 1280, "height": 720, "frameRate": 30}
    small = {"width": 320, "height": 240, "frameRate": 30}
    # one read: measure_camera resolves once
    stopped = page.evaluate(MEASURE, {"setting": big, "frames": 2, "settle_ms": 1500})
    assert stopped is not None, "the size wait never ended"
    assert stopped["settle_waited"] is True
    assert stopped["settle_ms"] is None
    assert stopped["reached"] == "Not in 1.5 s"

    # one read: measure_camera resolves once
    unwaited = page.evaluate(MEASURE, {"setting": big, "no_rvfc": True})
    assert unwaited["settle_waited"] is False
    assert unwaited["reached"] == "–"

    # one read: measure_camera resolves once
    timed = page.evaluate(MEASURE, {"setting": small, "delay": 200})
    assert timed["settle_waited"] is True
    assert timed["settle_ms"] is not None
    assert abs(timed["ring_rate"] - 50) < 1, timed["ring_rate"]
    assert abs(timed["link"]["bitrate"] - 1e6) < 2e4, timed["link"]["bitrate"]


KEPT = re.compile(
    r"^Kept (\d+) × (\d+), 30 fps as the setting\. This browser remembers it\.$"
)
NONE_PASSED = "No setting passed every check, so your previous choice stays."
# The encoded bytes the ring holds (#665).
MEMORY_HELD = re.compile(r"^\d+\.\d MB held$")


def test_find_the_best_setting_keeps_the_first_setting_that_passes(login, event):
    """The fake camera refuses 60 fps, so its capabilities skip both 60 fps
    settings. The Memory column shows the encoded bytes the ring holds
    (#665). Which setting passes, if any, depends on how fast this machine records
    under its load, so the test asserts the rule: the first setting that
    passes is kept and survives a reload, every setting before it failed a
    check it names, and with none passing the operator's choice stays."""
    page = login("RaceCoordinator")
    open_replay(page)
    expect(stream_info(page)).to_have_text("640x480, 30 fps")
    before = saved_choice(page)
    find_button(page).click()

    expect(status(page)).to_have_text(
        re.compile(rf"{KEPT.pattern}|^{NONE_PASSED}$"), timeout=90000
    )
    expect(row(page, "1920x1080@60")).to_have_attribute("data-result", "skipped")
    expect(row(page, "1280x720@60")).to_have_attribute("data-result", "skipped")
    # one read: the test is done, so its table no longer changes
    tried = (
        results(page)
        .locator("tbody tr:not([data-result=skipped])")
        .evaluate_all(
            "(rows) => rows.map((r) => ({setting: r.dataset.setting,"
            " result: r.dataset.result,"
            " memory: r.querySelector('[data-field=ring_bytes]').textContent,"
            " text: r.querySelector('[data-field=result]').textContent}))"
        )
    )
    for r in tried:
        assert MEMORY_HELD.match(r["memory"]), r
    kept = KEPT.match(status(page).inner_text())
    if kept is None:
        assert [r["result"] for r in tried] == ["fail"] * len(tried), tried
        assert saved_choice(page) == before
        expect(stream_info(page)).to_have_text("640x480, 30 fps")
        return
    width, height = map(int, kept.groups())
    assert tried[-1]["setting"] == f"{width}x{height}@30", tried
    assert tried[-1]["result"] == "pass", tried
    assert [r["result"] for r in tried[:-1]] == ["fail"] * (len(tried) - 1), tried
    last = results(page).locator(f'tr[data-setting="{width}x{height}@30"]')
    expect(last.locator('[data-field="delivered"]')).to_have_text(
        re.compile(rf"^{width} × {height}, (2[7-9]|3\d) fps$")
    )
    expect(page.locator("#camera-test-exposure")).to_be_visible()
    expect(page.locator("#camera-test-remote-note")).to_be_hidden()
    assert_accessible(page)
    shoot(page, "replay-camera-test")

    page.reload()
    expect(stream_info(page)).to_have_text(f"{width}x{height}, 30 fps")
    assert {k: saved_choice(page)[k] for k in ("width", "height", "frameRate")} == {
        "width": width,
        "height": height,
        "frameRate": 30,
    }


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_find_the_best_setting_as_the_camera_changes_tries_the_new_camera(login, event):
    """An operator who picks another camera and clicks Find the best
    setting before the page has run starts the test while the camera
    before it is still closing. The test skips no setting by that camera's
    limits: its first setting is tried on the camera just picked (#702)."""
    page = login("RaceCoordinator")
    # The first camera whose capabilities the page reads says it gives no
    # size of the ladder; every other camera answers for itself.
    page.add_init_script(
        """(() => {
          let first = null;
          const capabilities = MediaStreamTrack.prototype.getCapabilities;
          MediaStreamTrack.prototype.getCapabilities = function () {
            const found = capabilities.call(this);
            if (first === null) first = this.label;
            if (this.label !== first) return found;
            return {...found, width: {min: 1, max: 320}, height: {min: 1, max: 240}};
          };
        })();"""
    )
    open_replay(page)
    page.evaluate(
        """() => {
          const picker = document.getElementById('device-picker');
          picker.selectedIndex = picker.selectedIndex == 0 ? 1 : 0;
          picker.dispatchEvent(new Event('change'));
          document.getElementById('camera-test-ladder').click();
        }"""
    )
    expect(row(page, "1920x1080@60")).to_have_attribute(
        "data-result", re.compile(r"^(pass|fail)$"), timeout=30000
    )


def finished_one(page):
    """The one row of a Test this setting, once it is done: its result
    names each check it failed, or says it passed."""
    expect(status(page)).to_have_text(
        re.compile(
            r"^This setting "
            r"(passed every check|failed a check; the table says which)\.$"
        ),
        timeout=30000,
    )
    tried = results(page).locator("tbody tr")
    expect(tried).to_have_count(1)
    expect(tried).to_have_attribute("data-setting", "640x480@30")
    passed = status(page).inner_text().startswith("This setting passed")
    expect(tried).to_have_attribute("data-result", "pass" if passed else "fail")
    expect(tried.locator('[data-field="result"]')).to_have_text(
        "Passed every check." if passed else re.compile(r"^(The|This) .+\.$")
    )
    return tried


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_test_this_setting_measures_the_open_camera_and_keeps_the_choice(login, event):
    """Whether 640x480 at 30 passes depends on the machine's load; either
    way one row shows, and the choice stays. The results region is no tab
    stop until it has rows."""
    page = login("RaceCoordinator")
    open_replay(page)
    before = saved_choice(page)
    find_button(page).focus()
    page.keyboard.press("Tab")
    expect(page.get_by_role("link", name="Change in Settings")).to_be_focused()
    page.get_by_role("button", name="Test this setting").click()
    finished_one(page)
    expect(page.get_by_role("region", name="Camera test results")).to_be_visible()
    assert saved_choice(page) == before


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_camera_changed_while_the_test_measures_it_opens_at_the_new_size(
    login, event
):
    """The measurement's video holds clones of the camera's tracks (#723),
    which stop with the camera, so a size chosen while it measures opens:
    a live clone kept the camera open, and the camera opened next at the
    old size."""
    page = login("RaceCoordinator")
    open_replay(page)
    page.get_by_role("button", name="Test this setting").click()
    # The camera test's own video, beside the preview and the ring's.
    expect(page.locator("video")).to_have_count(3)
    page.get_by_label("Resolution").select_option("1280x720")
    expect(stream_info(page)).to_have_text("1280x720, 30 fps")


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_camera_the_test_reopens_after_a_measurement_opens_at_the_new_size(
    login, event
):
    """Find the best setting reopens the camera for each setting and keeps
    the ring for a replay (`on_device_selection(false, true)`), so the
    clones of the ring's video stop with the camera, after the clones of
    the measurement before it, or the camera opened next at the old size
    (#723)."""
    page = login("RaceCoordinator")
    open_replay(page)
    page.get_by_role("button", name="Test this setting").click()
    finished_one(page)
    page.evaluate(
        "() => { g_choice = {deviceId: g_choice.deviceId, label: g_choice.label,"
        " width: 1280, height: 720, frameRate: 30};"
        " on_device_selection(false, true); }"
    )
    expect(stream_info(page)).to_have_text("1280x720, 30 fps")


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_test_this_setting_with_the_camera_closed_measures_nothing(login, event):
    """With no camera open, as while one closes, Test this setting has no
    stream to measure, so its one row shows no frame, as on origin/master
    before #723, where it read the preview's stream."""
    page = login("RaceCoordinator")
    open_replay(page)
    page.evaluate("close_camera()")
    page.wait_for_function("document.getElementById('preview').srcObject === null")
    page.get_by_role("button", name="Test this setting").click()
    expect(results(page).locator('[data-field="delivered"]')).to_have_text(
        "0 × 0, 0 fps", timeout=30000
    )


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_browser_with_no_frame_callback_says_what_it_did_not_measure(login, event):
    """Without MediaStreamTrackProcessor and requestVideoFrameCallback the
    ring keeps a frame each animation frame, at most its 30 fps, and the
    camera's rate is the one it reports, so the table says neither rate was
    measured."""
    page = login("RaceCoordinator")
    page.add_init_script(
        "delete window.MediaStreamTrackProcessor;"
        "delete HTMLVideoElement.prototype.requestVideoFrameCallback;"
    )
    open_replay(page)
    page.get_by_role("button", name="Test this setting").click()
    tried = finished_one(page)
    expect(tried.locator('[data-field="delivered"]')).to_have_text(
        re.compile(r"^640 × 480, \d+ fps \(rate not measured\)$")
    )
    ring_rate = tried.locator('[data-field="ring_rate"]')
    expect(ring_rate).to_have_text(re.compile(r"^\d+ fps \(not measured\)$"))
    # one read: the row is finished; the animation frames come at 60 Hz, so
    # a ring that kept each would read about 60
    assert int(ring_rate.inner_text().split()[0]) <= 33


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_second_click_or_proceed_stops_a_test_and_the_choice_opens_again(
    login, event
):
    page = login("RaceCoordinator")
    open_replay(page)
    find_button(page).click()
    expect(status(page)).to_have_text(re.compile(r"^Testing 1920 × 1080, 30 fps"))
    page.get_by_role("button", name="Stop the test").click()
    expect(status(page)).to_have_text("The test stopped.")
    expect(stream_info(page)).to_have_text("640x480, 30 fps")
    expect(find_button(page)).to_be_visible()

    find_button(page).click()
    expect(status(page)).to_have_text(re.compile(r"^Testing "))
    page.get_by_label("Change to fullscreen").uncheck()
    page.get_by_role("button", name="Proceed").click()
    expect(page.locator("#replay")).to_have_attribute("data-replay-state", "watching")
    page.locator("#click-shield").click()
    expect(status(page)).to_have_text("The test stopped.")
    expect(stream_info(page)).to_have_text("640x480, 30 fps")
    # one read: the status above already says the test stopped
    assert page.evaluate("g_camera_test.state") == "stopped"


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_replay_during_a_test_plays_and_stops_the_test(login, event):
    """The replay plays the ring the test had open; the operator's choice
    opens again once it is done, and no test starts while it plays."""
    RaceSettings.objects.filter(event=event).update(
        replay_num_showings=1,
        replay_rate=100,
        replay_skipback_ms=1000,
        replay_post_roll_ms=500,
    )
    page = login("RaceCoordinator")
    open_replay(page)
    find_button(page).click()
    expect(status(page)).to_have_text(re.compile(r"^Testing 1920 × 1080, 30 fps"))
    page.wait_for_function("g_recorder && g_recorder.frames_captured() > 30")

    page.evaluate("handle_replay_message('REPLAY 1000 1 100')")
    expect(status(page)).to_have_text("The test stopped.")
    assert (
        page.wait_for_function(
            "() => document.getElementById('replay').dataset.replayState =="
            " 'playing' && (document.getElementById('camera-test-ladder').click(),"
            " g_camera_test.state)",
            polling="raf",
        ).json_value()
        == "stopped"
    )
    expect(page.locator("#replay")).to_have_attribute(
        "data-replay-state", "setup", timeout=10000
    )
    # one read: the replay is over, so its clip is fixed
    assert page.evaluate("g_last_clip.frames") > 0
    expect(stream_info(page)).to_have_text("640x480, 30 fps")


SLOW_CAMERA = """(() => {
  const media = navigator.mediaDevices;
  const getUserMedia = media.getUserMedia.bind(media);
  media.getUserMedia = (constraints) =>
    new Promise((r) => setTimeout(r, 1000)).then(() => getUserMedia(constraints));
})();"""


# Wraps the open ring's `playback`, so that this runs as a clip ends, just
# before the page's own `on_done`. The first time it sends the second REPLAY,
# with a post-roll of its own. `clip_ends` keeps what each end saw: the
# page's state, the camera that is open, whether the clip had been on for its
# whole length, and whether the page's `on_done` left the ring empty. The
# length goes by the animation frames' own times, as the page's playback does,
# so a busy page changes nothing; the 1 ms is for rounding between the clocks.
SECOND_REPLAY_AS_THE_FIRST_ENDS = """(post_roll_ms) => {
  const ring = g_recorder;
  const playback = ring.playback;
  window.clip_ends = [];
  ring.playback = (canvas, options) => {
    const clip = g_last_clip;
    let began = Infinity;
    return playback(canvas, {
      ...options,
      on_precanvas: (...args) => {
        began = document.timeline.currentTime;
        options.on_precanvas(...args);
      },
      on_done: (...args) => {
        const end = {
          state: document.getElementById('replay').dataset.replayState,
          camera: document.getElementById('recording-stream-size').textContent,
          shown_whole:
            document.timeline.currentTime - began >= clip.last - clip.first - 1,
        };
        if (clip_ends.push(end) == 1) {
          g_replay_config.post_roll_ms = post_roll_ms;
          handle_replay_message('START Wolves_Round1_Heat06');
          handle_replay_message('REPLAY 1000 1 100');
        }
        options.on_done(...args);
        end.ring_empty = ring.oldest() === null;
      },
    });
  };
}"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_second_replay_during_the_first_plays_before_the_choice_opens_again(
    login, event
):
    """A heat that finishes as the replay that stopped a test ends plays
    too: the operator's choice opens again after the last clip, not under
    it. The page sends the second REPLAY itself, as the first clip ends:
    sent from here 1250 ms into a 1500 ms clip, it came after a clip that
    load had made shorter, to a camera closed for the choice (#664, CI load
    run 47753020044); sent once the clip's length had passed, it came well
    before the end of a clip that a busy page showed late (#890).

    The ring starts again empty there, so the second clip holds only what
    its own post-roll records, and a page busy for all of a 500 ms one
    recorded nothing (#890). The second post-roll is 3000 ms: the longest
    stall #890's probe saw on a loaded page, plus the longest the ring took
    to keep a frame once it started again, plus over 500 ms of slack. The
    wait for the clip's end is 60 s, four times the longest that probe saw a
    clip with a 3000 ms post-roll take to show, so three quarters of it is
    slack. The wait for that clip to start is 60 s too: it covers the showing
    of the first clip, which is shorter, and the post-roll. The probe and
    what it printed are in #890's pull request."""
    RaceSettings.objects.filter(event=event).update(
        replay_num_showings=1,
        replay_rate=100,
        replay_skipback_ms=1000,
        replay_post_roll_ms=500,
    )
    page = login("RaceCoordinator")
    page.add_init_script(SLOW_CAMERA)
    open_replay(page)
    find_button(page).click()
    expect(stream_info(page)).to_have_text("1920x1080, 30 fps")
    page.wait_for_function("g_recorder.frames_captured() > 10")
    page.evaluate(SECOND_REPLAY_AS_THE_FIRST_ENDS, 3000)
    page.evaluate("handle_replay_message('REPLAY 1000 1 100')")
    page.wait_for_function(
        "g_last_clip.root == 'Wolves_Round1_Heat06'"
        " && g_last_clip.frames !== undefined",
        timeout=60000,
    )
    expect(page.locator("#replay")).to_have_attribute(
        "data-replay-state", "setup", timeout=60000
    )
    # one read: the second clip is over, so its count is fixed
    assert page.evaluate("g_last_clip.frames") > 0
    # one read: both clips are over, so what each end saw is fixed
    ends = page.evaluate("clip_ends")
    seen = {"state": "playing", "camera": "1920x1080, 30 fps"}
    assert ends == [{**seen, "shown_whole": True, "ring_empty": True}] * 2, ends
    expect(stream_info(page)).to_have_text("640x480, 30 fps")


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_camera_chosen_during_the_replay_that_stopped_a_test_stands(login, event):
    """A resolution chosen while a replay is playing stands after the
    replay ends instead of restoring the camera test's setting. The 3
    showings leave a slow test time to pick the resolution while the clip
    still plays. The wait for ``setup`` is 180 s (60 s x 3 showings),
    matching the 60 s per showing of the test above, so most of the wait
    is slack."""
    RaceSettings.objects.filter(event=event).update(
        replay_num_showings=3, replay_rate=100, replay_skipback_ms=2000
    )
    page = login("RaceCoordinator")
    open_replay(page)
    find_button(page).click()
    expect(status(page)).to_have_text(re.compile(r"^Testing "))
    page.wait_for_function("g_recorder && g_recorder.frames_captured() > 60")
    page.evaluate("handle_replay_message('REPLAY 2000 3 100')")
    expect(page.locator("#replay")).to_have_attribute("data-replay-state", "playing")
    page.get_by_label("Resolution").select_option("1280x720")
    expect(stream_info(page)).to_have_text("1280x720, 30 fps")
    expect(page.locator("#replay")).to_have_attribute(
        "data-replay-state", "setup", timeout=180000
    )
    page.wait_for_timeout(1500)  # a stale restore would reopen 640x480 here
    expect(stream_info(page)).to_have_text("1280x720, 30 fps")
    assert {k: saved_choice(page)[k] for k in ("width", "height")} == {
        "width": 1280,
        "height": 720,
    }


HOLDS_PLAYED_RING = """() => Object.keys(window).filter((k) => {
  if (!k.startsWith('g_')) return false;
  const v = window[k];
  return v === played_ring ||
    (v !== null && typeof v == 'object' && Object.values(v).includes(played_ring));
})"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_played_clip_lets_go_of_its_ring_once_the_camera_reopens(login, event):
    """A ring can hold over a gigabyte of frames, so once its clip has
    played and the camera reopens, nothing on the page still holds it."""
    fast_replays(event, replay_skipback_ms=1000, replay_post_roll_ms=500)
    page = login("RaceCoordinator")
    open_replay(page)
    page.wait_for_function("g_recorder && g_recorder.frames_captured() > 30")
    page.evaluate("window.played_ring = g_recorder; on_replay('x')")
    page.wait_for_function("g_last_clip.frames !== undefined")
    expect(replay_state(page)).to_have_attribute(
        "data-replay-state", "setup", timeout=10000
    )
    page.get_by_label("Resolution").select_option("1280x720")
    expect(stream_info(page)).to_have_text("1280x720, 30 fps")
    # one read: the camera has reopened on a new ring
    assert page.evaluate(HOLDS_PLAYED_RING) == []


# Chromium's fake camera ignores an ideal size and keeps its default one,
# where a real camera opens its nearest mode. The camera page asks for the
# viewers' size as ideal values (camera.js), so in these tests the camera
# page's ideal width and height become exact ones; its frame rate stays
# ideal, so a 60 fps ask still opens the 30 fps fake camera.
IDEAL_SIZE_AS_EXACT = """(() => {
  const media = navigator.mediaDevices;
  const getUserMedia = media.getUserMedia.bind(media);
  media.getUserMedia = (constraints) => {
    const video = constraints.video;
    for (const key of ['width', 'height']) {
      const ideal = video && video[key] && video[key].ideal;
      if (ideal) video[key] = {exact: ideal};
    }
    return getUserMedia(constraints);
  };
})();"""


def remote_camera(page):
    RaceSettings.objects.filter(event=page.event).update(replay_ice_servers="")
    camera = page.context.new_page()
    camera.goto("/replay/camera/?debug")
    expect(camera.locator("[data-stream-size]")).to_have_text(re.compile(r" × "))
    # After the page's adapter.js, which wraps getUserMedia in its own.
    camera.evaluate(IDEAL_SIZE_AS_EXACT)
    return camera


CAMERA_SENDER = """() => {
          const preview = document.getElementById('preview');
          if (!preview.srcObject) return null;
          const s = preview.srcObject.getVideoTracks()[0].getSettings();
          const senders = [];
          g_client_manager.each_client((vc) => {
            for (const sender of vc.connection.getSenders()) {
              if (!sender.track) continue;
              const p = sender.getParameters();
              const bitrates = p.encodings.map((e) => e.maxBitrate);
              // Empty until the answer names the codec.
              const codec = p.codecs.length ? p.codecs[0].mimeType : null;
              senders.push([p.degradationPreference, bitrates, codec]);
            }
          });
          return {size: [s.width, s.height, Math.round(s.frameRate)], senders};
        }"""


def wait_for_sender(camera, want):
    try:
        camera.wait_for_function(
            f"(want) => JSON.stringify(({CAMERA_SENDER})()) == JSON.stringify(want)",
            arg=want,
            timeout=20000,
        )
    except PlaywrightTimeoutError:
        assert camera.evaluate(CAMERA_SENDER) == want


@pytest.fixture
def replay_and_camera(login, event):
    page = login("RaceCoordinator")
    page.event = event
    camera = remote_camera(page)
    open_replay(page, "/replay/?debug")
    return page, camera


def choose_remote(page, size, rate):
    page.get_by_label("Camera", exact=True).select_option("remote")
    page.get_by_label("Resolution").select_option(size)
    page.get_by_label("Frame rate").select_option(rate)
    expect(page.locator("#waiting-for-remote")).to_be_hidden(timeout=20000)


KEEP_CONNECTIONS = (
    "() => { window.kept = [];"
    " g_client_manager.each_client((vc) => kept.push(vc.connection));"
    " return kept.length; }"
)
KEPT_CLOSED = "() => kept.every((c) => c.signalingState == 'closed')"
VIEWERS = "() => { let n = 0; g_client_manager.each_client(() => ++n); return n; }"


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_camera_sends_at_its_frame_rate_and_bitrate(replay_and_camera):
    """`maintain-framerate` and, in VP9, 0.06 bits per pixel per frame:
    1658880 at 1280x720 at 30; and once a viewer at 1280x720 has left
    (D157), the camera reopens at 640x480 for the one left, 552960."""
    page, camera = replay_and_camera
    choose_remote(page, "1280x720", "30")
    wait_for_sender(
        camera,
        {
            "size": [1280, 720, 30],
            "senders": [["maintain-framerate", [1658880], "video/VP9"]],
        },
    )
    # one read: the sender above shows the one viewer
    assert camera.evaluate(KEEP_CONNECTIONS) == 1

    page.get_by_label("Resolution").select_option("640x480")
    wait_for_sender(
        camera,
        {
            "size": [640, 480, 30],
            "senders": [["maintain-framerate", [552960], "video/VP9"]],
        },
    )
    # one read: the 1280x720 viewer has left, as the sender above shows
    assert camera.evaluate(KEPT_CLOSED)
    expect(stream_info(page)).to_have_text("640x480", timeout=20000)
    close_tab(page, camera)


# What rank_vp9_before_vp8() sets for each list of capabilities.
RANK = """(orders) => orders.map((order) => {
  const real = RTCRtpSender.getCapabilities;
  const codecs = order.map((m) => ({mimeType: m}));
  RTCRtpSender.getCapabilities = () => ({codecs});
  let chosen = null;
  try {
    const set = (c) => { chosen = c.map((x) => x.mimeType); };
    rank_vp9_before_vp8({setCodecPreferences: set});
  } finally {
    RTCRtpSender.getCapabilities = real;
  }
  return chosen;
})"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_camera_ranks_vp9_just_ahead_of_vp8(replay_and_camera):
    """VP9 moves to just ahead of VP8 and every other codec keeps its place,
    so a viewer with no VP9 still gets VP8 where the browser ranks VP8
    first, as Chromium does, and a browser that ranks H.264 first keeps it
    first. A VP9 already ahead of VP8 stays where it is."""
    _, camera = replay_and_camera
    chromium = ["video/VP8", "video/rtx", "video/H264", "video/AV1"]
    chromium += ["video/VP9", "video/VP9"]
    h264_first = ["video/H264", "video/VP8", "video/rtx", "video/VP9"]
    vp9_ahead = ["video/VP9", "video/H264", "video/VP8"]
    # one read: rank_vp9_before_vp8() ranks the lists it is given
    ranked = camera.evaluate(RANK, [chromium, h264_first, vp9_ahead])
    assert ranked == [
        ["video/VP9", "video/VP9", "video/VP8", "video/rtx", "video/H264", "video/AV1"],
        ["video/H264", "video/VP9", "video/VP8", "video/rtx"],
        ["video/VP9", "video/H264", "video/VP8"],
    ]


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_camera_answers_stats_with_what_the_table_shows(replay_and_camera):
    """What limits the camera's encoder and the bitrate it can send: the
    two figures the table's camera columns show, and nothing else."""
    page, camera = replay_and_camera
    choose_remote(page, "640x480", "30")
    # one read: the request resolves once, with the camera's answer
    answer = page.evaluate("g_remote_poller.camera_stats(10000)")
    assert answer and "qualityLimitationReason" in answer, answer
    assert set(answer) <= {"qualityLimitationReason", "availableOutgoingBitrate"}, (
        answer
    )
    close_tab(page, camera)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_overlapping_stats_requests_each_get_the_camera_answer(replay_and_camera):
    """A superseded measurement can ask for the camera's figures while the
    current one waits; neither loses the answer."""
    page, camera = replay_and_camera
    choose_remote(page, "640x480", "30")
    # one read: each request resolves once, with the camera's answer
    answers = page.evaluate(
        """async () => {
          const first = g_remote_poller.camera_stats(10000);
          await new Promise((r) => setTimeout(r, 200));
          const second = g_remote_poller.camera_stats(10000);
          return [await first, await second];
        }"""
    )
    assert all(a and "qualityLimitationReason" in a for a in answers), answers
    close_tab(page, camera)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_viewer_whose_connection_fails_no_longer_counts(replay_and_camera):
    """D157: a viewer gone without a bye leaves when its connection fails."""
    page, camera = replay_and_camera
    choose_remote(page, "1280x720", "30")
    wait_for_sender(
        camera,
        {
            "size": [1280, 720, 30],
            "senders": [["maintain-framerate", [1658880], "video/VP9"]],
        },
    )
    # one read: the camera's sender above already shows this viewer
    assert camera.evaluate("g_client_manager.ideal()")["width"] == 1280
    # one read: the sender above shows the one viewer
    assert camera.evaluate(KEEP_CONNECTIONS) == 1
    camera.evaluate(
        """() => g_client_manager.each_client((vc) => {
          Object.defineProperty(vc.connection, 'connectionState',
                                {get: () => 'failed'});
          vc.connection.dispatchEvent(new Event('connectionstatechange'));
        })"""
    )
    # one read: dispatchEvent runs the drop before it returns
    assert camera.evaluate("g_client_manager.ideal()") == {
        "width": 0,
        "height": 0,
        "frameRate": 0,
    }
    # one read: the drop closed the connection before dispatchEvent returned
    assert camera.evaluate(KEPT_CLOSED)
    close_tab(page, camera)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize("hold_ms", [1000, None], ids=["slow", "hung"])
def test_a_viewers_bye_waits_for_its_solicitation(replay_and_camera, hold_ms):
    """#670 (C61): the page sends one message at a time, so a viewer's bye
    goes once its solicitation's request has ended. A slow solicitation,
    held for `hold_ms`, reaches the camera first, and the camera drops the
    viewer on its bye; when each message was its own request, the bye came
    first. A request that never ends holds the bye for SEND_MS, and the bye
    goes then. The camera, which never got that solicitation, counts only
    the viewer that replaced it. The bye gets SEND_MS plus the 20 s the
    other waits here give."""
    page, camera = replay_and_camera
    choose_remote(page, "1280x720", "30")
    wait_for_sender(
        camera,
        {
            "size": [1280, 720, 30],
            "senders": [["maintain-framerate", [1658880], "video/VP9"]],
        },
    )
    camera_log = []
    camera.on("console", lambda message: camera_log.append(message.text))
    # Records each message.send's type, viewer, start and end, and holds the
    # first solicitation for `hold_ms`, or for good.
    page.evaluate(
        """(hold_ms) => {
          const fetch = window.fetch;
          window.__sends = [];
          window.fetch = (url, init) => {
            const body = String((init && init.body) || '');
            if (!body.startsWith('action=message.send')) return fetch(url, init);
            const send = {type: body.match(/message%5Btype%5D=(\\w+)/)[1],
                          viewer: (body.match(/viewer-[a-z0-9]+/) || [''])[0],
                          start: performance.now()};
            const first = send.type == 'solicitation' &&
              !window.__sends.some((s) => s.type == 'solicitation');
            window.__sends.push(send);
            let reply = fetch;
            if (first && hold_ms === null) {
              reply = () => new Promise(() => {});
            } else if (first) {
              reply = (u, i) => new Promise((resolve) => setTimeout(resolve, hold_ms))
                .then(() => fetch(u, i));
            }
            return reply(url, init).finally(() => { send.end = performance.now(); });
          };
        }""",
        hold_ms,
    )
    page.get_by_label("Resolution").select_option("640x480")
    page.wait_for_function("() => window.__sends.some((s) => s.type == 'solicitation')")
    # one read: the page records the solicitation as it sends it
    viewer = page.evaluate(
        "window.__sends.find((s) => s.type == 'solicitation').viewer"
    )
    page.get_by_label("Resolution").select_option("1280x720")
    # one read: a constant of message-poller.js
    send_ms = page.evaluate("SEND_MS")
    page.wait_for_function(
        "(viewer) => window.__sends.some((s) => s.type == 'bye' && s.viewer == viewer)",
        arg=viewer,
        timeout=send_ms + 20000,
    )
    # one read: both sends are recorded once the bye has started
    solicitation, bye = page.evaluate(
        """(viewer) => ['solicitation', 'bye'].map((type) =>
          window.__sends.find((s) => s.type == type && s.viewer == viewer))""",
        viewer,
    )
    camera.wait_for_function(
        "(viewer) => [...document.querySelectorAll('#log p')].some((p) =>"
        " p.textContent.includes('bye from ' + viewer))",
        arg=viewer,
        timeout=20000,
    )
    solicited = f"<= Solicitation received from {viewer}"
    said_bye = f"<= bye from {viewer}"
    received = [line for line in camera_log if line in (solicited, said_bye)]
    if hold_ms is None:
        assert "end" not in solicitation
        assert bye["start"] - solicitation["start"] >= send_ms
        # one read: the camera got the bye, and the request it gave up never went
        assert received == [said_bye]
    else:
        assert solicitation["end"] - solicitation["start"] >= hold_ms
        assert bye["start"] >= solicitation["end"]
        # The bye goes as the solicitation ends, before SEND_MS has passed;
        # the slack is SEND_MS less `hold_ms`.
        assert bye["start"] - solicitation["start"] < send_ms
        # one read: the camera logged both before the bye's line above
        assert len(received) == 2
        assert received[0] == solicited
        assert received[1] == said_bye
    wait_for_sender(
        camera,
        {
            "size": [1280, 720, 30],
            "senders": [["maintain-framerate", [1658880], "video/VP9"]],
        },
    )
    # one read: the sender above shows the camera settled on one viewer
    assert camera.evaluate(VIEWERS) == 1
    close_tab(page, camera)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_viewer_that_never_connects_no_longer_counts(login, event):
    """A replay tab closed with its solicitation unread leaves the camera a
    viewer that never answers; once VIEWER_CONNECT_MS has passed, the camera
    no longer counts it and opens at the size of the viewer still there."""
    page = login("RaceCoordinator")
    page.event = event
    RaceSettings.objects.filter(event=event).update(replay_ice_servers="")
    ghost = page.context.new_page()
    ghost.goto("/replay/?debug")
    expect(stream_info(ghost)).to_have_text(re.compile(r"^\d+x\d+, \d+ fps$"))
    ghost.get_by_label("Camera", exact=True).select_option("remote")
    ghost.get_by_label("Resolution").select_option("1920x1080")
    ghost.wait_for_function(
        "() => [...document.querySelectorAll('#log p')].some((p) =>"
        " p.textContent.startsWith('solicitation 1920x1080'))"
    )
    close_tab(page, ghost)
    camera = remote_camera(page)
    camera.wait_for_function("g_client_manager.ideal().width == 1920", timeout=20000)

    page.evaluate("localStorage.clear()")
    open_replay(page, "/replay/?debug")
    choose_remote(page, "640x480", "30")
    # one read: the camera page's constant
    connect_ms = camera.evaluate("VIEWER_CONNECT_MS")
    camera.wait_for_function(
        "g_client_manager.ideal().width == 640", timeout=connect_ms + 20000
    )
    wait_for_sender(
        camera,
        {
            "size": [640, 480, 30],
            "senders": [["maintain-framerate", [552960], "video/VP9"]],
        },
    )
    close_tab(page, camera)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_find_the_best_setting_with_the_remote_camera_shows_the_link(
    replay_and_camera,
):
    """The fake camera gives at most 30 fps, so 1920x1080 at 60 fails its
    rate, and its ring records no more than the camera sends. Each setting
    reconnects, and the camera reopens at it alone (D157), so a later,
    smaller setting comes at its own size. Which one depends on how fast
    this machine's software encoder runs: with `maintain-framerate` it gives
    up size to hold the rate. A setting that missed its size in the wait
    fails, and the camera says what limited it."""
    page, camera = replay_and_camera
    choose_remote(page, "640x480", "30")
    # one read: the longest ladder, each setting waiting its longest for a
    # first frame, its size and the camera's figures, then measuring
    longest_ms = page.evaluate(
        "CAMERA_LADDER.length * (CAMERA_FIRST_FRAME_MS + CAMERA_SETTLE_MS"
        " + CAMERA_TEST_MS + CAMERA_STATS_MS)"
    )
    find_button(page).click()
    expect(status(page)).to_have_text(
        re.compile(r"^(Kept|No setting)"), timeout=longest_ms + 10000
    )
    expect(page.locator("#camera-test-remote-note")).to_be_visible()
    # one read: the test is done, so its table no longer changes
    rows = (
        results(page)
        .locator("tbody tr")
        .evaluate_all(
            "(rows) => rows.map((r) => Object.fromEntries(["
            " ...[...r.querySelectorAll('td')].map((td) =>"
            " [td.dataset.field, td.textContent]),"
            " ['setting', r.dataset.setting], ['outcome', r.dataset.result]]))"
        )
    )
    assert len(rows) >= 2, rows
    limits = {
        "none": "",
        "bandwidth": r"The link was short of bandwidth\.|(The link was short of"
        r" bandwidth|The camera was still raising its bitrate when the wait ended):"
        r" the camera estimated the link could carry \d+\.\d Mbps, and this"
        r" setting sends up to \d+\.\d Mbps\.",
        "CPU": re.escape("The camera's encoder was short of CPU."),
        "other": re.escape(
            "Something other than CPU or bandwidth held back the camera's encoder."
        ),
        "–": "",
    }
    for r in rows:
        assert re.fullmatch(r"(?!0\.0)\d+\.\d Mbps", r["bitrate"]), r
        assert re.fullmatch(r"\d+ ms", r["round_trip_ms"]), r
        assert r["limited_by"] in limits, r
        assert re.fullmatch(r"\d+\.\d Mbps|–", r["camera_available"]), r
        if r["outcome"] == "fail":
            assert re.search(limits[r["limited_by"]], r["result"]), r
        if r["settle_ms"].startswith("Not in"):
            assert r["outcome"] == "fail", r
            assert "The camera did not reach this size within 40 s." in r["result"], r
    assert any(r["limited_by"] != "–" for r in rows), rows
    first = rows[0]
    assert first["setting"] == "1920x1080@60" and first["outcome"] == "fail", first
    assert MEMORY_HELD.match(first["ring_bytes"]), first
    assert int(first["ring_rate"].split()[0]) <= 33, first
    at_own_size = [
        r["setting"]
        for r in rows[1:]
        if r["delivered"].startswith(
            r["setting"].split("@")[0].replace("x", " × ") + ","
        )
    ]
    assert at_own_size, rows
    shoot(page, "replay-camera-test-remote")
    close_tab(page, camera)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_remote_cameras_test_keeps_the_pickers_size(replay_and_camera):
    """Unlike a livestream's (#742), the Remote Camera's test goes by the
    Resolution picker's size, which the camera page asks of its camera:
    Chromium's fake camera gives no 3840 x 2160, so the setting fails its
    size check once the wait for that size, cut to 2 s, ends. The picker
    stays enabled and lists each of its 5 sizes."""
    page, camera = replay_and_camera
    choose_remote(page, "3840x2160", "30")
    page.evaluate("CAMERA_SETTLE_MS = 2000")
    page.get_by_role("button", name="Test this setting").click()
    tried = results(page).locator("tbody tr")
    expect(tried).to_have_attribute("data-result", "fail", timeout=30000)
    expect(tried).to_have_attribute("data-setting", "3840x2160@30")
    expect(tried.locator('[data-field="setting"]')).to_have_text("3840 × 2160, 30 fps")
    expect(tried.locator('[data-field="settle_ms"]')).to_have_text("Not in 2 s")
    expect(tried.locator('[data-field="result"]')).to_contain_text(
        "The camera did not reach this size within 2 s."
    )
    resolution = page.get_by_label("Resolution")
    expect(resolution).to_be_enabled()
    expect(resolution.locator("option")).to_have_count(5)
    close_tab(page, camera)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_replay_between_remote_settings_plays(login, event):
    """Between two settings the Remote Camera reconnects, and a REPLAY
    then plays the frames the last setting's ring holds."""
    RaceSettings.objects.filter(event=event).update(
        replay_num_showings=1,
        replay_rate=100,
        replay_skipback_ms=1000,
        replay_post_roll_ms=500,
    )
    page = login("RaceCoordinator")
    page.event = event
    camera = remote_camera(page)
    open_replay(page, "/replay/?debug")
    choose_remote(page, "640x480", "30")
    page.wait_for_function("g_recorder && g_recorder.frames_captured() > 30")
    # one read: the first setting's longest wait for a first frame, its
    # size and the camera's figures, then its measuring
    first_ms = page.evaluate(
        "CAMERA_FIRST_FRAME_MS + CAMERA_SETTLE_MS + CAMERA_TEST_MS + CAMERA_STATS_MS"
    )
    find_button(page).click()
    page.wait_for_function(
        """() => {
          if (document.getElementById('waiting-for-remote').hidden ||
              !/\\(2 of/.test(
                document.getElementById('camera-test-status').textContent)) {
            return false;
          }
          handle_replay_message('REPLAY 1000 1 100');
          return true;
        }""",
        polling="raf",
        timeout=first_ms + 10000,
    )
    page.wait_for_function("g_last_clip !== null && g_last_clip.frames !== undefined")
    expect(page.locator("#replay")).to_have_attribute(
        "data-replay-state", "setup", timeout=10000
    )
    # one read: the replay is over, so its clip is fixed
    assert page.evaluate("g_last_clip.frames") > 0
    expect(status(page)).to_have_text("The test stopped.")
    close_tab(page, camera)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_camera_failure_after_it_opens_shows_in_the_console(login, event):
    page = login("RaceCoordinator")
    page.event = event
    camera = remote_camera(page)
    errors = []
    camera.on("console", lambda msg: msg.type == "error" and errors.append(msg.text))
    camera.evaluate(
        "g_client_manager.setstream = () => { throw new Error('the probe failed'); };"
        " on_device_selection();"
    )
    camera.wait_for_function(
        "() => document.getElementById('preview').srcObject !== null"
    )
    for _ in range(100):
        if any("the probe failed" in e for e in errors):
            break
        camera.wait_for_timeout(50)
    assert any("the probe failed" in e for e in errors), errors
    close_tab(page, camera)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_closed_remote_camera_ignores_an_offer_that_comes_late(login, event):
    """An offer in a poll's reply that lands after close() builds no
    connection and hands over no stream."""
    page = login("RaceCoordinator")
    open_replay(page)
    # one read: the probe settles once
    found = page.evaluate(
        """async () => {
          const RealPC = window.RTCPeerConnection;
          let made = 0;
          window.RTCPeerConnection = function (config) {
            ++made;
            return new RealPC(config);
          };
          const real_post = window.post_action;
          let release = null;
          window.post_action = (fields) => {
            if (fields.action != 'message.retrieve') {
              return Promise.resolve({outcome: 'success'});
            }
            return new Promise((r) => { if (!release) release = r; });
          };
          const offerer = new RealPC();
          const canvas = document.createElement('canvas');
          canvas.getContext('2d').fillRect(0, 0, 1, 1);
          offerer.addTrack(canvas.captureStream().getVideoTracks()[0]);
          await offerer.setLocalDescription(await offerer.createOffer());
          let streams = 0;
          const ideal = {width: 640, height: 480, frameRate: 30};
          const viewer = new RemoteCamera('viewer-late', ideal, () => ++streams);
          const wait = (ms) => new Promise((r) => setTimeout(r, ms));
          for (let i = 0; i < 50 && !release; ++i) await wait(100);
          const asked = !!release;
          const before = made;
          viewer.close();
          if (release) {
            release({messages: [{type: 'offer', from: 'camera-replay',
                                 sdp: offerer.localDescription.toJSON()}]});
          }
          await wait(1500);
          window.post_action = real_post;
          window.RTCPeerConnection = RealPC;
          offerer.close();
          return {asked, streams, made: made - before, connection: viewer.connection()};
        }"""
    )
    assert found == {"asked": True, "streams": 0, "made": 0, "connection": None}
