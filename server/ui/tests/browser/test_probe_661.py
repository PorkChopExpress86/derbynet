"""#661 probe: is the camera's after-the-stop POST swallowed by the
barrier's STOP_SENDING, which replaces window.fetch? Not committed."""

import re

import pytest
from playwright.sync_api import expect

from ui.tests.browser.conftest import close_tab
from ui.tests.browser.tab_closing import after_the_stop, at_the_server
from ui.tests.browser.test_replay import is_a_post_to_action_php

# The test's hook, which logs whether fetch was already STOP_SENDING's stub
# when the post ran.
LOGGED = """() => {
  console.log('probe661 stubbed=' + String(window.fetch).includes('new Promise'));
  const post = () => post_action({action: 'message.send', message: {
      recipient: 'viewer-409', type: 'ice-candidate', from: 'camera-replay'}})
    .catch(() => {})
    .then(post);
  post();
}"""

# The late order forced: the hook waits, task by task, until STOP_SENDING
# has replaced window.fetch, then posts.
LATE = """() => {
  const wait = () => {
    if (!String(window.fetch).includes('new Promise')) {
      const channel = new MessageChannel();
      channel.port1.onmessage = wait;
      channel.port2.postMessage(null);
      return;
    }
    console.log('probe661 stubbed=true');
    post_action({action: 'message.send', message: {
      recipient: 'viewer-409', type: 'ice-candidate', from: 'camera-replay'}})
      .catch(() => {});
  };
  wait();
}"""


@pytest.mark.sizes("desktop", reason="probe")
@pytest.mark.parametrize("script", ["logged", "late"])
def test_probe(login, event, script):
    page = login("RaceCoordinator")
    camera = page.context.new_page()
    camera.goto("/replay/camera/")
    expect(camera.locator("[data-stream-size]")).to_have_text(re.compile(r" × "))
    sent, logged = [], []
    camera.on("request", lambda r: sent.append(r.post_data or ""))
    camera.on("console", lambda m: m.text.startswith("probe661") and logged.append(m.text))
    after_the_stop(camera, LOGGED if script == "logged" else LATE)
    with at_the_server(is_a_post_to_action_php) as server:
        close_tab(page, camera)
        assert server.after_close(page) == (0, 0)
    viewer = [body for body in sent if "viewer-409" in body]
    if not (server.started and viewer):
        raise RuntimeError(
            f"probe661 FAIL started={server.started} viewer={len(viewer)} logged={logged}"
        )
    raise RuntimeError(f"probe661 PASS started={server.started} viewer={len(viewer)} logged={logged}")
