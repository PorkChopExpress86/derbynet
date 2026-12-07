"""The replay ring kept compressed (#665), with Chromium's fake camera at
1920x1080 and 60 fps, the best setting of #664's camera test.

- A 9.999 s heat replays from the pre-roll before RACE_STARTS to the
  post-roll after the finish, 12 s at most (D159), and its playback holds
  a few decoded frames at a time, closing each.
- After 15 s the ring holds the longest clip and at most one keyframe
  group more, in under 50 MB.
- The codec is the first of H.264 and VP8 the encoder takes, at 0.1 bits
  per pixel per frame of the stream (D158).
"""

import pytest
from playwright.sync_api import expect

from ui.tests.browser.test_replay import (
    HEAT_MS,
    PAST_THE_HEAT_MS,
    fast_replays,
    open_replay,
    race_a_heat,
    stream_info,
)

pytestmark = pytest.mark.chromium_only(
    reason="Chromium's fake camera at 60 fps (--use-fake-device-for-media-stream"
    "=fps=60); WebKit's mock cameras take no frame rate"
)

FAKE_CAMERA = "--use-fake-device-for-media-stream=device-count=2"
LONGEST_MS = 12000
KEYFRAME_MS = 1000


@pytest.fixture(scope="module")
def browser(browser_type, browser_type_launch_args):
    args = [
        f"{arg},fps=60" if arg == FAKE_CAMERA else arg
        for arg in browser_type_launch_args.get("args", [])
    ]
    assert f"{FAKE_CAMERA},fps=60" in args
    browser = browser_type.launch(**{**browser_type_launch_args, "args": args})
    yield browser
    browser.close()


def open_at_1080p60(page):
    open_replay(page)
    page.get_by_label("Resolution").select_option("1920x1080")
    page.get_by_label("Frame rate").select_option("60")
    expect(stream_info(page)).to_have_text("1920x1080, 60 fps")


# Counts the decoded frames the page holds open: each frame a VideoDecoder
# outputs, less each such frame closed, and the most open at once.
COUNT_DECODED_FRAMES = """(() => {
  const decoded = new WeakSet();
  window.__decoded = {open: 0, most: 0, total: 0};
  const close = VideoFrame.prototype.close;
  VideoFrame.prototype.close = function () {
    if (decoded.has(this)) { decoded.delete(this); window.__decoded.open--; }
    return close.call(this);
  };
  const Real = window.VideoDecoder;
  window.VideoDecoder = class extends Real {
    constructor(init) {
      super({...init, output: (frame) => {
        decoded.add(frame);
        const d = window.__decoded;
        d.total++;
        d.most = Math.max(d.most, ++d.open);
        init.output(frame);
      }});
    }
  };
})()"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_9999_ms_heat_replays_from_the_pre_roll_to_the_post_roll(login, event):
    """Acceptance (D159): RACE_STARTS, then a finish 9.999 s later through
    the legacy API, at 1920x1080 and 60 fps. The clip starts 1 s before
    RACE_STARTS arrived and ends 1 s after the finish, 12 s at most. The
    page hears each command at its next 250 ms poll, so the finish arrives
    9.999 s after RACE_STARTS give or take 250 ms: a clip of 11.75 s to
    12.25 s, which the longest clip cuts to 12 s from its start. A frame
    comes every 16.7 ms, and a loaded machine skips some: 250 ms of slack
    at each end, as in test_replay.py.

    Its playback decodes at most DECODE_AHEAD frames ahead of the one it
    shows, so the page holds DECODE_AHEAD decoded frames at most, and
    none once the replay is done (#665)."""
    fast_replays(
        event,
        replay_skipback_ms=PAST_THE_HEAT_MS,
        replay_pre_roll_ms=1000,
        replay_post_roll_ms=1000,
        replay_max_clip_ms=LONGEST_MS,
    )
    page = login("RaceCoordinator")
    page.add_init_script(COUNT_DECODED_FRAMES)
    open_at_1080p60(page)
    page.wait_for_timeout(2000)
    clip = race_a_heat(page, event, HEAT_MS)

    assert clip["end"] - clip["finish"] == 1000, clip
    assert abs(clip["finish"] - clip["race_start"] - HEAT_MS) <= 500, clip
    assert clip["start"] == max(clip["race_start"] - 1000, clip["end"] - LONGEST_MS)
    assert LONGEST_MS - 250 <= clip["end"] - clip["start"] <= LONGEST_MS, clip
    assert 0 <= clip["first"] - clip["start"] < 250, clip
    assert 0 <= clip["end"] - clip["last"] < 250, clip

    page.wait_for_function("g_last_clip.ring === null", timeout=20000)
    # one read: the replay is done, so no decoder is left to add a frame
    decoded = page.evaluate("window.__decoded")
    # one read: the ring's constant
    ahead = page.evaluate("DECODE_AHEAD")
    assert decoded["total"] >= clip["frames"], decoded
    assert decoded["most"] <= ahead, decoded
    assert decoded["open"] == 0, decoded


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_ring_holds_the_longest_clip_in_under_50_mb(login, event):
    """Acceptance (#665): after 15 s at 1920x1080 and 60 fps, the ring
    holds under 50 MB, and its oldest chunk is at least the longest clip
    old and no older than the longest clip plus one keyframe group. The
    ring drops a group once the next starts the longest clip before its
    newest chunk, and a group runs from one keyframe to the next, 1000 ms
    and at most a frame more, so the oldest chunk is under
    `LONGEST_MS + KEYFRAME_MS + 250 ms` old: 250 ms for the gaps between
    frames and the newest chunk's encoding."""
    page = login("RaceCoordinator")
    open_at_1080p60(page)
    page.wait_for_timeout(15000)
    # one read: the ring's figures at one moment
    held = page.evaluate(
        "({bytes: g_recorder.bytes_held(), oldest: g_recorder.oldest(),"
        " now: performance.now(), chunks: g_recorder.frames_captured()})"
    )
    print(f"ring after 15 s at 1920x1080 and 60 fps: {held}")
    assert held["bytes"] < 50e6, held
    age = held["now"] - held["oldest"]
    assert LONGEST_MS <= age < LONGEST_MS + KEYFRAME_MS + 250, held


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_codec_is_h264_then_vp8_at_the_senders_bitrate(login, event):
    """#665: `choose_replay_config` asks the encoder for H.264 first, then
    VP8, and the ring encodes at 0.1 bits per pixel per frame of the stream
    (send_bitrate(), D158): 12441600 bits a second at 1920x1080 and 60 fps."""
    page = login("RaceCoordinator")
    open_at_1080p60(page)
    page.wait_for_function("g_recorder.frames_captured() > 0")
    # one read: the encoder is set once the ring kept a chunk
    assert page.evaluate("g_recorder.bitrate()") == 12441600
    # one read: a pure function of the stubbed isConfigSupported
    chosen = page.evaluate(
        """async () => {
      const config = {width: 1920, height: 1080, bitrate: 12441600, framerate: 60};
      const real = VideoEncoder.isConfigSupported;
      const refusing = (prefix) => (c) => c.codec.startsWith(prefix)
        ? Promise.resolve({supported: false, config: c}) : real.call(VideoEncoder, c);
      const out = {};
      out.any = (await choose_replay_config(config)).codec;
      VideoEncoder.isConfigSupported = refusing('avc1');
      out.no_h264 = (await choose_replay_config(config)).codec;
      VideoEncoder.isConfigSupported = refusing('');
      out.none = await choose_replay_config(config);
      VideoEncoder.isConfigSupported = real;
      return out;
    }"""
    )
    assert chosen == {"any": "avc1.640033", "no_h264": "vp8", "none": None}
