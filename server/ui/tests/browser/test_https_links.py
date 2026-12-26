"""The link to https on the timer, replay and Remote Camera pages (#873), at
page addresses the live server has none of: an IPv6 address, a path in front,
and that of a proxy that ends HTTPS.
`test_plain_http_away_from_localhost_links_to_https`, in test_timer.py and
test_replay.py, opens the pages by a host name."""

import re

import pytest
from django.conf import settings as django_settings
from playwright.sync_api import expect

from ui.tests.browser.conftest import no_sideways_scroll

STATIC = django_settings.BASE_DIR / "ui" / "static"
IPV6 = "[2001:db8::1]"
PAGES = {
    # The page with its query, where its link is, and the link's path.
    "timer": ("/timer/no-serial/", "[data-not-secure]", "/timer.php"),
    "replay": ("/replay/?address=192.0.2.7", "#no-camera-warning", "/replay/"),
    "camera": ("/replay/camera/?debug", "#no-camera-warning", "/replay/camera/"),
}


def at(page, live_server, root: str, without: str | None = None) -> list[int]:
    """The live server's pages under `root` too, an address with or without a
    path, each request sent on with the host and the scheme a proxy there
    passes, and the context's session. `without` is a pattern to take out of
    each page; the list it returns gets the number taken out."""
    taken = []
    scheme, _, rest = root.partition("://")
    passed = {"host": rest.partition("/")[0], "x-forwarded-proto": scheme}

    def pass_on(route):
        url = route.request.url.replace(root, live_server.url, 1)
        headers = {**route.request.headers, **passed}
        answer = route.fetch(url=url, headers=headers)
        if without and route.request.resource_type == "document":
            body, count = re.subn(without, "", answer.text())
            taken.append(count)
            route.fulfill(response=answer, body=body)
        else:
            route.fulfill(response=answer)

    page.route(re.compile(re.escape(root) + "/"), pass_on)
    return taken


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
def test_the_link_keeps_the_path_the_server_is_under(
    settings, login, live_server, name
):
    """With DERBYNET_URL_PREFIX=/derbynet, as behind a proxy that strips it.
    Django's live server finds no static file under a path, so the test
    answers those from the folder. The address is longer than a phone's line,
    and breaks rather than widen the page."""
    settings.HTTPS_PORT = 8443
    path, place, linked = PAGES[name]
    page = login("RaceCoordinator")
    settings.FORCE_SCRIPT_NAME = "/derbynet"
    at(page, live_server, "http://derby.example.org/derbynet")

    def static_file(route):
        route.fulfill(path=STATIC / route.request.url.partition("/static/")[2])

    page.route(re.compile(r"^http://derby\.example\.org/.*static/"), static_file)
    page.goto(f"http://derby.example.org/derbynet{path}")
    expect(page.locator(place).get_by_role("link")).to_have_attribute(
        "href", f"https://derby.example.org:8443/derbynet{linked}"
    )
    no_sideways_scroll(page)


@pytest.mark.parametrize("name", ["replay", "camera"])
def test_the_picker_alone_still_links_to_https(settings, login, live_server, name):
    """After a return to an older server, its pages do not ask for
    https-link.js, and a browser may hold this server's
    video-device-picker.js. The page then warns as the older server's did, with
    no port, and its script goes on past the warning."""
    settings.HTTPS_PORT = 8443
    path, place, linked = PAGES[name]
    page = login("RaceCoordinator")
    tag = r'<script src="[^"]*/https-link\.js"[^>]*></script>'
    taken = at(page, live_server, f"http://{IPV6}:8088", without=tag)
    page.goto(f"http://{IPV6}:8088{path}")
    expect(page.locator(place).get_by_role("link")).to_have_attribute(
        "href", f"https://{IPV6}{linked}"
    )
    if name == "replay":
        expect(page.locator("#device-picker")).to_have_text("Remote Camera")
    assert taken == [1]


def test_a_tag_with_no_port_gives_a_link_with_none(settings, login, live_server):
    settings.HTTPS_PORT = 8443
    page = login("RaceCoordinator")
    port = r' data-https-port="8443"'
    taken = at(page, live_server, f"http://{IPV6}:8088", without=port)
    page.goto(f"http://{IPV6}:8088/timer/no-serial/")
    expect(page.locator("[data-not-secure] a")).to_have_attribute(
        "href", f"https://{IPV6}/timer.php"
    )
    assert taken == [1]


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
