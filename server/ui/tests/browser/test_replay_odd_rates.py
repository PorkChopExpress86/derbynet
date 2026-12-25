"""A track that says a frame rate no camera has (#853): not above 0, not
finite, or over the page's FRAME_RATE_LIMIT. Each reader of a track's rate
takes it as none. `test_replay.py` has the replay page's own camera.

- The ring holds as many frames as for a track that says none.
- A livestream's track that says one records and replays.
- The camera test shows no rate where it can measure none.
- The camera page sends video, and caps each usual rate as before.
"""

import pytest
from playwright.sync_api import expect

from ui.tests.browser.conftest import close_tab
from ui.tests.browser.test_replay import (
    fast_replays,
    open_replay,
    replay_plays,
    tracks_say,
)
from ui.tests.browser.test_replay_camera_test import (  # noqa: F401
    replay_and_camera,
    results,
)
from ui.tests.browser.test_replay_livestream import (  # noqa: F401
    camera,
    choose_livestream,
    keyed,
    media,
    shows_live,
)

pytestmark = pytest.mark.chromium_only(
    reason="the ring's track processor, a WebRTC stream's size and VP9 are"
    " Chromium's here: Playwright's WebKit gives a page no"
    " MediaStreamTrackProcessor and a remote stream no size (#553)"
)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_rate_no_camera_has_sizes_the_ring_as_a_missing_one(login, event):
    """Scope (#853): a rate that is not finite, or is over 1000, is a
    missing one, and so is one not above 0. A 15 fps ring's processor then
    holds one second at REPLAY_MAX_FPS, 60 frames; up to 1000 it holds one
    second of the faster of the ring's rate and the track's."""
    page = login("RaceCoordinator")
    open_replay(page)
    holds = {
        "Infinity": 60,
        "-Infinity": 60,
        "NaN": 60,
        "undefined": 60,
        "0": 60,
        "-1": 60,
        "-0.5": 60,
        "0.5": 15,
        "1": 15,
        "30": 30,
        "999.5": 1000,
        "1000": 1000,
        "1000.5": 60,
        "1001": 60,
        "90000": 60,
    }
    # The frames each ring's processor may hold, or the error it raised.
    buffers = """(rates) => {
      const Processor = MediaStreamTrackProcessor;
      const sizes = rates.map((rate) => {
        let size = null;
        window.MediaStreamTrackProcessor = function (init) {
          size = init.maxBufferSize;
          return new Processor(init);
        };
        const track = new MediaStreamTrackGenerator({kind: 'video'});
        track.getSettings = () => ({width: 320, height: 240, frameRate: rate});
        try {
          new CircularFrameBuffer(new MediaStream([track]), 6000, 15).release();
        } catch (error) {
          return error.name;
        }
        return size;
      });
      window.MediaStreamTrackProcessor = Processor;
      return sizes;
    }"""
    # one read: each ring is made and released in the call
    found = page.evaluate(f"({buffers})([{', '.join(holds)}])")
    assert dict(zip(holds, found, strict=True)) == holds


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize("rate", ["Infinity", "90000"])
def test_a_livestream_whose_rate_no_camera_has_records_and_replays(
    camera,  # noqa: F811
    login,
    keyed,  # noqa: F811
    rate,
):
    """Goal (#853): a livestream whose track says an infinite frame rate, as
    Chromium's once did, or 90000, records and shows a replay with no page
    error. The camera is set up before the page, so the page closes
    first."""
    fast_replays(keyed, replay_post_roll_ms=500)
    page = login("RaceCoordinator")
    errors = []
    page.on("pageerror", lambda error: errors.append(error.message))
    open_replay(page)
    page.evaluate(tracks_say(rate))
    choose_livestream(page)
    camera.start()
    # The page hides the waiting text in the task that makes the ring, so an
    # error of that task comes with it.
    page.locator("#waiting-for-remote").wait_for(state="hidden", timeout=20000)
    page.wait_for_timeout(500)
    assert errors == []
    shows_live(page)
    replay_plays(page)
    assert errors == []


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize("rate", ["Infinity", "90000"])
def test_a_rate_no_camera_has_is_none_where_no_frame_callback_measures_one(
    login, event, rate
):
    """#853: with no requestVideoFrameCallback the camera's rate is the one
    its track says, and an infinite one, or 90000, reads 0, as a track that
    says none does."""
    page = login("RaceCoordinator")
    page.add_init_script(
        "delete window.MediaStreamTrackProcessor;"
        "delete HTMLVideoElement.prototype.requestVideoFrameCallback;"
    )
    page.add_init_script(tracks_say(rate))
    page.goto("/replay/")
    page.wait_for_function("g_recorder !== null && g_recorder.frames_captured() > 0")
    page.get_by_role("button", name="Test this setting").click()
    expect(results(page).locator('[data-field="delivered"]')).to_have_text(
        "640 × 480, 0 fps (rate not measured)", timeout=30000
    )


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize("rate", ["Infinity", "undefined", "0", "90000"])
def test_the_camera_sends_video_when_its_track_gives_no_rate_a_camera_has(
    replay_and_camera,  # noqa: F811
    rate,
):
    """Goal (#853): the camera page caps its video as for the Frame rate
    picker's highest, 60 fps, when its track says an infinite frame rate,
    none, 0 or 90000, and the replay page's ring gets its frames."""
    bitrate = round(0.06 * 640 * 480 * 60)
    page, sender = replay_and_camera
    sender.evaluate(tracks_say(rate))
    page.get_by_label("Camera", exact=True).select_option("remote")
    page.get_by_label("Resolution").select_option("640x480")
    page.wait_for_function(
        "g_choice.deviceId == 'remote' && g_recorder !== null"
        " && g_recorder.frames_captured() > 0",
        timeout=20000,
    )
    sender.wait_for_function(
        """(want) => {
          const caps = [];
          g_client_manager.each_client((vc) => {
            for (const sender of vc.connection.getSenders()) {
              const {encodings, codecs} = sender.getParameters();
              const codec = codecs.length ? codecs[0].mimeType : null;
              encodings.forEach((e) => caps.push([codec, e.maxBitrate]));
            }
          });
          return JSON.stringify(caps) == JSON.stringify(want);
        }""",
        arg=[["video/VP9", bitrate]],
    )
    close_tab(page, sender)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize(("codec", "bits"), [("video/VP9", 0.06), ("video/VP8", 0.1)])
def test_the_camera_caps_each_usual_rate_at_its_bits_per_pixel(
    login, event, codec, bits
):
    """#853 changes no cap of a usual rate: each rate of the Frame rate
    picker, and 29.97, gives 0.06 bits per pixel per frame in VP9 and 0.1
    in VP8 (D160)."""
    page = login("RaceCoordinator")
    page.goto("/replay/camera/")
    # one read: a constant of the page's scripts
    rates = page.evaluate("REPLAY_FRAME_RATES")
    assert rates == [15, 20, 24, 25, 30, 50, 60]
    rates.append(29.97)
    # one read: the caps come from the call
    caps = page.evaluate(
        """async ([rates, codec]) => {
          const caps = [];
          for (const frameRate of rates) {
            const params = {encodings: [{}], codecs: [{mimeType: codec}]};
            await set_send_parameters({
              track: {getSettings: () => ({width: 1280, height: 720, frameRate})},
              getParameters: () => params,
              setParameters: async (p) => { caps.push(p.encodings[0].maxBitrate); },
            });
          }
          return caps;
        }""",
        [rates, codec],
    )
    assert caps == [round(bits * 1280 * 720 * rate) for rate in rates]
