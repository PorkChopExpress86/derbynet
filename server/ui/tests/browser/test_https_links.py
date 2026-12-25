"""The link to https on the timer, replay and Remote Camera pages (#873), at
page addresses the live server has none of: an IPv6 address, and that of a
proxy that ends HTTPS. `test_plain_http_away_from_localhost_links_to_https`,
in test_timer.py and test_replay.py, opens the pages by a host name."""

import re

import pytest
from playwright.sync_api import expect

IPV6 = "[2001:db8::1]"
PAGES = {
    # The page with its query, where its link is, and the link's path.
    "timer": ("/timer/no-serial/", "[data-not-secure]", "/timer.php"),
    "replay": ("/replay/?address=192.0.2.7", "#no-camera-warning", "/replay/"),
    "camera": ("/replay/camera/?debug", "#no-camera-warning", "/replay/camera/"),
}


def at(page, live_server, origin: str) -> None:
    """The live server's pages at `origin` too, each request sent on with the
    host and the scheme a proxy there passes, and the context's session."""
    scheme, host = origin.split("://")
    passed = {"host": host, "x-forwarded-proto": scheme}

    def answer(route):
        url = route.request.url.replace(origin, live_server.url, 1)
        headers = {**route.request.headers, **passed}
        route.fulfill(response=route.fetch(url=url, headers=headers))

    page.route(re.compile(re.escape(origin) + "/"), answer)


@pytest.mark.parametrize("name", PAGES)
def test_the_link_keeps_an_ipv6_address_and_leaves_out_the_query(
    settings, login, live_server, name
):
    """An IPv6 address keeps its brackets, and the port and the query of the
    page stay out, as in PHP's links (replay.php:245, camera.php:66)."""
    settings.HTTPS_PORT = 8443
    path, place, linked = PAGES[name]
    page = login("RaceCoordinator")
    at(page, live_server, f"http://{IPV6}:8088")
    page.goto(f"http://{IPV6}:8088{path}")
    link = page.locator(place).get_by_role("link")
    expect(link).to_have_attribute("href", f"https://{IPV6}:8443{linked}")
    expect(link).to_have_text(f"https://{IPV6}:8443{linked}")


@pytest.mark.parametrize("name", PAGES)
def test_a_page_over_https_has_no_link(settings, login, live_server, name):
    """Behind a proxy that ends HTTPS by itself, the port Compose publishes
    is not the page's. The replay pages have no camera here, so their warning
    shows, without a link."""
    settings.HTTPS_PORT = 8443
    path, place, _ = PAGES[name]
    page = login("RaceCoordinator")
    page.add_init_script("delete Navigator.prototype.mediaDevices")
    at(page, live_server, "https://derby.example.org")
    page.goto(f"https://derby.example.org{path}")
    if name == "timer":
        # Alpine takes x-cloak away, and only then says what shows.
        expect(page.locator(f"{place}:not([x-cloak])")).to_have_count(1)
        expect(page.locator(place)).to_be_hidden()
    else:
        expect(page.locator(place)).to_be_visible()
        expect(page.locator(place).get_by_role("link")).to_have_count(0)
