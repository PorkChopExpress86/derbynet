"""The kiosk pages listen to `/events` (#818, #820): a notice makes a page
poll at once, so three kiosks switch scene together (D21, ADR-15), and with
the stream blocked its polls go on as before.

Two tests time a scene switch, with the test's clock. The others pause the
page's before it loads, so none of the page's timers runs and only a notice,
or the reply to an earlier poll, can have sent a request. Most hear the live
server's stream; a stand-in stream (`answer_the_stream`) says what the server
says only in a rare case, such as the same token twice."""

import json
import time
from collections import Counter
from datetime import datetime
from urllib.parse import parse_qs, urlparse

import pytest
from django.utils import timezone
from playwright.sync_api import expect

from core.models import RaceSettings
from core.services import KIOSK_NAMES
from kiosks import stream_limits
from kiosks.models import Kiosk, Scene
from kiosks.services import assign, request_reload
from racing.services import heats
from roster.models import Racer
from roster.services.racers import pass_racer
from ui.tests.browser.helpers import pause_clock_at, post_message, wait_until
from ui.tests.browser.test_kiosk_pages import ADDRESS, day, open_kiosk  # noqa: F401
from ui.tests.race import run_heat
from ui.tests.roles import PASSWORDS

pytestmark = pytest.mark.sizes("desktop", reason="a kiosk is a TV")

PAUSED_AT = datetime(2026, 12, 25, 12, 0, 0)
EVENTS = "**/events?*"
CHECK_IN = "/kiosk/check-in/"
KIOSK_POLL = "query=poll.kiosk&"
# How long a test watches for a request that must not come. It is a window,
# not a deadline: a longer wait sees more, never less.
WATCH_MS = 500


# ----- a scene reaches every kiosk -----

# The owner's bound (D21).
TOGETHER_MS = 1000
POLL_MS = 5000
MARGIN_MS = 2000

# Tell the test each page the kiosk draws, once its document is parsed.
SAY_SHOWN = """addEventListener('DOMContentLoaded', () =>
  window.sayShown(document.body.dataset.page));"""

# Put the 5 s kiosk poll an hour away, and count it.
STRETCH_THE_KIOSK_POLL = """(() => {
  window.stretched = 0;
  const every = window.setInterval;
  window.setInterval = (fn, ms, ...rest) => {
    if (ms !== 5000) return every(fn, ms, ...rest);
    window.stretched += 1;
    return every(fn, 3600000, ...rest);
  };
})();"""

# Whether the page has the reply of a kiosk poll. A reload starts afresh.
FIRST_POLL_ANSWERED = """() => performance.getEntriesByType('resource')
  .some((e) => e.name.includes('query=poll.kiosk'))"""

# Every notice the page hears, as "<topic> <token>", in `window.heard`. The
# listeners are added as the stream is made, so once a read in a later task
# finds a notice there, the page's own listener has run too.
HEAR = """(() => {
  window.heard = [];
  window.EventSource = class extends window.EventSource {
    constructor(...args) {
      super(...args);
      for (const topic of ['kiosk', 'race']) {
        this.addEventListener(topic, (e) => window.heard.push(`${topic} ${e.data}`));
      }
    }
  };
})();"""


@pytest.fixture
def coordinator(playwright, live_server, event):
    """`coordinator(action=..., ...)` posts to action.php as the race
    coordinator, from no kiosk's browser."""
    client = playwright.request.new_context(base_url=live_server.url)

    def post(**form):
        reply = client.post("/action.php", form=form)
        assert reply.ok and "success" in reply.text(), reply.text()

    role = "RaceCoordinator"
    post(action="role.login", name=role, password=PASSWORDS[role])
    yield post
    client.dispose()


@pytest.fixture
def three_kiosks(page, event, day, coordinator):  # noqa: F811
    """`three_kiosks()` opens Main, Aux1 and Aux2, each in a tab of its own,
    on the Racing scene, and returns `switch(scene)`: it applies the scene
    and gives the ms each kiosk took to show its new page, counted from the
    moment the test sends the scene to the moment it hears that the page's
    document is parsed."""
    shown = {}

    def pages(scene):
        rows = Scene.objects.get(event=event, name=scene).kiosks
        return dict(rows.values_list("kiosk_name", "page"))

    def switch(scene, timeout_ms=30_000):
        expected = pages(scene)
        assert len(set(expected.values())) == len(KIOSK_NAMES)
        shown.clear()
        sent = time.monotonic()
        coordinator(action="scene.apply", name=scene)
        while len(shown) < len(KIOSK_NAMES):
            assert time.monotonic() - sent < timeout_ms / 1000, shown
            page.wait_for_timeout(10)
        assert {name: key for name, (key, _) in shown.items()} == expected
        return {name: round((at - sent) * 1000) for name, (_, at) in shown.items()}

    def open_them():
        tabs = {}

        def say_shown(source, key):
            for name, tab in tabs.items():
                if tab == source["page"]:
                    shown[name] = (key, time.monotonic())

        page.context.expose_binding("sayShown", say_shown)
        page.context.add_init_script(SAY_SHOWN)
        coordinator(action="scene.apply", name="Racing")
        for name, key in pages("Racing").items():
            address = f"kiosk-{name}"
            Kiosk.objects.create(
                event=event,
                address=address,
                name=name,
                page=key,
                last_contact=timezone.now(),
            )
            tabs[name] = page.context.new_page() if tabs else page
            tabs[name].goto(f"/kiosk.php?address={address}")
            expect(tabs[name].locator("body")).to_have_attribute("data-page", key)
        assert set(tabs) == set(KIOSK_NAMES)
        return switch

    return open_them


def test_three_kiosks_switch_scene_together_within_1_s(page, three_kiosks):
    """D21's bound, for Main, Aux1 and Aux2 as the race coordinator applies a
    scene. The 5 s kiosk poll of each is an hour away, so only the notice can
    bring it. The bound is counted from the moment the test sends
    `scene.apply`; the server hands a change on within 0.2 s
    (`READ_SECONDS`), so the poll, the reload and the new page have
    1000 - 200 = 800 ms.

    A busy computer can miss it, so the test switches up to three times and
    passes at the first switch that all three kiosks make in time. A page
    that is always late fails. One that is late now and then does not: only
    the delays printed here show that."""
    from kiosks.stream_limits import READ_SECONDS

    assert READ_SECONDS == 0.2
    page.context.add_init_script(STRETCH_THE_KIOSK_POLL)
    switch = three_kiosks()

    tries = []
    for scene in ("Check-In", "Racing", "Check-In"):
        for tab in page.context.pages:
            # The first token each page hears sends a kiosk poll, which could
            # bring the scene too, were it still out.
            tab.wait_for_function(FIRST_POLL_ANSWERED)
            # one read: the page starts its kiosk poll as it is parsed.
            assert tab.evaluate("stretched") == 1
        tries.append(switch(scene))
        if max(tries[-1].values()) < TOGETHER_MS:
            break

    print(f"{page.context.browser.browser_type.name}, by a notice, ms: {tries}")
    assert max(tries[-1].values()) < TOGETHER_MS, tries


def test_three_kiosks_with_the_stream_blocked_switch_within_one_poll(
    page, page_errors, three_kiosks
):
    """With every request for `/events` refused, the 5 s kiosk poll alone
    brings the scene to each kiosk. The slack is MARGIN_MS = 2000 ms, for the
    poll's reply, the reload and the new page."""
    page_errors.allow(r"^request failed: \S+/events\?\S+ ")
    page_errors.allow(r"^console: Failed to load resource: net::ERR_FAILED$")
    page_errors.allow(r"^console: event stream ended: \S+/events\?")
    page.context.route(EVENTS, lambda route: route.abort())
    switch = three_kiosks()

    took = switch("Check-In")

    print(f"{page.context.browser.browser_type.name}, by a poll, ms: {took}")
    assert max(took.values()) < POLL_MS + MARGIN_MS, took


# ----- what a notice makes a page fetch -----


def asked(page, path) -> list[str]:
    """The URL of each request the page sends from now on whose URL holds
    `path`."""
    urls = []
    page.on("request", lambda r: path in r.url and urls.append(r.url))
    return urls


def exactly(page, urls, count):
    """`urls` comes to `count` requests, and to no more while the test
    watches."""
    wait_until(page, lambda: len(urls) >= count, f"{count} requests")
    page.wait_for_timeout(WATCH_MS)
    assert len(urls) == count, urls


def notices(*said) -> dict:
    """What `route.fulfill` takes for a stream that says `said`, one
    "<topic> <token>" each, and ends. The browser asks again 100 ms later."""
    events = [line.split(" ", 1) for line in said]
    body = "".join(f"event: {topic}\ndata: {data}\n\n" for topic, data in events)
    return {"content_type": "text/event-stream", "body": f"retry: 100\n\n{body}"}


@pytest.fixture
def answer_the_stream(page, page_errors):
    """`answer_the_stream(*answers)` answers the page's requests for
    `/events` with `answers` in turn, each `route.fulfill`'s arguments, and
    never the ones after. It returns the URL of each, as they come."""
    page_errors.allow(r"^console: event stream ended: \S+/events\?")

    def start(*answers):
        urls = []

        def answer(route):
            urls.append(route.request.url)
            if len(urls) <= len(answers):
                route.fulfill(**answers[len(urls) - 1])

        page.route(EVENTS, answer)
        return urls

    return start


@pytest.fixture
def paused(page):
    """The page's clock stands still from before its load, so none of its
    timers runs until a test runs the clock."""
    pause_clock_at(page, PAUSED_AT)
    page.add_init_script(HEAR)


def heard(page, topic) -> int:
    # one read: the callers poll it, and a notice is never taken out.
    return page.evaluate(
        "topic => heard.filter((notice) => notice.startsWith(topic + ' ')).length",
        topic,
    )


@pytest.fixture
def change(page, event, day):  # noqa: F811
    """`change()` turns one more racer's inspection back, which the check-in
    list shows and the `race` topic tells, and returns once the page has
    heard it."""
    waiting = iter(Racer.objects.filter(event=event).order_by("car_number"))

    def turn_back():
        before = heard(page, "race")
        racer = next(waiting)
        pass_racer(racer, False)
        wait_until(page, lambda: heard(page, "race") > before, "the notice")
        return f"{racer.last_name}, {racer.first_name}"

    return turn_back


class Held:
    """Holds the page's next request for `path`, with the reply the server
    gave as it was sent, until `release()`."""

    def __init__(self, page, path):
        self._page = page
        self._route = self._reply = None
        page.route(lambda url: path in url, self._handle)

    def _handle(self, route):
        if self._route is not None:
            route.continue_()
            return
        self._route = route
        self._reply = route.fetch()

    def wait(self):
        wait_until(self._page, lambda: self._reply is not None, "the held reply")

    def release(self):
        self._route.fulfill(response=self._reply)

    def fail(self):
        self._route.fulfill(status=502, body="Bad Gateway")


@pytest.mark.usefixtures("paused")
@pytest.mark.parametrize(
    "url, topics",
    [
        ("/kiosk.php?address=tv", "kiosk,race"),
        ("/kiosk.php?page=kiosks/ondeck.kiosk", "race"),
        ("/ondeck/", "race"),
    ],
    ids=["a-kiosk", "a-preview", "standalone"],
)
def test_a_page_opens_one_stream_of_what_it_polls_for(page, event, day, url, topics):  # noqa: F811
    """A page with no address has no kiosk poll for a `kiosk` notice to
    run."""
    streams = asked(page, "/events")
    page.goto(url)

    exactly(page, streams, 1)

    assert streams[0].endswith(f"/events?topics={topics}")


@pytest.mark.usefixtures("paused")
@pytest.mark.parametrize(
    "topic, runs, leaves",
    [("kiosk", KIOSK_POLL, CHECK_IN), ("race", CHECK_IN, KIOSK_POLL)],
    ids=["kiosk", "race"],
)
def test_a_notice_runs_its_own_polls_alone(
    page,
    event,
    day,  # noqa: F811
    answer_the_stream,
    topic,
    runs,
    leaves,
):
    """The first token a page hears counts as a change, so nothing written
    between its render and its connection is missed: a `kiosk` one runs the
    kiosk poll, and a `race` one the content poll."""
    ran, left = asked(page, runs), asked(page, leaves)
    streams = answer_the_stream(notices(f"{topic} 1:1"))
    open_kiosk(page, event, "kiosks/please-check-in.kiosk")

    # The browser asks for the next stream once it has given the page this one.
    wait_until(page, lambda: len(streams) == 2, "the second stream")
    exactly(page, ran, 1)

    assert left == []


@pytest.mark.usefixtures("paused")
@pytest.mark.parametrize(
    "said, polls",
    [
        (["race 1:9", "race 1:9"], 1),
        (["race 1:9", "race 1:2"], 2),
        (["race 2:1", "race 1:9"], 2),
    ],
    ids=["the-same", "a-reset", "an-older-event"],
)
def test_a_token_that_differs_is_a_change_larger_or_not(
    page,
    event,
    day,  # noqa: F811
    answer_the_stream,
    said,
    polls,
):
    content = asked(page, CHECK_IN)
    answer_the_stream(notices(*said))
    open_kiosk(page, event, "kiosks/please-check-in.kiosk")

    exactly(page, content, polls)


@pytest.mark.usefixtures("no_stream")
def test_a_page_with_no_event_source_raises_no_error(page, event, day):  # noqa: F811
    """In a browser that has none, it only polls
    (`test_a_scene_reaches_the_kiosk_within_one_poll_with_no_stream`)."""
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    open_kiosk(page, event, "kiosks/please-check-in.kiosk")

    # one read: the page's scripts ran before its load event.
    assert page.evaluate("typeof window.EventSource") == "undefined"
    assert errors == []


# ----- a notice while a poll is out -----


@pytest.mark.usefixtures("paused")
def test_a_notice_while_a_reply_is_out_brings_one_more_request(
    page,
    event,
    day,  # noqa: F811
    change,
):
    """The check-in list's own poll is 30 s away, and never comes on the
    paused clock. A reply read before a change is on its way as the notices
    of two more changes come. Once the page has it, it asks once more, not
    twice, and shows both."""
    content = asked(page, CHECK_IN)
    open_kiosk(page, event, "kiosks/please-check-in.kiosk")
    # The stream's first token sends a poll, which is answered first.
    exactly(page, content, 1)
    held = Held(page, CHECK_IN)
    names = [change()]
    held.wait()
    names += [change(), change()]
    exactly(page, content, 2)

    held.release()

    expect(page.locator("[data-wanted] li")).to_have_text(names)
    exactly(page, content, 3)


@pytest.mark.usefixtures("paused")
def test_a_poll_that_fails_as_a_notice_waits_runs_once_more_too(
    page,
    page_errors,
    event,
    day,  # noqa: F811
    change,
):
    page_errors.allow(r"^console: Failed to load resource: .* status of 502 ")
    content = asked(page, CHECK_IN)
    open_kiosk(page, event, "kiosks/please-check-in.kiosk")
    exactly(page, content, 1)
    held = Held(page, CHECK_IN)
    names = [change()]
    held.wait()
    names.append(change())
    exactly(page, content, 2)

    held.fail()

    expect(page.locator("[data-wanted] li")).to_have_text(names)
    exactly(page, content, 3)


@pytest.mark.usefixtures("paused")
def test_a_poll_that_waits_after_each_reply_runs_once_more_too(
    page,
    event,
    day,  # noqa: F811
):
    """On deck asks 1 s after each reply, which never comes on the paused
    clock, where the check-in list asks on a timer of its own."""
    content = asked(page, "values=ondeck")
    open_kiosk(page, event, "kiosks/ondeck.kiosk")
    # The page's first poll, and the one its first token brings.
    exactly(page, content, 2)
    held = Held(page, "values=ondeck")
    for heat in (2, 3):
        before = heard(page, "race")
        heats.select_heat(event, round_id=day["Lions"].pk, heat=heat, now_racing=True)
        wait_until(page, lambda n=before: heard(page, "race") > n, "the notice")
        held.wait()
    exactly(page, content, 3)

    held.release()

    expect(page.locator('tr.k-current[data-heat$="_3"]')).to_have_count(1)
    exactly(page, content, 4)


@pytest.fixture
def say(event):
    """`say(title)` gives the kiosk's QR code page another title."""
    return lambda title: assign(
        event, ADDRESS, params=json.dumps({"title": title, "content": "a"})
    )


@pytest.mark.usefixtures("paused")
def test_a_kiosk_reply_that_a_newer_one_overtook_changes_nothing(page, event, say):
    """A notice asks beside a kiosk poll that is still out, so the reply read
    first can come last. The page goes on taking the ones after."""
    kiosk = asked(page, KIOSK_POLL)
    title = page.locator("[data-qr-title]")
    open_kiosk(page, event, "kiosks/qrcode.kiosk", '{"title":"One","content":"a"}')
    exactly(page, kiosk, 1)
    page.evaluate("window.old = true")
    held = Held(page, KIOSK_POLL)
    say("Two")
    held.wait()
    say("Three")
    expect(title).to_have_text("Three")

    held.release()

    page.wait_for_timeout(WATCH_MS)
    expect(title).to_have_text("Three")
    # one read: the older reply has been in for WATCH_MS.
    assert page.evaluate("window.old"), "the older reply reloaded the page"
    say("Four")
    expect(title).to_have_text("Four")


@pytest.mark.usefixtures("paused")
def test_an_overtaken_kiosk_reply_still_reloads_the_page(page, event, say):
    """The server says `reload` in one reply alone, so the newer reply that
    came first does not have it."""
    kiosk = asked(page, KIOSK_POLL)
    open_kiosk(page, event, "kiosks/qrcode.kiosk", '{"title":"One","content":"a"}')
    exactly(page, kiosk, 1)
    page.evaluate("window.old = true")
    held = Held(page, KIOSK_POLL)
    request_reload(event, ADDRESS)
    held.wait()
    say("Two")
    expect(page.locator("[data-qr-title]")).to_have_text("Two")
    # one read: the newer reply is handled, and did not reload the page.
    assert page.evaluate("window.old")

    held.release()

    page.wait_for_function("!window.old")


# ----- the check-in list, which used to refresh every 30 s alone -----

# Each animation the page starts, as "<its name> <the text it moves>".
ANIMATED = """window.animated = [];
addEventListener('animationstart', (e) =>
  animated.push(`${e.animationName} ${e.target.textContent}`), true);"""


@pytest.mark.usefixtures("paused")
@pytest.mark.parametrize("waiting", [2, 0], ids=["two-to-come", "all-in"])
def test_a_notice_that_changes_no_name_leaves_the_check_in_page_alone(
    page,
    event,
    day,  # noqa: F811
    waiting,
):
    """A race sends one for each heat. What the page showed fades in once, as
    it loads, and is not drawn again."""
    late = Racer.objects.filter(event=event).order_by("car_number")[:waiting]
    for racer in late:
        pass_racer(racer, False)
    fades = [f"k-fade {r.last_name}, {r.first_name}" for r in late]
    content = asked(page, CHECK_IN)
    page.add_init_script(ANIMATED)
    open_kiosk(page, event, "kiosks/please-check-in.kiosk")
    exactly(page, content, 1)
    page.evaluate(
        "() => { window.drawn ="
        " document.querySelector('[data-check-in] li, [data-all-in]'); }"
    )

    for heat in (2, 3):
        heats.select_heat(event, round_id=day["Lions"].pk, heat=heat, now_racing=True)
        exactly(page, content, heat)

    # one read: the last reply has been in for WATCH_MS.
    assert page.evaluate("drawn.isConnected")
    # one read: as above, and it lists every animation from the load on.
    assert page.evaluate("animated") == (fades or ["k-rise "])


@pytest.mark.usefixtures("paused")
def test_only_a_name_new_to_the_check_in_list_fades_in(page, event, day, change):  # noqa: F811
    page.add_init_script(ANIMATED)
    names = page.locator("[data-wanted] li")
    open_kiosk(page, event, "kiosks/please-check-in.kiosk")
    first, second = change(), change()
    expect(names).to_have_text([first, second])

    third = change()
    expect(names).to_have_text([first, second, third])
    pass_racer(Racer.objects.filter(event=event).order_by("car_number")[0], True)
    expect(names).to_have_text([second, third])

    page.wait_for_timeout(WATCH_MS)
    # one read: every animation the page started.
    faded = [each for each in page.evaluate("animated") if "k-fade" in each]
    assert faded == [f"k-fade {name}" for name in (first, second, third)]


# ----- a replay -----

NOW_RACING_POLL = "query=poll&"


@pytest.mark.usefixtures("paused")
def test_a_notice_in_a_replay_brings_no_poll_until_it_ends(page, event, day, change):  # noqa: F811
    """Now racing holds its polls through a replay (D137): the one a notice
    asks for, and the one more that a notice asks for while a reply is out.
    It asks again at once when the replay ends (#829)."""
    content = asked(page, NOW_RACING_POLL)
    open_kiosk(page, event, "kiosks/now-racing.kiosk")
    exactly(page, content, 2)
    held = Held(page, NOW_RACING_POLL)
    change()
    held.wait()
    post_message(page, "replay-started")
    change()
    held.release()
    exactly(page, content, 3)
    change()
    exactly(page, content, 3)

    post_message(page, "replay-ended")

    exactly(page, content, 4)


@pytest.mark.usefixtures("paused")
def test_a_notice_in_a_replay_still_reaches_the_other_pages(page, event, day, change):  # noqa: F811
    """Only now racing reads `replay-started` (D140)."""
    content = asked(page, CHECK_IN)
    open_kiosk(page, event, "kiosks/please-check-in.kiosk")
    exactly(page, content, 1)
    post_message(page, "replay-started")

    change()

    exactly(page, content, 2)


# ----- the slideshow -----


@pytest.mark.usefixtures("paused")
def test_a_slideshow_keeps_its_slide_through_three_notices(page, event, day, change):  # noqa: F811
    """Each poll of the slideshow shows the next slide, so its own 10 s timer
    alone runs it, and the nudge."""
    slides = asked(page, "query=slide.next")
    open_kiosk(page, event, "kiosks/slideshow.kiosk")
    wait_until(page, lambda: heard(page, "race") == 1, "the first token")
    for _ in range(3):
        change()
    assert heard(page, "race") == 4

    exactly(page, slides, 0)
    expect(page.locator(".k-slide img")).to_have_attribute("src", "/slide.php/title")

    page.evaluate("kioskNudge()")
    exactly(page, slides, 1)


# ----- a stream that ends -----


@pytest.mark.usefixtures("paused")
def test_a_stream_the_browser_reopens_brings_one_poll_of_each(
    page,
    event,
    day,  # noqa: F811
    answer_the_stream,
):
    """A stream that dropped comes back by itself, with the tokens it had:
    a change made in between brought no notice, so the page asks whatever
    they say (ADR-15). The page opens none of its own beside it, not even
    once 10 s have gone by."""
    kiosk, content = asked(page, KIOSK_POLL), asked(page, CHECK_IN)
    same = notices("kiosk 1:4", "race 1:9")
    streams = answer_the_stream(same, same)
    open_kiosk(page, event, "kiosks/please-check-in.kiosk")

    wait_until(page, lambda: len(streams) == 3, "the third stream")

    exactly(page, content, 2)
    exactly(page, kiosk, 2)

    page.clock.run_for(10_000)
    exactly(page, streams, 3)


@pytest.mark.usefixtures("paused")
@pytest.mark.parametrize("random, after_ms", [(0, 5000), (0.5, 7500), (0.9998, 9999)])
def test_a_stream_that_ended_for_good_is_opened_again_5_to_10_s_later(
    page,
    page_errors,
    event,
    day,  # noqa: F811
    answer_the_stream,
    random,
    after_ms,
):
    """The browser gives up on a 204, as the server answers where it cannot
    stream. The page opens a new stream 5 s later and up to 5 s more, by
    `Math.random()`, and asks once, though no token changed. Its own content
    poll is 30 s away. Its lost-contact banner stays hidden."""
    page_errors.allow(r"^console: event stream refused: \S+/events\?")
    # WebKit's failure of the same request.
    page_errors.allow(r"^request failed: \S+/events\?\S+ net::ERR_ABORTED$")
    page.add_init_script(f"Math.random = () => {random}")
    content = asked(page, CHECK_IN)
    said = notices("race 1:9")
    streams = answer_the_stream(said, {"status": 204}, said)
    open_kiosk(page, event, "kiosks/please-check-in.kiosk")
    exactly(page, streams, 2)
    exactly(page, content, 1)
    # Now, since a poll's reply hides the banner again.
    expect(page.locator("#ajax-failure")).to_be_hidden()

    page.clock.run_for(after_ms - 1)
    exactly(page, streams, 2)
    page.clock.run_for(1)

    exactly(page, content, 2)


# ----- stretched content polls while the stream is open (#829) -----

STRETCH_MS = 15_000
HEAT_WITHIN_MS = 1000
OWN_POLL_MS = 500
LINGER_MS = 2000
COUNT_WINDOW_MS = 20_000

RECORD_TIMEOUTS = """(() => {
  window.queuedDelays = [];
  const origSetTimeout = window.setTimeout;
  window.setTimeout = (fn, ms, ...rest) => {
    window.queuedDelays.push(ms);
    return origSetTimeout(fn, ms, ...rest);
  };
})();"""


def test_stretched_now_racing_shows_a_finished_heat_within_1_s(page, event, day):  # noqa: F811
    """AC1 (#829): with the stream open and the content poll stretched to
    15 s (`STRETCH_MS`), a heat that finishes shows its times on now racing
    within 1 s (`HEAT_WITHIN_MS`). Slack is `HEAT_WITHIN_MS - READ_SECONDS`
    (1000 - 200 = 800 ms) less the poll's round trip. A 2 s quiet watch
    before `run_heat` confirms no 500 ms timed poll is running, and the
    recorded `setTimeout` delays confirm `STRETCH_MS` was queued."""
    from kiosks.stream_limits import READ_SECONDS

    assert READ_SECONDS == 0.2
    page.add_init_script(HEAR)
    page.add_init_script(RECORD_TIMEOUTS)
    content = asked(page, NOW_RACING_POLL)
    open_kiosk(page, event, "kiosks/now-racing.kiosk")
    wait_until(page, lambda: heard(page, "race") >= 1, "first race token")
    wait_until(page, lambda: len(content) >= 2, "initial and token polls")
    after_init = len(content)
    page.wait_for_timeout(2000)
    assert len(content) == after_init, content
    # one read: queuedDelays records every setTimeout delay since page load.
    delays = page.evaluate("queuedDelays")
    assert STRETCH_MS in delays, delays
    before = len(content)

    run_heat(event, times=(2.5, 2.6, 2.7, 2.8))

    expect(page.locator('[data-lane="1"] [data-time]')).to_have_text(
        "2.500", timeout=HEAT_WITHIN_MS
    )
    assert len(content) == before + 1


def test_next_heat_shows_within_1_s_of_linger_end_with_no_notice(page, event, day):  # noqa: F811
    """AC2 (#829): with the stream open and no further notice, the next heat
    shows within 1 s (`HEAT_WITHIN_MS`) of the 2 s linger's end
    (`LINGER_MS`). Slack is `HEAT_WITHIN_MS` less the poll's round trip.
    Fails if `startLinger()`'s poll at linger end is removed, because the
    stretched poll is 15 s (`STRETCH_MS`) away."""
    RaceSettings.objects.filter(event=event).update(now_racing_linger_ms=LINGER_MS)
    page.add_init_script(HEAR)
    open_kiosk(page, event, "kiosks/now-racing.kiosk")
    expect(page.locator("[data-banner-title]")).to_have_text("Lions, Heat 1 of 4")
    wait_until(page, lambda: heard(page, "race") >= 1, "first race token")

    run_heat(event, times=(2.5, 2.6, 2.7, 2.8))
    for lane_num in range(1, 5):
        expect(page.locator(f'[data-lane="{lane_num}"] [data-place]')).not_to_be_empty(
            timeout=5000
        )
    notices_at_land = heard(page, "race")

    expect(page.locator("[data-banner-title]")).to_have_text(
        "Lions, Heat 2 of 4", timeout=LINGER_MS + HEAT_WITHIN_MS
    )
    assert heard(page, "race") == notices_at_land


def test_places_start_landing_again_within_1_s_of_replay_ended(page, event, day):  # noqa: F811
    """AC3 (#829): with the stream open and no further notice, places start
    to land again within 1 s (`HEAT_WITHIN_MS`) of `replay-ended`, blanking
    and re-landing on rows. Slack is `HEAT_WITHIN_MS` less the poll's round
    trip. Fails if `Kiosk.pollNow()` or `!columns` on `replay-ended` is
    removed."""
    RaceSettings.objects.filter(event=event).update(now_racing_linger_ms=10_000)
    page.add_init_script(HEAR)
    open_kiosk(page, event, "kiosks/now-racing.kiosk")
    expect(page.locator("[data-banner-title]")).to_have_text("Lions, Heat 1 of 4")
    run_heat(event, times=(2.5, 2.6, 2.7, 2.8))
    expect(page.locator("[data-place].k-shown")).to_have_count(4, timeout=5000)

    post_message(page, "replay-started")
    page.wait_for_function("window.Kiosk.paused === true")
    page.evaluate(
        """() => {
          window.placeCleared = false;
          const obs = new MutationObserver(() => {
            for (const el of document.querySelectorAll('[data-place]')) {
              if (el.textContent === '') window.placeCleared = true;
            }
          });
          for (const el of document.querySelectorAll('[data-place]')) {
            obs.observe(el, {childList: true, characterData: true, subtree: true});
          }
        }"""
    )
    notices_before = heard(page, "race")
    content = asked(page, NOW_RACING_POLL)

    post_message(page, "replay-ended")

    wait_until(
        page, lambda: len(content) >= 1, "replay-ended poll", HEAT_WITHIN_MS / 1000
    )
    page.wait_for_function("window.placeCleared === true", timeout=HEAT_WITHIN_MS)
    expect(page.locator("[data-place].k-shown")).to_have_count(4, timeout=5000)
    assert heard(page, "race") == notices_before


def test_columnar_polls_on_replay_ended_without_linger_or_relanding(
    page,
    event,
    day,  # noqa: F811
):
    """AC3 (#829): with the stream open, a columnar now-racing page polls
    within 1 s (`HEAT_WITHIN_MS`) of `replay-ended`, and neither lingers nor
    lands places again. Slack is `HEAT_WITHIN_MS` less the poll's round
    trip."""
    RaceSettings.objects.filter(event=event).update(now_racing_linger_ms=10_000)
    page.add_init_script(HEAR)
    open_kiosk(page, event, "kiosks/now-racing-columnar.kiosk")
    expect(page.locator("[data-banner-title]")).to_have_text("Lions, Heat 1 of 4")
    run_heat(event, times=(2.5, 2.6, 2.7, 2.8))
    expect(page.locator("[data-place].k-shown")).to_have_count(4, timeout=5000)

    post_message(page, "replay-started")
    page.wait_for_function("window.Kiosk.paused === true")
    page.evaluate(
        """() => {
          window.placeCleared = false;
          const obs = new MutationObserver(() => {
            for (const el of document.querySelectorAll('[data-place]')) {
              if (el.textContent === '') window.placeCleared = true;
            }
          });
          for (const el of document.querySelectorAll('[data-place]')) {
            obs.observe(el, {childList: true, characterData: true, subtree: true});
          }
        }"""
    )
    notices_before = heard(page, "race")
    content = asked(page, NOW_RACING_POLL)

    post_message(page, "replay-ended")

    wait_until(
        page,
        lambda: len(content) >= 1,
        "columnar replay-ended poll",
        HEAT_WITHIN_MS / 1000,
    )
    page.wait_for_timeout(500)
    # one read: placeCleared records whether any [data-place] cleared.
    assert not page.evaluate("window.placeCleared")
    expect(page.locator("[data-place].k-shown")).to_have_count(4)
    assert heard(page, "race") == notices_before


@pytest.mark.usefixtures("paused")
def test_replay_ended_replaces_earlier_linger_timer(page, event, day):  # noqa: F811
    """Scope (#829): `startLinger()` on `replay-ended` replaces an earlier
    linger timer set at the end of `results()`, so passing the first linger
    end fires no early poll; a replay starting before linger ends still
    pauses the poll."""
    linger_ms = 5000
    RaceSettings.objects.filter(event=event).update(now_racing_linger_ms=linger_ms)
    content = asked(page, NOW_RACING_POLL)
    open_kiosk(page, event, "kiosks/now-racing.kiosk")
    wait_until(page, lambda: heard(page, "race") >= 1, "first token")
    exactly(page, content, 2)

    with page.expect_response(lambda r: NOW_RACING_POLL in r.url):
        run_heat(event, times=(2.5, 2.6, 2.7, 2.8))
    expect(page.locator("[data-place].k-shown")).to_have_count(1)
    for _ in range(4):
        page.clock.run_for(400)
    expect(page.locator("[data-place].k-shown")).to_have_count(4)

    page.clock.run_for(2000)
    post_message(page, "replay-started")
    page.wait_for_function("window.Kiosk.paused === true")
    page.clock.run_for(500)
    exactly(page, content, 3)

    with page.expect_response(lambda r: NOW_RACING_POLL in r.url):
        post_message(page, "replay-ended")
    exactly(page, content, 4)

    for _ in range(4):
        page.clock.run_for(400)
    # Now at t0 + 4100 (901 ms before first linger end at t0 + 5001),
    # and poll.busy is false. Advancing 1000 ms passes t0 + 5001.
    page.clock.run_for(1000)
    exactly(page, content, 4)

    page.clock.run_for(linger_ms)
    wait_until(page, lambda: len(content) >= 5, "second linger end poll")


@pytest.mark.usefixtures("paused")
def test_stream_502_drops_to_own_intervals_and_recovers_to_stretched(
    page,
    page_errors,
    event,
    day,  # noqa: F811
):
    """AC4 (#829): when the stream ends with 502, the page polls at its own
    500 ms interval (`OWN_POLL_MS`) immediately; once the stream is served
    again, it returns to 15 s (`STRETCH_MS`). Runs in Chromium and WebKit."""
    page_errors.allow(r"^console: Failed to load resource: .* status of 502 ")
    page_errors.allow(r"^console: event stream ended: \S+/events\?")
    page_errors.allow(r"^console: event stream refused: \S+/events\?")
    page_errors.allow(r"^request failed: \S+/events\?\S+ net::ERR_ABORTED$")
    page.add_init_script("Math.random = () => 0")
    content = asked(page, NOW_RACING_POLL)

    fail_stream = False
    streams = []

    def handle_events(route):
        streams.append(route.request.url)
        if fail_stream:
            route.fulfill(status=502, body="Bad Gateway")
        else:
            route.continue_()

    page.route(EVENTS, handle_events)
    open_kiosk(page, event, "kiosks/now-racing.kiosk")
    wait_until(page, lambda: heard(page, "race") >= 1, "first token")
    exactly(page, content, 2)

    # Stream is open: 1000 ms brings no 500 ms poll.
    page.clock.run_for(1000)
    exactly(page, content, 2)

    # Advance to just before the 15 s silence timeout, then trigger 502.
    page.clock.run_for(STRETCH_MS - 1000 - 1)
    exactly(page, content, 2)
    fail_stream = True
    page.clock.run_for(1)
    wait_until(page, lambda: len(streams) >= 2, "502 stream")
    before_502 = len(content)

    # During 502 backoff (5000 ms), page polls at 500 ms. Wait for each
    # response so the 'after' timer for the next 500 ms poll is queued.
    with page.expect_response(lambda r: NOW_RACING_POLL in r.url):
        page.clock.run_for(OWN_POLL_MS)
    assert len(content) == before_502 + 1
    with page.expect_response(lambda r: NOW_RACING_POLL in r.url):
        page.clock.run_for(OWN_POLL_MS)
    assert len(content) == before_502 + 2

    # Recover stream at 5000 ms reopen.
    fail_stream = False
    page.clock.run_for(5000 - 2 * OWN_POLL_MS)
    wait_until(page, lambda: len(streams) >= 3, "recovered stream")
    wait_until(page, lambda: heard(page, "race") >= 2, "recovered token")
    page.wait_for_timeout(WATCH_MS)
    after_recover = len(content)

    # Back to stretched 15 s: 2000 ms brings no poll.
    page.clock.run_for(2000)
    exactly(page, content, after_recover)


@pytest.mark.usefixtures("paused")
def test_silent_open_stream_for_15_s_drops_back_to_own_intervals(
    page,
    page_errors,
    monkeypatch,
    event,
    day,  # noqa: F811
    change,
):
    """AC5 (#829): an open stream that sends nothing for 15 s (`STRETCH_MS`)
    is closed, a new stream is opened, and the page drops back to its own
    500 ms (`OWN_POLL_MS`) intervals immediately."""
    page_errors.allow(r"^console: Failed to load resource: .* status of 502 ")
    page_errors.allow(r"^console: event stream ended: \S+/events\?")
    page_errors.allow(r"^console: event stream refused: \S+/events\?")
    page_errors.allow(r"^request failed: \S+/events\?\S+ net::ERR_ABORTED$")
    monkeypatch.setattr(stream_limits, "ALIVE_SECONDS", 999)
    content = asked(page, NOW_RACING_POLL)
    streams = []

    def handle_events(route):
        streams.append(route.request.url)
        if len(streams) == 1:
            route.continue_()
        else:
            route.fulfill(status=502, body="Bad Gateway")

    page.route(EVENTS, handle_events)
    open_kiosk(page, event, "kiosks/now-racing.kiosk")
    wait_until(page, lambda: heard(page, "race") >= 1, "first token")
    exactly(page, content, 2)

    # Hold a notice poll for 1000 ms so its 15 s timer ends 1000 ms after
    # silentTimer; only dropStream() can reschedule it to 500 ms.
    held = Held(page, NOW_RACING_POLL)
    change()
    held.wait()
    page.clock.run_for(1000)
    held.release()
    exactly(page, content, 3)

    # Just before 15 s: still stretched, no polls.
    page.clock.run_for(STRETCH_MS - 1000 - 1)
    exactly(page, content, 3)
    assert len(streams) == 1

    # At 15 s: silence watchdog closes dead stream, opens stream 2, and
    # reschedules stretched poll to 500 ms.
    page.clock.run_for(1)
    wait_until(page, lambda: len(streams) == 2, "reopened stream")
    before = len(content)
    page.clock.run_for(OWN_POLL_MS)
    wait_until(page, lambda: len(content) >= before + 1, "own-rate poll after silence")


@pytest.mark.usefixtures("paused")
def test_failed_notice_poll_retries_at_own_500_ms_interval(
    page,
    page_errors,
    event,
    day,  # noqa: F811
    change,
):
    """AC6 (#829): with the stream open, a notice-triggered now-racing poll
    that gets HTTP 500 retries at its own 500 ms (`OWN_POLL_MS`) interval,
    not 15 s (`STRETCH_MS`). Fails if the reject path queues `interval(poll)`."""
    page_errors.allow(r"^console: Failed to load resource: .* status of 500 ")
    content = asked(page, NOW_RACING_POLL)
    open_kiosk(page, event, "kiosks/now-racing.kiosk")
    wait_until(page, lambda: heard(page, "race") >= 1, "first token")
    exactly(page, content, 2)

    fail_next = True

    def handle_poll(route):
        nonlocal fail_next
        if fail_next:
            fail_next = False
            route.fulfill(status=500, body="Server Error")
        else:
            route.continue_()

    page.route(lambda url: NOW_RACING_POLL in url, handle_poll)
    change()
    exactly(page, content, 3)

    page.clock.run_for(OWN_POLL_MS - 1)
    exactly(page, content, 3)
    page.clock.run_for(1)
    exactly(page, content, 4)


@pytest.mark.usefixtures("paused")
def test_onerror_in_connecting_keeps_silent_timer_and_unstretched_poll(
    page,
    page_errors,
    monkeypatch,
    event,
    day,  # noqa: F811
):
    """AC4/AC5 (#829): when an open stream drops into `CONNECTING`
    (`readyState === 0`), `onerror` drops polls to 500 ms (`OWN_POLL_MS`)
    and does not clear `silentTimer`, so `onSilent()` still reopens after
    15 s (`STRETCH_MS`); a second `onerror` while already unstretched does
    not reset the pending 500 ms poll timer."""
    monkeypatch.setattr(stream_limits, "ALIVE_SECONDS", 999)
    page_errors.allow(r"^console: Failed to load resource: .* status of 502 ")
    page_errors.allow(r"^console: event stream ended: \S+/events\?")
    page_errors.allow(r"^console: event stream refused: \S+/events\?")
    page_errors.allow(r"^request failed: \S+/events\?\S+ net::ERR_ABORTED$")
    content = asked(page, NOW_RACING_POLL)
    streams = []

    def handle_events(route):
        streams.append(route.request.url)
        if len(streams) == 1:
            route.fulfill(
                status=200,
                headers={"Content-Type": "text/event-stream"},
                body="event: race\ndata: 1:1\n\n",
            )
        else:
            route.fulfill(status=502, body="Bad Gateway")

    page.route(EVENTS, handle_events)
    open_kiosk(page, event, "kiosks/now-racing.kiosk")
    wait_until(page, lambda: heard(page, "race") >= 1, "first token")
    exactly(page, content, 2)

    # Stream 1 hit EOF -> readyState CONNECTING (0), dropped to 500 ms.
    # Advancing 250 ms leaves 250 ms on the 500 ms timer.
    page.clock.run_for(OWN_POLL_MS // 2)
    exactly(page, content, 2)
    held = Held(page, NOW_RACING_POLL)
    page.clock.run_for(OWN_POLL_MS // 2)
    held.wait()
    exactly(page, content, 3)

    # Hold poll 3 until 250 ms before 15 s so the next 500 ms timer is due at
    # 15_250 ms (250 ms after onSilent() calls dropStream() at 15_000 ms).
    page.clock.run_for(STRETCH_MS - OWN_POLL_MS - OWN_POLL_MS // 2)
    held.release()
    page.wait_for_timeout(WATCH_MS)

    # silentTimer was not cleared on CONNECTING error, so it fires at 15 s
    # and opens a new stream immediately.
    before = len(content)
    streams_before = len(streams)
    page.clock.run_for(OWN_POLL_MS // 2)
    wait_until(
        page,
        lambda: len(streams) > streams_before,
        "reopened after silence",
        timeout_s=0.2,
    )

    # dropStream() at 15 s must not reset the already-unstretched 500 ms timer.
    page.clock.run_for(OWN_POLL_MS // 2)
    wait_until(
        page,
        lambda: len(content) >= before + 1,
        "unstretched poll not reset",
        timeout_s=1,
    )


@pytest.mark.usefixtures("paused")
def test_slideshow_and_poll_kiosk_keep_their_intervals_with_stream_open(
    page,
    event,
    day,  # noqa: F811
):
    """AC7 (#829): with the stream open, slideshow still polls `slide.next`
    every 10 s and `poll.kiosk` still runs every 5 s."""
    slides = asked(page, "query=slide.next")
    kiosks = asked(page, KIOSK_POLL)
    open_kiosk(page, event, "kiosks/slideshow.kiosk")
    wait_until(page, lambda: heard(page, "race") >= 1, "first token")
    exactly(page, kiosks, 1)
    exactly(page, slides, 0)

    page.clock.run_for(POLL_MS)
    exactly(page, kiosks, 2)
    exactly(page, slides, 0)

    page.clock.run_for(POLL_MS)
    exactly(page, kiosks, 3)
    exactly(page, slides, 1)


@pytest.mark.usefixtures("paused")
def test_please_check_in_keeps_30_s_interval_with_stream_open(
    page,
    monkeypatch,
    event,
    day,  # noqa: F811
):
    """AC7 (#829): with the stream open, `please-check-in` still polls every
    30 s (`2 * STRETCH_MS`), not 15 s (`STRETCH_MS`)."""
    monkeypatch.setattr(stream_limits, "ALIVE_SECONDS", 0.2)
    checkins = asked(page, CHECK_IN)
    open_kiosk(page, event, "kiosks/please-check-in.kiosk")
    wait_until(page, lambda: heard(page, "race") >= 1, "check-in first token")
    exactly(page, checkins, 1)

    for _ in range(2):
        page.clock.run_for(10_000)
        page.wait_for_timeout(300)
    exactly(page, checkins, 1)

    page.clock.run_for(10_000)
    exactly(page, checkins, 2)


def _count_requests_for_20_s(page, event, block_stream: bool) -> Counter:
    counts = Counter()

    def record(req):
        parsed = urlparse(req.url)
        qs = parse_qs(parsed.query)
        label = qs["query"][0] if "query" in qs else parsed.path
        counts[label] += 1

    if block_stream:
        page.route(EVENTS, lambda route: route.abort())
    open_kiosk(page, event, "kiosks/now-racing.kiosk")
    expect(page.locator("[data-banner-title]")).to_have_text("Lions, Heat 1 of 4")
    page.wait_for_timeout(1000)
    counts.clear()
    page.on("request", record)
    page.wait_for_timeout(COUNT_WINDOW_MS)
    page.remove_listener("request", record)
    return counts


def test_20_s_now_racing_request_counts_open_vs_blocked(page, page_errors, event, day):  # noqa: F811
    """AC8 (#829): counts requests sent by one now-racing kiosk in 20 s
    (`COUNT_WINDOW_MS`) with `/events` open vs blocked, by endpoint, and
    asserts the open stream sends fewer."""
    page_errors.allow(r"^request failed: \S+/events\?\S+ ")
    page_errors.allow(r"^console: Failed to load resource: net::ERR_FAILED$")
    page_errors.allow(r"^console: event stream ended: \S+/events\?")

    open_counts = _count_requests_for_20_s(page, event, block_stream=False)
    blocked_counts = _count_requests_for_20_s(page, event, block_stream=True)

    print(f"20s open: {dict(open_counts)} total={sum(open_counts.values())}")
    print(f"20s blocked: {dict(blocked_counts)} total={sum(blocked_counts.values())}")
    assert sum(open_counts.values()) < sum(blocked_counts.values())
    assert open_counts["poll"] < blocked_counts["poll"]
    assert open_counts["/events"] == 0
