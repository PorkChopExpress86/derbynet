"""The replay ring's frame rate limit (#753), with a camera the test
drives: a MediaStreamTrackGenerator whose frames carry the
VideoFrame.timestamp the test gives them, their capture time. The test
writes a frame only once the ring has read the one before, so each frame
reaches the ring when the test writes it, except in a held step, which
writes its frames in one go, so they wait in the ring's track processor
before any read can run, as the frames that come while a page stalls do.

- A 15 fps ring whose page stalls 400 ms keeps every frame of a 15 fps
  camera: the 6 captured during the stall, which reach the ring one after
  another once the page runs again, and those before and after them.
- A 15 fps ring keeps at least 15 frames a second of a 30 fps camera's
  timestamps, and at most its allowance of 2 frames and 15 / 0.9 a second
  more, its interval being 0.9 of a frame (#664).
- A 15 fps ring keeps every frame of a camera whose timestamp goes back
  10 s, as a sender's restart can, and every frame after it; of 4 frames
  with one timestamp, which has not gone back, it keeps its allowance of 2,
  and of 4 more 2 s later, 2 again.
- A ring at 15 fps and at 60 fps reads and keeps every frame a camera at
  its rate delivered while the page stalled for the longest gap between
  the ring's reads #756's probe saw, and a 15 fps ring reads every frame
  such a stall leaves of a 30 fps camera, whose track says that rate or
  gives none (#756).
"""

import math

import pytest

from ui.tests.browser.test_replay import open_replay

pytestmark = pytest.mark.chromium_only(
    reason="MediaStreamTrackGenerator and a page's MediaStreamTrackProcessor are"
    " Chromium's; without them the ring keeps each frame its video presents"
    " (requestVideoFrameCallback), by when the page sees it"
)

RING_FPS = 15
# How long a held step waits, from its hold's end, for the ring to read
# its frames; a ring that dropped some never reads them all. Each held
# test's slack is HELD_READ_MS - (read_at[-1] - held_end), which
# `assert_held_reads()` asserts is more than 0.
HELD_READ_MS = 5000
# The longest gap between the ring's reads #756's probe saw, in its run
# with PROBE_LOG=var/probe-756/probe1.jsonl (`--delivered`,
# plan/notes/livestream-ring-probe.patch), and the Frame rate picker's
# highest rate (REPLAY_FRAME_RATES, video-device-picker.js).
LONGEST_GAP_MS = 988
TOP_FPS = 60
# The ring lets BURST frames through at once.
BURST = 2

# Gives a ring at `fps` a camera the test drives, and runs `steps` on it
# (`step()`): each waits `wait_ms`, holds the page up `stall_ms`, then
# writes a frame for each timestamp of `stamps` (microseconds), each once
# the ring has read the one before. A `held` step writes them all in one
# go, waiting only until the generator has taken them, then holds the page
# up `stall_ms`, so they wait in the ring's track processor before any
# read can run, and waits at most HELD_READ_MS from
# the hold's end for the ring to read `reads` of them (all by default);
# with a `marker` it then writes a frame of that timestamp and waits for
# the ring to read it, so every frame the processor still held is read
# before it. A camera at `track_fps` says that rate in its track's
# settings, as a camera of this browser's own does; otherwise it says
# none. Returns the timestamps of the frames the ring read, and of the
# frames it kept, the ones capture() makes a VideoFrame of for its encoder
# before its queue checks, when the ring read each frame, when the test
# wrote each, when the last held step's hold ended, and the rate its track
# said when the ring was made, or None.
DRIVE_RING = """async ({fps, steps, held_read_ms, track_fps}) => {
  const Frame = VideoFrame;
  const Processor = MediaStreamTrackProcessor;
  const read_at = [];
  const read = [];
  const kept = [];
  window.MediaStreamTrackProcessor = function (init) {
    const reader = new Processor(init).readable.getReader();
    return {readable: {getReader: () => ({
      read: () => reader.read().then((result) => {
        read_at.push(performance.now());
        if (!result.done) read.push(result.value.timestamp);
        return result;
      }),
      cancel: () => reader.cancel(),
    })}};
  };
  window.VideoFrame = class extends Frame {
    constructor(source, init) {
      super(source, init);
      kept.push(source.timestamp);
    }
  };
  const generator = new MediaStreamTrackGenerator({kind: 'video'});
  if (track_fps) {
    const settings = generator.getSettings();
    generator.getSettings = () => Object.assign({}, settings, {frameRate: track_fps});
  }
  const writer = generator.writable.getWriter();
  const pixels = new Uint8Array(320 * 240 * 4);
  g_recorder.release();
  const stream = new MediaStream([generator]);
  // The rate the ring's track says, when the ring is made, or null.
  const track_rate = stream.getVideoTracks()[0].getSettings().frameRate ?? null;
  g_recorder = new CircularFrameBuffer(stream, 6000, fps);
  g_recorder.start_recording();
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  let written = 0;
  let held_end = null;
  const written_at = [];
  const frame = (stamp) => {
    written_at.push(performance.now());
    return new Frame(pixels, {format: 'RGBA', codedWidth: 320, codedHeight: 240,
                              timestamp: stamp});
  };
  for (const step of steps) {
    await wait(step.wait_ms);
    if (step.held) {
      const expected = read_at.length + (step.reads ?? step.stamps.length);
      await Promise.all(step.stamps.map((stamp) => writer.write(frame(stamp))));
      const until = performance.now() + step.stall_ms;
      while (performance.now() < until) {}
      held_end = performance.now();
      const deadline = held_end + held_read_ms;
      while (read_at.length < expected && performance.now() < deadline) await wait(10);
      if (step.marker != null) {
        writer.write(frame(step.marker));
        const marked = () => read.includes(step.marker);
        while (!marked() && performance.now() < deadline) await wait(10);
      }
      written = read_at.length;
      continue;
    }
    const until = performance.now() + step.stall_ms;
    while (performance.now() < until) {}
    for (const stamp of step.stamps) {
      await writer.write(frame(stamp));
      ++written;
      while (read_at.length < written) await wait(0);
    }
  }
  return {kept, read, read_at, written_at, held_end, track_rate};
}"""


def stamps(first: int, count: int, fps: int) -> list[int]:
    """`count` capture times `fps` apart from frame `first`, in
    microseconds."""
    return [round((first + i) * 1_000_000 / fps) for i in range(count)]


def step(
    stamps: list[int],
    wait_ms: float = 0,
    stall_ms: float = 0,
    held: bool = False,
    reads: int | None = None,
    marker: int | None = None,
) -> dict:
    return {
        "stamps": stamps,
        "wait_ms": wait_ms,
        "stall_ms": stall_ms,
        "held": held,
        "reads": reads,
        "marker": marker,
    }


def drive(page, steps: list[dict], fps: int = RING_FPS, track_fps: int = 0) -> dict:
    open_replay(page)
    # one read: the ring has read every frame when the evaluate returns, or
    # a held step's HELD_READ_MS has passed
    return page.evaluate(
        DRIVE_RING,
        {
            "fps": fps,
            "steps": steps,
            "held_read_ms": HELD_READ_MS,
            "track_fps": track_fps,
        },
    )


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_keeps_the_frames_a_camera_delivered_after_the_page_stalls(login, event):
    """Acceptance (#753): a 15 fps ring keeps every frame of a 15 fps
    camera whose page stalls 400 ms. The camera's frames come at its rate,
    except the 6 it captured during the stall, which come one after another
    once the page runs again. A ring that judged frames by when it read
    them kept the first 2 of those 6 (#750)."""
    page = login("RaceCoordinator")
    before, during, after = stamps(0, 15, 15), stamps(15, 6, 15), stamps(21, 15, 15)
    found = drive(
        page,
        [step([s], wait_ms=1000 / 15) for s in before]
        + [step(during, stall_ms=400)]
        + [step([s], wait_ms=1000 / 15) for s in after],
    )
    read_at = found["read_at"]
    assert read_at[len(before)] - read_at[len(before) - 1] >= 400, found
    assert found["kept"] == before + during + after, found


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_keeps_no_more_than_its_rate_of_a_faster_camera(login, event):
    """Acceptance (#753): a 15 fps ring keeps at least 15 frames a second
    of a 30 fps camera's timestamps, and at most its allowance of 2 frames
    and 15 / 0.9 frames a second more: its interval is 0.9 of a frame
    (#664)."""
    page = login("RaceCoordinator")
    sent = stamps(0, 60, 30)
    found = drive(page, [step(sent)])
    span_s = (sent[-1] - sent[0]) / 1_000_000
    kept = found["kept"]
    assert set(kept) <= set(sent), found
    assert RING_FPS * span_s <= len(kept) <= BURST + RING_FPS / 0.9 * span_s, found


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_keeps_recording_when_the_timestamp_goes_back(login, event):
    """Acceptance (#753): a 15 fps ring keeps every frame of a 15 fps
    camera whose timestamp goes back 10 s, as a sender's restart can: the
    frame that goes back and every frame after it."""
    page = login("RaceCoordinator")
    back = 10_000_000
    first = [back + s for s in stamps(0, 15, 15)]
    then = [first[-1] - back + s for s in stamps(0, 15, 15)]
    found = drive(page, [step(first + then)])
    assert found["kept"] == first + then, found


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_frame_with_the_timestamp_before_it_is_no_restart(login, event):
    """A frame whose timestamp is the one before it has not gone back: of
    4 frames with one timestamp, a 15 fps ring keeps its allowance of 2
    frames."""
    page = login("RaceCoordinator")
    sent = [1_000_000] * 4
    found = drive(page, [step(sent)])
    assert found["kept"] == sent[:BURST], found


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_timestamp_that_jumps_ahead_gives_back_the_allowance(login, event):
    """A timestamp that jumps 2 s ahead, more than a second, gives a 15 fps
    ring back its allowance of 2 frames and no more, as a reset to it
    would: of 4 frames with one timestamp it keeps 2, and of 4 more 2 s
    later, 2."""
    page = login("RaceCoordinator")
    sent = [1_000_000] * 4 + [3_000_000] * 4
    found = drive(page, [step(sent)])
    assert found["kept"] == sent[:BURST] + sent[4 : 4 + BURST], found


def stall_of(
    camera_fps: int, frames: int, reads: int | None = None, marker: bool = False
) -> tuple[list[int], list[int], list[dict]]:
    """The frame before a stall of LONGEST_GAP_MS, the `frames` frames of a
    camera at `camera_fps` written during it, and the steps that drive
    them, the held step waiting for `reads` reads and, with `marker`, for
    the frame after them."""
    first = stamps(0, 1, camera_fps)
    held = stamps(1, frames, camera_fps)
    after = stamps(1 + frames, 1, camera_fps)[0] if marker else None
    steps = [
        step(first),
        step(
            held,
            wait_ms=100,
            stall_ms=LONGEST_GAP_MS,
            held=True,
            reads=reads,
            marker=after,
        ),
    ]
    return first, held, steps


def assert_held_reads(found: dict, held: list[int]):
    """Asserts the page was held up at least LONGEST_GAP_MS after the ring
    read the frame before the stall, every frame of the stall was written
    before the ring read the first of them, and the slack,
    HELD_READ_MS - (read_at[-1] - held_end), is more than 0."""
    read_at = found["read_at"]
    assert read_at[1] - read_at[0] >= LONGEST_GAP_MS, found
    assert max(found["written_at"][1 : 1 + len(held)]) < read_at[1], found
    assert read_at[-1] - found["held_end"] < HELD_READ_MS, found


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize(("fps", "frames"), [(15, 15), (TOP_FPS, 60)])
def test_a_ring_reads_every_frame_a_stall_leaves_waiting(login, event, fps, frames):
    """Acceptance (#756): a ring at the Frame rate picker's lowest rate,
    15 fps, and at its highest, 60 fps, reads and keeps every frame a
    camera at its rate, whose track says that rate, delivered while the
    page stalled for the longest gap between the ring's reads #756's probe
    saw: the ceil(gap * rate / 1000) frames of the stall, 15 at 15 fps and
    60 at 60 fps, and the frame before them. The frames are written in one
    go, so they wait in the processor before any read can run, which is
    the cause the test holds; the page is then held up for the gap. Slack:
    HELD_READ_MS - (read_at[-1] - held_end), more than 0
    (`assert_held_reads()`)."""
    page = login("RaceCoordinator")
    assert frames == math.ceil(LONGEST_GAP_MS * fps / 1000)
    first, held, steps = stall_of(fps, frames)
    found = drive(page, steps, fps=fps, track_fps=fps)
    assert_held_reads(found, held)
    assert found["kept"] == first + held, found


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_reads_every_frame_of_a_stall_of_a_camera_faster_than_it(login, event):
    """Acceptance (#756, the owner's choice recorded on the ticket): a 15
    fps ring reads every frame a 30 fps camera, whose track says 30 fps,
    delivered while the page stalled for the longest gap between the
    ring's reads #756's probe saw: the 30 frames of the stall, written in
    one go so they wait in the processor before any read can run, and the
    frame before them. One second of frames is one second of the faster
    rate, the camera's. Slack: HELD_READ_MS - (read_at[-1] - held_end),
    more than 0 (`assert_held_reads()`)."""
    page = login("RaceCoordinator")
    first, held, steps = stall_of(30, math.ceil(LONGEST_GAP_MS * 30 / 1000))
    assert len(held) == 30
    found = drive(page, steps, track_fps=30)
    assert found["track_rate"] == 30, found
    assert_held_reads(found, held)
    assert found["read"] == first + held, found


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_reads_one_second_of_a_slower_camera_at_its_own_rate(login, event):
    """Acceptance (#756, the owner's choice recorded on the ticket): a 30
    fps ring reads every frame of 30 that a camera whose track says 15 fps
    left waiting in a stall: one second of frames is one second of the
    faster rate, the ring's. Slack: HELD_READ_MS - (read_at[-1] -
    held_end), more than 0 (`assert_held_reads()`)."""
    page = login("RaceCoordinator")
    first, held, steps = stall_of(30, 30)
    found = drive(page, steps, fps=30, track_fps=15)
    assert found["track_rate"] == 15, found
    assert_held_reads(found, held)
    assert found["read"] == first + held, found


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_holds_no_more_than_one_second_of_frames(login, event):
    """Acceptance (#756, the owner's choice recorded on the ticket): of 20
    frames a 15 fps camera, whose track says 15 fps, left waiting in a
    stall, a 15 fps ring reads the newest 15, one second of its frames,
    and then the frame after them: its processor holds no more. Slack:
    HELD_READ_MS - (read_at[-1] - held_end), more than 0
    (`assert_held_reads()`)."""
    page = login("RaceCoordinator")
    first, held, steps = stall_of(15, 20, reads=15, marker=True)
    found = drive(page, steps, fps=15, track_fps=15)
    assert found["track_rate"] == 15, found
    assert_held_reads(found, held)
    assert found["read"] == first + held[-15:] + stamps(21, 1, 15), found


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_reads_every_frame_of_a_stall_of_a_camera_that_gives_no_rate(
    login, event
):
    """Acceptance (#756, the owner's choice recorded on the ticket): a 15
    fps ring reads every frame a 30 fps camera whose track gives no rate,
    as a MediaStreamTrackGenerator's does not, delivered while the page
    stalled for the longest gap between the ring's reads #756's probe saw:
    the 30 frames of the stall, written in one go so they wait in the
    processor before any read can run, and the frame before them. A track
    with no rate takes one second at the Frame rate picker's highest, 60
    fps, the ring's REPLAY_MAX_FPS. Slack: HELD_READ_MS - (read_at[-1] -
    held_end), more than 0 (`assert_held_reads()`)."""
    page = login("RaceCoordinator")
    first, held, steps = stall_of(30, math.ceil(LONGEST_GAP_MS * 30 / 1000))
    assert len(held) == 30
    found = drive(page, steps)
    assert found["track_rate"] is None, found
    # one read: two constants of the page's scripts
    top = page.evaluate(
        "[REPLAY_MAX_FPS, REPLAY_FRAME_RATES[REPLAY_FRAME_RATES.length - 1]]"
    )
    assert top == [60, 60]
    assert_held_reads(found, held)
    assert found["read"] == first + held, found
