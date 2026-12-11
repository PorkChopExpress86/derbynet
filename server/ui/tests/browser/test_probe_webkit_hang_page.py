"""The no-app-code page of #702's probe (probe_webkit_hang.py), whose arms
#723's run compares: each gives its video's stream up holding the tracks
the probe's docstring names."""

import pytest

from ui.tests.browser.probe_webkit_hang import PAGE


@pytest.mark.sizes("desktop", reason="the probe's page has no layout")
@pytest.mark.parametrize(
    "arm, video, camera, same",
    [
        ("detach-first", "live", "live", True),
        ("stop-first", "ended", "ended", True),
        ("own-clone", "ended", "live", False),
    ],
)
def test_each_arm_gives_up_the_tracks_the_probe_names(page, arm, video, camera, same):
    """When the video gives its stream up, detach-first's holds the camera's
    live tracks, stop-first's the camera's stopped ones, and own-clone's
    stopped clones of the camera's live tracks."""
    body = PAGE % {"arm": arm, "reopen": 50}
    page.route(
        "**/probe-723",
        lambda route: route.fulfill(body=body, content_type="text/html"),
    )
    page.goto("/probe-723")
    page.wait_for_function("window.__n >= 1 || window.__err !== null")
    # one read: the latest give-up's record; every cycle of an arm records alike
    gave_up, err = page.evaluate("[window.__gave_up, window.__err]")

    assert err is None
    assert {state for _, state in gave_up["video"]} == {video}
    assert {state for _, state in gave_up["camera"]} == {camera}
    ids = [[track for track, _ in gave_up[held]] for held in ("video", "camera")]
    assert (ids[0] == ids[1]) is same


@pytest.mark.sizes("desktop", reason="the probe's page has no layout")
def test_an_arm_the_page_does_not_know_stops_it(page):
    """A misspelt PROBE_ARMS stops the page, where it would otherwise run as
    detach-first under another arm's name."""
    body = PAGE % {"arm": "own-clones", "reopen": 50}
    page.route(
        "**/probe-723",
        lambda route: route.fulfill(body=body, content_type="text/html"),
    )
    page.goto("/probe-723")
    page.wait_for_function("window.__n >= 1 || window.__err !== null")
    # one read: the loop ends at its error, so neither changes again
    assert page.evaluate("[window.__n, window.__err]") == [
        0,
        "Error: no arm own-clones",
    ]
