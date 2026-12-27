"""The timer pages in a browser (#50): the browser timer at `/timer.php`
with every file it loads, its Timer settings button by role (D53), the
page a browser without Web Serial gets, the fake timer racing a heat in auto
mode and as the Timer role (D96), the parity boxes of `timer-test.php` and
`fake-timer.php`, and the screenshots.

The timer side posts `timer-message` from the page's own session, as the
fake timer and the browser timer do."""

import http.client
import re
import socket
import threading
from contextlib import contextmanager

import pytest
from playwright.sync_api import expect

from core.models import RaceSettings, RaceState
from racing.models import HeatLane, TimerSetting, TimerStatus
from racing.services import heats, timer
from ui import timer_build
from ui.tests.browser.conftest import (
    PLAIN_HTTP_HOST,
    assert_accessible,
    dismiss_toasts,
    htmx_post,
    htmx_settled,
    log_in,
    shoot,
)
from ui.tests.browser.held_swap import HeldReplies, after, press, swaps_since
from ui.tests.race import race_setup, scheduled
from ui.timer import state as timer_state

ABORTED = r"request failed: \S*/timer/(status|test/live)/\S* net::ERR_ABORTED$"


@pytest.fixture(scope="module", autouse=True)
def _built_timer(tmp_path_factory):
    """A fresh checkout or worktree has no copied timer scripts, and every
    test here then failed on its own missing file (#53 retro), in three
    tickets' full browser runs in a row (#212 retro). So build them, once,
    as `manage.py build_timer` does: a few seconds, with `javac` or docker.
    xdist workers share the base temp folder, so the first one builds under
    a file lock there and the others find the files."""
    import fcntl

    shared = tmp_path_factory.getbasetemp().parent
    with (shared / "timer-build.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if timer_build.built():
            return
        try:
            timer_build.copy_sources()
            timer_build.profiles_js()
        except timer_build.BuildError as error:
            pytest.fail(
                f"`manage.py build_timer` failed: {error}. Run it by hand.",
                pytrace=False,
            )


FLAGS = (
    "FLAGS&flag-debug=bool:false&desc-debug=Debug output&flag-delay=int:300"
    "&desc-delay=Milliseconds between polls&ports=COM1,COM2"
    "&device-SmartLine=SmartLine timer&device-Champ=Champ timer"
)


@pytest.fixture(autouse=True)
def _polls_may_be_cut_short(page_errors):
    """A control aborts the poll of its card still in flight
    (`hx-sync="...:replace"`)."""
    page_errors.allow(ABORTED)


def timer_message(page, fields: str) -> str:
    """A timer message from the page's session, as `derby-timer.jar` posts."""
    reply = page.request.post(
        "/action.php",
        data=f"action=timer-message&message={fields}",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert reply.ok
    return reply.text()


def connect(page, lanes=4):
    timer_message(page, "HELLO")
    timer_message(
        page, f"IDENTIFIED&lane_count={lanes}&timer=SmartLine&human=Test Timer"
    )


# ----- the browser timer -----------------------------------------------------------


@pytest.mark.chromium_only(
    reason=(
        "Web Serial (navigator.serial), which /timer.php needs: WebKit has none and "
        "goes to /timer/no-serial/ (D72), where PHP's page shows its no-Web-Serial "
        "dialog (templates/timer.html:180-184)"
    )
)
@pytest.mark.sizes("desktop", reason="the browser timer needs desktop Chrome or Edge")
def test_the_browser_timer_loads_every_file(login, page_errors):
    """Acceptance: `/timer.php` in headless Chrome with no 404 for any
    script, stylesheet, image or worker. It replaces the `timer.php` load of
    `testing/puppeteer/all-pages-test.js`."""
    page = login("RaceCoordinator")
    failed = []
    page.on(
        "response",
        lambda r: r.status >= 400 and failed.append(f"{r.status} {r.url}"),
    )
    page.on("requestfailed", lambda r: failed.append(f"failed {r.url}"))
    loaded = []
    page.on("requestfinished", lambda r: loaded.append(r.url))
    worker = []
    page.on("worker", lambda w: worker.append(w.url))
    page.goto("/timer.php")
    page.wait_for_load_state("networkidle")
    assert page.url.endswith("/timer.php"), "the page went to the no-serial page"
    # main.js asks for a click once it finds no port it may use.
    expect(page.locator("#need-gesture-modal")).to_be_visible()
    expect(page.locator("#profiles-list li").first).to_be_visible()
    assert failed == []
    assert worker and worker[0].endswith("/js/timer/clock-worker.js")
    for path in (
        "/css/timer.css",
        "/js/jquery.js",
        "/js/timer/profiles.js",
        "/js/timer/main.js",
        "/img/derbynet.png",
        "/img/gear_icon.png",
        "/img/status/unknown.png",
    ):
        assert any(url.endswith(path) for url in loaded), path
    assert page.evaluate("g_version.revision") >= 0
    assert page.evaluate("all_profiles().length") > 5
    shoot(page, "browser-timer")


@pytest.mark.chromium_only(
    reason=(
        "Web Serial (navigator.serial), which /timer.php needs: WebKit has none and "
        "goes to /timer/no-serial/ (D72), where PHP's page shows its no-Web-Serial "
        "dialog (templates/timer.html:180-184)"
    )
)
@pytest.mark.sizes("desktop", reason="the browser timer needs desktop Chrome or Edge")
def test_only_a_race_coordinator_gets_the_timer_settings_button(page, event):
    """D53: `timer.settings` needs CONTROL_RACE, so a Timer login sees no
    button; the race-day laptop logs in as RaceCoordinator."""
    log_in(page, "Timer")
    page.goto("/timer.php")
    expect(page.locator("#probe-button")).to_be_visible()
    expect(page.locator("#timer-settings-button")).to_have_count(0)
    log_in(page, "RaceCoordinator")
    page.goto("/timer.php")
    expect(page.locator("#timer-settings-button")).to_be_visible()


# Counts the timer page's window.focus() calls and records each
# `timer-focus` message. main.js looks window.focus up when the message comes
# (main.js:50-51), so the spy goes on after the page has loaded (#554).
FOCUS_SPY = """() => {
  window.focusCalls = 0;
  const focus = window.focus.bind(window);
  window.focus = () => { window.focusCalls += 1; focus(); };
  window.focusMessages = [];
  new BroadcastChannel('timer-focus').onmessage = (e) => {
    window.focusMessages.push(e.data);
  };
}"""


@pytest.mark.chromium_only(
    reason=(
        "CDP's Emulation.setFocusEmulationEnabled, which lets window.focus() run "
        "against the browser's own focus"
    )
)
@pytest.mark.sizes("desktop", reason="the Timer button shows only at the lg width")
def test_the_timer_button_brings_an_open_timer_to_the_front(login):
    """#50, D147: the dashboard's Timer button opens the browser timer, and
    pressed again while that timer runs it posts `timer-focus` instead of
    opening a second window (`open_timer_window()`, js/timer-alive.js:19-29).
    The timer page calls window.focus() on that message (main.js:50-51).

    A second window.open() into `timer3` would reload the timer window, not
    open another, so the counts are read on the timer document the first
    press opened, and a reload would have reset them.

    The timer page posts `timer-alive` every 1000 ms (main.js:45-47), and
    the dashboard treats it as running for 1500 ms after the last one
    (dashboard.js). The second press waits for a beat less than 500 ms old,
    which leaves 1500 - 500 = 1000 ms of slack for the click to land."""
    page = login("RaceCoordinator")
    opened = []
    page.context.on("page", lambda tab: opened.append(tab))
    page.goto("/dashboard/")
    timer_button = page.locator('[data-action="timer"]')
    with page.context.expect_page() as popup:
        timer_button.click()
    timer = popup.value
    # Playwright tells every page it has focus; with that off, window.focus()
    # runs against the browser's own focus, as on a race-day laptop.
    for tab in (page, timer):
        session = page.context.new_cdp_session(tab)
        session.send("Emulation.setFocusEmulationEnabled", {"enabled": False})
    expect(timer.locator("#profiles-list li").first).to_be_visible()
    assert timer.url.endswith("/timer.php")
    timer.evaluate(FOCUS_SPY)

    page.bring_to_front()
    page.wait_for_function("Date.now() - dashboard.lastHeard < 500")
    timer_button.click()

    timer.wait_for_function("window.focusCalls > 0")
    # one read: the spy logged every message since it went on, and the one
    # press sends one message, which has landed with the focus call.
    assert timer.evaluate("window.focusMessages") == [{"focus": True}]
    # one read: the spy counted every focus call since it went on.
    assert timer.evaluate("window.focusCalls") == 1
    # one read: every window the context opened was logged as it opened, and
    # a second window.open() into `timer3` would have left the spy's counts
    # at nothing.
    assert opened == [timer]
    assert timer.url.endswith("/timer.php")


def skip_timer_files(page, page_errors):
    """The guard leaves `/timer.php` while the browser's preload scanner is
    still fetching the timer's files; the page leaves before it would run
    them, so they are refused here. A refusal can come after the guard's
    navigation, and the harness then drops the request it cut off."""
    page.route(re.compile(r"/(js|css|img)/"), lambda route: route.abort())
    page_errors.allow(r"request failed: \S*/(js|css|img)/\S* net::ERR_FAILED$")
    page_errors.allow(r"^console: Failed to load resource: net::ERR_FAILED$")


def test_a_browser_without_web_serial_gets_a_page_that_says_so(login, page_errors):
    page = login("RaceCoordinator")
    page.add_init_script("delete Navigator.prototype.serial")
    skip_timer_files(page, page_errors)
    page.goto("/timer.php")
    page.wait_for_url(re.compile(r"/timer/no-serial/$"))
    found = page.locator("[data-no-serial]")
    expect(found).to_contain_text("Chrome")
    expect(found).to_contain_text("Edge")
    # localhost is a secure context.
    expect(page.locator("[data-not-secure]")).to_be_hidden()
    assert_accessible(page)
    shoot(page, "timer-no-serial")


@pytest.mark.chromium_only(
    reason=(
        "Chromium's --host-resolver-rules, which resolves PLAIN_HTTP_HOST to the live "
        "server; a real Safari's no-serial page over plain HTTP is #569's"
    )
)
@pytest.mark.parametrize(
    ("https_port", "suffix"), [(None, ""), (8443, ":8443")], ids=["unset", "8443"]
)
def test_plain_http_away_from_localhost_links_to_https(
    settings, login, live_server, page_errors, https_port, suffix
):
    if https_port:
        settings.HTTPS_PORT = https_port
    page = login("RaceCoordinator")
    skip_timer_files(page, page_errors)
    port = live_server.url.rsplit(":", 1)[1]
    page.goto(f"http://{PLAIN_HTTP_HOST}:{port}/login/?all")
    log_in_here = page.locator('button[data-role="RaceCoordinator"]')
    log_in_here.click()
    page.get_by_label("Password").fill("doyourbest")
    page.get_by_label("Password").press("Enter")
    page.wait_for_url(re.compile(r"/$"))
    page.goto(f"http://{PLAIN_HTTP_HOST}:{port}/timer.php")
    page.wait_for_url(re.compile(r"/timer/no-serial/$"))
    link = page.locator("[data-not-secure] a")
    # The port .env names for HTTPS, and never the one of this plain HTTP
    # page (#873).
    expect(link).to_have_attribute(
        "href", f"https://{PLAIN_HTTP_HOST}{suffix}/timer.php"
    )


# ----- the fake timer --------------------------------------------------------------


def test_the_fake_timer_page_at_both_sizes(login, event):
    """The screenshots of the fake timer, ready for a 4-lane heat (#238)."""
    page = login("RaceCoordinator")
    scheduled(race_setup(event, groups=(("Wolves", 4),), lanes=4)["Wolves"])
    page.goto("/timer/fake/")
    expect(page.locator("[data-summary]")).to_contain_text("Ready for heat 1 of")
    expect(page.locator("[data-lanes] li")).to_have_count(4)
    shoot(page, "fake-timer")


@pytest.mark.sizes("phone", reason="this acceptance check runs once, at 390x844")
def test_the_fake_timer_races_a_heat_in_auto_mode(login, event):
    """Acceptance: the fake timer in auto mode races a 4-lane heat against
    Django, and the race dashboard shows the result."""
    page = login("RaceCoordinator")
    wolves = scheduled(race_setup(event, groups=(("Wolves", 4),), lanes=4)["Wolves"])
    page.goto("/timer/fake/")
    expect(page.locator("[data-summary]")).to_contain_text("Ready for heat 1 of")
    expect(page.locator("[data-lanes] li")).to_have_count(4)
    page.locator("[data-auto-mode]").click()
    expect(page.locator("[data-auto-mode]")).to_have_attribute("aria-checked", "true")
    # 1 s for the heat to settle, 5 s for the crew, under 4 s down the track.
    heat_1 = HeatLane.objects.filter(round=wolves, heat=1)
    for _ in range(200):
        if heat_1.exclude(finish_time=None).count() == 4:
            break
        page.wait_for_timeout(100)
    times = sorted(heat_1.values_list("finish_time", flat=True))
    assert len(times) == 4 and all(2.8 <= t <= 3.8 for t in times), times
    page.goto("/dashboard/")
    card = page.locator(f'[data-roundid="{wolves.pk}"] [data-progress-text]')
    expect(card).to_contain_text("1 run")


def race_heat_1_by_hand(page, round_):
    """Start, once the page enables it, then Stop on each of the 4 lanes; the
    round's heat 1 then holds all 4 times, within 5 s."""
    start = page.get_by_role("button", name="Start", exact=True)
    expect(start).to_be_enabled(timeout=5000)
    start.click()
    for lane in range(1, 5):
        page.get_by_role("button", name=f"Stop lane {lane}").click()
    heat_1 = HeatLane.objects.filter(round=round_, heat=1)
    for _ in range(50):
        if heat_1.exclude(finish_time=None).count() == 4:
            break
        page.wait_for_timeout(100)
    assert heat_1.exclude(finish_time=None).count() == 4


@pytest.mark.sizes("phone", reason="this acceptance check runs once, at 390x844")
def test_fake_timer_parity_lanes_start_and_stop(login, event):
    """Parity: lane count, Start and a Stop per lane."""
    page = login("RaceCoordinator")
    wolves = race_setup(event, groups=(("Wolves", 4),), lanes=4)["Wolves"]
    scheduled(wolves, race=False)
    page.goto("/timer/fake/")
    expect(page.locator("[data-summary]")).to_have_text("Not racing.")
    page.get_by_role("button", name="More: Lanes on the track").click()
    expect(page.locator("[data-lanes] li")).to_have_count(5)
    page.get_by_role("button", name="Fewer: Lanes on the track").click()
    expect(page.locator("[data-lanes] li")).to_have_count(4)
    # The page asks again each second; racing on stages heat 1.
    assert heats.select_heat(event, round_id=wolves.pk, heat=1, now_racing=True) is None
    race_heat_1_by_hand(page, wolves)


@pytest.mark.sizes("phone", reason="this acceptance check runs once, at 390x844")
def test_the_timer_role_races_a_heat_from_the_fake_timer(login, event):
    """Acceptance (D96): logged in as Timer through the login page, the fake
    timer opens, and the lane results it sends are accepted. Timer holds
    TIMER_MESSAGE alone, so the race is set up on the server."""
    page = login("Timer")
    wolves = scheduled(race_setup(event, groups=(("Wolves", 4),), lanes=4)["Wolves"])
    page.goto("/timer/fake/")
    expect(page.locator("[data-summary]")).to_contain_text("Ready for heat 1 of")
    race_heat_1_by_hand(page, wolves)


# ----- timer status ----------------------------------------------------------------


def open_status(page):
    page.goto("/timer/")
    expect(page.locator("#timer-status")).to_be_visible()
    return page


def test_status_parity_details_settings_and_start_race(login, event):
    """Parity: timer status and details, timer settings for port, device
    and every flag type, Start Race, and the Fake Timer link."""
    page = open_status(login("RaceCoordinator"))
    status = page.locator("#timer-status")
    expect(status).to_contain_text("NOT CONNECTED")
    expect(status.get_by_role("link", name="Fake Timer")).to_have_attribute(
        "href", "/timer/fake/"
    )
    connect(page)
    timer_message(page, FLAGS.replace(" ", "+"))
    timer_message(page, "HEARTBEAT&remote-start=YES")
    expect(status).to_contain_text("CONNECTED", timeout=5000)
    expect(status).to_contain_text("Test Timer")
    # The agent the timer's messages came with: the browser's own (#553).
    agent = {"chromium": "Chrome", "webkit": "Safari"}[
        page.context.browser.browser_type.name
    ]
    expect(status.locator('[data-detail="agent"]')).to_contain_text(agent)
    expect(status.get_by_role("link", name="Fake Timer")).to_have_count(0)
    expect(page.locator("[data-contact-age]")).to_contain_text("Last contact")
    shoot(page, "timer-status")
    assert_accessible(page)

    with htmx_post(page, "/timer/start/"):
        status.get_by_role("button", name="Start Race").click()
    assert "<remote-start/>" in timer_message(page, "HEARTBEAT")
    # That heartbeat offered no remote start, so the next poll takes the
    # Start Race button out of the card. Wait for that swap before the taps
    # below: it moves Timer settings, and landing inside a tap it took the
    # tap (#635, plan/notes/tap-swap-probe.patch).
    expect(status.get_by_role("button", name="Start Race")).to_have_count(0)

    dismiss_toasts(page)
    page.get_by_role("button", name="Timer settings").click()
    sheet = page.locator('[data-sheet="timer"]')
    expect(sheet.get_by_label("Port")).to_be_visible()
    htmx_settled(page)
    shoot(page, "timer-settings", full_page=False)
    assert_accessible(page)
    with htmx_post(page, "/timer/settings/port/"):
        sheet.get_by_label("Port").select_option("COM2")
    pending = TimerSetting.objects.filter(event=event).exclude(pending=None)
    assert list(pending.values_list("kind", "pending")) == [
        (TimerSetting.Kind.PORTS, "COM2")
    ]

    dismiss_toasts(page)
    page.get_by_role("button", name="Timer settings").click()
    expect(sheet.get_by_label("Device")).to_be_visible()
    htmx_settled(page)
    with htmx_post(page, "/timer/settings/device/"):
        sheet.get_by_label("Device").select_option("Champ")

    dismiss_toasts(page)
    page.get_by_role("button", name="Timer settings").click()
    debug = sheet.get_by_role("switch", name="debug")
    expect(debug).to_be_visible()
    htmx_settled(page)
    with htmx_post(page, "/timer/settings/flag/"):
        debug.click()

    dismiss_toasts(page)
    page.get_by_role("button", name="Timer settings").click()
    delay = sheet.get_by_label("delay")
    expect(delay).to_have_value("300")
    htmx_settled(page)
    delay.fill("450")
    dismiss_toasts(page)
    sheet.get_by_role("button", name="Cancel").click()
    expect(delay).to_have_value("300")
    delay.fill("450")
    with htmx_post(page, "/timer/settings/flag/"):
        sheet.get_by_role("button", name="Save").click()
    expect(sheet).to_be_hidden()

    body = timer_message(page, "HEARTBEAT")
    assert '<assign-port port="COM2"/>' in body
    assert '<assign-device device="Champ"/>' in body
    assert '<assign-flag flag="debug" value="true"/>' in body
    assert '<assign-flag flag="delay" value="450"/>' in body


def test_status_parity_remote_logging_and_log_tail(login, event, tmp_path):
    """Parity: the remote logging switch, the log file location and the log
    tail."""
    RaceSettings.objects.filter(event=event).update(logs_directory=str(tmp_path))
    page = login("RaceCoordinator")
    connect(page)
    timer.append_log(event, b"timer says hello\n")
    open_status(page)
    log = page.locator("[data-log-text]")
    expect(log).to_contain_text("timer says hello")
    expect(page.locator("[data-log-path]")).to_contain_text(str(tmp_path))
    timer.append_log(event, b"and then some more\n")
    expect(log).to_contain_text("and then some more", timeout=5000)
    switch = page.get_by_role("switch", name="Remote logging")
    with htmx_post(page, "/timer/logging/"):
        switch.click()
    assert RaceSettings.objects.get(event=event).timer_send_logs
    assert "<remote-log send='true'/>" in timer_message(page, "HEARTBEAT")


def test_status_shows_the_unexpected_results(login, event):
    page = login("RaceCoordinator")
    RaceState.objects.filter(event=event).update(refused_results=3)
    open_status(page)
    found = page.locator("[data-refused-results]")
    expect(found).to_contain_text("3 unexpected results")
    found.get_by_role("link", name="Race dashboard").click()
    page.wait_for_url(re.compile(r"/dashboard/$"))


# ----- a press that spans a status card swap (D102, #646) ---------------------

STATUS_POLLS = "**/timer/status/**"

# The hold's bound, one poll interval from the pointerdown, stretched to an
# hour, so a test that releases the press by hand never races it under load.
# `test_a_press_never_released_holds_the_status_card_one_poll_interval`
# runs with the page's.
STRETCH_THE_STATUS_BOUND = """() => {
  Alpine.$data(document.querySelector('[data-timer-page]')).pressBound = 3600000;
}"""


def remote_start_offered(page, stretch=True):
    """The status page with a connected timer that offers a remote start,
    its card's polls held (`HeldReplies`) from the next one on."""
    open_status(page)
    connect(page)
    timer_message(page, "HEARTBEAT&remote-start=YES")
    start = page.locator("#timer-status").get_by_role("button", name="Start Race")
    expect(start).to_be_visible()
    htmx_settled(page)
    if stretch:
        page.evaluate(STRETCH_THE_STATUS_BOUND)
    return start, HeldReplies(page, "timer-status", STATUS_POLLS)


def lanes_change(page, polls, lanes, count):
    """The timer reports `lanes` lanes, still offering a remote start, and
    the card's `count`th poll since the hold, which brings that, is held."""
    timer_message(
        page, f"IDENTIFIED&lane_count={lanes}&timer=SmartLine&human=Test Timer"
    )
    timer_message(page, "HEARTBEAT&remote-start=YES")
    polls.wait_for(count)


def test_a_press_on_start_race_that_spans_a_status_swap_still_taps(login, event):
    """D102 on the status card (#646): a mouse press on Start Race whose
    pointerdown comes before the card's poll brings a change, and whose
    pointerup comes after it, still taps Start Race: its POST goes out, and
    the timer is told to start. No swap comes between the pointerdown and
    the click; the held card swaps in once Start Race's request has ended.
    Before #646 the reply replaced Start Race under the press, and no POST
    went out (#635's probe, plan/notes/tap-swap-probe.patch). PHP's
    timer-test.php only shows and hides its one Start Race button
    (timer-test.js:267-269), so no poll takes the tap (#646's probe)."""
    page = login("RaceCoordinator")
    start, polls = remote_start_offered(page)
    lanes_change(page, polls, 6, 1)
    press(page, start)
    polls.answer(0)
    page.mouse.up()
    polls.settled()
    log = polls.log()
    down = after(log, "down")
    click = after(log, "click", down)
    assert after(log, "reply", down) < click, log
    assert swaps_since(log, down, click) == [], log
    assert log[after(log, "send", click)]["path"] == "/timer/start/", log
    # The log's replies are the card's polls alone, not Start Race's.
    assert {r["path"] for r in log if r["what"] == "reply"} == {"/timer/status/"}, log
    expect(page.locator("#timer-status [data-lane-count]")).to_have_text("6 lanes")
    assert "<remote-start/>" in timer_message(page, "HEARTBEAT&remote-start=YES")
    polls.end()


def test_a_space_press_on_start_race_that_spans_a_status_swap_still_taps(login, event):
    """D125 on the status card (#646): Space goes down on a focused Start
    Race before the card's poll brings a change and comes up after it, and
    Start Race's POST still goes out. Without the hold the swap moved the
    focus to the page's body, and the keyup there clicked nothing."""
    page = login("RaceCoordinator")
    start, polls = remote_start_offered(page)
    lanes_change(page, polls, 6, 1)
    start.focus()
    page.keyboard.down(" ")
    polls.answer(0)
    page.keyboard.up(" ")
    polls.settled()
    log = polls.log()
    assert "/timer/start/" in [r["path"] for r in log if r["what"] == "send"], log
    expect(page.locator("#timer-status [data-lane-count]")).to_have_text("6 lanes")
    polls.end()


def test_a_press_moved_off_start_race_applies_only_the_newest_held_card(login, event):
    """Two polls bring a change while the mouse is down on Start Race, 6
    lanes and then 8. The mouse then moves off Start Race, which ends the
    press, and the card swaps once, to 8 lanes: a held card does not stack
    (D102, #646). No POST goes out."""
    page = login("RaceCoordinator")
    start, polls = remote_start_offered(page)
    lanes_change(page, polls, 6, 1)
    press(page, start)
    polls.answer(0)
    lanes_change(page, polls, 8, 2)
    polls.answer(1)
    log = polls.log()
    down = after(log, "down")
    assert swaps_since(log, down) == [], log
    heading = page.locator("#ts-h").bounding_box()  # one read: a point off
    page.mouse.move(heading["x"] + 2, heading["y"] + heading["height"] / 2)
    lanes = page.locator("#timer-status [data-lane-count]")
    expect(lanes).to_have_text("8 lanes")
    page.mouse.up()
    polls.settled()
    log = polls.log()
    assert len(swaps_since(log, down)) == 1, log
    # one read: a click would have sent its POST before mouse.up() returned.
    assert [r for r in log[down:] if r["what"] == "click"] == [], log
    assert [r for r in log[down:] if r.get("verb") == "post"] == [], log
    polls.end()


def test_a_press_outside_the_status_card_holds_nothing(login, event):
    """The mouse down on Timer settings, outside the status card, holds no
    swap of the card: the poll that brings 6 lanes swaps it in while the
    mouse is still down (#646: only a press on a control inside the card
    holds it)."""
    page = login("RaceCoordinator")
    _, polls = remote_start_offered(page)
    lanes_change(page, polls, 6, 1)
    press(page, page.get_by_role("button", name="Timer settings"))
    polls.answer(0)
    expect(page.locator("#timer-status [data-lane-count]")).to_have_text("6 lanes")
    log = polls.log()
    down = after(log, "down")
    assert after(log, "reply", down) < after(log, "swap", down), log
    page.mouse.move(1, 1)
    page.mouse.up()
    polls.end()


TOAST = '<div data-toast="info" role="status">Another section</div>'


@pytest.mark.parametrize(
    "swap, reply",
    [
        ("beforeend", TOAST),
        ("none", f'<div hx-swap-oob="beforeend:#toasts">{TOAST}</div>'),
    ],
    ids=["target", "out-of-band"],
)
def test_a_swap_of_another_section_under_a_press_goes_through(
    login, event, swap, reply
):
    """A reply that swaps #toasts while the mouse is down on Start Race,
    as its own target or out of band (toast.html, which the timer's start
    sends), swaps it in at once, and the card held under the press keeps
    its 6 lanes for the press's end: the hold takes only the card's own
    swaps (#646 review)."""
    page = login("RaceCoordinator")
    start, polls = remote_start_offered(page)
    lanes_change(page, polls, 6, 1)
    press(page, start)
    polls.answer(0)
    page.route(
        "**/another-section/",
        lambda route: route.fulfill(content_type="text/html", body=reply),
    )
    page.evaluate(
        "swap => htmx.ajax('GET', '/another-section/', {target: '#toasts', swap})",
        swap,
    )
    expect(page.locator("#toasts").get_by_text("Another section")).to_be_visible()
    log = polls.log()
    assert swaps_since(log, after(log, "down")) == [], log
    heading = page.locator("#ts-h").bounding_box()  # one read: a point off
    page.mouse.move(heading["x"] + 2, heading["y"] + heading["height"] / 2)
    page.mouse.up()
    expect(page.locator("#timer-status [data-lane-count]")).to_have_text("6 lanes")
    polls.end()


def test_a_press_never_released_holds_the_status_card_one_poll_interval(login, event):
    """A pointer that never comes up holds the card no longer than one poll
    interval, `state.STATUS_POLL_SECONDS`, from its pointerdown (#646's
    Risks). The swap comes no sooner than the pointerdown's timeStamp plus
    the bound, since a timer never fires early, and no later than one more
    poll interval of slack after the later of that and the reply: the reply
    comes after the bound under load, and then nothing holds it."""
    page = login("RaceCoordinator")
    start, polls = remote_start_offered(page, stretch=False)
    lanes_change(page, polls, 6, 1)
    press(page, start)
    polls.answer(0)
    lanes = page.locator("#timer-status [data-lane-count]")
    expect(lanes).to_have_text("6 lanes")
    log = polls.log()
    down = after(log, "down")
    bound_ms = timer_state.STATUS_POLL_SECONDS * 1000
    swap = swaps_since(log, down)[0]
    reply = log[after(log, "reply", down)]
    assert swap["at"] >= log[down]["at"] + bound_ms, log
    assert swap["at"] <= max(log[down]["at"] + bound_ms, reply["at"]) + bound_ms, log
    page.mouse.move(1, 1)
    page.mouse.up()
    polls.end()


# ----- the timer test --------------------------------------------------------------


def test_timer_test_parity_simulate_lanes_and_results(login, event):
    """Parity: simulate racing and the live results table; lane count,
    reverse lanes and the lane toggles."""
    RaceSettings.objects.filter(event=event).update(lane_count=4)
    page = login("RaceCoordinator")
    connect(page)
    page.goto("/timer/test/")
    live = page.locator("#timer-test-live")
    simulate = live.get_by_role("switch", name="Simulate racing")
    with htmx_post(page, "/timer/test/mode/"):
        simulate.click()
    assert RaceState.objects.get(event=event).timer_test
    expect(simulate).to_have_attribute("aria-checked", "true")
    # The status card's next poll adds its simulated-racing banner, and
    # later its reported-lanes line, each of which moves the controls
    # below. Wait for each swap before the next tap, which it would take
    # (#635, plan/notes/tap-swap-probe.patch).
    status = page.locator("#timer-status")
    expect(status.locator("[data-test-running]")).to_be_visible()

    lane_2 = live.get_by_role("button", name="Car in lane 2")
    dismiss_toasts(page)
    with htmx_post(page, "/timer/test/lane/"):
        lane_2.click()
    expect(lane_2).to_have_attribute("aria-pressed", "false")
    assert TimerStatus.objects.get(event=event).test_lane_mask == 0b0010
    body = timer_message(page, "HEARTBEAT")
    assert 'lane-mask="13"' in body

    timer_message(page, "STARTED")
    timer_message(page, "FINISHED&lane1=2.5&lane3=2.4&lane4=2.6")
    row_3 = live.locator('tr[data-lane="3"]')
    expect(row_3.locator("[data-time]")).to_have_text("2.4", timeout=3000)
    expect(row_3.locator("[data-place]")).to_have_text("1")
    shoot(page, "timer-test")
    assert_accessible(page)

    with htmx_post(page, "/timer/test/reverse/"):
        live.get_by_role("switch", name="Number lanes in reverse").click()
    assert RaceSettings.objects.get(event=event).reverse_lanes
    dismiss_toasts(page)
    with htmx_post(page, "/timer/test/lanes/"):
        live.get_by_role("button", name="More: Lanes on the track").click()
    assert RaceSettings.objects.get(event=event).lane_count == 5
    expect(live.locator("tr[data-lane]")).to_have_count(5)
    expect(status.locator("[data-reported-lanes]")).to_be_visible()

    with htmx_post(page, "/timer/test/mode/"):
        live.get_by_role("switch", name="Simulate racing").click()
    assert not RaceState.objects.get(event=event).timer_test


@pytest.mark.sizes("phone", reason="this acceptance check runs once, at 390x844")
def test_identified_waits_for_hello(login, event, page_errors):
    """PHP's send_hello() sends IDENTIFIED from HELLO's success callback, so a
    HELLO that fails sends no IDENTIFIED."""
    page = login("RaceCoordinator")
    page_errors.allow(r"request failed: \S*/action.php net::ERR_FAILED$")
    page_errors.allow(r"^console: Failed to load resource: net::ERR_FAILED$")
    # WebKit's text for the same abort (BLOCKED, #553).
    page_errors.allow(r"request failed: \S*/action.php Blocked by Web Inspector$")
    sent = []

    def route(route):
        body = route.request.post_data or ""
        sent.append(body)
        if "message=HELLO" in body:
            route.abort()
        else:
            route.continue_()

    page.route("**/action.php", route)
    page.goto("/timer/fake/")
    for _ in range(30):
        if sum("HEARTBEAT" in b for b in sent) >= 2:
            break
        page.wait_for_timeout(100)
    assert any("message=HELLO" in b for b in sent)
    assert not any("IDENTIFIED" in b for b in sent), sent
    page.goto("/timer/")


@contextmanager
def replies_cut_short():
    """The port of a server that ends each reply before the body its
    Content-Length promises."""
    with socket.create_server(("localhost", 0)) as listener:

        def answer(peer):
            with peer, peer.makefile("rb") as request:
                # The whole request, or closing on unread bytes resets
                # the connection instead of ending the reply short.
                request.readline()
                headers = http.client.parse_headers(request)
                request.read(int(headers["Content-Length"]))
                peer.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/xml\r\n"
                    b"Access-Control-Allow-Origin: *\r\n"
                    b"Content-Length: 1000\r\n\r\n<action-response>"
                )

        def serve():
            # A thread per connection, so a browser's idle preconnect
            # holds up no request behind it.
            while True:
                try:
                    peer, _ = listener.accept()
                except OSError:
                    return
                threading.Thread(target=answer, args=(peer,), daemon=True).start()

        threading.Thread(target=serve, daemon=True).start()
        yield listener.getsockname()[1]


@pytest.mark.sizes("phone", reason="this check of the page's script runs once")
def test_a_reply_cut_short_is_no_reply(login, event, page_errors):
    """A reply that ends before its body is whole is a message that failed:
    the page raises no error, and sends no IDENTIFIED after such a HELLO.
    `send()` read the body outside its `try`, so such a reply was an
    unhandled rejection, the page error that failed
    test_the_fake_timer_races_a_heat_in_auto_mode under load (#635)."""
    page = login("RaceCoordinator")
    cut = r"(Connection terminated unexpectedly|net::ERR_CONTENT_LENGTH_MISMATCH)$"
    sent = []
    with replies_cut_short() as port:
        page_errors.allow(rf"request failed: http://localhost:{port}/action\.php {cut}")
        page_errors.allow(rf"^console: Failed to load resource: {cut}")

        def route(route):
            sent.append(route.request.post_data)
            route.continue_(url=f"http://localhost:{port}/action.php")

        page.route("**/action.php", route)
        with page.expect_event("requestfailed"):
            page.goto("/timer/fake/")
        # A second message fails, after HELLO's, whose error the page has
        # raised by then if it raises one.
        with page.expect_event("requestfailed"):
            pass
        assert page_errors.errors == []
        assert any("message=HELLO" in b for b in sent)
        assert not any("IDENTIFIED" in b for b in sent), sent
        page.goto("/timer/")


@pytest.mark.sizes("phone", reason="this acceptance check runs once, at 390x844")
def test_the_log_tail_backs_off(login, event):
    """timer-test.js:345-354: 50 ms after data, then twice the wait up to 1 s;
    each read starts at the last size seen. The whole log stays on the
    page, as in PHP.

    Each wait is read from the page's own resource timing, from one reply's
    end to the next read's start, so the time a loaded runner takes to
    answer a read is in no wait (#601). Each wait has a ceiling (#620).
    Slack on each wait after a read with no data: 400 ms, so 1400 - 1000 =
    400 ms on the capped wait. The 50 ms wait after data also holds drawing
    what was read, so its slack is 950 - 50 = 900 ms, which a page that
    waits 1000 ms after data still fails. A page that waits 1000 ms from the
    start fails the 100 ms step (1000 >= 500), and one that triples to the
    cap fails the 400 ms step (1000 >= 800)."""
    page = login("RaceCoordinator")
    seeks = []
    big = "x" * 210_000 + "\n"

    def route(route):
        seek = int(route.request.url.split("seek=")[1])
        seeks.append(seek)
        if len(seeks) <= 2:
            data = big if len(seeks) == 1 else "end of log\n"
            route.fulfill(json={"found": True, "size": seek + len(data), "data": data})
        else:
            route.fulfill(json={"found": True, "size": seek})

    page.route("**/timer/log/?*", route)
    open_status(page)
    reads = page.wait_for_function(
        """() => {
          const reads = performance.getEntriesByType('resource')
            .filter((entry) => entry.name.includes('/timer/log/?'));
          return reads.length >= 8
            && reads.slice(0, 8).map((entry) => [entry.startTime, entry.responseEnd]);
        }"""
    ).json_value()
    page.unroute("**/timer/log/?*")
    assert seeks[:3] == [0, len(big), len(big) + 11]
    gaps = [
        round(start - end)
        for (_, end), (start, _) in zip(reads, reads[1:], strict=False)
    ]
    # 50 ms after each of the two reads with data, then twice the wait each
    # time, up to 1 s. The first gap also holds drawing 210 KB of log.
    assert gaps[0] >= 40, gaps
    gaps = gaps[1:]
    expected = [50, 100, 200, 400, 800, 1000]
    assert len(gaps) >= len(expected), gaps
    # Each wait has a floor and a ceiling, since a loaded machine adds delay;
    # the docstring gives each ceiling's slack.
    ceilings = [950, 500, 600, 800, 1200, 1400]
    for gap, want, ceiling in zip(gaps, expected, ceilings, strict=False):
        assert want - 10 <= gap < ceiling, (gaps, expected)
    text = page.locator("[data-log-text]").text_content()
    assert text == big + "end of log\n"


def _fake_champ_serial() -> str:
    return """(() => {
  const encoder = new TextEncoder();
  const decoder = new TextDecoder();
  let controller = null;
  let readBuf = "";
  const fake = {
    gateOpen: false,
    lanes: 2,
    writes: [],
    push(text) {
      controller.enqueue(encoder.encode(text));
    },
  };
  window.__serialFake = fake;

  const port = {
    readable: null,
    writable: null,
    getInfo() {
      return { usbVendorId: 0x0403, usbProductId: 0x6001 };
    },
    async open() {
      readBuf = "";
      port.readable = new ReadableStream({
        start(c) { controller = c; },
        cancel() { controller = null; },
      });
      port.writable = new WritableStream({
        write(chunk) {
          readBuf += decoder.decode(chunk);
          let idx;
          while ((idx = readBuf.indexOf("\\r")) >= 0) {
            const cmd = readBuf.slice(0, idx);
            readBuf = readBuf.slice(idx + 1);
            fake.writes.push({ cmd, at: Date.now() });
            const replies = {
              v: () => "eTekGadget SmartLine Timer\\n",
              on: () => fake.lanes + "\\n",
              rs: () => (fake.gateOpen ? "1\\n" : "0\\n"),
            };
            if (cmd in replies) {
              fake.push(replies[cmd]());
            }
          }
        },
      });
    },
    async close() {
      controller = null;
    },
  };

  Object.defineProperty(navigator, "serial", {
    configurable: true,
    value: {
      getPorts: async () => [port],
      requestPort: async () => port,
      addEventListener() {},
      removeEventListener() {},
    },
  });
})();"""


def _heat_times(round_, heat: int) -> list[float | None]:
    return list(
        HeatLane.objects.filter(round=round_, heat=heat)
        .order_by("lane")
        .values_list("finish_time", flat=True)
    )


def _post_has(response, needle: str) -> bool:
    body = response.request.post_data
    return body is not None and needle in body


def _push_and_wait_finished(page, text: str) -> None:
    with page.expect_response(lambda r: _post_has(r, "message=FINISHED")):
        page.evaluate("t => window.__serialFake.push(t)", text)


def _wait_for_mask_lanes(page, since_idx: int, min_at_ms: int = 0) -> None:
    page.wait_for_function(
        "([sinceIdx, minAt]) => Date.now() >= minAt"
        " && g_timer_proxy.sm.state === 'SET'"
        " && g_timer_proxy.result !== null"
        " && window.__serialFake.writes.slice(sinceIdx).some("
        "w => w.cmd === 'om0')"
        " && window.__serialFake.writes.slice(sinceIdx).some("
        "w => w.cmd === 'rg')",
        arg=[since_idx, min_at_ms],
    )


def _wait_for_running(page, since_idx: int, rg_count: int = 1) -> None:
    page.wait_for_function(
        "([sinceIdx, rgCount]) => g_timer_proxy.sm.state === 'RUNNING'"
        " && g_timer_proxy.overdue_time > 0"
        " && window.__serialFake.writes.slice(sinceIdx).filter("
        "w => w.cmd === 'rg').length === rgCount",
        arg=[since_idx, rg_count],
    )


def _sync_timer_sources() -> None:
    """Keep copied JS under `ui/static/timer/` current when `timer/derbynet-timer`
    is edited or mutated between runs (`timer_build.built()` checks existence only).
    Atomic rename avoids truncating a file while another xdist worker serves it."""
    import fcntl
    import tempfile
    from pathlib import Path

    target_dir = timer_build.ASSETS / "js" / "timer"
    target_dir.mkdir(parents=True, exist_ok=True)

    def _atomic_copy(name: str) -> None:
        src = timer_build.TIMER_SRC / "js" / name
        with tempfile.NamedTemporaryFile(
            "wb", dir=target_dir, delete=False, suffix=".tmp"
        ) as out:
            out.write(src.read_bytes())
        tmp = Path(out.name)
        tmp.chmod(timer_build.PUBLIC_FILE)
        tmp.replace(target_dir / name)

    with (Path(tempfile.gettempdir()) / "derbynet-timer-sync.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        _atomic_copy("events.js")
        _atomic_copy("timer_proxy.js")


def _start_and_finish_heat_1(page, event, delay_s: int):
    """Connect `/timer.php` to the stand-in Champ serial port, configure
    `delay-reset-after-race`, race heat 1 to completion, and return
    `(wolves_round, sent_messages, heat1_finish_ms, writes_after_heat1)`
    once heat 2 is staged on the timer."""
    _sync_timer_sources()
    wolves = race_setup(event, groups=(("Wolves", 2),), lanes=2)["Wolves"]
    scheduled(wolves, runs=1, race=True)

    sent = []

    def record_action(route):
        sent.append(route.request.post_data)
        route.continue_()

    page.route("**/action.php", record_action)
    page.add_init_script(_fake_champ_serial())
    with page.expect_response(lambda r: _post_has(r, "message=FLAGS")):
        page.goto("/timer.php")
    page.wait_for_function(
        "() => Boolean(window.g_timer_proxy && g_timer_proxy.sm"
        " && window.g_host_poller && g_host_poller.identified"
        " && g_timer_proxy.detected_lane_count === 2)"
    )

    timer.assign_flag(event, "delay-reset-after-race", str(delay_s))
    page.wait_for_function(
        "delayS => Flag.find('delay-reset-after-race').value === delayS",
        arg=delay_s,
    )

    # Heat 1 starts after MASK_LANES and GATE_CLOSED debounce into SET.
    page.wait_for_function(
        "() => g_timer_proxy.sm.state === 'SET'"
        " && g_timer_proxy.result !== null"
        " && window.__serialFake.writes.some(w => w.cmd === 'rg')"
    )
    heat1_writes = page.evaluate("window.__serialFake.writes.length")
    page.evaluate("window.__serialFake.gateOpen = true")
    _wait_for_running(page, heat1_writes)
    # Close the gate while RUNNING so heat 2's MARK -> SET begins at once.
    page.evaluate("window.__serialFake.gateOpen = false")
    _push_and_wait_finished(page, "A=3.001!\nB=3.002!\n")
    page.wait_for_function(
        "() => g_timer_proxy.lastFinishTime > 0 && g_timer_proxy.heat === 2"
    )
    assert _heat_times(wolves, 1) == [3.001, 3.002]
    finish_at = page.evaluate("g_timer_proxy.lastFinishTime")
    write_count = page.evaluate("window.__serialFake.writes.length")
    return wolves, sent, finish_at, write_count


def _non_poll_commands(writes: list[dict]) -> list[str]:
    return [w["cmd"] for w in writes if w["cmd"] != "rs"]


@pytest.mark.chromium_only(
    reason=(
        "Web Serial (navigator.serial), which /timer.php needs: WebKit has none and "
        "goes to /timer/no-serial/ (D72), where PHP's page shows its no-Web-Serial "
        "dialog (templates/timer.html:180-184)"
    )
)
@pytest.mark.sizes("desktop", reason="the browser timer needs desktop Chrome or Edge")
def test_fast_start_records_times_within_wait_with_no_reset(login, event):
    """#878: with a 5 s `delay-reset-after-race` wait (`5000 - 2000 = 3000 ms`
    slack for gate debounce), heat 2 starts and gets both lane times before
    the 5 s wait ends, both times are recorded, and no reset goes to the
    timer after the start."""
    page = login("RaceCoordinator")
    wolves, sent, finish_at, after_heat1 = _start_and_finish_heat_1(page, event, 5)
    page.wait_for_function("() => g_timer_proxy.sm.state === 'SET'")
    page.evaluate(
        """() => {
          const origDrain = g_timer_proxy.port_wrapper.drain.bind(
            g_timer_proxy.port_wrapper
          );
          window.__raceStartDrainStates = [];
          g_timer_proxy.port_wrapper.drain = async function(ms) {
            if (g_logger.scope === 'event.on' && ms === 50) {
              window.__raceStartDrainStates.push({
                pending: g_timer_proxy.pending_mask_lanes,
                hasResult: g_timer_proxy.result !== null,
              });
              TimerEvent.sendImmediately('MASK_LANES', [3, 2]);
            }
            return origDrain(ms);
          };
          window.__serialFake.gateOpen = true;
        }"""
    )
    _wait_for_running(page, after_heat1)
    # one read: RACE_STARTED cleared pending_mask_lanes before profile.on drain.
    assert page.evaluate("window.__raceStartDrainStates") == [
        {"pending": None, "hasResult": True}
    ]
    # one read: writes recorded up to heat 2's RACE_STARTED `rg` command.
    start_writes = page.evaluate("window.__serialFake.writes.length")
    # one read: verifies the injected times land before the 5 s wait ends.
    assert page.evaluate("Date.now()") < finish_at + 5000
    _push_and_wait_finished(page, "A=3.101!\nB=3.102!\n")
    assert _heat_times(wolves, 2) == [3.101, 3.102]
    page.wait_for_function("deadline => Date.now() >= deadline", arg=finish_at + 5500)
    # one read: all serial commands written since the prior heat finished.
    writes = page.evaluate(
        "since => window.__serialFake.writes.slice(since)", after_heat1
    )
    assert _non_poll_commands(writes) == ["rg"]
    # one read: no reset command was sent after heat 2 started.
    after_start = page.evaluate(
        "since => window.__serialFake.writes.slice(since)", start_writes
    )
    assert _non_poll_commands(after_start) == []
    assert any(
        "message=FINISHED" in b and "lane1=3.101" in b and "lane2=3.102" in b
        for b in sent
    )


@pytest.mark.chromium_only(
    reason=(
        "Web Serial (navigator.serial), which /timer.php needs: WebKit has none and "
        "goes to /timer/no-serial/ (D72), where PHP's page shows its no-Web-Serial "
        "dialog (templates/timer.html:180-184)"
    )
)
@pytest.mark.sizes("desktop", reason="the browser timer needs desktop Chrome or Edge")
def test_fast_start_records_times_after_wait_with_no_mid_race_reset(login, event):
    """#878: with a 5 s `delay-reset-after-race` wait (`5000 - 2000 = 3000 ms`
    slack for gate debounce), heat 2 starts within the wait and its times
    arrive after the 5 s wait expires; both times are recorded with no reset
    sent between start and times."""
    page = login("RaceCoordinator")
    wolves, sent, finish_at, after_heat1 = _start_and_finish_heat_1(page, event, 5)
    page.evaluate(
        """() => {
          window.__maskLanesEvents = 0;
          TimerEvent.register({
            onEvent(ev) {
              if (ev === 'MASK_LANES') window.__maskLanesEvents += 1;
            },
          });
        }"""
    )
    page.wait_for_function("() => g_timer_proxy.sm.state === 'SET'")
    page.evaluate("window.__serialFake.gateOpen = true")
    _wait_for_running(page, after_heat1)
    # one read: writes recorded up to heat 2's RACE_STARTED `rg` command.
    start_writes = page.evaluate("window.__serialFake.writes.length")
    page.wait_for_function("deadline => Date.now() >= deadline", arg=finish_at + 5500)
    # one read: clock-worker's MASK_LANES timer was cancelled, never fired.
    assert page.evaluate("window.__maskLanesEvents") == 0
    _push_and_wait_finished(page, "A=3.201!\nB=3.202!\n")
    assert _heat_times(wolves, 2) == [3.201, 3.202]
    # one read: all serial commands written since the prior heat finished.
    writes = page.evaluate(
        "since => window.__serialFake.writes.slice(since)", after_heat1
    )
    assert _non_poll_commands(writes) == ["rg"]
    # one read: no reset command was sent between start and times.
    after_start = page.evaluate(
        "since => window.__serialFake.writes.slice(since)", start_writes
    )
    assert _non_poll_commands(after_start) == []
    assert any(
        "message=FINISHED" in b and "lane1=3.201" in b and "lane2=3.202" in b
        for b in sent
    )


@pytest.mark.chromium_only(
    reason=(
        "Web Serial (navigator.serial), which /timer.php needs: WebKit has none and "
        "goes to /timer/no-serial/ (D72), where PHP's page shows its no-Web-Serial "
        "dialog (templates/timer.html:180-184)"
    )
)
@pytest.mark.sizes("desktop", reason="the browser timer needs desktop Chrome or Edge")
def test_heat_starting_after_wait_sends_reset_and_records_times(login, event):
    """#878: with a 3 s `delay-reset-after-race` wait, keeping the gate closed
    past the 3 s wait lets `MASK_LANES` run `om0` and `rg` before the gate
    opens; opening the gate then sends `STARTED` and `rg`, and records
    heat 2."""
    page = login("RaceCoordinator")
    wolves, sent, finish_at, after_heat1 = _start_and_finish_heat_1(page, event, 3)
    _wait_for_mask_lanes(page, after_heat1, finish_at + 3000)
    # one read: writes up through the delayed MASK_LANES reset.
    prep_writes = page.evaluate(
        "since => window.__serialFake.writes.slice(since)", after_heat1
    )
    assert _non_poll_commands(prep_writes) == ["om0", "rg"]
    sent_before_start = len(sent)
    page.evaluate("window.__serialFake.gateOpen = true")
    _wait_for_running(page, after_heat1, rg_count=2)
    _push_and_wait_finished(page, "A=3.301!\nB=3.302!\n")
    assert _heat_times(wolves, 2) == [3.301, 3.302]
    # one read: all serial commands written since the prior heat finished.
    all_writes = page.evaluate(
        "since => window.__serialFake.writes.slice(since)", after_heat1
    )
    assert _non_poll_commands(all_writes) == ["om0", "rg", "rg"]
    assert any("message=STARTED" in b for b in sent[sent_before_start:])
    assert any(
        "message=FINISHED" in b and "lane1=3.301" in b and "lane2=3.302" in b
        for b in sent[sent_before_start:]
    )


@pytest.mark.chromium_only(
    reason=(
        "Web Serial (navigator.serial), which /timer.php needs: WebKit has none and "
        "goes to /timer/no-serial/ (D72), where PHP's page shows its no-Web-Serial "
        "dialog (templates/timer.html:180-184)"
    )
)
@pytest.mark.sizes("desktop", reason="the browser timer needs desktop Chrome or Edge")
def test_times_without_start_during_wait_are_dropped_and_warned(login, event, tmp_path):
    """#878: with a 5 s `delay-reset-after-race` wait and no `RACE_STARTED`,
    lane times arriving inside the wait (`5000 - 4000 = 1000 ms` slack) are
    dropped, `#messages` shows 1 warning, `g_logger` logs the drop, and
    racing heat 2 after the wait records its times."""
    RaceSettings.objects.filter(event=event).update(
        logs_directory=str(tmp_path), timer_send_logs=True
    )
    page = login("RaceCoordinator")
    wolves, sent, finish_at, after_heat1 = _start_and_finish_heat_1(page, event, 5)
    page.wait_for_function("() => window.g_logger && g_logger.do_logging")
    sent_before_drop = len(sent)
    # one read: confirms the dropped times land well inside the 5 s wait.
    assert page.evaluate("Date.now()") < finish_at + 4000
    with page.expect_response(lambda r: _post_has(r, "not ready")):
        page.evaluate("window.__serialFake.push('A=3.401!\\nB=3.402!\\n')")

    messages = page.locator("#messages p")
    expect(messages).to_have_count(1)
    expect(messages).to_contain_text("not ready")
    expect(messages).to_contain_text("raced again")

    log_read = timer.read_log(event, 0)
    assert log_read.found
    assert "not ready" in log_read.data
    assert _heat_times(wolves, 2) == [None, None]
    assert not any("message=FINISHED" in b for b in sent[sent_before_drop:])

    # After the wait completes, the crew can race heat 2 cleanly.
    _wait_for_mask_lanes(page, after_heat1, finish_at + 5000)
    page.evaluate("window.__serialFake.gateOpen = true")
    _wait_for_running(page, after_heat1, rg_count=2)
    _push_and_wait_finished(page, "A=3.411!\nB=3.412!\n")
    assert _heat_times(wolves, 2) == [3.411, 3.412]


@pytest.mark.chromium_only(
    reason=(
        "Web Serial (navigator.serial), which /timer.php needs: WebKit has none and "
        "goes to /timer/no-serial/ (D72), where PHP's page shows its no-Web-Serial "
        "dialog (templates/timer.html:180-184)"
    )
)
@pytest.mark.sizes("desktop", reason="the browser timer needs desktop Chrome or Edge")
def test_abort_during_wait_clears_pending_reset_and_leaves_next_heat_clean(
    login, event
):
    """#878: aborting during the 5 s `delay-reset-after-race` wait
    (`5000 - 3000 = 2000 ms` slack) cancels `MASK_LANES` so no delayed reset
    runs past the 5 s wait, and re-staging heat 2 finishes cleanly."""
    page = login("RaceCoordinator")
    wolves, _, finish_at, after_heat1 = _start_and_finish_heat_1(page, event, 5)
    page.evaluate(
        """() => {
          window.__maskLanesEvents = 0;
          TimerEvent.register({
            onEvent(ev) {
              if (ev === 'MASK_LANES') window.__maskLanesEvents += 1;
            },
          });
        }"""
    )
    # one read: confirms abort runs well inside the 5 s wait.
    assert page.evaluate("Date.now()") < finish_at + 3000
    assert heats.select_heat(event, now_racing=False) is None
    page.wait_for_function(
        "() => g_timer_proxy.sm.state === 'IDLE'"
        " && g_timer_proxy.heat === 0"
        " && g_timer_proxy.lastFinishTime === 0"
    )
    page.wait_for_function("deadline => Date.now() >= deadline", arg=finish_at + 5500)
    # one read: clock-worker's MASK_LANES timer was cancelled by the abort.
    assert page.evaluate("window.__maskLanesEvents") == 0
    # An already-queued MASK_LANES or idle LANE_RESULT after abort is ignored.
    page.evaluate("TimerEvent.sendImmediately('MASK_LANES', [3, 2])")
    page.evaluate("window.__serialFake.push('A=3.999!\\n')")
    expect(page.locator("#messages p")).to_have_count(0)
    # one read: no delayed reset ran after the abort.
    writes_during_abort = page.evaluate(
        "since => window.__serialFake.writes.slice(since)", after_heat1
    )
    assert _non_poll_commands(writes_during_abort) == []

    # Re-staging heat 2 resets immediately and races cleanly.
    # one read: baseline write count before re-staging heat 2.
    before_restage = page.evaluate("window.__serialFake.writes.length")
    assert heats.select_heat(event, round_id=wolves.pk, heat=2, now_racing=True) is None
    page.wait_for_function("() => g_timer_proxy.heat === 2")
    _wait_for_mask_lanes(page, before_restage)
    page.evaluate("window.__serialFake.gateOpen = true")
    _wait_for_running(page, before_restage, rg_count=2)
    _push_and_wait_finished(page, "A=3.501!\nB=3.502!\n")
    assert _heat_times(wolves, 2) == [3.501, 3.502]


@pytest.mark.chromium_only(
    reason=(
        "Web Serial (navigator.serial), which /timer.php needs: WebKit has none and "
        "goes to /timer/no-serial/ (D72), where PHP's page shows its no-Web-Serial "
        "dialog (templates/timer.html:180-184)"
    )
)
@pytest.mark.sizes("desktop", reason="the browser timer needs desktop Chrome or Edge")
def test_timer_proxy_cleanup_across_prepare_abort_teardown_and_disconnect(
    login, event, page_errors
):
    """#878: `PREPARE_HEAT_RECEIVED`, `ABORT_HEAT_RECEIVED`, `teardown()`, and
    `LOST_CONNECTION` each clear pending `MASK_LANES` state and timers with a
    3 s `delay-reset-after-race` wait (`3000 - 2000 = 1000 ms` slack)."""
    page_errors.allow(r"^pageerror: (?:connection lost|Reader is closed)$")
    page = login("RaceCoordinator")
    wolves, sent, finish_at, after_heat1 = _start_and_finish_heat_1(page, event, 3)

    # Step A: PREPARE_HEAT_RECEIVED resets stale result and warned_not_ready.
    # one read: confirms dropped time runs well inside the 3 s wait.
    assert page.evaluate("Date.now()") < finish_at + 2000
    page.evaluate("window.__serialFake.push('A=3.601!\\n')")
    expect(page.locator("#messages p")).to_have_count(1)
    page.evaluate(
        "roundId => {"
        " g_timer_proxy.result = new HeatResult(3);"
        " TimerEvent.sendImmediately('PREPARE_HEAT_RECEIVED',"
        "   [roundId, 2, 3, 2, 1, 'Wolves']);"
        "}",
        wolves.pk,
    )
    # one read: PREPARE_HEAT_RECEIVED cleared result and warned_not_ready.
    assert page.evaluate(
        "() => [g_timer_proxy.result, g_timer_proxy.warned_not_ready]"
    ) == [None, False]
    page.evaluate("window.__serialFake.push('A=3.602!\\n')")
    expect(page.locator("#messages p")).to_have_count(2)

    # Step B: ABORT_HEAT_RECEIVED clears result, overdue_time, warned_not_ready.
    page.wait_for_function("() => g_timer_proxy.sm.state === 'SET'")
    page.evaluate("window.__serialFake.gateOpen = true")
    _wait_for_running(page, after_heat1)
    sent_before_abort = len(sent)
    assert heats.select_heat(event, now_racing=False) is None
    page.wait_for_function("() => g_timer_proxy.sm.state === 'IDLE'")
    # one read: active heat fields cleared on abort.
    assert page.evaluate(
        "() => [g_timer_proxy.result, g_timer_proxy.overdue_time,"
        " g_timer_proxy.warned_not_ready]"
    ) == [None, 0, False]
    page.evaluate("window.__serialFake.push('A=3.603!\\n')")
    page.wait_for_timeout(200)
    expect(page.locator("#messages p")).to_have_count(2)
    assert not any("message=FINISHED" in b for b in sent[sent_before_abort:])

    # Step C: teardown() clears pending_mask_lanes and cancels MASK_LANES.
    # one read: teardown runs synchronously and returns the wait deadline.
    teardown_deadline = page.evaluate(
        """roundId => {
          window.__maskLanesEvents = 0;
          TimerEvent.register({
            onEvent(ev) {
              if (ev === 'MASK_LANES') window.__maskLanesEvents += 1;
            },
          });
          const now = Date.now();
          g_timer_proxy.lastFinishTime = now;
          TimerEvent.sendImmediately(
            'PREPARE_HEAT_RECEIVED', [roundId, 2, 3, 2, 1, 'Wolves']);
          window.__tornDown = g_timer_proxy;
          TimerProxy.destroy();
          return now + 3500;
        }""",
        wolves.pk,
    )
    # one read: teardown cleared pending_mask_lanes.
    assert page.evaluate("window.__tornDown.pending_mask_lanes") is None
    page.wait_for_function("deadline => Date.now() >= deadline", arg=teardown_deadline)
    # one read: teardown cancelled clock-worker's MASK_LANES timer.
    assert page.evaluate("window.__maskLanesEvents") == 0

    # Step D: LOST_CONNECTION clears pending_mask_lanes and cancels MASK_LANES.
    page.evaluate("g_prober.probe_until_found()")
    page.wait_for_function("() => Boolean(window.g_timer_proxy && g_timer_proxy.sm)")
    # one read: arms lost connection and returns the wait deadline.
    lost_deadline = page.evaluate(
        """roundId => {
          window.__maskLanesEvents = 0;
          const now = Date.now();
          g_timer_proxy.lastFinishTime = now;
          TimerEvent.sendImmediately(
            'PREPARE_HEAT_RECEIVED', [roundId, 2, 3, 2, 1, 'Wolves']);
          window.__lostProxy = g_timer_proxy;
          g_prober.give_up = true;
          TimerProxy.destroy = () => {};
          g_timer_proxy.port_wrapper.simulate_lost_connection = true;
          return now + 3500;
        }""",
        wolves.pk,
    )
    page.wait_for_function("() => window.__lostProxy.pending_mask_lanes === null")
    page.wait_for_function("deadline => Date.now() >= deadline", arg=lost_deadline)
    # one read: LOST_CONNECTION cancelled clock-worker's MASK_LANES timer.
    assert page.evaluate("window.__maskLanesEvents") == 0
