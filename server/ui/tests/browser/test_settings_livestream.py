"""The settings page's livestream key in a browser (#736): Enter in the
key's box saves the typed key, the New key button makes a random one, and
each shows the address for the camera's app."""

import re

from playwright.sync_api import expect

from core.models import RaceSettings
from ui.tests.browser.conftest import assert_accessible, htmx_post, shoot
from ui.tests.browser.test_settings_ice_servers import open_replay_section


def key_box(page):
    return page.get_by_label("Livestream key")


def publish_url(page):
    return page.locator("#field-replay-livestream-key [data-publish-url]")


def test_enter_saves_the_typed_key_and_new_key_makes_another(settings, login, event):
    settings.LIVESTREAM_ADDRESS = "192.0.2.10"
    page = login("RaceCoordinator")
    section = open_replay_section(page)
    expect(key_box(page)).to_have_value("")
    expect(page.locator("#publish-replay-livestream-key")).to_have_text(
        "The livestream is off."
    )

    with htmx_post(page, "/settings/save/"):
        key_box(page).fill("gate-cam-k3y-0001")
        key_box(page).press("Enter")
    expect(publish_url(page)).to_have_text(
        "rtmp://192.0.2.10:1935/live/gate-cam-k3y-0001"
    )
    assert RaceSettings.for_event(event).replay_livestream_key == "gate-cam-k3y-0001"

    with htmx_post(page, "/settings/save/"):
        page.get_by_role("button", name="New key").click()
    expect(publish_url(page)).not_to_have_text(re.compile("gate-cam-k3y-0001"))
    key = RaceSettings.for_event(event).replay_livestream_key
    assert re.fullmatch(r"[a-km-np-z2-9]{20}", key), key
    expect(key_box(page)).to_have_value(key)
    expect(publish_url(page)).to_have_text(f"rtmp://192.0.2.10:1935/live/{key}")
    section.scroll_into_view_if_needed()
    page.locator("#field-replay-livestream-key").scroll_into_view_if_needed()
    assert shoot(page, "settings-replay-livestream-key", full_page=False).exists()
    assert_accessible(page)
