"""The replay ring kept compressed (#665), with Chromium's fake camera at
1920x1080 and 60 fps, the best setting of #664's camera test.

- A 9.999 s heat replays from the pre-roll before RACE_STARTS to the
  post-roll after the finish, 12 s at most (D159), and its playback holds
  a few decoded frames at a time, closing each.
- The ring drops a keyframe group once the next one starts the longest clip
  before its newest chunk, and holds under 50 MB.
- The tests of what the ring drops, asks for and plays go by the chunks the
  encoder gave, not by the clock, so a loaded machine's late frames pass
  (#867).
- The codec is the first of H.264 and VP8 the encoder takes, at 0.1 bits
  per pixel per frame of the stream (D158).
"""

from contextlib import nullcontext
from itertools import pairwise

import pytest
from playwright.sync_api import expect

from ui.tests.browser.test_replay import (
    HEAT_MS,
    fast_replays,
    open_replay,
    race_a_heat,
    stream_info,
    track_settings,
)

pytestmark = pytest.mark.chromium_only(
    reason="Chromium's fake camera at 60 fps (--use-fake-device-for-media-stream"
    "=fps=60); WebKit's mock cameras take no frame rate"
)

FAKE_CAMERA = "--use-fake-device-for-media-stream=device-count=2"
LONGEST_MS = 12000
KEYFRAME_MS = 1000
# The slowest a loaded machine decodes 1920x1080, and the slack past it.
DECODE_FPS_LOADED = 5
PLAYBACK_SLACK_MS = 5000
# How much later than on an idle machine the ring may be due to drop a group.
RING_SLACK_MS = 30000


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


def ring_holds(page, ms, timeout=30000):
    """Waits until the page's ring holds chunks from `ms` ago. The page
    makes its ring for a stream before it shows the stream's size, so after
    `open_at_1080p60` this is the ring of the stream it opened."""
    page.wait_for_function(
        "(ms) => g_recorder.oldest() !== null"
        " && performance.now() - g_recorder.oldest() >= ms",
        arg=ms,
        timeout=timeout,
    )


# Keeps, for each VideoEncoder the page makes, what went through it: in
# `asked`, for each time it was set up, the size it was set up for and each
# frame it was given: the frame's time and when it was given, in us, and
# whether it was asked to be a keyframe; in `chunks`, the time in ms and the
# type of each chunk it gave, with the ring's oldest chunk once the ring had
# that one; and in `ring`, the page's ring at the first.
RECORD_ENCODING = """(() => {
  window.__encoders = [];
  window.__ring_encoders = () => window.__encoders.filter((e) => e.ring === g_recorder);
  const Real = window.VideoEncoder;
  window.VideoEncoder = class extends Real {
    constructor(init) {
      const seen = {ring: null, asked: [], chunks: []};
      super({...init, output: (chunk, metadata) => {
        init.output(chunk, metadata);
        seen.ring = seen.ring || g_recorder;
        seen.chunks.push({ms: chunk.timestamp / 1000, key: chunk.type == 'key',
                          oldest: g_recorder && g_recorder.oldest()});
      }});
      this.seen = seen;
      window.__encoders.push(seen);
    }
    configure(config) {
      this.seen.asked.push({size: [config.width, config.height], frames: []});
      super.configure(config);
    }
    encode(frame, options) {
      this.seen.asked.at(-1).frames.push(
        {us: frame.timestamp, given_us: Math.round(performance.now() * 1000),
         key: Boolean(options && options.keyFrame)});
      super.encode(frame, options);
    }
  };
})()"""


def ring_record(page):
    """What the page's ring asked its encoder for and what that gave, with
    the bytes the ring holds, all read at once."""
    encoders, held = page.evaluate(
        "[window.__ring_encoders().map((e) => ({...e, ring: null})),"
        " g_recorder.bytes_held()]"
    )
    assert len(encoders) == 1, len(encoders)
    assert_set_up_for_new_sizes_and_stamped(encoders[0]["asked"])
    return {**encoders[0], "bytes": held}


def assert_set_up_for_new_sizes_and_stamped(asked):
    """The ring sets its encoder up again only for another size, since each
    time brings a keyframe, and stamps each frame with the time it came:
    after the ring gave the encoder the frame before, and before it gave it
    this one."""
    sizes = [setup["size"] for setup in asked]
    assert all(a != b for a, b in pairwise(sizes)), sizes
    given_us = 0
    for setup in asked:
        for frame in setup["frames"]:
            assert given_us <= frame["us"] <= frame["given_us"], (given_us, frame)
            given_us = frame["given_us"]


@pytest.mark.parametrize(
    ("second_size", "times", "outcome"),
    [
        ([640, 360], [(1, 2), (2, 3), (3, 3)], nullcontext()),
        ([640, 480], [(1, 2), (2, 3), (3, 3)], pytest.raises(AssertionError)),
        ([640, 360], [(1, 2), (1, 3), (3, 3)], pytest.raises(AssertionError)),
        ([640, 360], [(1, 2), (2, 3), (2, 4)], pytest.raises(AssertionError)),
        ([640, 360], [(1, 2), (2, 3), (4, 3)], pytest.raises(AssertionError)),
    ],
    ids=["right", "same size", "stamped early", "early after a set-up", "late"],
)
def test_the_rings_set_ups_and_stamps_are_checked(
    browser_name, second_size, times, outcome
):
    """`assert_set_up_for_new_sizes_and_stamped` on a ring that is right and
    on one that is wrong in each way. It opens no page: `browser_name` is
    there for the file's `chromium_only`."""
    frames = [{"us": us, "given_us": given_us} for us, given_us in times]
    with outcome:
        assert_set_up_for_new_sizes_and_stamped(
            [
                {"size": [640, 480], "frames": frames[:2]},
                {"size": second_size, "frames": frames[2:]},
            ]
        )


def keep_busy(page):
    """Keeps the page from running for 1200 ms at a time, over and over, as
    a loaded machine does, so its keyframes come late (#867)."""
    page.evaluate(
        """() => { setInterval(() => {
          const until = performance.now() + 1200;
          while (performance.now() < until);
        }, 1920); }"""
    )


def longest_gap_ms(chunks):
    return max(b["ms"] - a["ms"] for a, b in pairwise(chunks))


def assert_keyframes_asked_for_when_due(asked):
    """The ring asks for a keyframe on the first frame after each time it
    sets its encoder up, then on each frame REPLAY_KEYFRAME_MS or more after
    the last one it asked for, and on no other. The page compares times it
    has not yet rounded to 1 us, so a frame that close to due may be either.
    """
    assert any(setup["frames"] for setup in asked), asked
    for setup in asked:
        asked_us = float("-inf")
        for frame in setup["frames"]:
            past_due_us = frame["us"] - asked_us - KEYFRAME_MS * 1000
            if past_due_us > 1:
                assert frame["key"], (frame, asked_us)
            elif past_due_us < -1:
                assert not frame["key"], (frame, asked_us)
            if frame["key"]:
                asked_us = frame["us"]


@pytest.mark.parametrize(
    ("us", "key", "outcome"),
    [
        (999_998, True, pytest.raises(AssertionError)),
        (999_998, False, nullcontext()),
        (999_999, True, nullcontext()),
        (1_000_001, False, nullcontext()),
        (1_000_002, False, pytest.raises(AssertionError)),
        (1_000_002, True, nullcontext()),
    ],
    ids=["early", "none early", "1 us early", "none 1 us late", "none late", "late"],
)
def test_a_keyframe_is_due_a_second_after_the_last(browser_name, us, key, outcome):
    """`assert_keyframes_asked_for_when_due` goes by the second to 1 us, and
    2 us before or after it refuses what the ring must not do. It opens no
    page: `browser_name` is there for the file's `chromium_only`."""
    frames = [{"us": 0, "key": True}, {"us": 500_000, "key": False}]
    frames.append({"us": us, "key": key})
    with outcome:
        assert_keyframes_asked_for_when_due([{"frames": frames}])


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
    RACE_STARTS arrived and ends 1 s after the finish, 12 s at most.

    The page counts from when it hears each command, at a poll that a
    loaded machine delays (#724), so the clip's RACE_STARTS time falls while
    the page handled that command. Its finish comes from whichever the page
    ran first (D159). That is REPLAY, and the finish falls while the page
    handled it. Or, when a loaded machine delays REPLAY further (#845), it
    is the page's RACE_STARTS timeout, its longest heat plus the post-roll,
    and the finish comes before REPLAY and `10000 + 1000 = 11000 ms` or
    more after RACE_STARTS, less 1 ms for the timer. A timer the test sets
    just after the page's own, for the same time, says when that timeout
    was due: a finish from a REPLAY after it fails.

    Either way the finish comes more than `9999 - 2000 = 7999 ms` after
    RACE_STARTS, as in test_replay.py's
    `test_a_long_heat_cut_to_the_longest_clip_plays_its_last_seconds`, and
    the clip is as long as the heat the page counted, the pre-roll and the
    post-roll together, up to the longest clip.

    The clip shows the finish, and RACE_STARTS unless the longest clip cut
    it off, however many frames a loaded machine skips (#845). So its first
    frame comes less than the 1 s pre-roll after its start, and its last
    less than the 1 s post-roll before its end. There a busy page stops its
    ring before it reads the frames that waited, and a slow encoder still
    holds the last ones when the clip plays. The test named above holds
    both to 250 ms. The page must not stop its ring before the end, with
    1 ms of slack for its timer.

    Its playback decodes at most DECODE_AHEAD frames ahead of the one it
    shows, so the page holds DECODE_AHEAD decoded frames at most, and
    none once the replay is done (#665).

    The ring holds 1250 ms before RACE_STARTS is sent, the pre-roll and
    the poll's 250 ms. The replay is done once its one showing at 100% has
    played and its frames are decoded, whichever takes longer: the clip's
    `end - start` ms, or its frames and the keyframe group before them
    (`frames + 60`) at `DECODE_FPS_LOADED`: a loaded machine decodes
    1920x1080 at whatever its load leaves, so it is half the slowest rate
    measured under load (#665's PR body gives the runs). The bound is the
    longer plus `PLAYBACK_SLACK_MS`."""
    fast_replays(event)
    page = login("RaceCoordinator")
    page.add_init_script(COUNT_DECODED_FRAMES)
    open_at_1080p60(page)
    ring_holds(page, 1250)
    # Keeps from when to when the page handled each command, when a timer as
    # long as its RACE_STARTS timeout, set just after it, ran, and when the
    # page stopped its ring.
    page.evaluate(
        """() => {
      window.__seen = {RACE_STARTS: [0, 0], due: Infinity, stops: []};
      const handle = window.handle_replay_message;
      window.handle_replay_message = (command) => {
        const name = command.split(' ')[0];
        const from = performance.now();
        handle(command);
        window.__seen[name] = [from, performance.now()];
        if (name == 'RACE_STARTS') {
          setTimeout(() => { window.__seen.due = performance.now(); }, 11000);
        }
      };
      const stop = g_recorder.stop_recording;
      g_recorder.stop_recording = () => {
        window.__seen.stops.push(performance.now());
        stop();
      };
    }"""
    )
    clip = race_a_heat(page, event, HEAT_MS)

    page.wait_for_function("window.__seen.REPLAY !== undefined", timeout=10000)
    # one read: the clip plays, so the page has stopped its ring, and it has
    # handled both commands
    seen = page.evaluate("window.__seen")
    handled_from, handled_to = seen["RACE_STARTS"]
    assert handled_from <= clip["race_start"] <= handled_to, (seen, clip)
    heard_ms = clip["finish"] - clip["race_start"]
    assert HEAT_MS - 2000 < heard_ms, clip
    replay_from, replay_to = seen["REPLAY"]
    at_replay = replay_from <= clip["finish"] <= replay_to and replay_from < seen["due"]
    at_timeout = 10000 + 1000 - 1 < heard_ms and clip["finish"] < replay_from
    assert at_replay or at_timeout, (seen, clip)
    assert clip["end"] - clip["finish"] == 1000, clip
    assert clip["start"] == max(clip["race_start"] - 1000, clip["end"] - LONGEST_MS)
    playing_ms = clip["end"] - clip["start"]
    assert playing_ms == pytest.approx(min(heard_ms + 2000, LONGEST_MS)), clip
    assert 0 <= clip["first"] - clip["start"] < 1000, clip
    assert 0 <= clip["end"] - clip["last"] < 1000, clip
    assert seen["stops"] and min(seen["stops"]) > clip["end"] - 1, (seen, clip)

    decoding_ms = (clip["frames"] + 60) / DECODE_FPS_LOADED * 1000
    page.wait_for_function(
        "g_last_clip.ring === null",
        timeout=max(playing_ms, decoding_ms) + PLAYBACK_SLACK_MS,
    )
    # one read: the replay is done, so no decoder is left to add a frame
    decoded = page.evaluate("window.__decoded")
    # one read: the ring's constant
    ahead = page.evaluate("DECODE_AHEAD")
    assert decoded["total"] >= clip["frames"], decoded
    assert decoded["most"] <= ahead, decoded
    assert decoded["open"] == 0, decoded


# Records what playback draws: the timestamp, in ms, of each VideoFrame drawn
# on a canvas, and the rectangle each canvas is drawn at on another; the time,
# in ms, of each chunk given to a VideoDecoder; and each VideoDecoder made,
# whose frames come late, as from a slow one.
RECORD_PLAYBACK = """(() => {
  window.__drawn = {frames: [], rects: []};
  const draw = CanvasRenderingContext2D.prototype.drawImage;
  CanvasRenderingContext2D.prototype.drawImage = function (image, ...args) {
    if (image instanceof VideoFrame) window.__drawn.frames.push(image.timestamp / 1000);
    else if (image instanceof HTMLCanvasElement) window.__drawn.rects.push(args);
    return draw.call(this, image, ...args);
  };
  window.__decoders = [];
  window.__decodes = [];
  const Real = window.VideoDecoder;
  window.VideoDecoder = class extends Real {
    constructor(init) {
      super({...init, output: (frame) => setTimeout(() => init.output(frame), 300)});
      window.__decoders.push(this);
    }
    decode(chunk) {
      window.__decodes.push(chunk.timestamp / 1000);
      super.decode(chunk);
    }
  };
})()"""

# Plays a clip 1 s long on a canvas of the given size, up to the last frame
# the encoder gave 1.5 s ago or before, so that it has a frame however late
# they come. Answers, once it is done, with its window, what playback()
# returned and the chunks the encoder had given when it started.
PLAY_A_CLIP_INSIDE_THE_RING = """([w, h]) => new Promise((done) => {
  const canvas = document.createElement('canvas');
  canvas.width = w;
  canvas.height = h;
  const chunks = window.__ring_encoders()[0].chunks.slice();
  const now = performance.now();
  const end = chunks.findLast((c) => c.ms <= now - 1500).ms, start = end - 1000;
  let played = null;
  played = g_recorder.playback(canvas, {start, end, on_done: () => {
    setTimeout(() => done({start, end, chunks, ...played}), 0);
  }});
})"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize(
    ("width", "height", "busy"),
    [(400, 100, False), (100, 400, False), (400, 100, True)],
    ids=["wide", "tall", "busy"],
)
def test_a_clip_inside_the_ring_plays_from_its_start_to_its_end(
    login, event, width, height, busy
):
    """#665: a clip that starts and ends inside the ring decodes the chunks
    from the keyframe at or before its start, not the ring's oldest, to its
    end, and no other, in order. It draws its first frame first, though the
    decoder is slow, and none outside it, letterboxed in the middle of the
    canvas at the camera's shape, and closes its decoder once done.

    The chunks and the keyframes are held to what the encoder gave and was
    asked for, on a busy page too (#867)."""
    fast_replays(event)
    page = login("RaceCoordinator")
    page.add_init_script(RECORD_ENCODING)
    page.add_init_script(RECORD_PLAYBACK)
    open_replay(page)
    if busy:
        keep_busy(page)
    size = track_settings(page)
    ring_holds(page, 6000)
    # one read: it answers once the clip is done
    played = page.evaluate(PLAY_A_CLIP_INSIDE_THE_RING, [width, height])
    chunks = played.pop("chunks")

    assert played["frames"] > 0, played
    assert played["start"] <= played["first"], played
    assert played["last"] <= played["end"], played
    # one read: the clip is done, so nothing draws or decodes for it now
    drawn = page.evaluate("window.__drawn")
    assert drawn["frames"][0] == played["first"], (drawn["frames"][:3], played)
    assert played["start"] <= min(drawn["frames"]), played
    assert max(drawn["frames"]) <= played["end"], played
    assert not busy or longest_gap_ms(chunks) > 1190, chunks
    keyframe = max(c["ms"] for c in chunks if c["key"] and c["ms"] <= played["start"])
    # one read: as above
    assert page.evaluate("window.__decodes") == [
        c["ms"] for c in chunks if keyframe <= c["ms"] <= played["end"]
    ], (keyframe, played)
    for x, y, w, h in drawn["rects"]:
        assert w / h == pytest.approx(size["width"] / size["height"], rel=0.01)
        assert w <= width + 0.5 and h <= height + 0.5, (w, h)
        assert max(w / width, h / height) == pytest.approx(1, rel=0.01), (w, h)
        assert x == pytest.approx((width - w) / 2), x
        assert y == pytest.approx((height - h) / 2), y
    # one read: the clip is done, so its decoder is too
    assert page.evaluate("window.__decoders.every((d) => d.state == 'closed')")
    assert_keyframes_asked_for_when_due(ring_record(page)["asked"])


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize("busy", [False, True], ids=["alone", "busy"])
def test_the_ring_holds_the_longest_clip_in_under_50_mb(login, event, busy):
    """Acceptance (#665): the ring at 1920x1080 and 60 fps holds the longest
    clip in under 50 MB. As each chunk comes, its oldest is the last keyframe
    that came the longest clip or more before that chunk, or the first
    keyframe while none did, however late a busy page's keyframes come
    (#867). So it drops a group no sooner and no later than it should.

    The test waits until the ring is due to drop a group, by the chunks the
    encoder gave: `LONGEST_MS + KEYFRAME_MS` after the ring's first frame on
    an idle machine, and `RING_SLACK_MS` later at most."""
    page = login("RaceCoordinator")
    page.add_init_script(RECORD_ENCODING)
    open_at_1080p60(page)
    if busy:
        keep_busy(page)
    page.wait_for_function(
        """(ms) => {
          const [seen] = window.__ring_encoders();
          const keys = seen ? seen.chunks.filter((c) => c.key) : [];
          return keys.length > 1 && keys[1].ms <= seen.chunks.at(-1).ms - ms;
        }""",
        arg=LONGEST_MS,
        timeout=LONGEST_MS + KEYFRAME_MS + RING_SLACK_MS,
    )
    held = ring_record(page)
    chunks = held["chunks"]
    print(f"ring of {len(chunks)} chunks at 1920x1080, 60 fps: {held['bytes']} bytes")
    assert held["bytes"] < 50e6, held["bytes"]
    assert not busy or longest_gap_ms(chunks) > 1190, chunks
    keys = []
    for chunk in chunks:
        if chunk["key"]:
            keys.append(chunk["ms"])
        due = [ms for ms in keys if ms <= chunk["ms"] - LONGEST_MS]
        assert chunk["oldest"] == (due[-1] if due else keys[0]), (chunk, keys)
    assert_keyframes_asked_for_when_due(held["asked"])


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_codec_is_h264_then_vp8_at_the_rings_bitrate(login, event):
    """#665: `choose_replay_config` asks the encoder for H.264 first, then
    VP8, and the ring encodes at 0.1 bits per pixel per frame of the stream
    (REPLAY_BITS_PER_PIXEL, D158): 12441600 bits a second at 1920x1080 and
    60 fps."""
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
