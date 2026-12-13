"""The replay ring's frame rate limit (#753), with a camera the test
drives: a MediaStreamTrackGenerator whose frames carry the
VideoFrame.timestamp the test gives them, their capture time. The test
writes each frame as soon as the ring has read the one before, since a
track processor holds the last two frames and drops older ones, so the
frames reach the ring bunched, as a loaded page reads them.

- A 15 fps ring whose page stalls 400 ms keeps every frame of a 15 fps
  camera: the frames captured during the stall, which reach the ring one
  after another once the page runs again, and the frames after them.
- A 15 fps ring keeps at least 15 frames a second of a 30 fps camera's
  timestamps, and at most what its interval, 0.9 of a frame at 15 fps,
  and its allowance of 2 frames let through.
- A 15 fps ring keeps every frame of a camera whose timestamp goes back
  10 s, as a sender's restart can, and every frame after it; of 4 frames
  with one timestamp, which has not gone back, it keeps its allowance of 2.
"""

import pytest

from ui.tests.browser.test_replay import open_replay

pytestmark = pytest.mark.chromium_only(
    reason="MediaStreamTrackGenerator and a page's MediaStreamTrackProcessor are"
    " Chromium's; without them the ring keeps each frame its video presents"
    " (requestVideoFrameCallback), by when the page sees it"
)

RING_FPS = 15
# The ring's interval is 0.9 of a frame (CircularFrameBuffer's
# interval_ms), and it lets BURST frames through at once.
INTERVAL_MS = 0.9 * 1000 / RING_FPS
BURST = 2

# Gives a ring at `fps` a camera the test drives, and runs `steps` on it:
# each holds the page up `stall_ms`, then writes a frame for each
# timestamp of `stamps` (microseconds), each once the ring has read the one
# before. Returns the timestamps of the frames the ring kept, the ones it
# makes a VideoFrame of for its encoder, and when it read each frame.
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
      if (source instanceof Frame) kept.push(source.timestamp);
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


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_keeps_the_frames_a_camera_delivered_after_the_page_stalls(login, event):
    """Acceptance (#753): a 15 fps ring whose page stalls 400 ms keeps
    every frame of a 15 fps camera, those the camera captured during the
    stall and delivered once the page ran again included. A ring that
    judged them by when it read them refused some (#750)."""
    page = login("RaceCoordinator")
    open_replay(page)
    before, during, after = stamps(0, 15, 15), stamps(15, 6, 15), stamps(21, 15, 15)
    # one read: the ring has read every frame when the evaluate returns
    found = page.evaluate(
        DRIVE_RING,
        {
            "fps": RING_FPS,
            "steps": [
                {"stall_ms": 0, "stamps": before},
                {"stall_ms": 400, "stamps": during + after},
            ],
        },
    )
    read_at = found["read_at"]
    assert read_at[len(before)] - read_at[len(before) - 1] >= 400, found
    assert found["kept"] == before + during + after, found


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_keeps_no_more_than_its_rate_of_a_faster_camera(login, event):
    """Acceptance (#753): a 15 fps ring keeps at least 15 frames a second
    of a 30 fps camera's timestamps, and no more than its interval, 0.9 of
    a frame at 15 fps, lets through after its allowance of 2 frames."""
    page = login("RaceCoordinator")
    open_replay(page)
    sent = stamps(0, 60, 30)
    # one read: the ring has read every frame when the evaluate returns
    found = page.evaluate(
        DRIVE_RING,
        {"fps": RING_FPS, "steps": [{"stall_ms": 0, "stamps": sent}]},
    )
    span_ms = (sent[-1] - sent[0]) / 1000
    kept = found["kept"]
    assert set(kept) <= set(sent), found
    least, most = RING_FPS * span_ms / 1000, BURST + span_ms / INTERVAL_MS
    assert least <= len(kept) <= most, found


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_ring_keeps_recording_when_the_timestamp_goes_back(login, event):
    """Acceptance (#753): a 15 fps ring keeps every frame of a 15 fps
    camera whose timestamp goes back 10 s, as a sender's restart can: the
    frame that goes back and every frame after it."""
    page = login("RaceCoordinator")
    open_replay(page)
    restart = 10_000_000
    first = [restart + stamp for stamp in stamps(0, 15, 15)]
    then = stamps(0, 15, 15)
    # one read: the ring has read every frame when the evaluate returns
    found = page.evaluate(
        DRIVE_RING,
        {"fps": RING_FPS, "steps": [{"stall_ms": 0, "stamps": first + then}]},
    )
    assert found["kept"] == first + then, found


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_frame_with_the_timestamp_before_it_is_no_restart(login, event):
    """A frame whose timestamp is the one before it has not gone back: of
    4 frames with one timestamp, a 15 fps ring keeps its allowance of 2
    frames."""
    page = login("RaceCoordinator")
    open_replay(page)
    sent = [1_000_000] * 4
    # one read: the ring has read every frame when the evaluate returns
    found = page.evaluate(
        DRIVE_RING, {"fps": RING_FPS, "steps": [{"stall_ms": 0, "stamps": sent}]}
    )
    assert found["kept"] == sent[:BURST], found
