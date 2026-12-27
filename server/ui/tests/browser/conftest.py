"""The Playwright harness for every M4 page (#39, #40).

Each test that takes `page` runs twice, on a phone (390x844, touch) and on a
desktop (1280x800), against pytest-django's live server, which serves the
static files. A test that runs at one size is marked
`@pytest.mark.sizes("desktop", reason=...)`, and collection deselects its
other size before any page opens (#366); a `pytest.skip` on `page.size` in
its body fails `ui/tests/test_browser_size_skips.py`. Run them, after
installing Chromium once:

    uv run playwright install chromium
    uv run pytest -m browser ui

Every page fails its test on a page error, a console error, a failed
request for a static file, or an event stream that ends while its page
stays, unless the test expects that error with
`page_errors.allow(pattern)`. `shoot(page, name)` saves a screenshot under
`DERBYNET_SCREENSHOT_DIR` (default `server/var/screenshots`), which CI
uploads, and `assert_accessible(page)` runs axe-core and fails on a serious or
critical violation. `no_sideways_scroll(page)` fails a page wider than its
viewport; each `shoot()` runs it, and so does the end of every test (#44
retro: a phone page scrolled 407 px sideways, seen only in a screenshot).
A click, tap or check on a control a toast overlaps, or comes within
48 px of, fails at once (`TOAST_OVER`); close the toasts with
`dismiss_toasts(page)` first.

After a control posts, wrap the click in `with htmx_post(page, path):` before
reading the database: it waits for the POST's reply and htmx's swap. When the
test body returns, the harness stops every tab's timers, closes the other
tabs, stops the page's fetch and XMLHttpRequest requests, blocks every
other request the page sends after that, and waits for every request still
in flight before any fixture tears down (#45 and
#53 retros), so a late reply or a late poll never meets a flushed database
or `settings` already put back. Close a second tab with
`close_tab(page, tab)`: a tab closed with a request out fails the test.
A kiosk page's event stream (#820) stays open as long as its page, so it is
never waited for: the harness closes it, and lets none open after that. A
test that rests on a poll's own turn, or on its own `kioskNudge()`, takes
the `no_stream` fixture, or a notice does the fetch it credits to them.
In WebKit, a page's renderer that passes 800 MB, or that leaves the settle
or the teardown's read waiting past its bound, is killed and fails its test
with a message naming the kill and #702, where a renderer under load stopped
answering and grew without bound (`renderer_guard.py`). A renderer still running
once its page has closed is killed too, and fails no test.
`wait_for_load_state("networkidle")` waits for a page load only, and returns
at once after an htmx request. A swap that leaves an `hx-get` or `hx-post`
control unbound once its task ends fails the test (#46 retro).
"""

import os
import re
import subprocess
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from xml.sax.saxutils import escape

import pytest
import pytest_timeout

pytest.importorskip("playwright", reason="install the browser dependency group")

from importlib import import_module  # noqa: E402

from django.apps import apps  # noqa: E402
from django.conf import settings  # noqa: E402
from django.db import connection  # noqa: E402
from playwright.sync_api import Error as PlaywrightError  # noqa: E402

from accounts.models import Role  # noqa: E402
from awards.models import AwardType  # noqa: E402
from core.tests.factories import EventFactory  # noqa: E402
from ui.tests.browser.helpers import dismiss_toasts, htmx_settled  # noqa: E402, F401
from ui.tests.browser.renderer_guard import RendererGuard  # noqa: E402
from ui.tests.event_streams import end_streams  # noqa: E402
from ui.tests.roles import PASSWORDS  # noqa: E402

SIZES = {
    "phone": {
        "viewport": {"width": 390, "height": 844},
        "has_touch": True,
        "is_mobile": True,
        "device_scale_factor": 2,
    },
    "desktop": {"viewport": {"width": 1280, "height": 800}},
}
# A swap must bind its content's hx-* attributes before the browser can run
# anything else, or a tap on a control just shown sends nothing (#45's award
# sheet in CI, #46 retro). htmx binds at settle, so the base template settles
# at once; this fails any test whose swap leaves a control unbound after the
# task that swapped it, whatever the timing of the test's own steps.
UNBOUND_AFTER_SWAP = """document.addEventListener('htmx:afterSwap', (event) => {
  const root = event.detail.target;
  setTimeout(() => {
    if (!root.isConnected) return;
    const unbound = [root, ...root.querySelectorAll('[hx-get], [hx-post]')].filter(
      (e) => e.matches('[hx-get], [hx-post]') && e.isConnected
        && !(e['htmx-internal-data'] || {}).initHash);
    if (unbound.length) {
      const asked = event.detail.requestConfig || {};
      const tag = unbound[0].outerHTML.slice(0, 120);
      console.error(`htmx left unbound after ${asked.verb} ${asked.path}: ${tag}`);
    }
  }, 0);
});"""
AXE = Path(__file__).parent / "vendor" / "axe-4.10.3.min.js"
AXE_TAGS = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]
SCREENSHOTS = Path(
    os.environ.get("DERBYNET_SCREENSHOT_DIR")
    or settings.BASE_DIR / "var" / "screenshots"
)


# pytest 9.1 bound a conftest's fixtures to the first collector of its
# folder, so a browser file named on the command line after a file outside
# browser/ lost every fixture here, and each of its tests failed at setup
# with `SynchronousOnlyOperation` (pytest-dev/pytest#14635, #282). A pytest
# that drops them again fails the run at collection instead.
HARNESS_LOST = (
    "{} lost the browser harness's fixtures; pytest-dev/pytest#14635 drops a "
    "conftest's fixtures when a file outside its folder is named between two "
    "of its files: use pytest 9.2 or later, or name the browser files together"
)


def check_harness(items, here):
    """Raises `HARNESS_LOST` for the first test under `here` that lacks
    `_async_unsafe`, which every test there has as an autouse fixture."""
    for item in items:
        if here in Path(item.fspath).parents and "_async_unsafe" not in (
            item.fixturenames
        ):
            raise pytest.UsageError(HARNESS_LOST.format(item.nodeid))


def split_by_size(items) -> tuple[list, list]:
    """`(kept, dropped)`: a test marked `@pytest.mark.sizes(*names,
    reason=...)` keeps its cases at those `SIZES` and drops the others, so a
    one-size test never opens a page at the other size (#366). Raises
    `pytest.UsageError` for a mark that names no size, a name not in `SIZES`,
    no reason, or a test that takes no `size`."""
    kept, dropped = [], []
    for item in items:
        mark = item.get_closest_marker("sizes")
        if mark is None:
            kept.append(item)
            continue
        if not mark.args or not set(mark.args) <= set(SIZES):
            raise pytest.UsageError(
                f"{item.nodeid}: sizes() takes names from {tuple(SIZES)}, "
                f"not {mark.args}"
            )
        if not mark.kwargs.get("reason"):
            raise pytest.UsageError(f"{item.nodeid}: sizes() needs a reason=")
        callspec = getattr(item, "callspec", None)
        if callspec is None or "size" not in callspec.params:
            raise pytest.UsageError(f"{item.nodeid}: sizes() on a test with no page")
        (kept if callspec.params["size"] in mark.args else dropped).append(item)
    return kept, dropped


def skip_off_chromium(items):
    """A test marked `@pytest.mark.chromium_only(*sizes, reason=...)` skips
    under any other `--browser`, such as `--browser webkit` (#553), at the
    `SIZES` it names, or at every size when it names none, with its reason,
    which names the Chromium API or flag the test needs. Raises
    `pytest.UsageError` for a mark with no reason, a name not in `SIZES`,
    or a test that takes no browser."""
    for item in items:
        mark = item.get_closest_marker("chromium_only")
        if mark is None:
            continue
        if not mark.kwargs.get("reason"):
            raise pytest.UsageError(f"{item.nodeid}: chromium_only() needs a reason=")
        if not set(mark.args) <= set(SIZES):
            raise pytest.UsageError(
                f"{item.nodeid}: chromium_only() takes sizes from {tuple(SIZES)}, "
                f"not {mark.args}"
            )
        callspec = getattr(item, "callspec", None)
        if callspec is None or "browser_name" not in callspec.params:
            raise pytest.UsageError(
                f"{item.nodeid}: chromium_only() on a test with no browser"
            )
        name = callspec.params["browser_name"]
        sized = not mark.args or callspec.params.get("size") in mark.args
        if name != "chromium" and sized:
            item.add_marker(pytest.mark.skip(reason=f"{name}: {mark.kwargs['reason']}"))


def pytest_collection_modifyitems(items):
    here = Path(__file__).parent
    browser = [item for item in items if here in Path(item.fspath).parents]
    for item in browser:
        item.add_marker(pytest.mark.browser)
    check_harness(items, here)
    skip_off_chromium(browser)
    dropped = split_by_size(browser)[1]
    if dropped:
        dropped[0].config.hook.pytest_deselected(items=dropped)
        gone = {id(item) for item in dropped}
        items[:] = [item for item in items if id(item) not in gone]


# A host name that reaches the live server over plain HTTP. `localhost` is a
# secure context, so a page there may use the camera; check-in's photo sheet
# must also work where the browser refuses it, as on a venue's LAN (#42).
PLAIN_HTTP_HOST = "derbynet.test"


# Puts a family first for fontconfig's `sans-serif` (`font_config`).
FONTS_CONF = """<?xml version="1.0"?>
<!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">
<fontconfig>
  <include ignore_missing="yes">/etc/fonts/fonts.conf</include>
  <match target="pattern">
    <test name="family"><string>sans-serif</string></test>
    <edit name="family" mode="prepend" binding="strong"><string>{family}</string></edit>
  </match>
</fontconfig>
"""


def font_config(family: str, folder: Path) -> dict[str, str]:
    """The environment that makes Chromium draw `system-ui`, which
    kiosk.css's stack starts with, in `family`: a fontconfig file that puts
    it first for fontconfig's `sans-serif`, which Chromium asks for
    `system-ui` (`test_a_forced_font_draws_the_kiosk`). A CSS `sans-serif`
    goes to Chromium's own default, Arial, and stays. It fails when
    `family` is not installed, since fontconfig would fall back silently."""
    found = subprocess.run(
        ["fc-match", "-f", "%{family}", family],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    if family not in found.split(","):
        raise pytest.UsageError(f"font {family!r} is not installed: {found!r}")
    conf = folder / "fonts.conf"
    conf.write_text(FONTS_CONF.format(family=escape(family)))
    return {**os.environ, "FONTCONFIG_FILE": str(conf)}


@pytest.fixture(scope="session")
def browser_type_launch_args(browser_type_launch_args, browser_name, tmp_path_factory):
    """Chromium resolves `PLAIN_HTTP_HOST` to the live server, and offers
    two fake cameras that need no permission prompt, so the replay setup can
    choose between them (#53). WebKit takes none of these flags: its contexts
    grant the camera instead (`engine_options`), and a test that needs
    `--host-resolver-rules` is marked `chromium_only` (#553).
    `DERBYNET_BROWSER_FONT="DejaVu Sans"` draws `system-ui` as Ubuntu 24.04
    does (`font_config`, #273 retro)."""
    family = os.environ.get("DERBYNET_BROWSER_FONT")
    if family:
        folder = tmp_path_factory.mktemp("fonts")
        browser_type_launch_args = {
            **browser_type_launch_args,
            "env": font_config(family, folder),
        }
    if browser_name != "chromium":
        return browser_type_launch_args
    return {
        **browser_type_launch_args,
        "args": [
            *browser_type_launch_args.get("args", []),
            f"--host-resolver-rules=MAP {PLAIN_HTTP_HOST} 127.0.0.1",
            "--use-fake-device-for-media-stream=device-count=2",
            "--use-fake-ui-for-media-stream",
        ],
    }


@pytest.fixture(scope="session", autouse=True)
def _async_unsafe():
    """Playwright's sync API runs an event loop in the test thread, and Django
    refuses ORM calls from a thread with a running loop. Session scope sets it
    before pytest-django opens the database, and only once a browser test
    runs, so a default run keeps the check."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DJANGO_ALLOW_ASYNC_UNSAFE", "true")
        yield


def _css_is_fresh(tmp_path_factory, config) -> bool:
    """`css_build.check()`, run once per pytest run. Tailwind CLIs started at
    once by several xdist workers can fail to load their native binding, so
    the first worker runs it under a file lock in the directory every worker
    shares, and the others read its answer. It reads `config.workerinput`
    rather than xdist's `worker_id` fixture, which `-p no:xdist` removes: that
    errored every browser test at setup in #220 (#220 retro)."""
    from ui import css_build

    if not hasattr(config, "workerinput"):
        return css_build.check()
    import fcntl

    shared = tmp_path_factory.getbasetemp().parent
    answer = shared / "css-fresh.txt"
    with (shared / "css-fresh.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not answer.exists():
            answer.write_text(str(css_build.check()))
        return answer.read_text() == "True"


@pytest.fixture(scope="session", autouse=True)
def _fresh_css(tmp_path_factory, pytestconfig):
    """A page styled by a stale `app.css` lacks the classes a template just
    gained, so its screenshots and layout checks mislead. Where the Tailwind
    CLI is installed, refuse to run on a stale build; the `ui` CI job checks
    the same before it runs these tests."""
    from ui import css_build

    if css_build.binary_path().exists() and not _css_is_fresh(
        tmp_path_factory, pytestconfig
    ):
        pytest.fail(css_build.OUT_OF_DATE.format(css_build.OUTPUT), pytrace=False)


# The text of the first toast within `margin` px of the element, or null. The
# toasts stay 8 s, or until closed for an error, and Playwright clicks the
# centre of what it clicks. A toast over the bottom of a button let a local
# click through and timed out on CI's fonts (#212 retro), so any overlap
# fails, the same on every machine.
TOAST_OVER = """(element, margin) => {
  if (element.closest('#toasts')) return null;
  const r = element.getBoundingClientRect();
  const box = {left: r.left, right: r.right, top: r.top - margin,
               bottom: r.bottom + margin};
  for (const toast of document.querySelectorAll('#toasts > *')) {
    const t = toast.getBoundingClientRect();
    if (t.width && t.height && box.left < t.right && t.left < box.right
        && box.top < t.bottom && t.top < box.bottom) {
      return toast.textContent.trim().replace(/\\s+/g, ' ').slice(0, 80);
    }
  }
  return null;
}"""
# CI's fonts move the page and the toasts: two clicks clear locally by up
# to 32 px were covered there (PR #223). So the target counts as covered
# within this margin above and below it.
TOAST_MARGIN = 48
CLEAR_OF_TOASTS = ("click", "dblclick", "tap", "check", "uncheck")


def _clear_of_toasts(action):
    def act(self, *args, **kwargs):
        if not kwargs.get("force") and not kwargs.get("trial"):
            from playwright.sync_api import Error

            try:
                # Where the click lands: Playwright scrolls the element in first.
                self.scroll_into_view_if_needed(timeout=kwargs.get("timeout"))
                toast = self.evaluate(TOAST_OVER, TOAST_MARGIN)
            except Error:
                # A swap replaced the element mid-check (seen once on the
                # photos page); the action finds the new one, and its own
                # wait and error stand.
                toast = None
            if toast is not None:
                raise AssertionError(
                    f"the toast {toast!r} covers {self}: dismiss_toasts(page) "
                    "first, as a race crew would"
                )
        return action(self, *args, **kwargs)

    return act


@pytest.fixture(scope="session", autouse=True)
def _toasts_cover_nothing_clicked():
    """Each click, tap and check fails at once when a toast overlaps its
    target, where Playwright waited 30 s for the toast to go."""
    from playwright.sync_api import Locator

    with pytest.MonkeyPatch.context() as patch:
        for name in CLEAR_OF_TOASTS:
            patch.setattr(Locator, name, _clear_of_toasts(getattr(Locator, name)))
        yield


@pytest.fixture(autouse=True)
def _database(transactional_db, live_server):
    """The live server reads what the test writes, so the test runs outside a
    transaction. The flush after each test removes the roles the migration
    seeded, so seed them again, with the migration's own function. Before
    that flush, the server's event streams end, whose thread reads the
    database (`test_a_test_s_streams_end_before_the_flush`, #820)."""
    if not Role.objects.exists():
        import_module("accounts.migrations.0002_seed_default_roles").seed(apps, None)
    if not AwardType.objects.exists():
        seed = import_module("awards.migrations.0003_seed_award_types")
        seed.seed_award_types(apps, SimpleNamespace(connection=connection))
    yield
    end_streams()


@pytest.fixture
def event(_database):
    return EventFactory()


@pytest.fixture(params=list(SIZES))
def size(request) -> str:
    return request.param


class PageErrors:
    """What went wrong while a page loaded or ran.

    htmx logs an aborted request (an `hx-sync` replace, or a poll cut short)
    as two console errors, `htmx:afterRequest` then `htmx:sendAbort`. An abort
    is no failure, so that pair is dropped here and counted in `aborts`; the
    browser's `net::ERR_ABORTED` for the request still needs the test's
    `allow()`. A lone `htmx:afterRequest` is a failed request and stays."""

    # Chromium's console error for a page or resource answered 404; its
    # text names no URL, which the message's location holds.
    MISSING = "Failed to load resource: the server responded with a status of 404"

    def __init__(self):
        self.errors: list[str] = []
        self.allowed: list[re.Pattern] = []
        self.allowed_missing: list[re.Pattern] = []
        self.aborts = 0
        self._after_request = False
        # Reports the failures the harness holds (`InFlight.cancelled`).
        self.flush = None

    def allow(self, pattern: str):
        self.allowed.append(re.compile(pattern))

    def allow_missing(self, url_pattern: str):
        """Drop the 404 console error of a URL `url_pattern` matches, and
        only that one: a page meant to answer 404 (#206's bad vote link)."""
        self.allowed_missing.append(re.compile(url_pattern))

    def add(self, message: str):
        if not any(p.search(message) for p in self.allowed):
            self.errors.append(message)

    def console_error(self, text: str, url: str = ""):
        if text.startswith(self.MISSING) and any(
            p.search(url) for p in self.allowed_missing
        ):
            return
        after_request, self._after_request = self._after_request, False
        if text == "htmx:sendAbort":
            self.aborts += 1
            return
        if after_request:
            self.add("console: htmx:afterRequest")
        if text == "htmx:afterRequest":
            self._after_request = True
        else:
            self.add(f"console: {text}")

    def final(self) -> list[str]:
        """The errors, once `flush` has reported what the harness held."""
        if self.flush:
            self.flush()
        if self._after_request:
            self._after_request = False
            self.add("console: htmx:afterRequest")
        return self.errors


@pytest.fixture
def page_errors() -> PageErrors:
    return PageErrors()


class InFlight:
    """The requests a browser context has sent and not yet finished.

    A navigation ends the old document's htmx and fetch requests and its
    image, script and stylesheet loads, but Playwright then reports neither
    `requestfinished` nor `requestfailed` for them (seen on a reload right
    after a click, #188, for a thumbnail left loading by a link, #47, and
    for the timer's scripts when the Web Serial guard leaves `/timer.php`,
    #50). So when a frame
    navigates to a new document, those requests leave the set: their
    replies can no longer reach the page. The new document sends none
    before it commits.

    Where a route is set, Playwright reports a request only once Chromium
    pauses it, and the pause can come after the next document commits: the
    navigation's drop then ran before the old document's request joined the
    set, and it stayed there with no end (#530: a timer status image after
    the Web Serial guard left `/timer.php`). So a request of those types
    whose Referer names the document its frame left at its last navigation
    to a new document, and not the one it is on, never joins the set. One
    with no Referer, or after a reload to the same URL, does: it could be
    the new page's own."""

    TIMEOUT_MS = 10_000
    ORPHANED = ("xhr", "fetch", "image", "script", "stylesheet")
    # An `EventSource`'s request never joins the set: it ends with its page,
    # or when the harness closes it (`STOP_SENDING`, #820).
    STREAM = "eventsource"
    # `failure()`'s text for a stream the browser cut: its document went, or
    # called `close()`. A stream the server or the network ended has another.
    STREAM_CUT = "net::ERR_ABORTED"

    def __init__(self, context):
        self.requests = set()
        # Requests a tab still had out when it closed, as "METHOD URL".
        self.closed_with = []
        # The document URL each frame was on before its last navigation to
        # a new document, and the URL it is on.
        self.left = {}
        self._urls = {}
        # What WebKit's `WEBKIT_CANCELLED` failures left to report, not yet
        # told apart (`cancelled`), by frame: (the failed request's URL, or
        # None for an error that goes with it, and what reports it).
        self.held = {}
        # The frame of the last XMLHttpRequest WebKit cancelled, whose
        # console errors htmx logs next (`hold_with`).
        self.xhr_frame = None
        # The URLs of the requests the page aborted itself (`PAGE_ABORTS`).
        self.aborted = set()
        # The frames whose last request was a navigation's, until they load.
        self.leaving = set()
        # How many documents each frame has moved to, and for each event
        # stream, how many its frame had as the stream was asked for.
        self.documents = Counter()
        self.streams = {}
        context.on("request", self.sent)
        context.on("requestfinished", self.finished)
        context.on("requestfailed", lambda r: self.requests.discard(r))
        context.on("page", self.watch)

    def watch(self, page):
        self.attached(page.main_frame)
        page.on("frameattached", self.attached)
        page.on("load", lambda loaded: self.leaving.discard(loaded.main_frame))
        page.on("close", lambda closed: self.page_closed(closed))

    def of(self, tab) -> set:
        """The requests in flight that `tab` sent."""
        return {r for r in self.requests if _sent_by(r) == tab}

    def page_closed(self, tab):
        """Playwright reports no end for the requests of a tab closed with
        them out (the camera tab's POST, PR #205's ui (postgres)), so they
        leave the set and the harness names them: close a tab with
        `close_tab()`, which waits for them first."""
        left = self.of(tab)
        self.requests -= left
        self.closed_with += sorted(f"{r.method} {r.url}" for r in left)

    def attached(self, frame):
        """Follow the document `frame` is on. Playwright's `framenavigated`
        also fires for a fragment, `history.pushState` or `replaceState`,
        which keep the document and its requests (vote.js's `sorted()`
        replaces its URL), so the drop and `left` act only on a navigation
        to a new document: the frame's private `navigated` event carries
        `newDocument` only then
        (`test_only_a_new_document_moves_the_page_left`)."""
        frame._impl_obj._event_emitter.on(
            "navigated", lambda event: self.moved(frame, event)
        )

    def moved(self, frame, event):
        if "error" in event:
            return
        if "newDocument" in event:
            self.documents[frame] += 1
            self.left[frame] = _document_url(self._urls.get(frame, "about:blank"))
            orphans = {
                r
                for r in self.requests
                if _frame_of(r) == frame and r.resource_type in self.ORPHANED
            }
            self.requests -= orphans
        self._urls[frame] = event["url"]

    def finished(self, request):
        self.requests.discard(request)
        # A request that ended was not aborted, whatever a late mark says.
        self.aborted -= _chain(request)

    def page_aborted(self, url):
        """Take the page's mark that it aborted a request to `url`
        (`PAGE_ABORTS`), if one to `url` is out or held: a signal aborted
        after its fetch ended marks a URL no request of it is out for, and
        a later cancel of that URL by a navigation is still the navigation's
        (`test_a_stale_abort_mark_leaves_a_navigation_cancel_dropped`)."""
        out = set().union(*(_chain(r) for r in self.requests))
        held = {
            url for entries in self.held.values() for urls, _ in entries for url in urls
        }
        if url in out | held:
            self.aborted.add(url)

    def cancelled(self, request, report):
        """Hold a request WebKit failed with `WEBKIT_CANCELLED` until its
        frame sends again, `report` being what reports it. A navigation
        cancels the requests of the document it leaves, which WebKit fails
        before Playwright reports the navigation's own request, and
        Chromium reports none of them: when the frame's next request is a
        navigation, the failure is no page error
        (`test_webkit_fails_what_a_navigation_leaves`, #553). Any other next
        request, or the test's end, reports it: a request the page aborted
        (`test_webkit_names_a_page_abort_cancelled`). So does a navigation
        when the page aborted one of the held requests itself
        (`PAGE_ABORTS`, `test_a_page_abort_before_a_navigation_is_a_page_error`)."""
        frame = _frame_of(request)
        self.held.setdefault(frame, []).append((_chain(request), report))
        if request.resource_type == "xhr":
            self.xhr_frame = frame

    def stream_cut(self, request, report):
        """An event stream failed with `STREAM_CUT`, which is a page error
        only if the document that opened it stays. WebKit fails it before the
        navigation's own request, so it is held as `cancelled` holds a
        request. Chromium says nothing of a page's own stream, and fails a
        frame's as the frame's next document commits. A frame inside the page
        that leaves goes with it
        (`test_a_cut_stream_is_an_error_only_while_its_document_stays`)."""
        frame = _frame_of(request)
        opened_in = self.streams[request]

        def report_if_it_stays():
            if self.documents[frame] == opened_in and not frame.is_detached():
                report()

        self.cancelled(request, report_if_it_stays)

    def hold_with(self, frame, report) -> bool:
        """Hold `report`, htmx's console error for such a request, with the
        failure held for `frame`, if one is: WebKit fires the cancelled
        XMLHttpRequest's `error`, which htmx logs as `htmx:afterRequest`
        and `htmx:sendError`, where Chromium's document goes with no word
        (`test_webkit_fails_what_a_navigation_leaves`)."""
        if frame not in self.held:
            return False
        self.held[frame].append((frozenset(), report))
        return True

    def report_held(self, frame=None):
        """Report what is held for `frame`, or for every frame."""
        frames = list(self.held) if frame is None else [frame]
        for each in frames:
            for _, report in self.held.pop(each, []):
                report()

    def sent(self, request):
        frame = _frame_of(request)
        if request.is_navigation_request():
            self.leaving.add(frame)
        else:
            self.leaving.discard(frame)
        if frame in self.held:
            if request.is_navigation_request():
                # Only the cancels the page aborted itself, and the errors
                # held with each, are page errors; the rest are the
                # navigation's, which Chromium reports none of
                # (`test_a_navigation_drops_the_cancels_the_page_did_not_abort`).
                keep = False
                for urls, report in self.held.pop(frame):
                    if urls:
                        keep = bool(urls & self.aborted)
                        self.aborted -= urls
                    if keep:
                        report()
            else:
                for urls, _ in self.held[frame]:
                    self.aborted -= urls
                self.report_held(frame)
        if request.resource_type == self.STREAM:
            self.streams[request] = self.documents[frame]
            return
        referer = request.headers.get("referer")
        if (
            request.resource_type in self.ORPHANED
            and referer is not None
            and referer == self.left.get(frame)
            and referer != _document_url(frame.url)
        ):
            return
        self.requests.add(request)

    def drain(self, page) -> list[str]:
        """Wait until nothing is in flight; return what still is after the
        timeout. Playwright delivers the events only inside its own calls,
        hence the short waits."""
        waited = 0
        while self.requests and waited < self.TIMEOUT_MS and not page.is_closed():
            page.wait_for_timeout(50)
            waited += 50
        return sorted(f"{r.method} {r.url}" for r in self.requests)


def _document_url(url):
    """`url` as a Referer names its document: without its fragment."""
    return url.split("#", 1)[0]


def _frame_of(request):
    """The frame that sent `request`, or None where Playwright refuses it: a
    service worker's request, and a `target="_blank"` link's navigation
    request, sent before Playwright has its popup's page
    (`test_a_blank_link_followed_while_a_frame_navigates_is_tracked`, #378)."""
    from playwright.sync_api import Error

    try:
        return request.frame
    except Error:
        return None


def _chain(request) -> frozenset:
    """The URLs of `request` and of each request it was redirected from:
    the page aborts the URL it asked for, and WebKit may fail a later hop
    (`test_a_page_abort_before_a_navigation_is_a_page_error`, redirect)."""
    urls = set()
    while request is not None:
        urls.add(request.url)
        request = request.redirected_from
    return frozenset(urls)


def _sent_by(request):
    frame = _frame_of(request)
    return frame.page if frame is not None else None


# Clears every timeout and interval the frame has set. Timer ids count up
# from 1, or from 1e12 under Playwright's clock (`page.clock.install()`), so
# the loop runs over the first and the last SPAN ids from there: from 0 it
# spun the renderer for hours on test_toasts.py's fake clock (#53 retro), and
# over ids 0 to SPAN the fake `clearTimeout` built an Error for each and took
# seconds (#347). Under the fake clock only its own ids are cleared: the
# native ones include the clock's own timer. `window.__pwClock` is the
# global Playwright 1.64's clock sets, private to Playwright and no API. A
# native timer set before `page.clock.install()` keeps running; in the
# settle, STOP_SENDING stops its fetches
# (`test_the_settle_stops_a_poll_set_before_the_fake_clock`). The fake
# `clearTimeout` throws on a pending animation frame's id, which shares the
# clock's ids, so each clear is caught on its own (#347).
STOP_TIMERS = """() => {
  const SPAN = 100000;
  const first = window.__pwClock ? 1e12 : 0;
  // clearTimeout clears an interval too.
  const stop = (id) => {
    try { clearTimeout(id); } catch {}
  };
  const last = setTimeout(() => {});
  for (let id = first; id <= Math.min(last, first + SPAN); id++) stop(id);
  for (let id = Math.max(first + SPAN + 1, last - SPAN); id <= last; id++) stop(id);
}"""

# Makes every later `fetch` a promise that never settles and every later
# XMLHttpRequest send nothing, so no callback of the page sends again: with
# a URL, it first fetches that URL, in the same task (as #424 has it). A
# reply handled after the stop that queues htmx's next request or chains a
# fetch, an animation-frame loop, a native timer under the fake clock then
# starts no request, and no handler of theirs runs on a failure
# (`test_a_reply_handled_after_the_stop_starts_no_request`). It also closes
# the frame's event streams, which end no other way while the page stays,
# and makes every later `EventSource` one that connects to nothing, as a
# kiosk page opens a new stream some seconds after it lost one
# (`test_the_settle_closes_a_stream_and_opens_no_other`, #820).
STOP_SENDING = """(barrier) => {
  if (barrier) fetch(barrier).catch(() => {});
  window.fetch = () => new Promise(() => {});
  XMLHttpRequest.prototype.send = function () {};
  for (const stream of window.__derbynetStreams || []) stream.close();
  window.EventSource = class extends EventTarget { close() {} };
}"""

# Keeps each `EventSource` a frame opens, for STOP_SENDING to close, and logs
# an error for one that ended, which the browser opens again
# (`test_a_stream_the_server_ends_is_a_page_error`), and for one the browser
# gave up on, as it does when the server answers with no stream
# (`test_a_stream_the_server_refuses_is_a_page_error`, #820). The network
# events do not tell: a stream that ended is a request that finished, and so
# is a 204 in Chromium, and WebKit fails any such answer as it fails a stream
# its page left. Chromium gives up on a stream as its frame moves on too, so
# the error waits for the next task, which a document that has gone never
# runs (`test_a_stream_a_frame_leaves_is_no_page_error`): a message's, since a
# test may hold the page's timers still.
KEEP_STREAMS = """(() => {
  const streams = window.__derbynetStreams = [];
  window.EventSource = class extends window.EventSource {
    constructor(...args) {
      super(...args);
      streams.push(this);
      this.addEventListener('error', () => {
        const what = this.readyState === this.CLOSED ? 'refused' : 'ended';
        const {port1, port2} = new MessageChannel();
        port1.onmessage = () => console.error(`event stream ${what}: ${this.url}`);
        port2.postMessage(null);
      });
    }
  };
})();"""


def stop_timers(tab):
    """Stop every poll in every frame of `tab`, so no request starts after
    the harness drained them."""
    for frame in tab.frames:
        try:
            frame.evaluate(STOP_TIMERS)
        except Exception:  # noqa: BLE001, S110 - a detached frame has no timers
            pass


def stop_sending(tab, but=None):
    """Stop every frame of `tab` but the frame `but` sending fetch and
    XMLHttpRequest requests. The settle passes the main frame, whose stop
    sends the barrier (`_barrier`)."""
    for frame in tab.frames:
        if frame == but:
            continue
        try:
            frame.evaluate(STOP_SENDING, None)
        except Exception:  # noqa: BLE001, S110 - a detached frame sends nothing
            pass


def close_tab(page, tab):
    """Close a second tab of `page`'s context, such as the camera or a
    kiosk, once its polls have stopped and its requests are answered. A tab
    closed with a request out fails the test (`InFlight.page_closed`).

    Stopping the timers leaves the callbacks that send on no timer: the
    camera's `onicecandidate` and `onnegotiationneeded` post a message
    (camera-signaling.js), and a reply's handler can send again. So the
    settle's block (`block_sending`) runs STOP_SENDING in every frame of
    the tab, then fails every other request the tab makes until it
    closes. The wait is for the server's
    replies to the requests sent before (#409:
    `test_closing_the_camera_tab_waits_for_a_post_sent_as_its_timers_stop`,
    `test_close_tab_stops_a_loop_the_block_would_fail`,
    `test_close_tab_closes_a_tab_that_keeps_sending`).

    Before the block, the settle's barrier (`_barrier`) waits until
    Playwright has reported the requests the tab sent as its timers
    stopped: without it, a fetch whose `request` event reached Python
    after the wait's first read left the tab closed with it out (#577:
    `test_close_tab_waits_for_a_request_whose_event_comes_after_its_first_read`)."""
    stop_timers(tab)
    _barrier(tab)
    block_sending(tab)
    waited = 0
    while waited < InFlight.TIMEOUT_MS and page.in_flight.of(tab):
        tab.wait_for_timeout(50)
        waited += 50
    if not _chromium(tab):
        # WebKit's block is a route, which fails a request only once Python
        # answers it, and a request still waiting for that when the tab
        # closes reaches the server: the navigation a reply's handler made
        # as the last request ended, 4 runs in 20
        # (`test_close_tab_closes_a_tab_whose_reply_navigates`, #553). So the
        # tab must also send nothing for WEBKIT_QUIET_MS.
        quiet = 0
        while waited < InFlight.TIMEOUT_MS and quiet < WEBKIT_QUIET_MS:
            tab.wait_for_timeout(50)
            waited += 50
            quiet = 0 if page.in_flight.of(tab) else quiet + 50
    tab.close()


# How long `close_tab` waits under WebKit for a tab to send nothing more.
# A reply's handler that navigates sends its request at once, so the slack
# is WEBKIT_QUIET_MS - 0 = 250 ms for a request sent as the last one ends:
# with the navigation 150 ms late the test still passes 20 in 20
# (should-pass), and with WEBKIT_QUIET_MS = 0 it failed 3 runs in 40
# (should-fail; `test_close_tab_closes_a_tab_whose_reply_navigates`, #553
# review).
WEBKIT_QUIET_MS = 250


# A fetch the settle sends after it stops the timers.
SETTLE_BARRIER = "/settle-barrier"
# How long the settle waits for the barrier's end: its own, so a test that
# shortens the drain's `InFlight.TIMEOUT_MS` to 300 ms does not shorten it.
# Under CI load the barrier's end came later than that (#545).
BARRIER_TIMEOUT_MS = 10_000


def _chromium(page) -> bool:
    """Whether `page` runs in Chromium, which alone gives a CDP session."""
    return page.context.browser.browser_type.name == "chromium"


def _intercepted(page) -> bool:
    """Whether Playwright already intercepts `page`'s requests: a route on
    the page or on its context turns it on (Playwright 1.64's
    `needsRequestInterception`). Read from Playwright's own route lists,
    which are private, with no default: a release that renames them fails
    here instead of guessing."""
    return bool(page._impl_obj._routes or page.context._impl_obj._routes)


def _barrier(page):
    """Wait until Playwright has reported the requests `page` sent before
    its timers stopped. A `request` event can reach Python after the
    evaluate that sent it returns, so the drain found the set empty with a
    poll's last request out (#224 retro, 1 run in 50 under load;
    `test_the_settle_drains_a_request_sent_as_it_stops`). The barrier is a
    fetch sent after the stop, and its end must reach Python by the path
    the page's own requests take
    (`test_the_barrier_follows_a_fetch_sent_before_it`): through Chromium's
    Fetch domain where a route already has Playwright intercepting, so a
    route answers it there. Elsewhere a URL block on a CDP session of its
    own fails it, and the session stays open until the context closes. A
    route there turned the interception on and off at each settle, and a
    document that committed as it turned on sent its requests, the
    barrier's among them, to the server with no `request` event (#347,
    gap 1: `test_the_settle_sees_every_request_of_a_page_that_commits_as_it_starts`).
    So its end follows
    the earlier fetch's start (the same test). STOP_SENDING sends it, and
    then stops the main frame's fetch and XMLHttpRequest in the same task.
    WebKit has no CDP session, so there a route answers it too (#553).
    A commit during the send ends it with `CONTEXT_GONE`, and the barrier
    then goes again from the document that committed, as in WebKit
    (`test_the_chromium_barrier_goes_again_after_a_commit_ends_its_send`,
    #577); any other error is raised
    (`test_the_chromium_barrier_raises_any_other_error_of_its_send`), and so
    is the commit's once BARRIER_TIMEOUT_MS has passed
    (`test_the_chromium_barrier_gives_up_on_time_when_every_send_ends_in_a_commit`)."""
    if not page.url.startswith("http"):
        return
    if not _chromium(page):
        _webkit_barrier(page)
        return
    if _intercepted(page):
        page.route(f"**{SETTLE_BARRIER}", lambda route: route.fulfill(status=204))
        end = "requestfinished"
    else:
        session = page.context.new_cdp_session(page)
        session.send("Network.enable")
        session.send("Network.setBlockedURLs", {"urls": [f"*{SETTLE_BARRIER}"]})
        end = "requestfailed"
    with page.expect_event(
        end,
        lambda r: r.url.endswith(SETTLE_BARRIER),
        timeout=BARRIER_TIMEOUT_MS,
    ):
        page.barrier_sent = True
        # A commit during the send, such as a tab's reply that reloads as
        # `close_tab` stops it, ends the send with `CONTEXT_GONE`: the
        # barrier then goes again from the document that committed
        # (`test_the_chromium_barrier_goes_again_after_a_commit_ends_its_send`).
        give_up = time.monotonic() + BARRIER_TIMEOUT_MS / 1000
        while True:
            try:
                page.evaluate(STOP_SENDING, SETTLE_BARRIER)
                break
            except PlaywrightError as error:
                if CONTEXT_GONE not in error.message or time.monotonic() > give_up:
                    raise


def _webkit_barrier(page):
    """`_barrier` in WebKit, where a route answers the barrier. Its end is
    its `requestfinished`. A document that commits as the settle starts
    refuses the barrier the document it replaces sent, with the page error
    `WEBKIT_REFUSED` or with nothing, and sends no request for it. So once
    the page has committed a document since the barrier went, it goes
    again, from that document, whose fetch and XMLHttpRequest it also stops
    (`test_the_settle_sees_every_request_of_a_page_that_commits_as_it_starts`,
    #553). A commit during the send itself ends the send with `CONTEXT_GONE`,
    and the barrier then goes again from the document that committed
    (`test_the_webkit_barrier_goes_again_after_a_commit_ends_its_send`). The
    wait is BARRIER_TIMEOUT_MS by the clock, however long each send takes
    (`test_the_webkit_barrier_gives_up_on_time_when_every_send_ends_in_a_commit`)."""
    page.route(f"**{SETTLE_BARRIER}", lambda route: route.fulfill(status=204))
    ended, documents = [], [0]

    def end(request):
        if request.url.endswith(SETTLE_BARRIER):
            ended.append(request)

    def committed(frame):
        if frame == page.main_frame:
            documents[0] += 1

    page.on("requestfinished", end)
    page.on("framenavigated", committed)
    try:
        page.barrier_sent = True
        sent_on, give_up = None, time.monotonic() + BARRIER_TIMEOUT_MS / 1000
        while not ended and time.monotonic() < give_up and not page.is_closed():
            if sent_on != documents[0]:
                document = documents[0]
                try:
                    page.evaluate(STOP_SENDING, SETTLE_BARRIER)
                    sent_on = document
                except PlaywrightError as error:
                    if CONTEXT_GONE not in error.message:
                        raise
            page.wait_for_timeout(20)
    finally:
        page.remove_listener("requestfinished", end)
        page.remove_listener("framenavigated", committed)
    if not ended:
        raise AssertionError(f"the barrier did not end within {BARRIER_TIMEOUT_MS} ms")


# Playwright's error for an evaluate whose document a commit replaced (#553).
CONTEXT_GONE = "Execution context was destroyed"

# WebKit's page error for the barrier a replaced document sent (#553).
WEBKIT_REFUSED = re.compile(rf"\S+{SETTLE_BARRIER} due to access control checks\.")


# Playwright's failure texts for a request `block_sending` blocked: by its
# URL block, and a navigation's by its Fetch block; and WebKit's for its
# route's abort, which WebKit gives every `route.abort()` whatever its error
# code (`test_webkit_names_every_abort_alike`, #553).
BLOCKED = ("inspector", "net::ERR_BLOCKED_BY_CLIENT", "Blocked by Web Inspector")
# WebKit's failure text for a request the page aborted, an htmx `replace`,
# an `AbortController` or `xhr.abort()`, where Chromium's is
# `net::ERR_ABORTED` (`test_webkit_names_a_page_abort_cancelled`, #553).
WEBKIT_CANCELLED = "Load request cancelled"
# Under WebKit, tell `InFlight` the URL of each request the page aborts
# itself, an XMLHttpRequest's `abort()` or a fetch's signal, since WebKit
# gives that the same failure, in the same order, as a request a
# navigation cancels (`InFlight.cancelled`, #553 review).
# Each URL is resolved against the document's base, its fragment cut, as
# Playwright's `request.url` has none, and nothing here stops the page's
# own call: a URL it cannot resolve, as in an about:blank or about:srcdoc
# frame before #553 review's fix, marks nothing
# (`test_page_aborts_leaves_each_frame_s_requests_alone`). A Worker's
# requests never pass through it, so under WebKit a Worker's cancel reads
# as a navigation's.
PAGE_ABORTS = """(() => {
  const mark = (url) => {
    try { if (url) window.__derbynetAborted(url); } catch (e) {}
  };
  const absolute = (url) => {
    try { return new URL(String(url), document.baseURI).href.split('#')[0]; }
    catch (e) { return null; }
  };
  const open = XMLHttpRequest.prototype.open;
  XMLHttpRequest.prototype.open = function (method, url) {
    this.__derbynetUrl = absolute(url);
    return open.apply(this, arguments);
  };
  const abort = XMLHttpRequest.prototype.abort;
  XMLHttpRequest.prototype.abort = function () {
    if (this.readyState > 0 && this.readyState < 4) mark(this.__derbynetUrl);
    return abort.apply(this, arguments);
  };
  const fetch = window.fetch;
  window.fetch = function (input, init) {
    try {
      const request = input instanceof Request ? input : null;
      const signal = (init && init.signal) || (request && request.signal);
      if (signal) {
        const url = absolute(request ? request.url : input);
        signal.addEventListener('abort', () => mark(url), { once: true });
      }
    } catch (e) {}
    return fetch.apply(this, arguments);
  };
})();"""
# htmx's console errors for an XMLHttpRequest WebKit cancels: `error`'s
# pair, or `abort`'s, which the page errors drop.
WEBKIT_HTMX_ERROR = ("htmx:afterRequest", "htmx:sendError", "htmx:sendAbort")
# WebKit's page error for a fetch a document starts as it is left (#553).
WEBKIT_LEFT_FETCH = re.compile(r"\S+ due to access control checks\.")
# WebKit's console lines for a beacon and a navigation its route's block
# refused (#553).
WEBKIT_BLOCKED_LINE = re.compile(
    r"Beacon API cannot load \S+\. Blocked by Web Inspector"
    r"|Web Inspector blocked \S+ from loading"
)


def failure(request) -> str | None:
    """`request.failure` in Chromium's words: WebKit's text for a page's
    abort becomes `net::ERR_ABORTED`, so an `allow()` or an assert written
    for Chromium reads the same failure in WebKit. Every other text is
    left as it is."""
    return (
        "net::ERR_ABORTED" if request.failure == WEBKIT_CANCELLED else request.failure
    )


def block_sending(page):
    """Make Chromium block every later request of `page`, the settle's
    page or a tab `close_tab` closes, for the rest of its life: an image, a
    beacon, a frame made after STOP_SENDING, and a navigation, whose own
    request only the Fetch block stops
    (`test_the_settle_blocks_what_the_stops_leave`). The block ends with its
    CDP session (#409, PR #424), so the session stays open on the page and
    closes with it (`test_close_tab_closes_a_tab_that_keeps_sending`). A
    blocked request fails at once, so every new document and frame gets
    STOP_SENDING first: a fetch of theirs never fails into a handler that
    would send again. A page that loads an image again on its error would
    spin, the block failing each load at once; no script under
    `ui/static/ui/` sets an image's `onerror`.

    A document that commits as the init script is added misses it: a
    reload in `close_tab`, sent before the block and committed then, kept
    its own fetch, whose loop spun on the block's failures until the tab
    closed, and the server got one more of its fetches (#531). So
    STOP_SENDING also runs in every frame on the page, after the init
    script is added and before the block starts
    (`test_close_tab_stops_a_document_that_commits_as_it_blocks`).

    WebKit has no CDP session, so there a route on the page aborts every
    later request instead, navigations included (#553)."""
    page.add_init_script(f"({STOP_SENDING})(null)")
    stop_sending(page)
    if not _chromium(page):
        page.blocker = True
        page.route("**/*", lambda route: route.abort("blockedbyclient"))
        return
    blocker = page.context.new_cdp_session(page)
    # Before the first send: Playwright hands the page's events over while
    # a send waits, so a failure the block causes then must find the page
    # blocked (#451, test_a_request_the_block_fails_while_it_starts_is_no_page_error).
    page.blocker = blocker
    blocker.send("Network.enable")
    blocker.send("Network.setBlockedURLs", {"urls": ["*"]})
    blocker.on(
        "Fetch.requestPaused",
        lambda paused: blocker.send(
            "Fetch.failRequest",
            {"requestId": paused["requestId"], "errorReason": "BlockedByClient"},
        ),
    )
    blocker.send("Fetch.enable", {"patterns": [{"resourceType": "Document"}]})


def _settle(page) -> list[str]:
    """Stop every tab's polls, close the other tabs, stop the page's fetch
    and XMLHttpRequest requests, block the rest, and drain what is out. A
    second settle of the page only drains.
    A page that polls more often than the drain's 50 ms check, such as the
    replay page's 250 ms `replay.message`, could otherwise start a request
    after the drain that met the database flush (a Postgres deadlock, #53).
    Returns the requests still out after the timeout."""
    if page.is_closed():
        return []
    for tab in page.context.pages:
        if tab != page:
            close_tab(page, tab)
    if not getattr(page, "blocker", None):
        page.settling = True
        stop_timers(page)
        stop_sending(page, but=page.main_frame)
        _barrier(page)
        block_sending(page)
    return page.in_flight.drain(page)


# pytest-timeout's failure, "Timeout (>300.0s) from pytest-timeout.".
TIMED_OUT = re.compile(
    re.escape(pytest_timeout.PYTEST_FAILURE_MESSAGE).replace(re.escape("%s"), ".+")
)


def _timed_out(page, error: BaseException) -> bool:
    """Whether `error` is the browser timeout firing, and if so mark `page`
    so its teardown reads nothing from it. The timer fires once: a read of a
    page frozen in a script loop after that waits for ever. #250's fit() loop
    with no floor hung the settle's evaluate, and with the timer spent, the
    teardown's no_sideways_scroll hung too, until the renderer was killed
    (#250 retro)."""
    timed_out = isinstance(error, pytest.fail.Exception) and bool(
        TIMED_OUT.fullmatch(str(error))
    )
    if timed_out and page is not None:
        page.timed_out = True
    return timed_out


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item):
    """After the test body and before any fixture's teardown, stop every
    tab's polls and wait for its requests in flight. A test that ends on a
    click, or a poll that happens to be out, would otherwise get its reply
    after `settings` turned the test endpoints off (a 404) or the database
    was flushed."""
    page = item.funcargs.get("page")
    in_flight = getattr(page, "in_flight", None)
    guard = _guard(page)
    try:
        result = yield
    except BaseException as error:
        if in_flight is not None and not _timed_out(page, error):
            try:
                with guard.bounded(SETTLE_BOUND_S, "the settle"):
                    _settle(page)
            except Exception:  # noqa: BLE001, S110 - the test's own error wins
                pass
        _raise_kill(page, guard, error)
        raise
    _raise_kill(page, guard)
    # A body that took the guard's report itself, as
    # test_the_renderer_guard_kills_the_pages_own_renderer_past_its_cap
    # does, marked its killed page timed out: the settle would read it.
    if in_flight is None or getattr(page, "timed_out", False):
        return result
    try:
        with guard.bounded(SETTLE_BOUND_S, "the settle"):
            stuck = _settle(page)
    except BaseException as error:
        _timed_out(page, error)
        _raise_kill(page, guard, error)
        raise
    if in_flight.closed_with:
        raise AssertionError(
            f"a tab closed with requests out: {in_flight.closed_with}; "
            "close it with close_tab(page, tab)"
        )
    if stuck:
        raise AssertionError(f"still in flight after 10 s: {stuck}")
    return result


# How long the settle and the teardown's read may wait on a WebKit page
# before its renderer is taken as hung and killed (#702): twice their own
# waits, the barrier's and the drain's for the settle, and the barrier's,
# which the teardown's read gives up after, for the read.
SETTLE_BOUND_S = 2 * (BARRIER_TIMEOUT_MS + InFlight.TIMEOUT_MS) / 1000
TEARDOWN_BOUND_S = 2 * BARRIER_TIMEOUT_MS / 1000


class _NoGuard:
    """Chromium's pages, which nothing has seen hang (#702)."""

    @contextmanager
    def bounded(self, seconds, what):
        yield

    def report(self):
        return None

    def stop(self):
        pass


def _guard(page):
    return getattr(page, "renderer_guard", None) or _NoGuard()


def _raise_kill(page, guard, error=None):
    """Fails the test, once, when its guard killed a renderer, whatever the
    test body did with the error the kill raised in it, and marks the page
    so nothing reads it again."""
    failure = guard.report()
    if failure is None:
        return
    page.timed_out = True
    raise AssertionError(failure) from error


def engine_options(browser) -> dict:
    """A context's options for `browser`'s engine. WebKit offers its two
    mock cameras, "Mock video device 1" and "2", once the context grants
    the camera, where Chromium's fake ones need no grant
    (`browser_type_launch_args`, #553)."""
    if browser.browser_type.name == "chromium":
        return {}
    return {"permissions": ["camera", "microphone"]}


def _open_page(browser, live_server, size, page_errors, guard):
    """The `page` fixture's page, yielded, then read and closed; returns it."""
    context = browser.new_context(
        **SIZES[size], **engine_options(browser), base_url=live_server.url
    )
    context.add_init_script(UNBOUND_AFTER_SWAP)
    context.add_init_script(KEEP_STREAMS)
    if browser.browser_type.name != "chromium":
        # Interception on from the start, so the settle's route for its
        # barrier never turns it on: in WebKit a document that committed as
        # it turned on sent its requests with no `request` event, and the
        # barrier's end never came, as in Chromium before #347
        # (`test_the_settle_sees_every_request_of_a_page_that_commits_as_it_starts`).
        context.route("**/*", lambda route: route.fallback())
    in_flight = InFlight(context)
    if browser.browser_type.name != "chromium":
        context.expose_binding(
            "__derbynetAborted", lambda source, url: in_flight.page_aborted(url)
        )
        context.add_init_script(PAGE_ABORTS)
    page_errors.flush = in_flight.report_held
    page = context.new_page()
    page.size = size
    page.in_flight = in_flight
    page.renderer_guard = guard

    def page_error(error):
        text = str(error)
        if getattr(page, "barrier_sent", False) and WEBKIT_REFUSED.fullmatch(text):
            return
        report = lambda: page_errors.add(f"pageerror: {text}")  # noqa: E731
        if WEBKIT_LEFT_FETCH.fullmatch(text) and (
            page.main_frame in in_flight.leaving
            or in_flight.hold_with(page.main_frame, report)
        ):
            # A fetch the document started as it was left: WebKit refuses
            # it, with no request, where Chromium sends nothing
            # (`test_a_fetch_as_the_page_leaves_is_no_page_error`, #553).
            return
        report()

    page.on("pageerror", page_error)

    def console(msg):
        if msg.type != "error":
            return
        if getattr(page, "blocker", None) and WEBKIT_BLOCKED_LINE.fullmatch(msg.text):
            return
        text, url = msg.text, msg.location.get("url", "")
        if text in WEBKIT_HTMX_ERROR and (
            # An htmx request the document started as it was left: WebKit
            # fails it with no request, where Chromium sends nothing
            # (`test_an_htmx_request_as_the_page_leaves_is_no_page_error`).
            page.main_frame in in_flight.leaving
            or in_flight.hold_with(
                in_flight.xhr_frame, lambda: page_errors.console_error(text, url)
            )
        ):
            return
        page_errors.console_error(text, url)

    page.on("console", console)

    def request_failed(request):
        if request.failure in BLOCKED and getattr(page, "blocker", None):
            return
        if (
            request.resource_type == InFlight.STREAM
            and failure(request) == InFlight.STREAM_CUT
        ):
            # The settle closes the page's streams itself (`STOP_SENDING`).
            if not getattr(page, "settling", False):
                error = f"request failed: {request.url} {InFlight.STREAM_CUT}"
                in_flight.stream_cut(request, lambda: page_errors.add(error))
            return
        if (
            request.failure == WEBKIT_CANCELLED
            and request.url.endswith(SETTLE_BARRIER)
            and getattr(page, "barrier_sent", False)
        ):
            return
        if request.failure == WEBKIT_CANCELLED:
            error = f"request failed: {request.url} {failure(request)}"
            in_flight.cancelled(request, lambda: page_errors.add(error))
            return
        if (
            request.failure == BLOCKED[0]
            and request.url.endswith(SETTLE_BARRIER)
            and getattr(page, "barrier_sent", False)
        ):
            return
        page_errors.add(f"request failed: {request.url} {failure(request)}")

    page.on("requestfailed", request_failed)

    def static_status(response):
        if "/static/" in response.url and response.status >= 400:
            page_errors.add(f"static {response.status}: {response.url}")

    page.on("response", static_status)
    # PHP's pages used alert() and confirm(). No new page may.
    page.on("dialog", lambda dialog: page_errors.add(f"dialog: {dialog.message}"))
    yield page
    try:
        _teardown_read(page, guard)
    finally:
        # Before the close, whose own cancels are no page's.
        in_flight.report_held()
        context.close()
    return page


@pytest.fixture
def no_stream(page):
    """No page of the test has an `EventSource`, as in a browser that lacks
    it, so no notice makes a kiosk page poll (#820): what it fetches, its
    own timers or the test's `kioskNudge()` asked for."""
    page.context.add_init_script("delete window.EventSource")


@pytest.fixture
def page(browser, live_server, size, page_errors):
    # The guard starts before the context, so the page's renderers are new
    # to it, and stops whatever the setup or the teardown raises: one left
    # running would kill a later test's renderer (#702). Its stop, after the
    # close, kills the page's renderers still running, which a later test's
    # guard would take for no page of its own. A kill nothing has reported
    # yet, such as one during the close, fails the test then.
    guard = RendererGuard() if browser.browser_type.name == "webkit" else _NoGuard()
    try:
        tab = yield from _open_page(browser, live_server, size, page_errors, guard)
    finally:
        guard.stop()
    _raise_kill(tab, guard)
    errors = page_errors.final()
    # Every item, one per line: pytest's diff names only the first, and
    # tools/network_changed.py reruns a load run only when each item is a
    # changed network (#373).
    assert errors == [], f"{len(errors)} page errors, one per line:\n" + "\n".join(
        map(repr, errors)
    )


def log_in(page, role: str):
    """Log in through the login page, as a race crew would: tap the role,
    type the password, press Enter."""
    page.goto("/login/?all")
    page.locator(f'button[data-role="{role}"]').click()
    password = page.get_by_label("Password")
    password.fill(PASSWORDS[role])
    password.press("Enter")
    page.wait_for_url(re.compile(r"/$"))


@pytest.fixture
def login(page, event):
    """`login(role)`: the page, logged in as that default role, or left a
    visitor for "anonymous"."""

    def as_role(role: str):
        if role != "anonymous":
            log_in(page, role)
        return page

    return as_role


@contextmanager
def htmx_post(page, path: str):
    """Wait for the change the block makes: a POST to a URL holding `path`
    answers OK, and htmx has swapped and settled what it sent back."""
    with page.expect_response(
        lambda r: r.request.method == "POST" and path in r.url
    ) as reply:
        yield
    assert reply.value.ok, reply.value.status
    htmx_settled(page)


_SHOOT_OWNERS: Path | None = None


@pytest.fixture(scope="session", autouse=True)
def _shoot_owners(tmp_path_factory):
    """A directory shared across all xdist workers of one pytest run to
    record which test wrote each screenshot name (#888)."""
    global _SHOOT_OWNERS
    base = tmp_path_factory.getbasetemp()
    if os.environ.get("PYTEST_XDIST_WORKER"):
        base = base.parent
    owners = base / "shoot-owners"
    owners.mkdir(parents=True, exist_ok=True)
    _SHOOT_OWNERS = owners
    yield
    _SHOOT_OWNERS = None


def _current_test_id() -> str:
    raw = os.environ.get("PYTEST_CURRENT_TEST", "").split(" (", 1)[0]
    raw = re.sub(r"\[\d+-\d+\]$", "", raw)
    return re.sub(r"-\d+-\d+\]$", "]", raw)


def _claim_screenshot(name: str, size: str, browser_name: str) -> None:
    if _SHOOT_OWNERS is None:
        return
    test_id = _current_test_id()
    owner_file = _SHOOT_OWNERS / f"{name}-{size}-{browser_name}.owner"
    owner_file.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=_SHOOT_OWNERS)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(test_id)
        try:
            os.link(tmp_name, owner_file)
        except FileExistsError:
            other = owner_file.read_text(encoding="utf-8")
            if other != test_id:
                raise AssertionError(
                    f"duplicate screenshot {name}-{size}.png ({browser_name}): "
                    f"written by {other} and {test_id}"
                ) from None
    finally:
        Path(tmp_name).unlink(missing_ok=True)


def shoot(page, name: str, full_page: bool = True) -> Path:
    """`full_page=False` for an open sheet, which is fixed to the screen."""
    no_sideways_scroll(page)
    browser = getattr(getattr(page.context, "browser", None), "browser_type", None)
    browser_name = browser.name if browser is not None else "unknown"
    _claim_screenshot(name, page.size, browser_name)
    path = SCREENSHOTS / f"{name}-{page.size}.png"
    path.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=path, full_page=full_page)
    return path


def no_sideways_scroll(page):
    width = page.evaluate("document.documentElement.scrollWidth")
    _fits(page, width)


def _fits(page, width):
    viewport = page.viewport_size["width"]
    assert width <= viewport, f"{page.url} is {width} px wide in {viewport} px"


def _teardown_read(page, guard):
    """The teardown's read of an http page the test left answering, which
    `guard` ends by killing the page's renderer once it outlasts
    TEARDOWN_BOUND_S (#702)."""
    if not page.url.startswith("http") or getattr(page, "timed_out", False):
        return
    try:
        with guard.bounded(TEARDOWN_BOUND_S, "the teardown's read"):
            _teardown_scroll(page)
    except BaseException as error:
        _raise_kill(page, guard, error)
        raise


def _teardown_scroll(page):
    """The page's teardown `no_sideways_scroll`
    (`test_the_teardown_fails_a_page_wider_than_its_viewport`). A document
    that commits during its read ends the read with `CONTEXT_GONE`: under
    load, the error page of the navigation the settle's block failed
    committed after the test had ended
    (`test_the_settle_blocks_what_the_stops_leave`, navigation, #651). The
    read then goes again from the document that committed
    (`test_the_teardown_reads_again_after_a_commit_ends_its_read`), unless
    that document is no http page, as Chromium's error page, 980 px wide on
    a phone, is not (`test_the_teardown_reads_no_page_a_commit_takes_off_http`).
    One evaluate asks the document where it is and reads its width, so no
    commit falls between the two
    (`test_the_teardown_reads_the_page_in_one_evaluate`); `page.url` can
    still name the old document when the read ends. Any other error is
    raised (`test_the_teardown_raises_any_other_error_of_its_read`), and so
    is the commit's once BARRIER_TIMEOUT_MS, the settle's own wait, has
    passed (`test_the_teardown_gives_up_on_time_when_every_read_ends_in_a_commit`)."""
    give_up = time.monotonic() + BARRIER_TIMEOUT_MS / 1000
    while True:
        try:
            width = page.evaluate(TEARDOWN_WIDTH)
            break
        except PlaywrightError as error:
            if CONTEXT_GONE not in error.message or time.monotonic() > give_up:
                raise
    if width is not None:
        _fits(page, width)


# The document's scroll width, or null when it is no http page.
TEARDOWN_WIDTH = """() => location.protocol.startsWith('http')
  ? document.documentElement.scrollWidth
  : null"""


def axe_violations(page) -> list[dict]:
    page.add_script_tag(path=str(AXE))
    result = page.evaluate(
        "tags => axe.run(document, {runOnly: {type: 'tag', values: tags}})", AXE_TAGS
    )
    return [v for v in result["violations"] if v["impact"] in ("serious", "critical")]


def assert_accessible(page):
    violations = axe_violations(page)
    assert violations == [], [
        (v["id"], v["help"], [n["target"] for n in v["nodes"]]) for v in violations
    ]
