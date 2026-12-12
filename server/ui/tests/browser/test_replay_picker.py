"""The replay page's camera picker before the browser names the cameras
(#743): the port waited for the camera permission prompt before it filled
the picker until #743.

`HOLD_THE_PROMPT` stands in for the prompt: until the test answers it, the
page sees the cameras as a page with no camera permission sees them, and
each `getUserMedia` call waits, as behind a prompt left open.

- With the prompt open, the picker lists Remote Camera and Livestream.
- A remembered Livestream plays with no camera asked for, and the page
  asks once the operator picks a local camera.
- A camera picked before it is named opens once the prompt is answered.
- A choice made while the prompt is open stays once it is answered, and
  the picker then shows the cameras' names.
- A remembered local camera still asks, and opens once the prompt is
  answered, with a devicechange before or after the answer's camera
  opens (#553).
- A refused prompt is asked no more, and a camera picked over a
  remembered Remote Camera or Livestream stays picked when it is refused.
"""

import re

import pytest
from playwright.sync_api import expect

from ui.tests.browser.test_replay import cameras, stream_info
from ui.tests.browser.test_replay_livestream import (  # noqa: F401
    HEIGHT,
    WAITING,
    WIDTH,
    camera,
    keyed,
    media,
    picker,
    shows_live,
    waiting,
)

# Until `__answerPrompt(answer)` runs, enumerateDevices answers one device of
# each kind with no id and no label, and each getUserMedia call waits;
# `__cameraRequests` counts the calls. `refuse` refuses each waiting call and
# names nothing. Any other answer names the cameras, lets the waiting calls
# go on, and with `before` fires a devicechange before those calls get their
# camera, with `after` once the first has. `__listsSinceAnswer` counts the
# enumerateDevices calls after the answer, and `__listedSinceAnswer` those
# that have answered, each in a task after its answer: by then the page has
# run every promise callback that answer started, so a read once it counts
# sees what the page made of that listing.
HOLD_THE_PROMPT = """(() => {
  const media = navigator.mediaDevices;
  const enumerate = media.enumerateDevices.bind(media);
  const open = media.getUserMedia.bind(media);
  let given = false;
  let allowed = false;
  let order = null;
  let settle;
  const answered = new Promise((resolve) => { settle = resolve; });
  window.__cameraRequests = 0;
  window.__listsSinceAnswer = 0;
  window.__listedSinceAnswer = 0;
  window.__answerPrompt = (answer) => {
    given = true;
    allowed = answer != 'refuse';
    order = answer;
    if (order == 'before') media.dispatchEvent(new Event('devicechange'));
    settle();
  };
  media.enumerateDevices = () => {
    const late = given;
    if (late) window.__listsSinceAnswer++;
    return enumerate().then((devices) => {
      if (late) setTimeout(() => { window.__listedSinceAnswer++; });
      if (allowed) return devices;
      const kinds = [...new Set(devices.map((d) => d.kind))];
      return kinds.map((kind) => ({kind, deviceId: '', label: '', groupId: ''}));
    });
  };
  media.getUserMedia = (constraints) => {
    window.__cameraRequests++;
    return answered.then(() => {
      if (!allowed) throw new DOMException('Permission denied', 'NotAllowedError');
      return open(constraints);
    }).then((stream) => {
      if (order == 'after') {
        order = null;
        setTimeout(() => media.dispatchEvent(new Event('devicechange')));
      }
      return stream;
    });
  };
})()"""

CAMERA_REQUESTS = "window.__cameraRequests"


def options(page):
    return picker(page).locator("option")


def hold_the_prompt(page):
    page.context.add_init_script(HOLD_THE_PROMPT)


def remember(page, choice: dict):
    page.evaluate(
        "(c) => localStorage.setItem('derbynet.replay.camera', JSON.stringify(c))",
        choice,
    )


def wait_until_saved(page, field: str, value):
    """Waits until the remembered choice's `field` is `value`."""
    page.wait_for_function(
        "([f, v]) => (JSON.parse(localStorage.getItem('derbynet.replay.camera'))"
        " || {})[f] === v",
        arg=[field, value],
    )


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_picker_offers_remote_camera_and_livestream_while_the_prompt_is_open(
    login,
    keyed,  # noqa: F811
    media,  # noqa: F811
):
    """Acceptance: in a context with no camera permission and the prompt
    left unanswered, the picker lists Remote Camera and Livestream within
    5 s, beside the camera the browser has not named yet.

    The 5 s bound is the ticket's. Its slack is 5 s less the time from the
    page's load to its first fill: with the first fill held 4.5 s the test
    still passes, and held 6 s it fails (the PR's H10 and H9)."""
    page = login("RaceCoordinator")
    page.context.clear_permissions()
    hold_the_prompt(page)
    page.goto("/replay/")
    expect(options(page)).to_have_text(
        ["Camera 1", "Remote Camera", "Livestream"], timeout=5000
    )
    # The prompt is open: the page asked for a camera.
    page.wait_for_function(f"{CAMERA_REQUESTS} == 1")


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_remembered_livestream_plays_with_no_camera_asked_for(
    camera,  # noqa: F811
    login,
    keyed,  # noqa: F811
):
    """Acceptance: with Livestream remembered, in a context with no camera
    permission, the livestream plays and the page makes no getUserMedia
    call. Scope: the page asks once the operator picks a local camera."""
    camera.start()
    page = login("RaceCoordinator")
    remember(
        page,
        {"deviceId": "livestream", "width": WIDTH, "height": HEIGHT, "frameRate": 30},
    )
    page.context.clear_permissions()
    hold_the_prompt(page)
    page.goto("/replay/")
    expect(picker(page)).to_have_value("livestream")
    shows_live(page)
    # one read: no call came while the livestream opened and played
    assert page.evaluate(CAMERA_REQUESTS) == 0

    picker(page).select_option(label="Camera 1")
    page.wait_for_function(f"{CAMERA_REQUESTS} == 1")


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_camera_picked_before_it_is_named_opens_once_the_prompt_is_answered(
    login, event
):
    """Scope: with Remote Camera remembered, no prompt shows until the
    operator picks a local camera. Picked before the browser names it, the
    camera asks, and once the prompt is answered the first camera opens and
    this browser remembers it."""
    page = login("RaceCoordinator")
    first, second = cameras(page)
    remember(page, {"deviceId": "remote"})
    hold_the_prompt(page)
    page.goto("/replay/")
    expect(waiting(page)).to_have_text("Waiting for remote camera to connect...")
    # one read: the Remote Camera opened with no camera asked for
    assert page.evaluate(CAMERA_REQUESTS) == 0

    picker(page).select_option(label="Camera 1")
    page.wait_for_function(f"{CAMERA_REQUESTS} == 1")
    page.evaluate("window.__answerPrompt('allow')")
    expect(picker(page).locator("option:checked")).to_have_text(first)
    expect(options(page)).to_have_text([first, second, "Remote Camera"])
    expect(stream_info(page)).to_have_text(re.compile(r"^\d+x\d+, \d+ fps$"))
    wait_until_saved(page, "label", first)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_choice_made_while_the_prompt_is_open_stays_once_it_is_answered(login, event):
    """Scope: once the prompt is answered the picker is filled again with
    the cameras' names, keeping the operator's choice: the Remote Camera
    picked while the prompt was open is remembered, and stays chosen."""
    page = login("RaceCoordinator")
    first, second = cameras(page)
    hold_the_prompt(page)
    page.goto("/replay/")
    expect(options(page)).to_have_text(["Camera 1", "Remote Camera"])
    picker(page).select_option("remote")
    expect(waiting(page)).to_have_text("Waiting for remote camera to connect...")
    wait_until_saved(page, "deviceId", "remote")

    page.evaluate("window.__answerPrompt('allow')")
    expect(options(page)).to_have_text([first, second, "Remote Camera"])
    expect(picker(page)).to_have_value("remote")
    expect(waiting(page)).to_have_text("Waiting for remote camera to connect...")


@pytest.mark.parametrize("devicechange", ["before", "after"])
@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_remembered_camera_asks_and_opens_once_the_prompt_is_answered(
    login, event, devicechange
):
    """Scope: a remembered local camera still asks, since its name is
    needed to find it. Remembered by its label under an id this session
    does not give it, it opens at its saved size once the prompt is
    answered. Risks: a devicechange as the answer names the cameras, before
    or after its camera opens, keeps that choice (#553)."""
    page = login("RaceCoordinator")
    first, second = cameras(page)
    remember(
        page,
        {"deviceId": "stale", "label": second, "width": 1280, "height": 720,
         "frameRate": 15},
    )  # fmt: skip
    hold_the_prompt(page)
    page.goto("/replay/")
    page.wait_for_function(f"{CAMERA_REQUESTS} == 1")
    expect(options(page)).to_have_text(["Camera 1", "Remote Camera"])

    page.evaluate("(order) => window.__answerPrompt(order)", devicechange)
    expect(stream_info(page)).to_have_text("1280x720, 15 fps")
    expect(picker(page).locator("option:checked")).to_have_text(second)
    expect(options(page)).to_have_text([first, second, "Remote Camera"])


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_refused_prompt_is_asked_no_more(login, event):
    """A refused prompt leaves the cameras unnamed, and the page lists them
    once more and asks for no camera again, as it did before #743."""
    page = login("RaceCoordinator")
    hold_the_prompt(page)
    page.goto("/replay/")
    page.wait_for_function(f"{CAMERA_REQUESTS} == 1")

    page.evaluate("window.__answerPrompt('refuse')")
    page.wait_for_function("window.__listedSinceAnswer >= 1")
    # one read: a second listing would start before the first counts
    found = page.evaluate(
        "[window.__listsSinceAnswer, window.__listedSinceAnswer,"
        " window.__cameraRequests]"
    )
    assert found == [1, 1, 1]
    expect(options(page)).to_have_text(["Camera 1", "Remote Camera"])


@pytest.mark.parametrize(
    "source, text",
    [
        pytest.param("remote", "Waiting for remote camera to connect...", id="remote"),
        pytest.param("livestream", WAITING, id="livestream"),
    ],
)
@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_camera_picked_over_a_remembered_source_stays_picked_when_refused(
    login,
    keyed,  # noqa: F811
    media,  # noqa: F811
    source,
    text,
):
    """Scope: the operator's choice is kept. With Remote Camera or
    Livestream remembered, the operator picks the camera the browser has
    not named, then refuses the prompt: the picker stays on that camera and
    no longer says it waits for the source it left (#743 review)."""
    page = login("RaceCoordinator")
    remember(page, {"deviceId": source})
    hold_the_prompt(page)
    page.goto("/replay/")
    expect(picker(page)).to_have_value(source)
    expect(waiting(page)).to_have_text(text)

    picker(page).select_option(label="Camera 1")
    page.wait_for_function(f"{CAMERA_REQUESTS} == 1")
    page.evaluate("window.__answerPrompt('refuse')")
    page.wait_for_function("window.__listedSinceAnswer >= 1")
    # one read: the page's refill lands before the listing counts
    assert page.evaluate(
        "[document.getElementById('device-picker').value,"
        " document.querySelector('#device-picker option:checked').textContent,"
        " window.__listedSinceAnswer]"
    ) == ["", "Camera 1", 1]
    expect(waiting(page)).to_be_hidden()
