"""The replay ring's frame rate limit (#753), with a camera the test
drives: a MediaStreamTrackGenerator whose frames carry the
VideoFrame.timestamp the test gives them, their capture time. The test
writes a frame only once the ring has read the one before, since the
ring's track processor holds its last 2 frames and drops older ones; a
frame the test does not wait for comes as soon as that read.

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
"""

import pytest

from ui.tests.browser.test_replay import open_replay

pytestmark = pytest.mark.chromium_only(
    reason="MediaStreamTrackGenerator and a page's MediaStreamTrackProcessor are"
    " Chromium's; without them the ring keeps each frame its video presents"
    " (requestVideoFrameCallback), by when the page sees it"
)

RING_FPS = 15
# The ring lets BURST frames through at once.
BURST = 2

# Gives a ring at `fps` a camera the test drives, and runs `steps` on it
# (`step()`): each waits `wait_ms`, holds the page up `stall_ms`, then
# writes a frame for each timestamp of `stamps` (microseconds), each once
# the ring has read the one before. Returns the timestamps of the frames
# the ring kept, the ones capture() makes a VideoFrame of for its encoder
# before its queue checks, and when the ring read each frame.
DRIVE_RING = """async ({fps, steps}) => {
  const Frame = VideoFrame;
  const Processor = MediaStreamTrackProcessor;
  const read_at = [];
  const kept = [];
  window.MediaStreamTrackProcessor = function (init) {
    const reader = new Processor(init).readable.getReader();
    return {readable: {getReader: () => ({
      read: () => reader.read().then((result) => {
        read_at.push(performance.now());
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
  const writer = generator.writable.getWriter();
  const pixels = new Uint8Array(320 * 240 * 4);
  g_recorder.release();
  g_recorder = new CircularFrameBuffer(new MediaStream([generator]), 6000, fps);
  g_recorder.start_recording();
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  let written = 0;
  for (const step of steps) {
    await wait(step.wait_ms);
    const until = performance.now() + step.stall_ms;
    while (performance.now() < until) {}
    for (const stamp of step.stamps) {
      await writer.write(new Frame(pixels, {format: 'RGBA', codedWidth: 320,
                                            codedHeight: 240, timestamp: stamp}));
      ++written;
      while (read_at.length < written) await wait(0);
    }
  }
  return {kept, read_at};
}"""


def stamps(first: int, count: int, fps: int) -> list[int]:
    """`count` capture times `fps` apart from frame `first`, in
    microseconds."""
    return [round((first + i) * 1_000_000 / fps) for i in range(count)]


def step(stamps: list[int], wait_ms: float = 0, stall_ms: float = 0) -> dict:
    return {"stamps": stamps, "wait_ms": wait_ms, "stall_ms": stall_ms}


def drive(page, steps: list[dict]) -> dict:
    open_replay(page)
    # one read: the ring has read every frame when the evaluate returns
    return page.evaluate(DRIVE_RING, {"fps": RING_FPS, "steps": steps})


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
