"""The page fixture's own rules (#42 retro)."""

import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
from django.core.signals import request_started
from playwright.sync_api import Error, Route, expect

from tools.network_changed import STREAM_ENDED
from ui.tests.browser import conftest
from ui.tests.browser.conftest import (
    BLOCKED,
    InFlight,
    _settle,
    check_harness,
    close_tab,
    font_config,
    stop_timers,
)
from ui.tests.browser.helpers import pause_clock_at, wait_until
from ui.tests.browser.renderer_guard import RendererGuard, renderers
from ui.tests.browser.tab_closing import after_the_stop, at_the_server
from ui.tests.event_streams import readers


def test_an_aborted_htmx_request_is_no_page_error(page, page_errors, event):
    """htmx logs an abort as console errors. A poll that a control cuts short
    failed #42's browser tests at random until the fixture learned the pair."""
    page_errors.allow(r"/never-answers/ net::ERR_ABORTED$")
    page.route("**/never-answers/", lambda route: None)
    page.goto("/login/")
    page.evaluate(
        """() => {
          const d = document.createElement('div');
          d.id = 'slow';
          d.setAttribute('hx-get', '/never-answers/');
          d.setAttribute('hx-trigger', 'go');
          document.body.append(d);
          htmx.process(d);
          htmx.trigger(d, 'go');
        }"""
    )
    expect(page.locator("#slow.htmx-request")).to_have_count(1)
    with page.expect_console_message(lambda m: m.text == "htmx:sendAbort"):
        page.evaluate("() => htmx.trigger('#slow', 'htmx:abort')")
    # WebKit's cancel is held until the frame's next request (#553).
    page.in_flight.report_held()
    assert page_errors.aborts == 1


# A request of each type in `InFlight.ORPHANED`, sent to a route that never
# answers.
HELD = {
    "xhr": """() => { const x = new XMLHttpRequest();
      x.open('GET', '/held-request'); x.send(); }""",
    "fetch": "() => { fetch('/held-request').catch(() => {}); }",
    "image": """() => { const img = document.createElement('img');
      img.src = '/held-request'; document.body.append(img); }""",
    "script": """() => { const script = document.createElement('script');
      script.src = '/held-request'; document.body.append(script); }""",
    "stylesheet": """() => { const link = document.createElement('link');
      link.rel = 'stylesheet'; link.href = '/held-request';
      document.head.append(link); }""",
}


@pytest.mark.parametrize("kind", HELD)
def test_a_navigation_drops_a_request_still_loading(page, page_errors, event, kind):
    """Playwright reports no end for a request a navigation cut off, so the
    drain after the test waited 10 s on it and failed: an image left loading
    by a link (#47 retro), the timer's scripts when the Web Serial guard
    leaves `/timer.php` (#50, seen in CI on #52's PR). Each type the harness
    drops gets its own held request here (#52 retro: script and stylesheet
    were listed with no test)."""
    page_errors.allow(r"/held-request net::ERR_ABORTED$")
    page.route("**/held-request", lambda route: None)
    page.goto("/login/")
    with page.expect_request(
        lambda r: r.url.endswith("/held-request") and r.resource_type == kind
    ):
        page.evaluate(HELD[kind])
    page.goto("/login/")
    assert not [r for r in page.in_flight.requests if "held-request" in r.url]


# A page that leaves as it loads, as the timer's Web Serial guard does,
# with many images out, since the race needs one reported after the commit:
# the guard page's status images met it about 1 run in 180 under load (#530).
LEAVES = "<script>location.replace('/login/')</script>" + "".join(
    f'<img src="/static/timer/img/derbynet.png?{n}">' for n in range(300)
)


@pytest.mark.parametrize(
    "images",
    [lambda route: route.continue_(), lambda route: route.abort()],
    ids=["loaded", "refused"],
)
def test_a_request_reported_after_its_page_left_is_not_in_flight(
    page, page_errors, images
):
    """A route makes Playwright report a request only once Chromium pauses
    it, which can be after the next document commits. The old page's
    images then joined the set after the navigation's drop and stayed with
    no end, whether they went on to the server or a route refused them
    (#530). Before the fix, each case failed on 19 runs in 20."""
    page.route(
        "**/leaves/",
        lambda route: route.fulfill(content_type="text/html", body=LEAVES),
    )
    page.route("**/derbynet.png*", images)
    page_errors.allow(r"request failed: \S*/derbynet.png\S* net::ERR_FAILED$")
    page_errors.allow(r"^console: Failed to load resource: net::ERR_FAILED$")
    page.goto("/leaves/")
    page.wait_for_url("**/login/")
    assert page.in_flight.drain(page) == []


class _Fake:
    """A frame or request by its attributes, hashed by identity, as
    Playwright's are."""

    def __init__(self, **attributes):
        self.__dict__.update(attributes)


def _joins(navigations, on, kind, referer):
    """Whether a request of `kind` with `referer`, reported after its frame
    made `navigations` and is on `on`, joins the set of the requests in
    flight."""
    in_flight = InFlight(SimpleNamespace(on=lambda event, handler: None))
    frame = _Fake(url=on)
    for event in navigations:
        in_flight.moved(frame, event)
    request = _Fake(
        resource_type=kind,
        headers={"referer": referer},
        frame=frame,
        is_navigation_request=lambda: False,
    )
    in_flight.sent(request)
    return request in in_flight.requests


A, B = "http://derbynet.test/a/", "http://derbynet.test/b/"
C = "http://derbynet.test/c/"


def new(url):
    """Playwright's private `navigated` event for a new document."""
    return {"url": url, "name": "", "newDocument": {}}


def same(url):
    """The event for a fragment or `history.replaceState`."""
    return {"url": url, "name": ""}


def failed(url):
    """The event for a navigation to a new document that never commits."""
    return {"url": url, "name": "", "newDocument": {}, "error": "net::ERR_ABORTED"}


@pytest.mark.parametrize(
    "joins, navigations, on, kind, referer",
    [
        (False, [new(A), new(B)], B, "image", A),
        (False, [new(A), new(B), same(B + "#x")], B + "#x", "script", A),
        (True, [new(A), new(B)], B, "image", B),
        (True, [new(A), new(B), same(B + "#x")], B + "#x", "image", B),
        (True, [new(A), same(B)], B, "fetch", A),
        (False, [new(A), new(B), failed(C)], B, "image", A),
        (True, [new(A), new(A)], A, "image", A),
        (True, [new(A), new(B)], B, "image", None),
        (True, [], "about:blank", "image", None),
        (True, [new(A), new(B)], B, "image", C),
        (True, [new(A), new(B)], B, "ping", A),
    ],
    ids=[
        "left-image",
        "left-script-then-a-fragment",
        "the-new-page",
        "the-new-page-with-a-fragment",
        "before-a-replace-state",
        "left-image-after-a-failed-navigation",
        "after-a-reload",
        "no-referer",
        "no-referer-before-any-navigation",
        "a-third-page",
        "a-ping-from-the-left-page",
    ],
)
def test_only_a_late_request_of_the_page_left_is_kept_out(
    joins, navigations, on, kind, referer
):
    """`InFlight.sent` keeps out only a request of a type the navigation
    ends whose Referer names the page its frame left for a new document,
    not the page it is on (#530). A ping, such as a beacon, is no such
    type: it outlives its page. Any request that could be the new page's
    own, or the same document's after `history.replaceState`, stays in."""
    assert _joins(navigations, on, kind, referer) is joins


@pytest.mark.parametrize(
    "navigation, aborted, reported, leaving",
    [
        (True, None, [], True),
        (True, B, ["cancelled"], True),
        (True, A, ["cancelled"], True),
        (False, None, ["cancelled"], False),
    ],
    ids=[
        "a-navigation-drops-it",
        "a-navigation-reports-a-page-abort",
        "a-navigation-reports-a-page-abort-of-the-url-it-was-redirected-from",
        "another-request-reports-it",
    ],
)
def test_a_held_cancel_waits_for_its_frame_s_next_request(
    navigation, aborted, reported, leaving
):
    """`InFlight.sent` drops a cancel `InFlight.cancelled` holds for a
    frame when the frame's next request is a navigation, unless the page
    aborted that request itself, by its URL or the URL it was redirected
    from, and reports it when the next request is any other; it marks the
    frame `leaving` only while its last request is a navigation's (#553)."""
    in_flight = InFlight(SimpleNamespace(on=lambda event, handler: None))
    frame = _Fake(url=A)
    errors = []
    if aborted:
        in_flight.aborted.add(aborted)
    first_hop = _Fake(url=A, redirected_from=None)
    in_flight.cancelled(
        _Fake(frame=frame, url=B, resource_type="fetch", redirected_from=first_hop),
        lambda: errors.append("cancelled"),
    )
    in_flight.sent(
        _Fake(
            resource_type="document" if navigation else "fetch",
            headers={},
            frame=frame,
            is_navigation_request=lambda: navigation,
        )
    )
    assert errors == reported
    assert in_flight.held == {}
    assert in_flight.aborted == set()
    assert (frame in in_flight.leaving) is leaving


def test_only_a_new_document_moves_the_page_left(page):
    """A fetch sent just before `history.replaceState`, as vote.js's
    `sorted()` calls it, is still out, so it stays in the set whether
    Playwright reports it before the navigation or after it (#530 review:
    the drop on any navigation lost it before, the `left` rule after). And
    Playwright's private `navigated` event,
    which `InFlight.attached` reads, still names a new document: a page's
    `left` follows its `goto`."""
    page.route("**/held-request", lambda route: None)
    page.goto("/login/")
    first = page.url
    page.goto("/login/?again")
    assert page.in_flight.left[page.main_frame] == first
    with page.expect_request("**/held-request") as sent:
        page.evaluate(
            """() => { fetch('/held-request').catch(() => {});
            history.replaceState(null, '', '/login/?order=x'); }"""
        )
    assert page.in_flight.left[page.main_frame] == first
    assert sent.value in page.in_flight.requests
    # The route holds it, so it never reaches the server.
    page.in_flight.requests.discard(sent.value)


def test_every_type_the_harness_drops_has_a_held_request():
    assert sorted(HELD) == sorted(InFlight.ORPHANED)


def test_a_tab_closed_with_a_request_out_is_named(page, event):
    """A tab closed with its request out left that request in the set with
    no end, and the drain failed 10 s later with no hint why (the camera tab
    in PR #205's ui (postgres)). The harness now names it."""
    page.goto("/login/")
    tab = page.context.new_page()
    tab.route("**/held-request", lambda route: None)
    tab.goto("/login/")
    with tab.expect_request("**/held-request"):
        tab.evaluate(HELD["fetch"])
    tab.close()
    assert not page.in_flight.of(tab)
    assert page.in_flight.closed_with == [
        f"GET {page.url.rsplit('/', 2)[0]}/held-request"
    ]
    page.in_flight.closed_with.clear()


def test_close_tab_waits_for_the_request_out(page, event):
    """`close_tab()` waits for a held request's reply before the tab
    closes, so nothing is left to name."""
    page.goto("/login/")
    tab = page.context.new_page()
    held = []
    tab.route("**/held-request", lambda route: held.append(route))
    tab.goto("/login/")
    with tab.expect_request("**/held-request"):
        tab.evaluate(HELD["fetch"])
    for _ in range(200):
        if held:
            break
        tab.wait_for_timeout(20)
    held[0].fulfill(status=204)
    close_tab(page, tab)
    assert page.in_flight.closed_with == []


# Each sends `/login/?again` and, once it ends, sends it again: by fetch,
# by XMLHttpRequest, by fetch from an iframe of the tab (`keep_sending`), by
# an image once it loads (no script under `ui/static/ui/` loads an image
# again on its error: `block_sending`), and by fetch from a new iframe each
# time.
KEEPS_SENDING = {
    "fetch": "() => { const go = () => fetch('/login/?again').finally(go); go(); }",
    "xhr": """() => {
      const go = () => {
        const xhr = new XMLHttpRequest();
        xhr.open('GET', '/login/?again');
        xhr.onloadend = go;
        xhr.send();
      };
      go();
    }""",
    "image": """() => {
      const go = () => {
        const img = new Image();
        img.onload = go;
        img.src = '/login/?again';
      };
      go();
    }""",
    "new-frame": """() => {
      const go = () => {
        const frame = document.createElement('iframe');
        document.body.append(frame);
        frame.contentWindow.fetch('/login/?again').finally(go);
      };
      go();
    }""",
}


def keep_sending(tab, how):
    """Start the tab sending `/login/?again` on each end, as `how` names,
    wait until the server has answered it, and return that request."""
    frame = tab.main_frame
    if how == "iframe":
        # No src: XFrameOptionsMiddleware keeps the login page out of a
        # frame, and a blank frame takes the tab's origin and base URL.
        with tab.expect_event("frameattached") as attached:
            tab.evaluate("() => document.body.append(document.createElement('iframe'))")
        frame = attached.value
    with tab.expect_event(
        "requestfinished", lambda r: r.url.endswith("/login/?again")
    ) as finished:
        frame.evaluate(KEEPS_SENDING["fetch" if how == "iframe" else how])
    return finished.value


def close_tab_in_time(page, tab):
    """`close_tab`, asserted to end before its wait gives up at
    `InFlight.TIMEOUT_MS`: a tab that still sends keeps a request out, and
    the wait then ends only there."""
    started = time.monotonic()
    close_tab(page, tab)
    assert time.monotonic() - started < InFlight.TIMEOUT_MS / 1000


# The server holds each request, so that a tab that keeps sending always
# has one out, and the reply to the one out at the stop lands after
# `close_tab` has stopped the tab.
HOLD_S = 0.1


@pytest.mark.chromium_only(
    reason=(
        "a CDP session: the test reads the block's own Network domain "
        "(tab.blocker.send)"
    )
)
@pytest.mark.parametrize("how", ["fetch", "xhr", "iframe", "image", "new-frame"])
def test_close_tab_closes_a_tab_that_keeps_sending(page, event, how):
    """A reply's handler can send again on no timer, so a tab that does so
    always has a request out, and waiting until it has none never ends.
    Once `close_tab` has stopped the timers, the tab's fetch and
    XMLHttpRequest, of frames made after too, send nothing, and Chromium
    fails every other request the tab makes; `close_tab` waits for the
    server's reply to the ones sent before, and names none of them (#409).
    When it returns, the server has no request of the tab in hand, and none
    arrives after. The block's CDP session has closed with the tab."""
    page.goto("/login/")
    tab = page.context.new_page()
    tab.goto("/login/")
    with at_the_server(
        lambda environ: environ["QUERY_STRING"] == "again", hold=HOLD_S
    ) as server:
        sent_from = keep_sending(tab, how).frame
        assert server.started
        assert sent_from.parent_frame == (
            tab.main_frame if how in ("iframe", "new-frame") else None
        )
        close_tab_in_time(page, tab)
        assert server.after_close(page) == (0, 0)
    assert page.in_flight.closed_with == []
    with pytest.raises(Error, match="closed"):
        tab.blocker.send("Network.enable")


# A MessageChannel loop, which no stop of timers ends, that fetches `?tick`
# on every 200th turn.
TICKS = """() => {
  let n = 0;
  const tick = () => {
    if (n++ % 200 == 0) fetch('/login/?tick').catch(() => {});
    const channel = new MessageChannel();
    channel.port1.onmessage = tick;
    channel.port2.postMessage(null);
  };
  tick();
}"""


def test_close_tab_stops_a_loop_the_block_would_fail(page, event):
    """A loop on no timer, as the camera's WebRTC callbacks and a reply's
    handler are, keeps sending after `close_tab` stops the timers. Under
    the block alone, Chromium would fail each of its fetches into the
    loop's handler (#409). With STOP_SENDING first, each later fetch is a
    promise that never settles: here the loop starts in the task after the
    stop and runs until the tab closes, and Chromium fails none of its
    fetches."""
    page.goto("/login/")
    tab = page.context.new_page()
    tab.goto("/login/")
    ticks, failed = [], []
    tab.on("request", lambda r: r.url.endswith("?tick") and ticks.append(r))
    tab.on("requestfailed", lambda r: r.url.endswith("?tick") and failed.append(r))
    with at_the_server(lambda environ: environ["QUERY_STRING"] == "tick") as server:
        after_the_stop(tab, TICKS)
        close_tab_in_time(page, tab)
        assert server.after_close(page) == (0, 0)
    assert ticks, "the loop sent nothing after the stop"
    assert [r.failure for r in failed] == []
    assert page.in_flight.closed_with == []


# In a document loaded at `?nav`: fetch `?again` on each reply, until the
# first reply after the stop, which reloads the page or loads `?nav` again.
NAVIGATES_AFTER_THE_STOP = """if (location.search == '?nav') {
  addEventListener('DOMContentLoaded', () => {
    const go = () => fetch('/login/?again').finally(() => {
      if (!window.stopped) return go();
      console.log('navigates');
      if ('%s' == 'reload') location.reload(); else location.href = '/login/?nav';
    });
    go();
  });
}"""


@pytest.mark.parametrize("how", ["href", "reload"])
def test_close_tab_closes_a_tab_whose_reply_navigates(page, event, how):
    """A reply's handler can reload the page or set `location.href`
    (kiosk.js's `Kiosk.pollKiosk` has both), and
    the new document sends afresh. Here the reply to the fetch out at the
    stop navigates, and each new document keeps sending. When `close_tab`
    returns, the server has no request of the tab in hand, and none arrives
    after (#409)."""
    page.goto("/login/")
    tab = page.context.new_page()
    tab.add_init_script(NAVIGATES_AFTER_THE_STOP % how)
    navigated = []
    tab.on("console", lambda message: navigated.append(message.text))
    with tab.expect_event("requestfinished", lambda r: r.url.endswith("/login/?again")):
        tab.goto("/login/?nav")
    after_the_stop(tab, "() => { window.stopped = true; }")
    with at_the_server(
        lambda environ: environ["QUERY_STRING"] in ("again", "nav"), hold=HOLD_S
    ) as server:
        close_tab_in_time(page, tab)
        assert server.after_close(page) == (0, 0)
    assert page.in_flight.closed_with == []
    # one read: the tab is closed, so no later message can join the list.
    # WebKit also logs the navigation the block refused (#553).
    assert [
        text for text in navigated if not conftest.WEBKIT_BLOCKED_LINE.fullmatch(text)
    ] == ["navigates"]


# Once the document loads: fetch `?again` on each end.
LOOPS_ONCE_LOADED = """addEventListener('DOMContentLoaded', () => {
  console.log('loops');
  const go = () => fetch('/login/?again').finally(go);
  go();
});"""


@pytest.mark.parametrize(
    "commits",
    [
        "before the stops",
        "as the block starts",
        "before the init script",
        "after the init script",
        "never",
    ],
)
def test_close_tab_stops_a_document_that_commits_as_it_blocks(
    page, event, monkeypatch, commits
):
    """A document that commits between STOP_SENDING and the block's init
    script gets neither, and keeps the page's own `fetch`: in the reload
    case of `test_close_tab_closes_a_tab_whose_reply_navigates`, under
    load, the block then failed each fetch of its loop at once, and the
    loop spun until the tab closed (#531). Here the tab loads its next
    document, whose loop starts as it loads, at one point of `close_tab`,
    or never. Once the block is on and Playwright has reported each
    request the server answered, the tab sends nothing more."""
    page.goto("/login/")
    tab = page.context.new_page()
    tab.goto("/login/")
    sent, finished, loops = [], [], []
    tab.on("console", lambda message: loops.append(message.text))
    tab.on("request", lambda r: r.url.endswith("?again") and sent.append(r))
    tab.on("requestfinished", lambda r: r.url.endswith("?again") and finished.append(r))

    def commit(at):
        if at == commits:
            add_init_script(LOOPS_ONCE_LOADED)
            with tab.expect_event("domcontentloaded"):
                tab.evaluate("() => { location.href = '/login/?loop'; }")

    add_init_script = tab.add_init_script

    def init_script(script):
        commit("before the init script")
        add_init_script(script)
        commit("after the init script")

    stop_timers, block_sending = conftest.stop_timers, conftest.block_sending

    # The settle after the test stops and blocks the page with these too.
    def stops(of):
        if of == tab:
            commit("before the stops")
        stop_timers(of)

    sent_after_the_block = []

    def block(of):
        if of != tab:
            return block_sending(of)
        commit("as the block starts")
        block_sending(tab)
        wait_until(
            tab,
            lambda: server.started == server.finished == len(finished),
            "the server's replies reported",
        )
        before = len(sent)
        # A window, not a deadline: at the block's failures a loop sends
        # thousands of fetches in it, and a stopped one none, however long.
        tab.wait_for_timeout(HOLD_S * 1000 * 3)
        sent_after_the_block.append(len(sent) - before)

    tab.add_init_script = init_script
    monkeypatch.setattr(conftest, "stop_timers", stops)
    monkeypatch.setattr(conftest, "block_sending", block)
    with at_the_server(
        lambda environ: environ["QUERY_STRING"] == "again", hold=HOLD_S
    ) as server:
        close_tab_in_time(page, tab)
        assert server.after_close(page) == (0, 0)
    assert sent_after_the_block == [0]
    # one read: the tab is closed, so no later message can join the list.
    assert loops == ([] if commits == "never" else ["loops"])
    assert page.in_flight.closed_with == []


def test_close_tab_waits_for_a_request_sent_as_it_stops(page, event, monkeypatch):
    """A request sent in the task that stops the timers, whose `request`
    event reaches Python late (a route holds it, as in
    `test_the_settle_drains_a_request_sent_as_it_stops`), is still one
    `close_tab` waits for: it waits until it gives up, and names it."""
    page.goto("/login/")
    tab = page.context.new_page()
    tab.route("**/held-request", lambda route: None)
    tab.goto("/login/")
    tab.evaluate(
        """() => {
          const clear = window.clearTimeout;
          window.clearTimeout = (id) => {
            window.clearTimeout = clear;
            fetch('/held-request');
            clear(id);
          };
        }"""
    )
    monkeypatch.setattr(InFlight, "TIMEOUT_MS", 300)
    started = time.monotonic()
    close_tab(page, tab)
    assert time.monotonic() - started >= InFlight.TIMEOUT_MS / 1000
    assert page.in_flight.closed_with == [
        f"GET {page.url.rsplit('/', 2)[0]}/held-request"
    ]
    page.in_flight.closed_with.clear()


def test_close_tab_waits_for_a_request_whose_event_comes_after_its_first_read(
    page, event, monkeypatch
):
    """The order CI's early return needed (#577): the held fetch's `request`
    event reaches `InFlight` only after `close_tab`'s first read of the
    tab's requests, or with the barrier's end if that comes first, since
    the barrier's end follows it (`test_the_barrier_follows_a_fetch_sent_before_it`).
    With no barrier, `close_tab` read nothing out and closed the tab at once."""
    in_flight = page.in_flight
    late = []

    def sent(request):
        if request.url.endswith("/held-request"):
            late.append(request)
        else:
            in_flight.sent(request)

    def deliver():
        while late:
            in_flight.sent(late.pop())

    def barrier_ended(request):
        if request.url.endswith(conftest.SETTLE_BARRIER):
            deliver()

    read = in_flight.of

    def first_read(tab):
        requests = read(tab)
        deliver()
        return requests

    page.context.remove_listener("request", in_flight.sent)
    page.context.on("request", sent)
    page.context.on("requestfinished", barrier_ended)
    page.context.on("requestfailed", barrier_ended)
    monkeypatch.setattr(in_flight, "of", first_read)
    page.goto("/login/")
    tab = page.context.new_page()
    tab.route("**/held-request", lambda route: None)
    tab.goto("/login/")
    tab.evaluate(
        """() => {
          const clear = window.clearTimeout;
          window.clearTimeout = (id) => {
            window.clearTimeout = clear;
            fetch('/held-request');
            clear(id);
          };
        }"""
    )
    monkeypatch.setattr(InFlight, "TIMEOUT_MS", 300)
    started = time.monotonic()
    close_tab(page, tab)
    assert time.monotonic() - started >= InFlight.TIMEOUT_MS / 1000
    assert in_flight.closed_with == [f"GET {page.url.rsplit('/', 2)[0]}/held-request"]
    in_flight.closed_with.clear()


@pytest.mark.chromium_only(
    reason="a CDP session: the test checks Chromium's URL block ends with it"
)
@pytest.mark.parametrize("freeze", [False, True])
def test_a_cdp_block_ends_with_its_session(page, event, freeze):
    """Why `close_tab` keeps its block's CDP session open until the tab
    closes (#409): a tab that keeps sending, under Chromium's block of
    every request through a CDP session, sends to the server again once
    that session detaches, and so it does with the page frozen through the
    session first."""
    page.goto("/login/")
    tab = page.context.new_page()
    tab.goto("/login/")
    keep_sending(tab, "fetch")
    blocker = tab.context.new_cdp_session(tab)
    blocker.send("Network.enable")
    blocker.send("Network.setBlockedURLs", {"urls": ["*"]})
    with tab.expect_event("requestfailed", lambda r: r.url.endswith("/login/?again")):
        pass
    if freeze:
        blocker.send("Page.setWebLifecycleState", {"state": "frozen"})
    blocker.detach()
    with tab.expect_event("requestfinished", lambda r: r.url.endswith("/login/?again")):
        pass
    close_tab(page, tab)
    assert page.in_flight.closed_with == []


def test_close_tab_closes_a_tab_that_never_loaded(page, event):
    """`close_tab` closes a tab still on `about:blank`, as the settle does
    every other tab of the context."""
    page.goto("/login/")
    close_tab(page, page.context.new_page())
    assert page.in_flight.closed_with == []


def answer_the_poll(route):
    """A 204, as the port's polls answer when nothing changed. An empty 200
    that the page never reads fails with `net::ERR_ABORTED` while the page
    is still open (`test_an_unread_empty_200_is_an_abort`), so a poll the
    settle tests answered that way failed them at teardown (#224)."""
    route.fulfill(status=204)


def start_a_fast_poll(page):
    """Start a 10 ms poll, and return once its first request is out, so the
    settle always meets a poll that has already sent. Without that wait,
    whether the poll had sent first was down to timing: with the empty 200
    above the settle tests failed only a few load runs in 50, where with
    the wait they fail every run (#224)."""
    with page.expect_request("**/held-request"):
        page.evaluate("() => setInterval(() => fetch('/held-request'), 10)")


@pytest.mark.chromium_only(
    reason=(
        "Chromium's net::ERR_ABORTED for an empty 200 the page never reads, which "
        "WebKit ends as finished"
    )
)
def test_an_unread_empty_200_is_an_abort(page, page_errors, event):
    """Chromium ends an empty 200 that the page never reads with
    `net::ERR_ABORTED`, while the page is still open, and a 204 that the
    page never reads finishes (#224). Hence `answer_the_poll`."""
    page_errors.allow(r"/empty-200 net::ERR_ABORTED$")
    page.route("**/empty-200", lambda route: route.fulfill(body=""))
    page.route("**/held-request", answer_the_poll)
    page.goto("/login/")
    with page.expect_event(
        "requestfailed", lambda r: r.url.endswith("/empty-200")
    ) as failed:
        page.evaluate("() => { fetch('/empty-200'); }")
    assert failed.value.failure == "net::ERR_ABORTED"
    with page.expect_event(
        "requestfinished", lambda r: r.url.endswith("/held-request")
    ):
        page.evaluate("() => { fetch('/held-request'); }")


def test_the_settle_after_a_test_stops_a_fast_poll(page, event):
    """A poll faster than the drain's 50 ms check could start a request
    after the drain and meet the database flush (the replay page's 250 ms
    poll, a Postgres deadlock in #53). The settle stops every timer first."""
    page.route("**/held-request", answer_the_poll)
    page.goto("/login/")
    sent = []
    page.on("request", lambda r: sent.append(r))
    start_a_fast_poll(page)
    assert _settle(page) == []
    after = len(sent)
    page.wait_for_timeout(200)
    # One read after the wait: the point is that nothing more was sent.
    assert len(sent) == after


def test_the_settle_drains_a_request_sent_as_it_stops(page, event, monkeypatch):
    """A poll's last tick can send in the task that stops the timers, and
    its `request` event reach Python after the stop returns. The drain then
    found nothing out and returned (1 run in 50 under load, #224 retro).
    Here the tick is held in that task: `clearTimeout` sends first."""
    held = []
    page.route("**/held-request", lambda route: held.append(route))
    page.goto("/login/")
    page.evaluate(
        """() => {
          const clear = window.clearTimeout;
          window.clearTimeout = (id) => {
            window.clearTimeout = clear;
            fetch('/held-request');
            clear(id);
          };
        }"""
    )
    monkeypatch.setattr(InFlight, "TIMEOUT_MS", 300)
    assert _settle(page) == [f"GET {page.url.rsplit('/', 2)[0]}/held-request"]
    held[0].fulfill(status=204)
    assert page.in_flight.drain(page) == []


# How late the barrier test's routes answer.
LATE_S = 1.3


def test_the_barrier_outwaits_a_shortened_drain_timeout(page, event, monkeypatch):
    """A test that shortens `InFlight.TIMEOUT_MS` to 300 ms leaves the
    barrier its own wait: under CI load the barrier's end came after 300 ms,
    and the settle raised `Timeout 300ms exceeded` (#545). Here every route
    answers LATE_S late; the page's own route, which turns interception on,
    answers nothing, so only the barrier's is late. The slack is
    BARRIER_TIMEOUT_MS / 1000 - LATE_S, 8.7 s; with the fix reverted the
    barrier's wait ends LATE_S - 0.3, 1.0 s, before the answer."""
    fulfill = Route.fulfill

    def late(route, **kwargs):
        time.sleep(LATE_S)
        fulfill(route, **kwargs)

    page.route("**/held-request", answer_the_poll)
    page.goto("/login/")
    monkeypatch.setattr(Route, "fulfill", late)
    monkeypatch.setattr(InFlight, "TIMEOUT_MS", 300)
    assert _settle(page) == []
    assert conftest.BARRIER_TIMEOUT_MS / 1000 - LATE_S == pytest.approx(8.7)
    assert LATE_S - InFlight.TIMEOUT_MS / 1000 == pytest.approx(1.0)


def test_the_settle_sends_no_barrier_from_a_blank_page(page):
    """A page that never left `about:blank` has no server to fetch from; a
    barrier there would wait out its timeout."""
    sent = []
    page.on("request", lambda r: sent.append(r))
    assert _settle(page) == []
    assert sent == []


def test_the_settle_stops_the_polls_of_a_page_on_a_fake_clock(page, event):
    """Playwright's clock numbers its timers from 1e12, so clearing every id
    from 0 spun the renderer for hours and hung the whole run (test_toasts,
    #53 retro). The settle clears only the ids a page can hold."""
    page.clock.install()
    page.route("**/held-request", answer_the_poll)
    page.goto("/login/")
    start_a_fast_poll(page)
    assert _settle(page) == []
    sent = []
    page.on("request", lambda r: sent.append(r))
    page.clock.run_for(1000)
    page.wait_for_timeout(100)
    # One read after the wait: the point is that nothing more was sent.
    assert sent == []


# The renderer main thread's CPU time the settle on a fake-clock page may
# take (#347, #659).
FAKE_CLOCK_SETTLE_CPU_S = 0.25


def renderer_cpu_time(session) -> float:
    """The CPU time, in seconds, the main thread of the renderer `session`
    is attached to has spent so far: CDP's `ThreadTime`, which needs
    `Performance.enable` first."""
    metrics = session.send("Performance.getMetrics")["metrics"]
    return {m["name"]: m["value"] for m in metrics}["ThreadTime"]


@pytest.mark.chromium_only(
    reason="CDP's Performance.getMetrics, the renderer main thread's CPU time"
)
def test_the_settle_on_a_fake_clock_spends_little_renderer_time(page, event):
    """STOP_TIMERS cleared the native id range through the fake clock's
    `clearTimeout`, which builds an Error for each id below its own, and
    blocked the renderer, during which a resumed fake clock ran on toward
    kiosk.js's give-up (#347). Under the fake clock it now clears only the
    clock's own ids. The bound is on the CPU time the renderer's main thread
    spends over the settle, not on the wall clock: on a loaded host the
    settle's round trips to the browser and the server took longer than
    #347's blocked renderer while the renderer spent little CPU (#659). The
    slack is FAKE_CLOCK_SETTLE_CPU_S less that CPU time (`slack`), which the
    PR body measures beside #347's clear and a should-pass mutation that
    clears a tenth of its ids. The page polls once a second, not at
    `start_a_fast_poll`'s pace: each poll's fetch costs the renderer CPU,
    and on a host loaded far past D101 a fast poll that ran on through a
    long settle spent more than the bound (#659)."""
    page.clock.install()
    page.route("**/held-request", answer_the_poll)
    page.goto("/login/")
    with page.expect_request("**/held-request"):
        page.evaluate(
            "() => { fetch('/held-request');"
            " setInterval(() => fetch('/held-request'), 1000); }"
        )
    session = page.context.new_cdp_session(page)
    session.send("Performance.enable")
    started = renderer_cpu_time(session)
    assert _settle(page) == []
    took = renderer_cpu_time(session) - started
    slack = FAKE_CLOCK_SETTLE_CPU_S - took
    assert slack > 0, (
        f"the settle took {took:.3f} s of the renderer's main thread, "
        "over FAKE_CLOCK_SETTLE_CPU_S"
    )


def test_stop_timers_stops_a_poll_set_after_a_pending_animation_frame(page, event):
    """The fake clock's `clearTimeout` throws on the id of a pending
    `requestAnimationFrame`, so STOP_TIMERS stopped at that id and left
    every later timer running (#347). Here the frame is requested before
    the poll, on a paused clock, so it is still pending at the stop.
    `stop_timers` runs alone, as `close_tab` and `stop_the_kiosk` run it:
    the settle's request freeze would hide a timer left running."""
    pause_clock_at(page, datetime(2026, 1, 1, 12, 0))
    page.route("**/held-request", answer_the_poll)
    page.goto("/login/")
    page.evaluate(
        """() => {
          requestAnimationFrame(() => {});
          setInterval(() => fetch('/held-request'), 10);
        }"""
    )
    stop_timers(page)
    sent = []
    page.on("request", lambda r: sent.append(r))
    page.clock.run_for(1000)
    page.wait_for_timeout(100)
    # One read after the wait: the point is that nothing more was sent.
    assert sent == []


def test_the_settle_stops_a_timer_that_loads_images(page, event):
    """The settle's request freeze stops fetch and XMLHttpRequest only; a
    timer that loads an image is stopped by clearing the timers."""
    page.route("**/held-request*", answer_the_poll)
    page.goto("/login/")
    with page.expect_request("**/held-request*"):
        page.evaluate(
            """() => {
              let n = 0;
              setInterval(() => { new Image().src = '/held-request?' + n++; }, 10);
            }"""
        )
    assert _settle(page) == []
    sent = []
    page.on("request", lambda r: sent.append(r))
    page.wait_for_timeout(200)
    # One read after the wait: the point is that nothing more was sent.
    assert sent == []


def test_the_settle_stops_a_poll_set_before_the_fake_clock(page, event):
    """A poll set before `page.clock.install()` runs on a native timer,
    which STOP_TIMERS leaves running under the clock. The settle's request
    freeze stops its requests (#347 review)."""
    page.route("**/held-request", answer_the_poll)
    page.goto("/login/")
    start_a_fast_poll(page)
    page.clock.install()
    assert _settle(page) == []
    sent = []
    page.on("request", lambda r: sent.append(r))
    page.wait_for_timeout(200)
    # One read after the wait: the point is that nothing more was sent.
    assert sent == []


# Polls that send their next request only once the last reply is handled,
# each to /held-request, a frame's among them, and when each has its next
# request ready: htmx's `every` queues a trigger that comes while its
# request is out.
REPLY_POLLS = {
    "setTimeout": (
        """() => {
          const poll = () => fetch('/held-request').then(() => setTimeout(poll, 10));
          poll();
        }""",
        "() => true",
    ),
    "setInterval": (
        """() => {
          const poll = () => fetch('/held-request').then(() => setInterval(poll, 10));
          poll();
        }""",
        "() => true",
    ),
    "fetch-chain": (
        """() => {
          const poll = () => fetch('/held-request').then((r) => r.text()).then(poll);
          poll();
        }""",
        "() => true",
    ),
    "animation-frame": (
        """() => {
          let out = false;
          const loop = () => {
            if (!out) {
              out = true;
              fetch('/held-request').then(() => { out = false; });
            }
            requestAnimationFrame(loop);
          };
          requestAnimationFrame(loop);
        }""",
        "() => true",
    ),
    "frame-fetch-chain": (
        """() => {
          const frame = document.createElement('iframe');
          document.body.append(frame);
          const w = frame.contentWindow;
          const poll = () => w.fetch('/held-request').then((r) => r.text()).then(poll);
          poll();
        }""",
        "() => true",
    ),
    "htmx-every": (
        """() => {
          const poll = document.createElement('div');
          poll.id = 'poll';
          poll.setAttribute('hx-get', '/held-request');
          poll.setAttribute('hx-trigger', 'every 20ms');
          poll.setAttribute('hx-swap', 'none');
          document.body.append(poll);
          htmx.process(poll);
        }""",
        # htmx's private queue on the element (htmx-2.0.4.min.js,
        # `queuedRequests`).
        "() => document.getElementById('poll')['htmx-internal-data']"
        ".queuedRequests?.length > 0",
    ),
}


@pytest.mark.parametrize("source", REPLY_POLLS)
def test_a_reply_handled_after_the_stop_starts_no_request(
    page, page_errors, event, monkeypatch, source
):
    """A poll whose reply lands after the stop sent its next request after
    the drain came back empty: on a new timer (#317's results-by-racer
    kiosk, #347), from the reply's own handler, from an animation frame,
    and from htmx's queue, with no timer at all (#347 review). The settle
    now also stops the page's fetch and XMLHttpRequest. Here the reply is
    released from Python after the barrier, the settle's last stop."""
    held = []
    page.route("**/held-request", lambda route: held.append(route))
    page.goto("/login/")
    start, ready = REPLY_POLLS[source]
    page.evaluate(start)
    wait_until(page, lambda: held, "the poll's request")
    page.wait_for_function(ready, timeout=InFlight.TIMEOUT_MS)
    barrier = conftest._barrier

    def barrier_then_reply(tab):
        barrier(tab)
        held.pop().fulfill(status=204)

    sent = []
    page.on("request", lambda r: r.url.endswith("/held-request") and sent.append(r))
    with monkeypatch.context() as patch:
        patch.setattr(conftest, "_barrier", barrier_then_reply)
        assert _settle(page) == []
    page.wait_for_timeout(500)
    # One read after the wait: the point is that no request was tried
    # again, blocked or not.
    assert sent == []
    assert page_errors.errors == []


# What a reply handled after the stops can send by neither the page's fetch
# nor its XMLHttpRequest, each to /held-request (#409's review of PR #424,
# its probes; kiosk-awards.js sets an image in a reply's handler, kiosk.js
# navigates on one): an image, a beacon, a fetch from a frame made then,
# and a navigation to a document that polls.
LEAKS = {
    "image": "new Image().src = '/held-request?image';",
    "beacon": "navigator.sendBeacon('/held-request');",
    "new-frame": """const frame = document.createElement('iframe');
      document.body.append(frame);
      frame.contentWindow.fetch('/held-request');""",
    "navigation": "location.href = '/login/?nav';",
}


@pytest.mark.parametrize("source", LEAKS)
def test_the_settle_blocks_what_the_stops_leave(
    page, page_errors, event, monkeypatch, source
):
    """The stubs of the page's own fetch and XMLHttpRequest leave an image,
    a beacon, a frame made after them and a new document free to send; the
    settle then has Chromium block every request of the page. A frame or
    document made after the block gets the stubs too, so no fetch of its
    fails into a handler (a `pageerror` here). The reply is held until the
    block is on."""
    page.route("**/held-request*", answer_the_poll)
    first = []
    page.route(lambda url: url.endswith("?first"), lambda route: first.append(route))
    page.add_init_script(
        """if (location.search === '?nav') addEventListener('DOMContentLoaded', () => {
          fetch('/held-request');
        });"""
    )
    page.goto("/login/")
    with page.expect_request(lambda r: r.url.endswith("?first")):
        page.evaluate(
            """(leak) => {
              fetch('/held-request?first').then(() => new Function(leak)());
            }""",
            LEAKS[source],
        )
    block = conftest.block_sending
    reached = []

    def block_then_reply(tab):
        block(tab)
        page.on(
            "requestfinished",
            lambda r: not r.url.endswith("?first") and reached.append(r),
        )
        first.pop().fulfill(status=204)

    with monkeypatch.context() as patch:
        patch.setattr(conftest, "block_sending", block_then_reply)
        assert _settle(page) == []
    page.wait_for_timeout(300)
    # One read after the wait: the point is that nothing reached a reply.
    assert reached == []
    assert page_errors.errors == []


@pytest.mark.chromium_only(
    reason="a CDP session: the test blocks a request with Network.setBlockedURLs"
)
def test_a_blocked_request_before_the_settle_is_a_page_error(page, page_errors, event):
    """The page errors drop a request the settle's block failed, and only
    after the settle: the same failure before it still counts."""
    page.goto("/login/")
    session = page.context.new_cdp_session(page)
    session.send("Network.enable")
    session.send("Network.setBlockedURLs", {"urls": ["*held-request"]})
    with page.expect_event("requestfailed"):
        page.evaluate("() => { fetch('/held-request').catch(() => {}); }")
    session.detach()
    url = f"{page.url.rsplit('/', 2)[0]}/held-request"
    assert page_errors.errors == [f"request failed: {url} {BLOCKED[0]}"]
    page_errors.errors.clear()


@pytest.mark.chromium_only(
    reason="a CDP session: the test fails a request inside the block's own CDP start"
)
def test_a_request_the_block_fails_while_it_starts_is_no_page_error(
    page, page_errors, event, monkeypatch
):
    """Playwright hands the page's events over while a CDP send waits for
    its reply, so a request the URL block fails can reach the page errors
    before `block_sending` returns: a thumbnail's kiosk.css and logo, on a
    board swapped in as the settle ran (#451). Here an image is loaded, and
    its failure waited for, as soon as the URL block's send returns."""
    page.route("**/held-request*", answer_the_poll)
    page.goto("/login/")
    new_session = page.context.new_cdp_session
    failures = []

    def session_that_fails_an_image(target):
        session = new_session(target)
        send = session.send

        def send_then_fail_an_image(method, params=None):
            reply = send(method, params)
            if method == "Network.setBlockedURLs":
                with page.expect_event("requestfailed") as failed:
                    page.evaluate("() => { new Image().src = '/held-request?early'; }")
                failures.append(failed.value.failure)
            return reply

        session.send = send_then_fail_an_image
        return session

    monkeypatch.setattr(page.context, "new_cdp_session", session_that_fails_an_image)
    assert _settle(page) == []
    assert failures == [BLOCKED[0]]
    assert page_errors.errors == []


def test_the_block_outlasts_the_settle(page, event):
    """The block ends with its CDP session (#409, PR #424), so the session
    stays open after the settle returns: an image the page asks for later
    is still blocked."""
    page.route("**/held-request*", answer_the_poll)
    page.goto("/login/")
    assert _settle(page) == []
    page.wait_for_timeout(100)
    with page.expect_event("requestfailed") as failed:
        page.evaluate("() => { new Image().src = '/held-request?later'; }")
    assert failed.value.failure == BLOCKED[0 if engine(page) == "chromium" else 2]


@pytest.mark.chromium_only(
    reason=(
        "route.abort()'s error code: WebKit fails every abort with the block's own "
        "text (test_webkit_names_every_abort_alike), so a failure after the block "
        "reads as the block's"
    )
)
def test_another_failure_after_the_settle_is_a_page_error(
    page, page_errors, event, monkeypatch
):
    """After the settle the page errors drop the block's failures only: a
    request sent before the block that fails otherwise still counts."""
    held = []
    page.route("**/held-request", lambda route: held.append(route))
    page.goto("/login/")
    with page.expect_request("**/held-request"):
        page.evaluate("() => { fetch('/held-request').catch(() => {}); }")
    block = conftest.block_sending

    def block_then_abort(tab):
        block(tab)
        held.pop().abort()

    with monkeypatch.context() as patch:
        patch.setattr(conftest, "block_sending", block_then_abort)
        assert _settle(page) == []
    url = f"{page.url.rsplit('/', 2)[0]}/held-request"
    wait_until(page, lambda: len(page_errors.errors) > 1, "the console error")
    assert sorted(page_errors.errors) == [
        "console: Failed to load resource: net::ERR_FAILED",
        f"request failed: {url} net::ERR_FAILED",
    ]
    page_errors.errors.clear()


# kiosk.css's font stack, and the name of the font Chromium draws it in.
KIOSK_FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif'


def drawn_font(page) -> list[str]:
    page.set_content(f"<p style='font-family: {KIOSK_FONT}'>Heat 100</p>")
    cdp = page.context.new_cdp_session(page)
    cdp.send("DOM.enable")
    cdp.send("CSS.enable")
    root = cdp.send("DOM.getDocument")["root"]["nodeId"]
    node = cdp.send("DOM.querySelector", {"nodeId": root, "selector": "p"})
    fonts = cdp.send("CSS.getPlatformFontsForNode", {"nodeId": node["nodeId"]})
    return [font["familyName"] for font in fonts["fonts"]]


@pytest.mark.chromium_only(
    reason="CDP's CSS.getPlatformFontsForNode, which names the font drawn"
)
@pytest.mark.parametrize("family", ["DejaVu Sans", "Liberation Sans"])
def test_a_forced_font_draws_the_kiosk(
    browser_type, browser_type_launch_args, tmp_path, family
):
    """`DERBYNET_BROWSER_FONT` draws kiosk.css's stack in the font it names,
    whatever this machine's own sans-serif is. Two families, so one of them
    differs from the machine's default."""
    env = font_config(family, tmp_path)
    browser = browser_type.launch(**{**browser_type_launch_args, "env": env})
    try:
        assert drawn_font(browser.new_page()) == [family]
    finally:
        browser.close()


def test_a_font_not_installed_is_refused(tmp_path):
    """fontconfig falls back without a word, so a misspelt family would run
    the suite in this machine's font."""
    with pytest.raises(pytest.UsageError, match="not installed"):
        font_config("No Such Font Sans", tmp_path)


@pytest.mark.chromium_only(
    reason="CDP's CSS.getPlatformFontsForNode, which names the font drawn"
)
def test_the_page_draws_the_font_asked_for(page):
    """The `page` fixture draws kiosk.css's stack in `DERBYNET_BROWSER_FONT`
    when it is set, and in this machine's fontconfig sans-serif when not."""
    family = (
        os.environ.get("DERBYNET_BROWSER_FONT")
        or subprocess.run(
            ["fc-match", "-f", "%{family[0]}", "sans-serif"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    assert drawn_font(page) == [family]


SERVER_DIR = Path(__file__).resolve().parents[3]
# #282's command: a test outside browser/ named between two browser files.
SPLIT_ARGS = [
    "ui/tests/browser/test_shell.py",
    "ui/tests/test_kiosk_screens_tool.py",
    "ui/tests/browser/test_kiosk_names.py",
]


def test_a_browser_file_named_after_one_outside_keeps_the_harness():
    """pytest 9.1 bound a conftest's fixtures to the first collector of its
    folder, so a browser file named after a file outside browser/ lost all
    of them (pytest-dev/pytest#14635, fixed in 9.2.0): no phone and desktop
    sizes, and no `_async_unsafe`, so every test errored at setup with
    `SynchronousOnlyOperation` (#282). `--setup-plan` collects and plans the
    fixtures without running a test, in its own process, as #282's command
    was run."""
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_ADDOPTS"}
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-m",
            "browser",
            "-p",
            "no:xdist",
            "-p",
            "no:cacheprovider",
            "--setup-plan",
            "-k",
            "test_long_names_show_whole",
            *SPLIT_ARGS,
        ],
        cwd=SERVER_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    out = result.stdout
    assert result.returncode == 0, out + result.stderr
    names = "ui/tests/browser/test_kiosk_names.py::test_long_names_show_whole"
    assert f"{names}[phone-chromium]" in out
    assert f"{names}[desktop-chromium]" in out
    assert re.search(r"^ *SETUP +S _async_unsafe$", out, re.M), out


def collected(path, *fixtures):
    return SimpleNamespace(
        fspath=path,
        nodeid=f"{path.name}::t",
        fixturenames=fixtures,
        add_marker=lambda mark: None,
    )


def test_a_browser_test_without_the_harness_fails_the_run():
    """`check_harness` turns #282's setup errors into one usage error at
    collection, for a test under browser/ only, and names the first test
    that lost the harness."""
    here = Path(__file__).parent
    kept = collected(here / "test_a.py", "page", "_async_unsafe")
    lost = collected(here / "test_b.py", "page")
    later = collected(here / "test_d.py", "page")
    outside = collected(here.parent / "test_c.py", "page")
    check_harness([kept, outside], here)
    with pytest.raises(pytest.UsageError, match=r"^test_b\.py::t lost .*#14635"):
        check_harness([kept, outside, lost, later], here)


def test_the_collection_hook_runs_the_harness_check():
    """The browser conftest's `pytest_collection_modifyitems` calls
    `check_harness` on the items it marks, so a collection that lost the
    harness stops there."""
    from ui.tests.browser import conftest

    here = Path(conftest.__file__).parent
    with pytest.raises(pytest.UsageError, match=r"^test_b\.py::t lost "):
        conftest.pytest_collection_modifyitems([collected(here / "test_b.py", "page")])


class Sent:
    """A stand-in request of `resource_type`, sent by `frame`."""

    def __init__(self, frame, resource_type):
        self.frame = frame
        self.resource_type = resource_type

    def is_navigation_request(self):
        return False


class RefusedFrame:
    """A request whose `frame` Playwright refuses, as it does a
    `target="_blank"` popup's navigation request."""

    def __init__(self, resource_type):
        self.resource_type = resource_type

    @property
    def frame(self):
        from playwright.sync_api import Error

        raise Error("Frame for this navigation request is not available")


# A page with an iframe and a `target="_blank"` link to a popup.
FRAME_AND_BLANK_LINK = """() => {
  const frame = document.createElement('iframe');
  frame.src = '/frame-target?first';
  document.body.append(frame);
  const link = document.createElement('a');
  link.href = '/popup-target';
  link.target = '_blank';
  link.id = 'blank-link';
  link.textContent = 'Open';
  document.body.prepend(link);
}"""
MOVE_THE_IFRAME = (
    "() => { document.querySelector('iframe').src = '/frame-target?second'; }"
)


def test_a_navigation_keeps_a_request_whose_frame_is_refused(page, event):
    """When a frame navigates, the harness drops that frame's own requests
    of the types in `InFlight.ORPHANED`, and keeps its document request,
    another frame's request and a request whose frame Playwright refuses
    (#378). Only a navigation request has its frame refused, and that is a
    document, which `ORPHANED` never holds
    (`test_a_blank_link_followed_while_a_frame_navigates_is_tracked`), so
    these requests are stand-ins, put in the page's set while its iframe
    navigates."""
    page.route(
        "**/frame-target?*",
        lambda route: route.fulfill(body="<p>frame</p>", content_type="text/html"),
    )
    page.goto("/login/")
    with page.expect_event(
        "framenavigated", lambda f: f.url.endswith("/frame-target?first")
    ):
        page.evaluate(FRAME_AND_BLANK_LINK)
    iframe = next(f for f in page.frames if f.url.endswith("/frame-target?first"))
    own = Sent(iframe, "fetch")
    document = Sent(iframe, "document")
    others = Sent(page.main_frame, "fetch")
    refused = RefusedFrame("fetch")
    stand_ins = {own, document, others, refused}
    page.in_flight.requests |= stand_ins
    try:
        with page.expect_event(
            "framenavigated", lambda f: f.url.endswith("/frame-target?second")
        ):
            page.evaluate(MOVE_THE_IFRAME)
        left = page.in_flight.requests & stand_ins
    finally:
        # The drain after the test names what is left, and a stand-in has
        # no method or url.
        page.in_flight.requests -= stand_ins
    assert left == {document, others, refused}


def test_a_blank_link_followed_while_a_frame_navigates_is_tracked(page, event):
    """A `target="_blank"` link sends the popup's navigation request before
    Playwright has a page for the popup, and `request.frame` raises for that
    request. While it was out, the opener's iframe navigated, and
    `InFlight.navigated`, which read every request's frame, raised from the
    `framenavigated` listener; the test's next call failed with it (#344's
    Preview test, whose thumbnails swap; #378). The harness now keeps
    tracking that request, and drains it once the popup's page loads. It is
    a document request, and the opener's own `request` listener never sees
    it, since Playwright gives it no page; so a recorder there that reads
    `request.frame`, as `test_kiosk_thumbnails.py`'s does, never meets it."""
    held = []
    page.context.route("**/popup-target", lambda route: held.append(route))
    page.route(
        "**/frame-target?*",
        lambda route: route.fulfill(body="<p>frame</p>", content_type="text/html"),
    )
    on_the_opener = []
    page.on("request", lambda r: on_the_opener.append(r.url))
    page.goto("/login/")
    with page.expect_event(
        "framenavigated", lambda f: f.url.endswith("/frame-target?first")
    ):
        page.evaluate(FRAME_AND_BLANK_LINK)
    page.click("#blank-link")
    wait_until(page, lambda: held, "the popup's request")
    assert len(held) == 1
    request = held[0].request
    assert request.resource_type == "document"
    assert request.is_navigation_request()
    # The popup has no page yet while its request is held.
    assert page.context.pages == [page]
    page.evaluate(MOVE_THE_IFRAME)
    wait_until(
        page,
        lambda: any(f.url.endswith("/frame-target?second") for f in page.frames),
        "the iframe's navigation",
    )
    assert [r.url for r in page.in_flight.requests if "popup-target" in r.url] == [
        request.url
    ]
    # No tab is known to have sent it, and asking does not raise.
    assert request not in page.in_flight.of(page)
    with page.context.expect_page() as opened:
        held[0].fulfill(body="<p>popup</p>", content_type="text/html")
    popup = opened.value
    expect(popup.locator("p")).to_have_text("popup")
    assert page.in_flight.drain(page) == []
    assert not [url for url in on_the_opener if "popup-target" in url]
    close_tab(page, popup)


@pytest.mark.chromium_only(
    reason="a CDP session: the test blocks the barrier with Network.setBlockedURLs"
)
def test_the_barrier_blocked_before_the_settle_is_a_page_error(
    page, page_errors, event
):
    """The page errors drop the settle's blocked barrier, and only once the
    settle sent it: the same failure before then still counts."""
    page.goto("/login/")
    session = page.context.new_cdp_session(page)
    session.send("Network.enable")
    session.send("Network.setBlockedURLs", {"urls": [f"*{conftest.SETTLE_BARRIER}"]})
    with page.expect_event("requestfailed"):
        page.evaluate(
            "(url) => { fetch(url).catch(() => {}); }", conftest.SETTLE_BARRIER
        )
    session.detach()
    url = f"{page.url.rsplit('/', 2)[0]}{conftest.SETTLE_BARRIER}"
    assert page_errors.errors == [f"request failed: {url} {BLOCKED[0]}"]
    page_errors.errors.clear()


@pytest.mark.chromium_only(
    reason="a CDP session: the test blocks a request with Network.setBlockedURLs"
)
def test_another_request_blocked_after_the_barrier_is_a_page_error(
    page, page_errors, event, monkeypatch
):
    """The page errors drop the barrier's failure alone: another request
    blocked once the barrier is sent, before the settle's own block, still
    counts."""
    page.goto("/login/")
    block = conftest.block_sending

    def fail_one_then_block(tab):
        session = tab.context.new_cdp_session(tab)
        session.send("Network.enable")
        session.send("Network.setBlockedURLs", {"urls": ["*held-request"]})
        # A stylesheet, which no stop stubs (#409's PR #424 stubs images).
        with tab.expect_event("requestfailed"):
            tab.evaluate(
                """() => document.head.append(Object.assign(
                  document.createElement('link'),
                  {rel: 'stylesheet', href: '/held-request'}))"""
            )
        session.detach()
        block(tab)

    monkeypatch.setattr(conftest, "block_sending", fail_one_then_block)
    assert _settle(page) == []
    url = f"{page.url.rsplit('/', 2)[0]}/held-request"
    assert page_errors.errors == [f"request failed: {url} {BLOCKED[0]}"]
    page_errors.errors.clear()


# Fetches /login/?held in the task that sends the barrier, just before it.
FETCH_BEFORE_THE_BARRIER = """() => {
  const send = window.fetch.bind(window);
  window.fetch = (url, ...rest) => {
    if (String(url).endsWith('settle-barrier')) send('/login/?held').catch(() => {});
    return send(url, ...rest);
  };
}"""


@pytest.mark.parametrize("route", ["page", "context", "none"])
def test_the_barrier_follows_a_fetch_sent_before_it(
    page, page_errors, event, monkeypatch, route
):
    """The barrier's end reaches Python after the `request` event of a fetch
    the page sent just before it, with a route on the page, on its context,
    or none: Playwright reports a request by the Fetch domain where a route
    has it intercepting, and a blocked barrier there came first (#347). The
    fetch is held, by the route or by the server, until the barrier is in."""
    gate = threading.Event()
    held = []

    def hold(sender, environ, **kwargs):
        if environ.get("QUERY_STRING") == "held":
            gate.wait(InFlight.TIMEOUT_MS / 1000)

    request_started.connect(hold, weak=False)
    if route == "page":
        page.route("**/login/?held", lambda r: held.append(r))
    elif route == "context":
        page.context.route("**/login/?held", lambda r: held.append(r))
    seen = []
    page.on("request", lambda r: r.url.endswith("?held") and seen.append(r))
    barrier = conftest._barrier
    at_barrier = []

    def barrier_then_release(tab):
        barrier(tab)
        at_barrier.append(len(seen))
        gate.set()
        for held_route in held:
            held_route.fulfill(status=204)

    try:
        page.goto("/login/")
        page.evaluate(FETCH_BEFORE_THE_BARRIER)
        monkeypatch.setattr(conftest, "_barrier", barrier_then_release)
        assert _settle(page) == []
    finally:
        gate.set()
        request_started.disconnect(hold)
    assert at_barrier == [1]
    assert page_errors.errors == []


# The commit and the barrier race, and the old barrier lost only in some
# runs, fewer under load (#347): each size runs the test this many times.
COMMIT_RACES = 3


@pytest.mark.parametrize("attempt", range(COMMIT_RACES))
def test_the_settle_sees_every_request_of_a_page_that_commits_as_it_starts(
    page, page_errors, event, monkeypatch, attempt
):
    """The settle ran while a navigation was out: a test that failed in
    `log_in` with the login POST held (#347 gap 1). Its stop waits for the
    new document's commit, and the barrier's `page.route` then turned
    Playwright's interception on as the commit landed. The new document's
    requests then reached the server with no `request` event, the barrier's
    among them: a 404 and a 10 s wait for its end (#316's log). Here the
    server holds a navigation until the settle's first stop, and the held
    page fetches once as it loads. The barrier now never reaches the
    server, and every request the server gets after the release has its
    `request` event."""
    gate = threading.Event()
    held = []
    after = []

    def hold(sender, environ, **kwargs):
        if environ.get("QUERY_STRING") == "held":
            held.append(environ["PATH_INFO"])
            gate.wait(InFlight.TIMEOUT_MS / 1000)
        elif gate.is_set():
            after.append(environ["PATH_INFO"])

    request_started.connect(hold, weak=False)
    page.add_init_script(
        "if (location.search === '?held') fetch('/login/?from-the-held-page');"
    )
    try:
        page.goto("/login/?all")
        seen = []
        page.on(
            "request", lambda r: gate.is_set() and seen.append(urlsplit(r.url).path)
        )
        page.evaluate("() => { location.href = '/login/?held'; }")
        wait_until(page, lambda: held, "the held navigation at the server")
        stop = conftest.stop_timers

        def release_then_stop(tab):
            gate.set()
            stop(tab)

        with monkeypatch.context() as patch:
            patch.setattr(conftest, "stop_timers", release_then_stop)
            assert _settle(page) == []
        assert page.url.endswith("/login/?held")
    finally:
        gate.set()
        request_started.disconnect(hold)
    assert conftest.SETTLE_BARRIER not in after
    assert "/login/" in after, "the held page's own fetch reached the server"
    wait_until(
        page,
        lambda: not Counter(after) - Counter(seen),
        f"a request event for each of {after} (got {seen})",
    )
    assert page_errors.errors == []


# ----- a commit during the WebKit barrier's send (#553 review) ----------------

# Stand-ins for the settle's stop. The first reloads the page and never
# returns, so the commit ends its evaluate, once; run again, it sends the
# barrier. The second does so every time, SEND_MS after it starts, and never
# sends it.
SEND_MS = 100
RELOADS_ONCE = """(barrier) => {
  if (sessionStorage.getItem('reloaded')) return void fetch(barrier).catch(() => {});
  sessionStorage.setItem('reloaded', 'yes');
  location.reload();
  return new Promise(() => {});
}"""
RELOADS_EVERY_TIME = f"""() => {{
  setTimeout(() => location.reload(), {SEND_MS});
  return new Promise(() => {{}});
}}"""


# A scroll width read that reloads the page the first time.
RELOADS_ONCE_AS_IT_READS = """(() => {
  if (sessionStorage.getItem('reloaded')) return document.documentElement.scrollWidth;
  sessionStorage.setItem('reloaded', 'yes');
  location.reload();
  return new Promise(() => {});
})()"""


def test_the_teardown_reads_again_after_a_commit_ends_its_read(
    page, event, monkeypatch
):
    """A document that commits during the teardown's scroll width read ends
    the read with `CONTEXT_GONE`: the error page of the navigation the
    settle's block failed did, under load, once the test had ended (#651).
    Here the first read always reloads. The read now goes again from the
    document that committed."""
    page.goto("/login/")
    commits = []
    page.on("framenavigated", lambda frame: commits.append(frame))
    with monkeypatch.context() as patch:
        patch.setattr(conftest, "TEARDOWN_WIDTH", RELOADS_ONCE_AS_IT_READS)
        conftest._teardown_scroll(page)
    assert commits == [page.main_frame]


def test_the_teardown_fails_a_page_wider_than_its_viewport(page, event):
    """The teardown's read fails a page that scrolls sideways (#44 retro)."""
    page.goto("/login/")
    page.evaluate(
        """() => {
          const wide = document.createElement('div');
          wide.id = 'wide';
          wide.style.width = '5000px';
          wide.style.height = '1px';
          document.body.append(wide);
        }"""
    )
    with pytest.raises(AssertionError, match="px wide in"):
        conftest._teardown_scroll(page)
    page.evaluate("() => document.getElementById('wide').remove()")


def test_the_teardown_reads_no_page_a_commit_takes_off_http(page, event, monkeypatch):
    """A commit during the read to a document that is no http page, as the
    block's failed navigation commits Chromium's error page, ends the
    teardown's read: the teardown reads an http page only."""
    page.goto("/login/")
    with monkeypatch.context() as patch:
        patch.setattr(
            conftest,
            "TEARDOWN_WIDTH",
            # The teardown's own read, once the page is off http.
            f"""() => location.href === 'about:blank'
              ? ({conftest.TEARDOWN_WIDTH})()
              : (location.href = 'about:blank', new Promise(() => {{}}))""",
        )
        conftest._teardown_scroll(page)
    assert page.url == "about:blank"


def test_the_teardown_raises_any_other_error_of_its_read(page, event, monkeypatch):
    """Only a commit's error reads the scroll width again: any other ends
    the first read."""
    page.goto("/login/")
    with monkeypatch.context() as patch:
        patch.setattr(
            conftest,
            "TEARDOWN_WIDTH",
            """(() => {
              window.reads = (window.reads || 0) + 1;
              throw new Error('no commit');
            })()""",
        )
        with pytest.raises(Error, match="no commit"):
            conftest._teardown_scroll(page)
    # one read: `_teardown_scroll` has returned, so the page reads no more;
    # `window.reads` counts the reads, which must be the first alone.
    assert page.evaluate("() => window.reads") == 1


def test_the_teardown_gives_up_on_time_when_every_read_ends_in_a_commit(
    page, event, monkeypatch
):
    """A page that commits during every read never gives the teardown its
    width, and the teardown gave up only at pytest's timeout (#657 review).
    It gives up with the commit's error no sooner than SHORT_BARRIER_MS, and
    at most a pass after it, a pass being a read: SEND_MS, then the reload.
    So BARRIER_SLACK_S less that pass is the slack, as for the barriers."""
    bare = '<meta name="viewport" content="width=device-width"><title>Bare</title>'
    page.route(
        "**/bare-page",
        lambda route: route.fulfill(content_type="text/html", body=bare),
    )
    page.goto("/bare-page")
    with monkeypatch.context() as patch:
        patch.setattr(conftest, "BARRIER_TIMEOUT_MS", SHORT_BARRIER_MS)
        patch.setattr(conftest, "TEARDOWN_WIDTH", RELOADS_EVERY_TIME)
        start = time.monotonic()
        with pytest.raises(Error, match=conftest.CONTEXT_GONE):
            conftest._teardown_scroll(page)
        took = time.monotonic() - start
    assert SHORT_BARRIER_MS / 1000 <= took < SHORT_BARRIER_MS / 1000 + BARRIER_SLACK_S


@pytest.mark.chromium_only(reason="Chromium's error page, 980 px wide")
def test_the_teardown_reads_the_page_in_one_evaluate(
    page, page_errors, event, monkeypatch
):
    """Chromium's error page commits after the teardown's first evaluate
    returns. Had that evaluate only asked whether the page is on http, a
    second one would read the error page's 980 px and fail the phone (#657
    review). The teardown reads the protocol and the width in one."""
    page.goto("/login/")
    page.route("**/aborted", lambda route: route.abort())
    page_errors.allow(r"request failed: \S*/aborted net::ERR_FAILED$")
    evaluate, reads = page.evaluate, []

    def commits_after_the_first(expression, *args):
        result = evaluate(expression, *args)
        reads.append(expression)
        if len(reads) == 1:
            with page.expect_event("framenavigated"):
                evaluate("() => { location.href = '/aborted'; }")
        return result

    with monkeypatch.context() as patch:
        patch.setattr(page, "evaluate", commits_after_the_first)
        conftest._teardown_scroll(page)
    assert page.url.startswith("chrome-error") and len(reads) == 1
    page.goto("/login/")


def test_the_webkit_barrier_goes_again_after_a_commit_ends_its_send(
    page, event, monkeypatch
):
    """A document that commits during the barrier's send ends the evaluate
    with `CONTEXT_GONE`, which failed the settle of
    `test_the_settle_sees_every_request_of_a_page_that_commits_as_it_starts`
    in some runs under WebKit. The barrier now goes again from the document
    that committed, and ends. The route that answers it works in Chromium
    too, so the test runs there."""
    page.goto("/login/")
    commits = []
    page.on("framenavigated", lambda frame: commits.append(frame))
    with monkeypatch.context() as patch:
        patch.setattr(conftest, "STOP_SENDING", RELOADS_ONCE)
        conftest._webkit_barrier(page)
    assert commits == [page.main_frame]


def test_the_webkit_barrier_raises_any_other_error_of_its_send(
    page, event, monkeypatch
):
    """Only a commit's error sends the barrier again."""
    page.goto("/login/")
    with monkeypatch.context() as patch:
        patch.setattr(
            conftest, "STOP_SENDING", "() => { throw new Error('no commit'); }"
        )
        with pytest.raises(Error, match="no commit"):
            conftest._webkit_barrier(page)


# The barrier's wait in the test below, and how long past it the barrier may
# take to give up.
SHORT_BARRIER_MS = 2000
BARRIER_SLACK_S = 2.0


def test_the_webkit_barrier_gives_up_on_time_when_every_send_ends_in_a_commit(
    page, event, monkeypatch
):
    """A page that commits during every send never sends the barrier, and
    each pass of the wait then takes a send as well as the sleep the loop
    counted, so the wait outran BARRIER_TIMEOUT_MS several times over (#553
    review). It is now by the clock. Here the wait is SHORT_BARRIER_MS, each
    send takes SEND_MS, and the page has nothing else to load. The barrier
    gives up no sooner than the wait, and at most a pass after it:
    BARRIER_SLACK_S less that pass is the slack. Counting sleeps,
    the wait took the sends of all its passes longer, which is more."""
    bare = '<meta name="viewport" content="width=device-width"><title>Bare</title>'
    page.route(
        "**/bare-page",
        lambda route: route.fulfill(content_type="text/html", body=bare),
    )
    page.goto("/bare-page")
    with monkeypatch.context() as patch:
        patch.setattr(conftest, "BARRIER_TIMEOUT_MS", SHORT_BARRIER_MS)
        patch.setattr(conftest, "STOP_SENDING", RELOADS_EVERY_TIME)
        start = time.monotonic()
        with pytest.raises(
            AssertionError, match=f"did not end within {SHORT_BARRIER_MS} ms"
        ):
            conftest._webkit_barrier(page)
        took = time.monotonic() - start
    assert SHORT_BARRIER_MS / 1000 <= took < SHORT_BARRIER_MS / 1000 + BARRIER_SLACK_S
    passes = SHORT_BARRIER_MS // 20
    assert passes * SEND_MS / 1000 > BARRIER_SLACK_S


CHROMIUM_BARRIER = "the Chromium barrier: `_barrier` hands WebKit to `_webkit_barrier`"


@pytest.mark.chromium_only(reason=CHROMIUM_BARRIER)
def test_the_chromium_barrier_goes_again_after_a_commit_ends_its_send(
    page, event, monkeypatch
):
    """A document that commits during the barrier's send ends the evaluate
    with `CONTEXT_GONE`. Once `close_tab` sent the barrier (#577), a tab
    whose reply reloads it as its timers stop did so, and
    `test_close_tab_closes_a_tab_whose_reply_navigates` failed in some
    runs. Here the first send always reloads. The barrier now goes again
    from the document that committed, and ends, as in WebKit."""
    page.goto("/login/")
    commits = []
    page.on("framenavigated", lambda frame: commits.append(frame))
    with monkeypatch.context() as patch:
        patch.setattr(conftest, "STOP_SENDING", RELOADS_ONCE)
        conftest._barrier(page)
    assert commits == [page.main_frame]


@pytest.mark.chromium_only(reason=CHROMIUM_BARRIER)
def test_the_chromium_barrier_raises_any_other_error_of_its_send(
    page, event, monkeypatch
):
    """Only a commit's error sends the barrier again: any other ends the
    first send."""
    page.goto("/login/")
    with monkeypatch.context() as patch:
        patch.setattr(
            conftest,
            "STOP_SENDING",
            """() => {
              window.sends = (window.sends || 0) + 1;
              throw new Error('no commit');
            }""",
        )
        with pytest.raises(Error, match="no commit"):
            conftest._barrier(page)
    # one read: `_barrier` has returned, so the page sends no more;
    # `window.sends` counts the sends, which must be the first alone.
    assert page.evaluate("() => window.sends") == 1


@pytest.mark.chromium_only(reason=CHROMIUM_BARRIER)
def test_the_chromium_barrier_gives_up_on_time_when_every_send_ends_in_a_commit(
    page, event, monkeypatch
):
    """A page that commits during every send never sends the barrier. The
    barrier gives up with the commit's error no sooner than
    SHORT_BARRIER_MS, and at most a pass after it, a pass being a send:
    SEND_MS, then the reload. So BARRIER_SLACK_S less that pass is the
    slack, as for the WebKit barrier."""
    bare = '<meta name="viewport" content="width=device-width"><title>Bare</title>'
    page.route(
        "**/bare-page",
        lambda route: route.fulfill(content_type="text/html", body=bare),
    )
    page.goto("/bare-page")
    with monkeypatch.context() as patch:
        patch.setattr(conftest, "BARRIER_TIMEOUT_MS", SHORT_BARRIER_MS)
        patch.setattr(conftest, "STOP_SENDING", RELOADS_EVERY_TIME)
        start = time.monotonic()
        with pytest.raises(Error, match=conftest.CONTEXT_GONE):
            conftest._barrier(page)
        took = time.monotonic() - start
    assert SHORT_BARRIER_MS / 1000 <= took < SHORT_BARRIER_MS / 1000 + BARRIER_SLACK_S


# ----- WebKit's failure texts (#553) -----------------------------------------

# Each engine's failure text for `route.abort(code)`: Chromium names the
# code, WebKit gives every code the text of its route's block.
ABORT_TEXTS = {
    "chromium": {
        "failed": "net::ERR_FAILED",
        "aborted": "net::ERR_ABORTED",
        "blockedbyclient": "net::ERR_BLOCKED_BY_CLIENT.Inspector",
    },
    "webkit": dict.fromkeys(("failed", "aborted", "blockedbyclient"), BLOCKED[2]),
}


def engine(page) -> str:
    return page.context.browser.browser_type.name


@pytest.mark.parametrize("code", ["failed", "aborted", "blockedbyclient"])
def test_webkit_names_every_abort_alike(page, page_errors, event, code):
    """WebKit fails a request a route aborts with "Blocked by Web
    Inspector", whatever the code, which is also the settle's block's text
    there (`BLOCKED`). Before the settle such a failure is still a page
    error."""
    page.route("**/held-request", lambda route: route.abort(code))
    page.goto("/login/")
    with page.expect_event("requestfailed") as failed:
        page.evaluate("() => { fetch('/held-request').catch(() => {}); }")
    text = ABORT_TEXTS[engine(page)][code]
    assert failed.value.failure == text
    url = f"{page.url.rsplit('/', 2)[0]}/held-request"
    expected = [f"request failed: {url} {text}"]
    # Chromium also logs a console line for each failure but its abort.
    if engine(page) == "chromium" and code != "aborted":
        expected.append(f"console: Failed to load resource: {text}")
    wait_until(page, lambda: len(page_errors.errors) >= len(expected), "the errors")
    assert sorted(page_errors.errors) == sorted(expected)
    page_errors.errors.clear()


def test_webkit_names_a_page_abort_cancelled(page, page_errors, event):
    """A request the page aborts fails as `net::ERR_ABORTED` in Chromium and
    "Load request cancelled" in WebKit; `failure()` reads both as Chromium's,
    so the page error, and an `allow()` written for it, read the same."""
    page.route("**/held-request", lambda route: None)
    page.goto("/login/")
    with page.expect_event("requestfailed") as failed:
        page.evaluate(
            """() => { const stop = new AbortController();
              fetch('/held-request', {signal: stop.signal}).catch(() => {});
              setTimeout(() => stop.abort(), 100); }"""
        )
    expected = {"chromium": "net::ERR_ABORTED", "webkit": conftest.WEBKIT_CANCELLED}
    assert failed.value.failure == expected[engine(page)]
    assert conftest.failure(failed.value) == "net::ERR_ABORTED"
    url = f"{page.url.rsplit('/', 2)[0]}/held-request"
    # The page's next request, no navigation, tells WebKit's failure apart.
    page.evaluate("() => { fetch('/login/').catch(() => {}); }")
    wait_until(page, lambda: page_errors.errors, "the page error")
    assert page_errors.errors == [f"request failed: {url} net::ERR_ABORTED"]
    page_errors.errors.clear()


def test_a_range_request_the_page_aborts_is_a_page_error(page, page_errors, event):
    """A request with a Range header that the page aborts is a page error in
    both engines: only the award kiosk allows WebKit's cancels of its
    confetti video's range requests
    (`test_kiosk_pages.py::test_the_award_kiosk_shows_the_current_award_at_the_nudge`,
    #553)."""
    page.route("**/held-request", lambda route: None)
    page.goto("/login/")
    with page.expect_event("requestfailed"):
        page.evaluate(
            """() => { const stop = new AbortController();
              fetch('/held-request', {signal: stop.signal,
                headers: {Range: 'bytes=0-'}}).catch(() => {});
              setTimeout(() => stop.abort(), 100); }"""
        )
    url = f"{page.url.rsplit('/', 2)[0]}/held-request"
    # The page's next request, no navigation, tells WebKit's failure apart.
    page.evaluate("() => { fetch('/login/').catch(() => {}); }")
    wait_until(page, lambda: page_errors.errors, "the page error")
    assert page_errors.errors == [f"request failed: {url} net::ERR_ABORTED"]
    page_errors.errors.clear()


# A fetch the page aborts once it is out.
ABORT_FETCH = """(url) => { const stop = new AbortController();
  fetch(url, {signal: stop.signal}).catch(() => {});
  setTimeout(() => stop.abort(), 100); }"""

# A page's own abort of a request held at its route, the URL it asks for,
# and the path of the request that fails: a fetch's signal, htmx's
# `htmx:abort` on an `hx-get`, a URL with a fragment (which
# `request.url` lacks), and a URL under the page's `<base href>` (#553
# review). A redirected request is
# `test_a_held_cancel_waits_for_its_frame_s_next_request`'s, since a route
# sees no redirect's later hop to hold.
PAGE_ABORT = {
    "fetch": (ABORT_FETCH, "/held-request", "/held-request"),
    "htmx": (
        """(url) => {
          const d = document.createElement('div');
          d.id = 'slow';
          d.setAttribute('hx-get', url);
          d.setAttribute('hx-trigger', 'go');
          document.body.append(d);
          htmx.process(d);
          htmx.trigger(d, 'go');
          setTimeout(() => htmx.trigger(d, 'htmx:abort'), 100); }""",
        "/held-request",
        "/held-request",
    ),
    "fragment": (ABORT_FETCH, "/held-request#part", "/held-request"),
    "base": (ABORT_FETCH, "held-request", "/sub/held-request"),
}


@pytest.mark.parametrize("how", PAGE_ABORT)
def test_a_page_abort_before_a_navigation_is_a_page_error(
    page, page_errors, event, how
):
    """A request the page aborts and then leaves is a page error in both
    engines, though WebKit fails it as it fails a request a navigation
    cancels, and before the navigation's request (`PAGE_ABORTS`, #553
    review); htmx's console pair for it still counts as an abort."""
    script, url, failed = PAGE_ABORT[how]
    page.route("**/held-request*", lambda route: None)
    page.route(
        "**/bare-page",
        lambda route: route.fulfill(
            body='<base href="/sub/"><meta name="viewport" '
            'content="width=device-width"><p>bare</p>',
            content_type="text/html",
        ),
    )
    page.goto("/bare-page" if how == "base" else "/login/")
    with page.expect_event("requestfailed"):
        page.evaluate(script, url)
    page.goto("/login/?next")
    page.in_flight.report_held()
    origin = page.url.rsplit("/", 2)[0]
    assert page_errors.errors == [f"request failed: {origin}{failed} net::ERR_ABORTED"]
    assert page_errors.aborts == (how == "htmx")
    page_errors.errors.clear()


def test_a_navigation_drops_the_cancels_the_page_did_not_abort(
    page, page_errors, event
):
    """A request out when the page leaves, beside one the page aborted: only
    the abort is a page error, in both engines, as in Chromium the
    navigation's cancel has no report (#553 review)."""
    page.route("**/held-request*", lambda route: None)
    page.goto("/login/")
    with page.expect_request("**/held-request?a"):
        page.evaluate("() => { fetch('/held-request?a').catch(() => {}); }")
    with page.expect_event("requestfailed"):
        page.evaluate(ABORT_FETCH, "/held-request?b")
    page.goto("/login/?next")
    page.in_flight.report_held()
    origin = page.url.rsplit("/", 2)[0]
    assert page_errors.errors == [
        f"request failed: {origin}/held-request?b net::ERR_ABORTED"
    ]
    page_errors.errors.clear()


def test_a_stale_abort_mark_leaves_a_navigation_cancel_dropped(
    page, page_errors, event
):
    """A signal aborted after its fetch ended aborts nothing, so a later
    request to the same URL that a navigation cancels is still no page
    error, as in Chromium (`InFlight.page_aborted`, #553 review)."""
    calls = []

    def handle(route):
        calls.append(route)
        if len(calls) == 1:
            route.fulfill(body="ok")

    page.route("**/held-request", handle)
    page.goto("/login/")
    page.evaluate(
        """async () => { const stop = new AbortController();
          await (await fetch('/held-request', {signal: stop.signal})).text();
          stop.abort(); }"""
    )
    with page.expect_request("**/held-request"):
        page.evaluate("() => { fetch('/held-request').catch(() => {}); }")
    page.goto("/login/?next")
    page.in_flight.report_held()
    assert page_errors.errors == []


# A fetch and an XMLHttpRequest from a frame, each run to its end: what
# each gave, or what it threw.
FRAME_REQUESTS = """async () => {
  const out = [];
  try {
    const r = await fetch('/login/', {signal: new AbortController().signal});
    out.push('fetch ' + r.status);
  } catch (e) { out.push('fetch threw ' + e); }
  try {
    const x = new XMLHttpRequest();
    x.open('GET', '/login/');
    await new Promise((done) => { x.onloadend = done; x.send(); });
    out.push('xhr ' + x.status);
  } catch (e) { out.push('xhr threw ' + e); }
  return out;
}"""


@pytest.mark.parametrize("kind", ["srcdoc", "blank"])
def test_page_aborts_leaves_each_frame_s_requests_alone(page, event, kind):
    """A frame's fetch and XMLHttpRequest run as they do with no init
    script: an about:srcdoc frame, and an iframe used as soon as it is
    appended, on its first about:blank, where `PAGE_ABORTS` once threw for
    a URL it resolved against `location.href` (#553 review)."""
    page.goto("/login/")
    if kind == "srcdoc":
        page.evaluate(
            """() => new Promise((ok) => { const f = document.createElement('iframe');
              f.srcdoc = '<p>x</p>'; f.onload = ok; document.body.append(f); })"""
        )
        # one read: the frame's requests have run to their ends.
        got = page.frames[-1].evaluate(FRAME_REQUESTS)
    else:
        # one read: the new frame's requests have run to their ends.
        got = page.evaluate(
            f"""() => {{ const f = document.createElement('iframe');
              document.body.append(f);
              return f.contentWindow.eval('(' + {FRAME_REQUESTS!r} + ')()'); }}"""
        )
    assert got == ["fetch 200", "xhr 200"]


def test_webkit_fails_what_a_navigation_leaves(page, page_errors, event):
    """A fetch and an htmx request out when their document is left:
    Chromium reports no end for them, and WebKit fails each with "Load
    request cancelled", and htmx logs `htmx:afterRequest` and
    `htmx:sendError` for its own, which are no page errors, as Chromium's
    silence is none. The same text for a request the page aborts still is
    (`test_webkit_names_a_page_abort_cancelled`)."""
    page.route("**/held-request*", lambda route: None)
    page.goto("/login/")
    with page.expect_request("**/held-request?htmx"):
        page.evaluate(
            """() => {
              fetch('/held-request').catch(() => {});
              const d = document.createElement('div');
              d.setAttribute('hx-get', '/held-request?htmx');
              d.setAttribute('hx-trigger', 'go');
              document.body.append(d);
              htmx.process(d);
              htmx.trigger(d, 'go');
            }"""
        )
    if engine(page) == "webkit":
        with page.expect_event("console", lambda m: m.text == "htmx:sendError"):
            page.goto("/login/?again")
    else:
        page.goto("/login/?again")
    page.in_flight.report_held()
    assert page_errors.errors == []


def test_a_beacon_the_block_refuses_is_no_page_error(page, page_errors, event):
    """WebKit logs a console error for a beacon its route refuses. After the
    settle the block's refusal is no page error; before it, the same
    refusal by a test's route is."""
    page.route("**/held-request", lambda route: route.abort())
    page.goto("/login/")
    page.evaluate("() => navigator.sendBeacon('/held-request')")
    # Each engine's failure and console line, which Chromium logs after the
    # failure: a wait on the first error alone let the line through to the
    # end on CI (#553).
    wait_until(page, lambda: len(page_errors.errors) == 2, "the two page errors")
    assert len(page_errors.errors) == 2, page_errors.errors
    page_errors.errors.clear()
    page.unroute("**/held-request")
    assert _settle(page) == []
    with page.expect_event("requestfailed"):
        page.evaluate("() => navigator.sendBeacon('/held-request?later')")
    # one read: WebKit logs its console lines before the failure, and
    # Chromium logs none for a request the block refuses.
    assert page_errors.errors == []


def test_a_refused_fetch_once_the_page_has_loaded_is_a_page_error(
    page, page_errors, event
):
    """The refusal `test_a_fetch_as_the_page_leaves_is_no_page_error` lets
    through is a page error once the page it left has loaded: `leaving`
    ends at the load, not only at the frame's next request, which a page
    with no subresource never sends (#553 review)."""
    page.route(
        "**/bare-page",
        lambda route: route.fulfill(
            body='<meta name="viewport" content="width=device-width"><p>bare</p>',
            content_type="text/html",
        ),
    )
    page.goto("/bare-page")
    page.evaluate("() => { fetch('file:///etc/hostname').catch(() => {}); }")
    expected = {
        "chromium": [
            "console: Fetch API cannot load file:///etc/hostname. "
            'URL scheme "file" is not supported.'
        ],
        "webkit": [
            "console: Cross origin requests are only supported for HTTP.",
            "pageerror: //etc/hostname due to access control checks.",
        ],
    }[engine(page)]
    wait_until(
        page, lambda: len(page_errors.errors) == len(expected), "the page errors"
    )
    assert page_errors.errors == expected
    page_errors.errors.clear()


def test_an_htmx_request_as_the_page_leaves_is_no_page_error(page, page_errors, event):
    """An htmx request a page's poll starts once its navigation is under
    way: WebKit fails its XMLHttpRequest with no request, which htmx logs
    as `htmx:afterRequest` and `htmx:sendError`, where Chromium sends
    nothing, as the timer test page's poll showed on a `goto` away from it
    (`test_the_help_link_opens_the_quick_reference_on_every_manager_page`,
    #653)."""
    page.goto("/login/")
    page.evaluate(
        """() => {
          const poll = document.createElement('div');
          poll.setAttribute('hx-get', '/login/?as-it-leaves');
          poll.setAttribute('hx-trigger', 'every 5ms');
          poll.setAttribute('hx-swap', 'none');
          document.body.append(poll);
          htmx.process(poll);
        }"""
    )
    page.goto("/login/?next")
    page.in_flight.report_held()
    assert page_errors.errors == []


def test_a_failed_htmx_request_on_a_page_not_left_is_a_page_error(
    page, page_errors, event
):
    """The htmx errors `test_an_htmx_request_as_the_page_leaves_is_no_page_error`
    drops are page errors for a request that fails on a page nobody is
    leaving (#653)."""
    page.route("**/refused-request", lambda route: route.abort())
    # The refusal's own failure and console line, which come in no set order.
    page_errors.allow(
        r"refused-request|^console: Failed to load resource: net::ERR_FAILED$"
    )
    page.goto("/login/")
    with page.expect_event("console", lambda m: m.text == "htmx:sendError"):
        page.evaluate(
            """() => {
              const d = document.createElement('div');
              d.setAttribute('hx-get', '/refused-request');
              d.setAttribute('hx-trigger', 'go');
              d.setAttribute('hx-swap', 'none');
              document.body.append(d);
              htmx.process(d);
              htmx.trigger(d, 'go');
            }"""
        )
    page.in_flight.report_held()
    # one read: htmx logged its pair before the awaited sendError.
    assert page_errors.errors == [
        "console: htmx:afterRequest",
        "console: htmx:sendError",
    ]
    page_errors.errors.clear()


def test_a_console_error_as_the_page_leaves_is_a_page_error(page, page_errors, event):
    """Only htmx's errors are dropped as the page is left: the page's own
    console error then is a page error, each one the browser logs (#653)."""
    logged = []
    page.on("console", lambda m: m.text == "as-it-leaves" and logged.append(m.text))
    page.goto("/login/")
    page.evaluate("() => setInterval(() => console.error('as-it-leaves'), 5)")
    page.goto("/login/?next")
    page.in_flight.report_held()
    # one read: the old document's lines came before the commit the goto waited for.
    assert page_errors.errors == [f"console: {text}" for text in logged]
    page_errors.errors.clear()


def test_a_fetch_as_the_page_leaves_is_no_page_error(page, page_errors, event):
    """A fetch a page's poll starts once its navigation is under way:
    WebKit refuses it with the page error "URL due to access control
    checks." and no request, where Chromium sends nothing, as the replay
    page's 250 ms poll showed (`test_debug_shows_the_log_on_both_pages`,
    #553). The poll catches its fetch's failure, as the pages' polls do."""
    refused = []
    page.on("pageerror", lambda e: refused.append(str(e)))
    page.goto("/login/")
    page.evaluate(
        "() => setInterval(() => fetch('/login/?as-it-leaves').catch(() => {}), 5)"
    )
    page.goto("/login/?next")
    page.in_flight.report_held()
    if engine(page) == "webkit":
        assert refused and all(map(conftest.WEBKIT_LEFT_FETCH.fullmatch, refused))
    # one read: the refusals came before the commit the goto waited for.
    assert page_errors.errors == []


# ----- the renderer guard (#702) ---------------------------------------------------


def test_the_renderer_guard_kills_the_pages_own_renderer_past_its_cap(page, event):
    """A WebKit page has a renderer guard, a Chromium page none (#702). The
    guard's cap, lowered to 1 MB, kills the page's own renderer, and the
    harness fails the test naming it."""
    guard = page.renderer_guard
    if engine(page) != "webkit":
        assert isinstance(guard, conftest._NoGuard)
        return
    page.goto("/login/")
    with page.expect_event("crash", timeout=10_000):
        guard.cap_kb = 1000
    with pytest.raises(AssertionError, match=r"WPEWebProcess \d+ passed 1 MB.*#702"):
        conftest._raise_kill(page, guard)


def open_page(browser, live_server, page_errors):
    """The `page` fixture run by hand, at the desktop size: its generator."""
    return conftest.page.__wrapped__(browser, live_server, "desktop", page_errors)


def guards_running() -> list:
    return [t for t in threading.enumerate() if t.name == "renderer-guard"]


def test_the_page_fixture_ends_a_teardown_read_the_page_never_answers(
    browser, live_server, page_errors, event, monkeypatch
):
    """A page stuck in a script, as a renderer deadlocked in GStreamer is
    stuck (#702), never answers the teardown's read: once TEARDOWN_BOUND_S,
    here 1 s, has passed, the guard kills its renderer, which ends the read,
    and the teardown fails saying the page stopped answering."""
    if browser.browser_type.name != "webkit":
        return
    monkeypatch.setattr(conftest, "TEARDOWN_BOUND_S", 1)
    opened = open_page(browser, live_server, page_errors)
    page = next(opened)
    page.goto("/login/")
    # The teardown's read must come once the script spins: under load, a
    # read sent just after the timer was set ran before it fired, and got
    # its answer.
    with page.expect_console_message(lambda message: message.text == "spinning"):
        page.evaluate(
            "() => { setTimeout(() => { console.log('spinning'); for (;;) {} }, 0); }"
        )
    with pytest.raises(
        AssertionError, match=r"stopped answering for 1 s \(the teardown's read\)"
    ):
        next(opened)
    assert guards_running() == []


def test_a_renderer_kill_the_teardown_reads_nothing_after_fails_the_test(
    browser, live_server, page_errors, event
):
    """A kill that comes where nothing reads the page, here on a page that
    never left about:blank, whose teardown reads nothing, still fails the
    test once the guard stops."""
    if browser.browser_type.name != "webkit":
        return
    opened = open_page(browser, live_server, page_errors)
    page = next(opened)
    with page.expect_event("crash", timeout=10_000):
        page.renderer_guard.cap_kb = 1000
    with pytest.raises(AssertionError, match=r"WPEWebProcess \d+ passed 1 MB"):
        next(opened)
    # The kill fails the test only after the close: raised before it, it
    # would leave the context open.
    assert page.is_closed()
    assert guards_running() == []


def test_the_teardown_reads_nothing_from_a_page_closed_off_http(
    browser, live_server, page_errors, event
):
    """A page that is no http document is not the server's to read, and a
    closed page can't be read: the teardown of a page closed on about:blank
    ends clean."""
    opened = open_page(browser, live_server, page_errors)
    page = next(opened)
    page.close()
    with pytest.raises(StopIteration):
        next(opened)


def test_the_teardown_reads_nothing_from_a_page_whose_test_timed_out(
    browser, live_server, page_errors, event
):
    """A page whose test timed out may never answer, so the teardown reads
    nothing from it: a page wider than its viewport, which the read fails,
    ends its teardown clean once marked `timed_out`."""
    opened = open_page(browser, live_server, page_errors)
    page = next(opened)
    page.goto("/login/")
    page.evaluate("() => { document.body.style.width = '3000px'; }")
    page.timed_out = True
    with pytest.raises(StopIteration):
        next(opened)


def test_the_renderer_guard_stops_when_the_close_raises(
    browser, live_server, page_errors, event
):
    """A guard left running would kill a later test's renderer. A WebKit
    page's own guard runs while the page is open, and stops though the
    close raises."""
    opened = open_page(browser, live_server, page_errors)
    page = next(opened)
    assert len(guards_running()) == (browser.browser_type.name == "webkit")
    close = page.context.close

    def close_then_raise():
        close()
        raise RuntimeError("the close failed")

    page.context.close = close_then_raise
    with pytest.raises(RuntimeError, match="the close failed"):
        next(opened)
    assert guards_running() == []


def running(pid) -> bool:
    """Whether process `pid` still runs: neither gone, nor ended and waiting
    for its parent to reap it."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return f.read().rpartition(") ")[2][0] != "Z"
    except FileNotFoundError, ProcessLookupError:
        return False


def test_a_renderer_that_never_answers_the_close_ends_with_its_page(
    browser, live_server, page_errors, event
):
    """WebKit closes a context without waiting for its renderers. A
    renderer that never answers the close, here stopped, would live on
    under every later test, whose guard takes it for an earlier test's and
    never kills it (#702): the page's teardown kills it. A killed renderer
    has ended once it is gone or a zombie, which the browser reaps in its
    own time. The teardown sends the kill before it returns, so the 5 s
    each of the page's renderers has to end in are all to spare, for the
    kernel on a loaded machine. A Chromium page has no such renderer."""
    opened = open_page(browser, live_server, page_errors)
    page = next(opened)
    page.goto("/login/")
    own = set(renderers(os.getpid())) - getattr(page.renderer_guard, "before", set())
    assert bool(own) == (browser.browser_type.name == "webkit")
    for pid in own:
        os.kill(pid, signal.SIGSTOP)
    # A stopped page answers no read.
    page.timed_out = True
    with pytest.raises(StopIteration):
        next(opened)
    ended_by = time.monotonic() + 5
    while left := sorted(filter(running, own)):
        assert time.monotonic() < ended_by, f"{left} outlived the page's close"
        time.sleep(0.1)


def test_the_renderer_guard_stops_when_the_setup_raises(
    browser, live_server, page_errors, event, monkeypatch
):
    def refuse(**options):
        raise RuntimeError("no context")

    monkeypatch.setattr(browser, "new_context", refuse)
    with pytest.raises(RuntimeError, match="no context"):
        next(open_page(browser, live_server, page_errors))
    assert guards_running() == []


def killed_guard():
    """A stopped guard with one kill to report."""
    guard = RendererGuard()
    guard.stop()
    guard.killed.append("WPEWebProcess 7 passed 900 MB (1000 MB)")
    return guard


def call_hook(page, error=None):
    """Runs the harness's `pytest_runtest_call` around a test body that
    returns "result", or raises `error`, and returns what the hook returns."""
    hook = conftest.pytest_runtest_call(SimpleNamespace(funcargs={"page": page}))
    next(hook)
    try:
        if error is None:
            hook.send("result")
        else:
            hook.throw(error)
    except StopIteration as stop:
        return stop.value
    raise AssertionError("the hook yielded twice")


GUARD_HOOK = "the harness's hook, whatever the engine"


@pytest.mark.sizes("desktop", reason=GUARD_HOOK)
def test_a_renderer_kill_fails_a_test_whose_body_passed(page, event):
    """A body that caught the error the kill raised in it, or never read
    the page again, still fails, and the teardown then reads nothing."""
    page.goto("/login/")
    page.renderer_guard = killed_guard()
    with pytest.raises(AssertionError, match="WPEWebProcess 7 passed 900 MB"):
        call_hook(page)
    assert page.timed_out


@pytest.mark.sizes("desktop", reason=GUARD_HOOK)
def test_a_renderer_kill_fails_a_test_with_its_error_as_the_cause(page, event):
    page.goto("/login/")
    page.renderer_guard = killed_guard()
    error = RuntimeError("Target crashed")
    with pytest.raises(AssertionError, match="WPEWebProcess 7") as raised:
        call_hook(page, error)
    assert raised.value.__cause__ is error


@pytest.mark.sizes("desktop", reason=GUARD_HOOK)
def test_a_renderer_kill_fails_its_test_once(page, event):
    """The second hook does not fail again."""
    page.goto("/login/")
    page.renderer_guard = killed_guard()
    with pytest.raises(AssertionError):
        call_hook(page)
    assert call_hook(page) == "result"


@pytest.mark.sizes("desktop", reason=GUARD_HOOK)
def test_a_test_with_no_renderer_kill_keeps_its_outcome(page, event):
    page.goto("/login/")
    page.renderer_guard = conftest._NoGuard()
    assert call_hook(page) == "result"
    error = RuntimeError("the test's own")
    with pytest.raises(RuntimeError) as raised:
        call_hook(page, error)
    assert raised.value is error


@pytest.mark.parametrize("body", ["passed", "failed"])
def test_the_settle_runs_inside_the_renderer_guards_bound(monkeypatch, body):
    """After the body, passed or failed, the settle reads the page under
    SETTLE_BOUND_S, so a page that stopped answering ends it (#702)."""
    seen, bounds = [], []

    class Recording(conftest._NoGuard):
        @contextmanager
        def bounded(self, seconds, what):
            seen.append("bound")
            bounds.append(f"{seconds} s, {what}")
            yield
            seen.append("end")

    monkeypatch.setattr(conftest, "_settle", lambda page: seen.append("settle") or [])
    page = SimpleNamespace(
        in_flight=SimpleNamespace(closed_with=[]), renderer_guard=Recording()
    )
    if body == "passed":
        call_hook(page)
    else:
        with pytest.raises(RuntimeError):
            call_hook(page, RuntimeError("the test's own"))
    assert seen == ["bound", "settle", "end"]
    assert bounds == [f"{conftest.SETTLE_BOUND_S} s, the settle"]


# ----- event streams (#820) -----

EVENTS = "**/events?*"

# Opens an `EventSource` on `/events`, as a kiosk page does.
OPEN_STREAM = "() => { window.stream = new EventSource('/events?topics=race'); }"
CLOSED = "stream.readyState === 2"


def open_stream(frame):
    """Open a stream in `frame`, a page or a frame of one, and wait until the
    server has answered it."""
    frame.evaluate(OPEN_STREAM)
    frame.wait_for_function("stream.readyState === EventSource.OPEN")


def streams_asked_for(page) -> list[str]:
    """The URL of each stream the page's context asks for from now on."""
    urls = []
    page.context.on(
        "request",
        lambda r: r.resource_type == InFlight.STREAM and urls.append(r.url),
    )
    return urls


def frame_of(page, url):
    """`/login/` with a frame on `url`, which it returns once it has loaded."""
    page.goto("/login/")
    page.evaluate(
        """url => new Promise((done) => {
          const frame = document.createElement('iframe');
          frame.name = 'inner';
          frame.onload = done;
          frame.src = url;
          document.body.append(frame); })""",
        url,
    )
    return page.frame("inner")


def test_an_open_stream_is_no_request_in_flight(page, event):
    page.goto("/login/")
    open_stream(page)

    assert page.in_flight.drain(page) == []

    # one read: the drain neither closes the stream nor waits for its end.
    assert page.evaluate("stream.readyState") == 1


@pytest.mark.parametrize(
    "before, after, error",
    [
        ([], "a-request", True),
        ([], "the-test-s-end", True),
        ([same(A + "#x")], "a-request", True),
        ([failed(B)], "a-request", True),
        ([new(A)], "a-request", False),
        ([], "a-navigation", False),
        ([], "its-frame-goes", False),
    ],
    ids=[
        "it-stays",
        "it-stays-to-the-end",
        "it-moves-to-a-fragment",
        "its-navigation-failed",
        "a-new-document-came-first",
        "a-navigation-comes-next",
        "its-frame-goes",
    ],
)
def test_a_cut_stream_is_an_error_only_while_its_document_stays(before, after, error):
    """The orders in which its document can go, `before` and `after` the
    failure. A frame's next document can ask for its own files before
    Chromium fails the last one's stream."""
    in_flight = InFlight(SimpleNamespace(on=lambda event, handler: None))
    gone = []
    frame = _Fake(url=A, is_detached=lambda: bool(gone))

    def request(kind, navigation=False):
        return _Fake(
            resource_type=kind,
            url=A,
            headers={},
            frame=frame,
            redirected_from=None,
            is_navigation_request=lambda: navigation,
        )

    in_flight.moved(frame, new(A))
    stream = request(InFlight.STREAM)
    in_flight.sent(stream)
    for event in before:
        in_flight.moved(frame, event)
    reported = []

    in_flight.stream_cut(stream, lambda: reported.append("cut"))
    if after == "a-request":
        in_flight.sent(request("fetch"))
    elif after == "a-navigation":
        in_flight.sent(request("document", navigation=True))
    elif after == "its-frame-goes":
        gone.append(True)
    in_flight.report_held()

    assert reported == (["cut"] if error else [])


# How a page takes its stream with it, or a frame of the page its own. The
# frame's pages are a kiosk's, which the server lets a page frame.
FRAMED = "/kiosk.php?page=kiosks/welcome.kiosk"
LEAVES_ITS_STREAM = {
    "reload": lambda page: page.reload(),
    "goto": lambda page: page.goto("/login/?next"),
    "by-its-script": lambda page: page.evaluate(
        "() => { setTimeout(() => location.assign('/login/?next')); }"
    ),
}


@pytest.mark.parametrize("how", LEAVES_ITS_STREAM)
def test_a_stream_a_page_leaves_is_no_page_error(page, page_errors, event, how):
    page.goto("/login/")
    open_stream(page)
    page.evaluate("window.old = true")

    LEAVES_ITS_STREAM[how](page)

    page.wait_for_function("!window.old")
    page.in_flight.report_held()
    assert page_errors.errors == []


@pytest.mark.parametrize("around", [True, False], ids=["with-its-page", "alone"])
def test_a_stream_a_frame_leaves_is_no_page_error(page, page_errors, event, around):
    """The replay page holds a kiosk in a frame. WebKit cuts the frame's
    stream as the page around it leaves, and both engines as the frame goes
    on alone."""
    frame = frame_of(page, FRAMED)
    open_stream(frame)

    if around:
        page.goto("/login/?next")
        assert frame.is_detached()
    else:
        frame.goto(FRAMED + "&next")

    page.in_flight.report_held()
    assert page_errors.errors == []


def test_a_stream_the_page_closes_is_a_page_error(page, page_errors, event):
    """The same failure text as a stream its page left, but the page stays:
    its next request, no navigation, reports it."""
    page.goto("/login/")
    open_stream(page)

    with page.expect_event("requestfailed"):
        page.evaluate("stream.close()")
    page.evaluate("() => { fetch('/login/').catch(() => {}); }")

    wait_until(page, lambda: page_errors.errors, "the page error")
    origin = page.url.rsplit("/", 2)[0]
    assert page_errors.errors == [
        f"request failed: {origin}/events?topics=race net::ERR_ABORTED"
    ]
    page_errors.errors.clear()


@pytest.mark.parametrize("status", [204, 502])
def test_a_stream_the_server_refuses_is_a_page_error(page, page_errors, event, status):
    """Also when the page leaves next, which WebKit's failure of such a
    request reads as."""
    page.route(EVENTS, lambda route: route.fulfill(status=status))
    page.goto("/login/")
    with page.expect_console_message(lambda m: "event stream refused" in m.text):
        page.evaluate(OPEN_STREAM)

    page.goto("/login/?next")

    origin = page.url.rsplit("/", 2)[0]
    refused = f"console: event stream refused: {origin}/events?topics=race"
    assert refused in page_errors.errors
    page_errors.errors.clear()


def test_a_stream_the_server_ends_is_a_page_error(page, page_errors, event):
    """The network's own events say that the request finished. A load run
    lost to a changed network is run again only if `network_changed.py`
    reads this line."""
    ends = {"content_type": "text/event-stream", "body": "retry: 60000\n\n"}
    page.route(EVENTS, lambda route: route.fulfill(**ends))
    page.goto("/login/")
    with page.expect_console_message(lambda m: "event stream ended" in m.text):
        page.evaluate(OPEN_STREAM)

    origin = page.url.rsplit("/", 2)[0]
    assert page_errors.errors == [
        f"console: event stream ended: {origin}/events?topics=race"
    ]
    assert STREAM_ENDED.fullmatch(repr(page_errors.errors[0]))
    page_errors.errors.clear()


def test_a_stream_the_network_drops_is_a_page_error(page, page_errors, event):
    page_errors.allow(r"^console: Failed to load resource: net::ERR_FAILED$")
    page.route(EVENTS, lambda route: route.abort())
    page.goto("/login/")
    with page.expect_event("requestfailed"):
        page.evaluate(OPEN_STREAM)
    # The browser would try again in a few seconds.
    page.evaluate("stream.close()")

    text = ABORT_TEXTS[engine(page)]["failed"]
    origin = page.url.rsplit("/", 2)[0]
    both = {
        f"request failed: {origin}/events?topics=race {text}",
        f"console: event stream ended: {origin}/events?topics=race",
    }
    wait_until(page, lambda: len(page_errors.errors) == 2, "the page errors")
    assert set(page_errors.errors) == both
    page_errors.errors.clear()


@pytest.mark.parametrize("framed", [False, True], ids=["page", "frame"])
def test_the_settle_closes_a_stream_and_opens_no_other(
    page, page_errors, event, framed
):
    """A kiosk page would open a new stream 5 to 10 s after it lost one."""
    frame = page
    if framed:
        frame = frame_of(page, FRAMED)
    else:
        page.goto("/login/")
    asked = streams_asked_for(page)
    open_stream(frame)
    before = [*asked]
    assert before

    with page.expect_event("requestfailed", lambda r: "/events" in r.url):
        assert _settle(page) == []

    # one read: the settle closed it before it returned.
    assert frame.evaluate(CLOSED)
    frame.evaluate(OPEN_STREAM)
    page.wait_for_timeout(300)
    assert asked == before
    page.in_flight.report_held()
    assert page_errors.errors == []


def test_close_tab_closes_a_stream_and_opens_no_other(page, event):
    page.goto("/login/")
    tab = page.context.new_page()
    tab.goto("/login/")
    asked = streams_asked_for(page)
    open_stream(tab)
    before = [*asked]
    assert before
    found = []
    close = tab.close

    def look_and_close():
        # one read: `close_tab` has stopped the tab, and closes it next.
        found.append(tab.evaluate(CLOSED))
        tab.evaluate(OPEN_STREAM)
        tab.wait_for_timeout(300)
        close()

    tab.close = look_and_close
    close_tab(page, tab)

    assert found == [True]
    assert asked == before
    assert page.in_flight.closed_with == []


def test_a_tab_closed_with_its_stream_open_left_no_request_out(page, event):
    page.goto("/login/")
    tab = page.context.new_page()
    tab.goto("/login/")
    open_stream(tab)

    tab.close()

    assert page.in_flight.closed_with == []


def test_a_test_s_streams_end_before_the_flush(page, event):
    """The browser has closed the stream, and the server would find out only
    at a later write."""
    page.goto("/login/")
    open_stream(page)
    page.goto("/login/?next")
    assert len(readers()) == 1

    fixture = conftest._database.__wrapped__(None, None)
    next(fixture)
    with pytest.raises(StopIteration):
        next(fixture)

    assert readers() == []
