"""A track that says a frame rate no camera has (#853): not above 0, not
finite, or over the page's FRAME_RATE_LIMIT. Each reader of a track's rate
takes it as none. `test_replay.py` has the replay page's own camera.

- The ring holds as many frames as for a track that says none.
- A livestream's track that says one records and replays.
- The camera test shows no rate where it can measure none.
- The camera page sends video, and caps each usual rate as before.
"""

import re

import pytest
from playwright.sync_api import expect

from ui.tests.browser.conftest import close_tab
from ui.tests.browser.test_replay import (
    cameras,
    fast_replays,
    open_replay,
    replay_plays,
    saved_choice,
    stream_info,
    track_settings,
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

FAKE_CAMERA = "--use-fake-device-for-media-stream=device-count=2"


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


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("width", "0"),
        ("width", "undefined"),
        ("width", "Infinity"),
        ("height", "0"),
        ("height", "undefined"),
        ("height", "Infinity"),
    ],
)
def test_the_camera_sends_video_when_its_track_gives_an_odd_size(
    replay_and_camera,  # noqa: F811
    field,
    value,
):
    """Acceptance (#889): with a width or height of 0, missing or infinite
    on the camera page's track, the camera sets no maxBitrate and the replay
    page's ring gets frames from the Remote Camera."""
    page, sender = replay_and_camera
    sender.evaluate(
        f"""(() => {{
          const real = MediaStreamTrack.prototype.getSettings;
          MediaStreamTrack.prototype.getSettings = function () {{
            return Object.assign({{}}, real.call(this), {{{field}: {value}}});
          }};
        }})()"""
    )
    page.get_by_label("Camera", exact=True).select_option("remote")
    page.get_by_label("Resolution").select_option("640x480")
    page.wait_for_function(
        "g_choice.deviceId == 'remote' && g_recorder !== null"
        " && g_recorder.frames_captured() > 0",
        timeout=20000,
    )
    sender.wait_for_function(
        """() => {
          const caps = [];
          g_client_manager.each_client((vc) => {
            for (const s of vc.connection.getSenders()) {
              for (const e of s.getParameters().encodings) caps.push(e.maxBitrate);
            }
          });
          return caps.length > 0 && caps.every((b) => b === undefined);
        }"""
    )
    close_tab(page, sender)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_60_fps_camera_whose_track_says_infinity_keeps_60_fps(login, event):
    """Acceptance (#889): with a 60 fps camera whose track says an infinite
    rate and 60 picked, the ring encodes at 60 fps (0.1 bits per pixel per
    frame), the picker shows 60 and the saved choice holds 60. After
    1280x720 is picked, the page still asks the camera for 60."""
    page = login("RaceCoordinator")
    open_replay(page)
    page.evaluate(tracks_say("Infinity"))
    page.get_by_label("Frame rate").select_option("60")
    expect(stream_info(page)).to_have_text(re.compile(r"^\d+x\d+, 60 fps$"))
    expect(page.get_by_label("Frame rate")).to_have_value("60")
    # one read: saved once the camera opened at 60 fps
    assert saved_choice(page)["frameRate"] == 60

    page.wait_for_function("g_recorder !== null && g_recorder.frames_captured() > 0")
    size = track_settings(page)
    # one read: the encoder is set once the ring kept a chunk
    assert page.evaluate("g_recorder.bitrate()") == round(
        0.1 * size["width"] * size["height"] * 60
    )

    page.evaluate(
        """() => {
          window._asked = [];
          const real = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
          navigator.mediaDevices.getUserMedia = (constraints) => {
            window._asked.push(constraints.video);
            return real(constraints);
          };
        }"""
    )
    page.get_by_label("Resolution").select_option("1280x720")
    expect(stream_info(page)).to_have_text("1280x720, 60 fps")
    # one read: recorded during the getUserMedia call above
    asked = page.evaluate("window._asked")
    assert len(asked) == 1
    assert asked[0]["frameRate"] == {"exact": 60}
    expect(page.get_by_label("Frame rate")).to_have_value("60")
    # one read: saved once the camera reopened at 1280x720
    assert saved_choice(page)["frameRate"] == 60


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize("max_rate", ["NaN", "null", "0", "-1"])
def test_the_frame_rate_picker_offers_usual_rates_when_max_is_not_positive(
    login, event, max_rate
):
    """Acceptance (#889): with a highest rate of NaN, null, 0 or -1 in the
    camera's capabilities, the Frame rate picker lists the usual rates."""
    page = login("RaceCoordinator")
    page.add_init_script(
        f"""(() => {{
          const real = MediaStreamTrack.prototype.getCapabilities;
          MediaStreamTrack.prototype.getCapabilities = function () {{
            const caps = real.call(this);
            return Object.assign({{}}, caps, {{
              frameRate: Object.assign({{}}, caps.frameRate, {{max: {max_rate}}}),
            }});
          }};
        }})()"""
    )
    open_replay(page)
    # one read: REPLAY_FRAME_RATES is a constant of the page's scripts
    usual = page.evaluate("REPLAY_FRAME_RATES")
    expect(page.locator("#frame-rate-picker option")).to_have_text(
        [f"{f} fps" for f in usual]
    )


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_frame_rate_choices_keeps_a_30_fps_cap_and_handles_missing_capabilities(
    login, event
):
    """Usual capabilities (#889): missing frameRate capabilities offer
    every usual rate, and a 30 fps cap stops at 30."""
    page = login("RaceCoordinator")
    open_replay(page)
    expect(page.get_by_label("Frame rate")).to_have_value("60")
    # one read: frame_rate_choices is a pure helper of the page's scripts
    got = page.evaluate(
        "[frame_rate_choices({}, 30),"
        " frame_rate_choices({frameRate: {min: 0, max: 30}}, 30)]"
    )
    assert got == [[15, 20, 24, 25, 30, 50, 60], [15, 20, 24, 25, 30]]


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_an_overconstrained_fallback_does_not_keep_the_ungranted_rate(login, event):
    """Fallback (#889): when an exact open fails and the camera falls back
    to its own settings while reporting an infinite frame rate, it does not
    claim the ungranted 60 fps."""
    page = login("RaceCoordinator")
    first, _ = cameras(page)
    page.add_init_script(tracks_say("Infinity"))
    page.evaluate(
        "(label) => localStorage.setItem('derbynet.replay.camera', JSON.stringify("
        "{deviceId: 'stale', label, width: 9999, height: 9999, frameRate: 60}))",
        first,
    )
    open_replay(page)
    expect(page.locator("#camera-error")).to_contain_text(
        "This camera cannot record at 9999 × 9999, 60 fps"
    )
    expect(stream_info(page)).to_have_text(re.compile(r"^\d+x\d+, 0 fps$"))
