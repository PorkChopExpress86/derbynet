"""The replay camera test (#664) in a browser, with Chromium's fake cameras
at 30 fps, as the owner's webcam gives at most.

- `recommend` names each check that fails alone, and an all-passing ladder
  gives its first setting.
- Find the best setting with a local camera fills the table, keeps one
  setting and remembers it; with the Remote Camera it shows the link's
  figures, and a later, smaller setting comes at its own size.
- The camera sends with `maintain-framerate` and 0.1 bits per pixel per
  frame, again when it reopens at a new size; a viewer that says bye, or
  whose connection fails, no longer counts toward the camera's size (D157).
- A second click, Proceed or a REPLAY stops a test, and the replay plays.
"""

import re

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import expect

from core.models import RaceSettings
from ui.tests.browser.conftest import assert_accessible, close_tab, shoot
from ui.tests.browser.test_replay import open_replay, saved_choice, stream_info

pytestmark = pytest.mark.chromium_only(
    reason="Chromium's fake camera at 30 fps (--use-fake-device-for-media-stream"
    "=fps=30); WebKit's mock cameras take no frame rate"
)

# The default fake camera gives at most 20 fps, so no setting of the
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


# ----- recommend -------------------------------------------------------------------

# A measurement of `setting` that passes every check at a 2 GB budget.
RECOMMEND = """(cases) => {
  const budget = 2e9;
  function passing(s) {
    return {width: s.width, height: s.height, frame_rate: s.frameRate,
            frame_rate_measured: true, ring_rate: s.frameRate, ring_bytes: budget,
            exposure_control: false,
            link: {bitrate: 1e6, frame_rate: s.frameRate, frames_dropped: 0,
                   frames_decoded: 1000, packets_lost: 0, packets_received: 1000,
                   round_trip_ms: 1, available_bitrate: null}};
  }
  const out = {};
  for (const [name, change] of Object.entries(cases)) {
    const results = CAMERA_LADDER.map((s) => ({setting: s, measurement: passing(s)}));
    new Function('m', 's', change)(results[0].measurement, results[0].setting);
    const found = recommend(results, budget);
    out[name] = {chosen: found.chosen, first: found.rows[0].failures};
  }
  out.budgets = [undefined, 2, 4, 8, 16].map(camera_budget_bytes);
  return out;
}"""


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_recommend_names_each_check_that_fails_alone(login, event):
    """The ticket's six cases each fail one check of the first setting, so
    the second is chosen; each has a near miss that passes."""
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
            "memory over": "m.ring_bytes = 2e9 + 1;",
            "loss at 1 percent": "m.link.packets_lost = 10;",
            "loss under 1 percent": "m.link.packets_lost = 9;",
            "dropped at 2 percent": "m.link.frames_dropped = 20;",
            "dropped under 2 percent": "m.link.frames_dropped = 19;",
            "no link": "m.link = null;",
        },
    )
    first = {"width": 1920, "height": 1080, "frameRate": 60}
    second = {"width": 1280, "height": 720, "frameRate": 60}
    failing = {
        "smaller size": "size",
        "rate under 90 percent": "frame rate",
        "ring under 90 percent": "ring rate",
        "memory over": "memory",
        "loss at 1 percent": "loss",
        "dropped at 2 percent": "dropped frames",
    }
    for name, check in failing.items():
        assert found[name] == {"chosen": second, "first": [check]}, name
    for name in [
        "all pass",
        "rate at 90 percent",
        "ring at 90 percent",
        "loss under 1 percent",
        "dropped under 2 percent",
        "no link",
    ]:
        assert found[name] == {"chosen": first, "first": []}, name
    # A quarter of the memory, at most 2 GB, and 1 GB unreported.
    assert found["budgets"] == [1e9, 5e8, 1e9, 2e9, 2e9]


# ----- a local camera --------------------------------------------------------------


def test_find_the_best_setting_keeps_a_setting_that_survives_a_reload(login, event):
    """The fake camera refuses 60 fps, so its capabilities skip both 60 fps
    settings. A 10 s clip (8 s skipback, 2 s post-roll) puts 1920x1080 at
    30 over the 2 GB budget (Chromium reports 32 GB of device memory here).
    1280x720 at 30 is kept when this machine records 90 percent of its
    rate; under a full suite's load it may not, and 640x480 is kept. Either
    way the kept setting is the first that passes, and the last row."""
    RaceSettings.objects.filter(event=event).update(
        replay_skipback_ms=8000, replay_post_roll_ms=2000
    )
    page = login("RaceCoordinator")
    open_replay(page)
    expect(stream_info(page)).to_have_text("640x480, 30 fps")
    find_button(page).click()

    kept_text = re.compile(
        r"^Kept (1280 × 720|640 × 480), 30 fps as the setting\. "
        r"This browser remembers it\.$"
    )
    expect(status(page)).to_have_text(kept_text, timeout=60000)
    width, height = map(int, kept_text.match(status(page).inner_text())[1].split(" × "))
    expect(row(page, "1920x1080@60")).to_have_attribute("data-result", "skipped")
    expect(row(page, "1280x720@60")).to_have_attribute("data-result", "skipped")
    big = row(page, "1920x1080@30")
    expect(big).to_have_attribute("data-result", "fail")
    expect(big.locator('[data-field="result"]')).to_contain_text(
        "The replay clip needs more memory than this station can spare."
    )
    tried = results(page).locator("tbody tr")
    kept = tried.last
    expect(kept).to_have_attribute("data-setting", f"{width}x{height}@30")
    expect(kept).to_have_attribute("data-result", "pass")
    expect(tried.nth(-2)).to_have_attribute("data-result", "fail")
    expect(kept.locator('[data-field="delivered"]')).to_have_text(
        re.compile(rf"^{width} × {height}, (2[7-9]|3\d) fps$")
    )
    # The ring's own figure, not the ticket's arithmetic.
    # one read: the test is done and the kept ring stays open
    memory = page.evaluate(
        "(g_recorder.full_bytes() / 1e9).toFixed(2) + ' GB for a 10 s clip'"
    )
    expect(kept.locator('[data-field="ring_bytes"]')).to_have_text(memory)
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
def test_test_this_setting_measures_the_open_camera_and_keeps_the_choice(login, event):
    page = login("RaceCoordinator")
    open_replay(page)
    before = saved_choice(page)
    page.get_by_role("button", name="Test this setting").click()
    expect(status(page)).to_have_text("This setting passed every check.", timeout=30000)
    expect(results(page).locator("tbody tr")).to_have_count(1)
    expect(row(page, "640x480@30")).to_have_attribute("data-result", "pass")
    assert saved_choice(page) == before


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
    # The click lands in the frame that sees the replay playing.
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


# ----- the remote camera -----------------------------------------------------------


# Chromium's fake camera ignores an ideal size and stays at 640x480 (a
# probe for #664 asked it for an ideal 1280x720 and got 640x480), where a
# real camera opens its nearest mode. The camera page asks for the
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


# The camera's track size and each viewer's video sender parameters.
CAMERA_SENDER = """() => {
          const preview = document.getElementById('preview');
          // Null while the camera reopens.
          if (!preview.srcObject) return null;
          const s = preview.srcObject.getVideoTracks()[0].getSettings();
          const senders = [];
          g_client_manager.each_client((vc) => {
            for (const sender of vc.connection.getSenders()) {
              if (!sender.track) continue;
              const p = sender.getParameters();
              const bitrates = p.encodings.map((e) => e.maxBitrate);
              senders.push([p.degradationPreference, bitrates]);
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


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_camera_sends_at_its_frame_rate_and_bitrate(replay_and_camera):
    """`maintain-framerate` and 0.1 bits per pixel per frame: 2764800 at
    1280x720 at 30; and once a viewer at 1280x720 has left (D157), the
    camera reopens at 640x480 for the one left, 921600."""
    page, camera = replay_and_camera
    choose_remote(page, "1280x720", "30")
    wait_for_sender(
        camera,
        {"size": [1280, 720, 30], "senders": [["maintain-framerate", [2764800]]]},
    )

    page.get_by_label("Resolution").select_option("640x480")
    wait_for_sender(
        camera, {"size": [640, 480, 30], "senders": [["maintain-framerate", [921600]]]}
    )
    expect(stream_info(page)).to_have_text("640x480", timeout=20000)
    close_tab(page, camera)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_viewer_whose_connection_fails_no_longer_counts(replay_and_camera):
    """D157: a viewer gone without a bye leaves when its connection fails."""
    page, camera = replay_and_camera
    choose_remote(page, "1280x720", "30")
    wait_for_sender(
        camera,
        {"size": [1280, 720, 30], "senders": [["maintain-framerate", [2764800]]]},
    )
    # one read: the camera's sender above already shows this viewer
    assert camera.evaluate("g_client_manager.ideal()")["width"] == 1280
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
    close_tab(page, camera)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_find_the_best_setting_with_the_remote_camera_shows_the_link(
    replay_and_camera,
):
    """The fake camera gives at most 30 fps, so 1920x1080 at 60 fails its
    rate. Each setting reconnects, and the camera reopens at it alone
    (D157), so a later, smaller setting comes at its own size. Which one
    depends on how fast this machine's software encoder runs: with
    `maintain-framerate` it gives up size to hold the rate."""
    page, camera = replay_and_camera
    choose_remote(page, "640x480", "30")
    find_button(page).click()
    expect(status(page)).to_have_text(re.compile(r"^(Kept|No setting)"), timeout=120000)
    expect(page.locator("#camera-test-remote-note")).to_be_visible()
    tried = results(page).locator("tbody tr")
    assert tried.count() >= 2
    for i in range(tried.count()):
        expect(tried.nth(i).locator('[data-field="bitrate"]')).to_have_text(
            re.compile(r"^(?!0\.0)\d+\.\d Mbps$")
        )
        expect(tried.nth(i).locator('[data-field="round_trip_ms"]')).to_have_text(
            re.compile(r"^\d+ ms$")
        )
    expect(row(page, "1920x1080@60")).to_have_attribute("data-result", "fail")
    # one read: the test is done, so its table no longer changes
    at_own_size = [
        setting
        for setting, delivered in tried.evaluate_all(
            "(rows) => rows.map((r) => [r.dataset.setting,"
            " r.querySelector('[data-field=delivered]').textContent])"
        )[1:]
        if delivered.startswith(setting.split("@")[0].replace("x", " × ") + ",")
    ]
    assert at_own_size, tried.all_inner_texts()
    shoot(page, "replay-camera-test-remote")
    close_tab(page, camera)
