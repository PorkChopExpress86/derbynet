"""Photo management in a browser (#47): tap to assign and unassign at
390x844, a check-in car photo cropped and turned here, bulk upload with a
failed file and its Retry, delete, the deep link, sort and search, Take
photo, and the screenshots for the PR."""

import io
import re
import socket
import time
from pathlib import Path

import pytest
from PIL import Image
from playwright.sync_api import expect

from core.models import RaceSettings
from media.models import PhotoRotation
from roster.models import Racer
from tools.race_day_screens import LANDSCAPE, PORTRAIT, placeholders
from ui.tests.browser.conftest import (
    assert_accessible,
    dismiss_toasts,
    htmx_post,
    htmx_settled,
    shoot,
)
from ui.tests.browser.held_swap import HeldReplies, after, press, swaps_since
from ui.tests.browser.test_checkin import CAR_PHOTO, open_checkin, take_photo
from ui.tests.browser.test_checkin import card as checkin_card
from ui.tests.race import add_racers

FAILED_UPLOAD = r"Failed to load resource: the server responded with a status of 503"
# How long the bulk upload test holds the retried file's request, and how
# long it waits for the uploads, the retry's included, to finish (#565).
RETRY_HOLD_S = 6
UPLOAD_WAIT_MS = 20_000
# The bound photos.js puts on each upload request (#619), and the bound the
# stalled-upload test cuts it to.
UPLOAD_TIMEOUT_MS = 60_000
STALL_MS = 2_000
# Before the page's scripts run, for each upload request the page sends
# (`sent`): record the timeout the page set on it (`timeouts`), cut that
# timeout to the function's argument, and record how long after send() it
# ended (`ended`, ms). htmx's own requests pass through untouched.
UPLOAD_HOOKS = """((stallMs) => {
  const hooks = window.uploadTest = {sent: [], timeouts: [], ended: []};
  const proto = XMLHttpRequest.prototype;
  const open = proto.open;
  proto.open = function (method, url, ...rest) {
    this.uploadTestUrl = String(url);
    return open.call(this, method, url, ...rest);
  };
  const send = proto.send;
  proto.send = function (...args) {
    if (/\\/photos\\/head\\/upload\\/$/.test(this.uploadTestUrl)) {
      const at = performance.now();
      hooks.sent.push(this);
      hooks.timeouts.push(this.timeout);
      this.timeout = stallMs;
      this.addEventListener('loadend', () => hooks.ended.push(performance.now() - at));
    }
    return send.apply(this, args);
  };
})"""


@pytest.fixture
def folders(event, tmp_path):
    RaceSettings.objects.filter(event=event).update(
        photo_directory=str(tmp_path / "racers"),
        car_photo_directory=str(tmp_path / "cars"),
    )
    (tmp_path / "racers").mkdir()
    (tmp_path / "cars").mkdir()
    return tmp_path


@pytest.fixture
def silent_port():
    """A port that never answers: its socket listens and never accepts, so
    the kernel takes a request's connection and bytes and no reply comes.
    WebKit fires an upload's `timeout` on a request sent there, and none
    on a request a route handler leaves unanswered (#663)."""
    with socket.create_server(("localhost", 0)) as listener:
        yield listener.getsockname()[1]


def jpeg(path: Path, color=(30, 120, 200), size=(600, 800)) -> Path:
    Image.new("RGB", size, color).save(path, "JPEG")
    return path


def open_photos(page, repo="racers", query=""):
    page.goto(f"/photos/{repo}/{query}")
    expect(page.locator("#photos-list")).to_be_visible()
    htmx_settled(page)
    return page


def sheet(page):
    return page.locator('[data-sheet="photos"]')


def card(page, racer):
    return page.locator(f'#photos-list [data-racer="{racer.pk}"]')


def pool(page):
    return page.locator("#photos-list [data-pool-photo]")


def photos_loaded(page):
    """Wait until each photo the page shows has loaded, so a screenshot has
    no blank one (#816)."""
    page.wait_for_function(
        "[...document.images].filter(i => i.checkVisibility())"
        ".every(i => i.complete && i.naturalWidth > 0)",
        timeout=10_000,
    )


def toast(page, text):
    return page.locator("#toasts [data-toast]").filter(has_text=text)


def render_size(page, url: str) -> tuple[int, int]:
    """The size of the image the server serves at `url` now."""
    reply = page.request.get(url)
    assert reply.ok, (url, reply.status)
    with Image.open(io.BytesIO(reply.body())) as image:
        return image.size


# ----- tap to assign, unassign with Undo -----------------------------------------


@pytest.mark.sizes("phone", reason="this acceptance check is at 390x844")
def test_a_phone_assigns_and_unassigns_with_no_drag(login, event, folders):
    """Acceptance: tap a racer, then a photo; Unassign and Undo; tap a
    photo, then a racer found by search. No step drags."""
    first, second, _ = add_racers(event, "Scouts", 3, 101)
    jpeg(folders / "racers" / "blue.jpg")
    jpeg(folders / "racers" / "red.jpg", (200, 30, 30))
    page = login("RaceCrew")
    open_photos(page)
    expect(card(page, first)).to_have_attribute("data-photo-state", "none")
    expect(pool(page)).to_have_count(2)

    card(page, first).get_by_role(
        "button", name="Pick a photo for Scouts1 Racer"
    ).click()
    choices = sheet(page).locator("[data-photo-choices]")
    expect(choices).to_be_visible()
    choices.get_by_role("button", name="Assign blue.jpg").click()
    expect(sheet(page)).to_be_hidden()
    expect(card(page, first)).to_have_attribute("data-photo-state", "assigned")
    expect(card(page, first).locator("[data-thumb]")).to_be_visible()
    expect(pool(page)).to_have_count(1)
    first.refresh_from_db()
    assert first.headshot == "blue.jpg"

    dismiss_toasts(page)
    card(page, first).get_by_role(
        "button", name="Unassign the photo of Scouts1 Racer"
    ).click()
    undo = toast(page, "Racer photo taken from Scouts1 Racer.")
    expect(undo).to_be_visible()
    expect(card(page, first)).to_have_attribute("data-photo-state", "none")
    expect(pool(page)).to_have_count(2)
    undo.get_by_role("button", name="Undo").click()
    expect(card(page, first)).to_have_attribute("data-photo-state", "assigned")
    first.refresh_from_db()
    assert first.headshot == "blue.jpg"

    pool(page).first.click()
    racers = sheet(page).locator("[data-racer-choices]")
    expect(racers).to_be_visible()
    htmx_settled(page)
    expect(racers.locator(f'[data-choice="{first.pk}"]')).to_have_count(0)
    racers.get_by_label("Find a racer by name or car number").fill("102")
    # The third racer goes with the search's swap, which this waits for.
    # Landing inside the tap below, that swap took the tap, and the sheet
    # stayed open (#635, plan/notes/tap-swap-probe.patch).
    expect(racers.locator("[data-choice]")).to_have_count(1)
    shoot(page, "photos-racer-sheet", full_page=False)
    racers.locator(f'[data-choice="{second.pk}"]').click()
    expect(sheet(page)).to_be_hidden()
    expect(card(page, second)).to_have_attribute("data-photo-state", "assigned")
    expect(page.locator("#photos-list [data-pool-empty]")).to_be_visible()
    second.refresh_from_db()
    assert second.headshot == "red.jpg"


# ----- a press that spans the racer list's swap (D102, #646) ------------------

# The hold's bound, stretched to an hour, so a test that releases the press
# by hand never races it under load.
# `test_a_press_never_released_holds_the_racer_list_for_its_bound` runs
# with the page's.
STRETCH_THE_LIST_BOUND = "() => { photos.pressBound = 3600000; }"
# The bound photos.js gives the hold.
LIST_BOUND_MS = 2000


def racer_sheet_searched(page, event, folders, stretch=True):
    """The racer sheet of a photo, open on three racers with no photo, and
    a search for "10" typed, whose list is held at its route
    (`HeldReplies`). Returns the racers and the held lists."""
    racers = add_racers(event, "Scouts", 3, 101)
    jpeg(folders / "racers" / "blue.jpg")
    open_photos(page)
    pool(page).first.click()
    choices = sheet(page).locator("[data-racer-choices]")
    expect(choices.locator("[data-choice]")).to_have_count(3)
    htmx_settled(page)
    if stretch:
        page.evaluate(STRETCH_THE_LIST_BOUND)
    lists = HeldReplies(page, "photos-racer-list", "**/racers/list/**")
    choices.get_by_label("Find a racer by name or car number").fill("10")
    lists.wait_for(1)
    return racers, lists


def choice(page, racer):
    return sheet(page).locator(f'#photos-racer-list [data-choice="{racer.pk}"]')


def test_a_press_on_a_racer_choice_that_spans_the_search_swap_still_taps(
    login, event, folders
):
    """D102 on the racer sheet (#646): the mouse goes down on a racer
    choice's car number, the search's list comes, the mouse moves onto the
    racer's name in the same choice and comes up, and the tap still assigns
    the photo to that racer. No swap comes between the pointerdown and the
    click. Before #646 the list replaced the choice under the press, and no
    POST went out (#635's probe, plan/notes/tap-swap-probe.patch); a move
    between the parts of the choice ended the hold before its click. PHP's
    photo-thumbs.php has no racer sheet: a photo is dragged onto a racer, and
    its find-racer box only marks matches in the list it has
    (photo-thumbs.js:324-350), so no search reply takes the press (#646's
    probe)."""
    page = login("RaceCrew")
    (_, second, _), lists = racer_sheet_searched(page, event, folders)
    target = choice(page, second)
    press(page, target, at=target.locator("span").first)
    lists.answer(0)
    name = target.locator("span").nth(1).bounding_box()  # one read: the name
    page.mouse.move(name["x"] + name["width"] / 2, name["y"] + name["height"] / 2)
    with htmx_post(page, "/assign/"):
        page.mouse.up()
    log = lists.log()
    down = after(log, "down")
    assert log[down]["text"] == "102", log
    click = after(log, "click", down)
    assert after(log, "reply", down) < click, log
    assert swaps_since(log, down, click) == [], log
    expect(sheet(page)).to_be_hidden()
    expect(card(page, second)).to_have_attribute("data-photo-state", "assigned")
    second.refresh_from_db()
    assert second.headshot == "blue.jpg"
    lists.end()


def test_a_press_never_released_holds_the_racer_list_for_its_bound(
    login, event, folders
):
    """A pointer that never comes up holds the racer list no longer than the
    hold's bound, 2 s, from its pointerdown (#646's Risks). The swap comes
    no sooner than the pointerdown's timeStamp plus the bound, since a timer
    never fires early, and no later than one more bound of slack after the
    later of that and the reply: the reply comes after the bound under load,
    and then nothing holds it."""
    page = login("RaceCrew")
    (first, _, _), lists = racer_sheet_searched(page, event, folders, stretch=False)
    press(page, choice(page, first))
    lists.answer(0)
    log = lists.log()
    down = after(log, "down")
    page.wait_for_function(
        "n => window.swapLog.slice(n).some((r) => r.what === 'swap')", arg=down
    )
    log = lists.log()
    swap = swaps_since(log, down)[0]
    reply = log[after(log, "reply", down)]
    assert swap["at"] >= log[down]["at"] + LIST_BOUND_MS, log
    assert (
        swap["at"] <= max(log[down]["at"] + LIST_BOUND_MS, reply["at"]) + LIST_BOUND_MS
    ), log
    page.mouse.move(1, 1)
    page.mouse.up()
    lists.end()


# ----- the check-in car photo, cropped and turned here ---------------------------


@pytest.mark.sizes("phone", reason="this acceptance check is at 390x844")
def test_a_check_in_car_photo_shows_assigned_and_crops_and_turns(login, event, folders):
    """Acceptance: the car photo taken at check-in (#42) is the racer's in
    the Cars repository with no other step, and Turn and Crop change the
    render the server serves."""
    racer = add_racers(event, "Scouts", 1, 101, passed=False)[0]
    page = login("RaceCrew")
    open_checkin(page)
    checkin_card(page, racer).get_by_role(
        "button", name="Car photo of Scouts1 Racer"
    ).click()
    take_photo(page, CAR_PHOTO, "Capture and check in")
    check_in_crop = page.locator('[data-sheet="checkin"] [data-crop-sheet]')
    expect(check_in_crop.get_by_role("button", name="Crop", exact=True)).to_be_enabled()
    page.locator('[data-sheet="checkin"]').get_by_role(
        "button", name="Keep as is"
    ).click()
    expect(checkin_card(page, racer).locator('[data-thumb="car"]')).to_be_visible()
    racer.refresh_from_db()
    assert racer.car_photo == "Car-1637.jpg" and racer.passed_inspection

    open_photos(page, "cars")
    racer_card = card(page, racer)
    expect(racer_card).to_have_attribute("data-photo-state", "assigned")
    thumb = racer_card.locator("[data-thumb]")
    expect(thumb).to_be_visible()
    before_src = thumb.get_attribute("src")
    before = render_size(page, before_src)

    racer_card.get_by_role("button", name="Crop the photo of Scouts1 Racer").click()
    crop_sheet = sheet(page).locator('[data-crop-sheet="car"]')
    expect(crop_sheet).to_be_visible()
    with htmx_post(page, "/photos/car/rotate/left/"):
        crop_sheet.get_by_role("button", name="Turn left").click()
    expect(crop_sheet.get_by_role("button", name="Crop", exact=True)).to_be_enabled()
    assert PhotoRotation.objects.get(name="Car-1637.jpg").degrees == 90
    turned = render_size(page, f"/photo.php/car/racer/{racer.pk}/200x200/1")
    assert turned == (before[1], before[0]), (before, turned)

    with page.expect_response(lambda r: "/photos/car/crop/save/" in r.url) as reply:
        crop_sheet.get_by_role("button", name="Crop", exact=True).click()
    assert reply.value.ok
    expect(sheet(page)).to_be_hidden()
    racer.refresh_from_db()
    assert racer.car_photo == "0-cropped/Car-1637.jpg"
    # The list shows the new crop at once, though PHP's breaker counts
    # seconds and all of this takes less than one.
    new_thumb = card(page, racer).locator("[data-thumb]")
    expect(new_thumb).not_to_have_attribute("src", before_src)
    expect(new_thumb).to_have_attribute(
        "src", re.compile(r"/photo\.php/car/file/200x200/Car-1637\.jpg/\d+\?v=\d+$")
    )
    # The crop box is 3:4 in the turned, now portrait photo.
    width, height = render_size(page, f"/photo.php/car/racer/{racer.pk}/200x200/2")
    assert abs(width / height - 3 / 4) < 0.05, (width, height)


# ----- bulk upload ----------------------------------------------------------------


@pytest.mark.parametrize("count", [3, 10])
def test_bulk_upload_retries_a_failed_file(
    login, event, folders, tmp_path, page_errors, count
):
    """Acceptance: of `count` files the server fails one request; the others
    upload, the failed one shows Retry, and Retry succeeds. Files go one at a
    time.

    A retry may be slow, and the page still marks it done (#565): under load
    the retry's downscale is sometimes slow, more often after the full-page
    screenshot just before Retry. The test holds the retried request for
    RETRY_HOLD_S, longer than expect's default wait, so the wait after Retry
    must allow for a slow retry. Its slack is UPLOAD_WAIT_MS minus (the hold
    plus the slowest retry downscale #565 measured under load)."""
    page_errors.allow(FAILED_UPLOAD)
    files = [
        jpeg(tmp_path / f"photo-{n:02d}.jpg", (20 * n, 100, 200 - 10 * n))
        for n in range(count)
    ]
    failing = files[1].name
    page = login("RaceCrew")
    open_photos(page)
    seen = []
    out = {"now": 0, "most": 0}

    def started(request):
        if "/photos/head/upload/" in request.url:
            out["now"] += 1
            out["most"] = max(out["most"], out["now"])

    def ended(request):
        if "/photos/head/upload/" in request.url:
            out["now"] -= 1

    page.on("request", started)
    page.on("requestfinished", ended)
    page.on("requestfailed", ended)

    def handle(route):
        body = route.request.post_data_buffer or b""
        name = re.search(rb'filename="([^"]+)"', body).group(1).decode()
        seen.append(name)
        if name == failing and seen.count(name) == 1:
            route.fulfill(status=503, content_type="application/json", body="{}")
            return
        if name == failing:
            time.sleep(RETRY_HOLD_S)
        route.continue_()

    page.route("**/photos/head/upload/", handle)
    page.locator("[data-upload-input]").set_input_files([str(f) for f in files])
    items = page.locator("[data-upload-item]")
    expect(items).to_have_count(count)
    expect(page.locator('[data-upload-item][data-state="done"]')).to_have_count(
        count - 1, timeout=UPLOAD_WAIT_MS
    )
    failed = page.locator('[data-upload-item][data-state="failed"]')
    expect(failed).to_have_count(1)
    expect(failed).to_contain_text(failing)
    expect(page.locator("[data-upload-summary]")).to_have_text(
        f"{count - 1} of {count} uploaded, 1 failed."
    )
    expect(pool(page)).to_have_count(count - 1)
    shoot(page, f"photos-upload-progress-{count}")

    clicked = time.monotonic()
    failed.get_by_role("button", name=f"Retry {failing}").click()
    expect(page.locator('[data-upload-item][data-state="done"]')).to_have_count(
        count, timeout=UPLOAD_WAIT_MS
    )
    assert time.monotonic() - clicked >= RETRY_HOLD_S
    expect(pool(page)).to_have_count(count)
    stored = sorted(p.name for p in (folders / "racers").glob("*.jpg"))
    assert stored == sorted(f.name for f in files)
    assert seen.count(failing) == 2
    assert out["most"] == 1, "the uploads overlapped"
    with Image.open(folders / "racers" / files[0].name) as uploaded:
        assert max(uploaded.size) <= 1600


@pytest.mark.sizes("phone", reason="a stalled upload is a phone on a slow connection")
@pytest.mark.parametrize(
    ("ending", "status", "after_ms"),
    [
        ("null", "Timed out.", STALL_MS),
        ("uploadTest.sent[0].abort()", "Upload stopped.", 0),
    ],
    ids=["held", "aborted"],
)
def test_bulk_upload_fails_a_request_that_never_ends(
    login, event, folders, tmp_path, page_errors, silent_port, ending, status, after_ms
):
    """Acceptance (#619): the server never answers the first file's request
    ("held"), or the test's `ending` aborts it, so it ends with an `abort`
    and no `load` or `error` ("aborted"). The file fails with its Retry and
    `status` no sooner than `after_ms` after its send(), the next file
    uploads, and Retry succeeds. The route sends the first file's first
    request to `silent_port`, since WebKit times out no request a route
    handler holds (#663). Chromium reports the ended request as failed,
    which the test allows for that port's upload URL alone.

    The page bounds each upload request at UPLOAD_TIMEOUT_MS, which
    UPLOAD_HOOKS records and cuts to STALL_MS. The held request ends no sooner than
    STALL_MS after its send(); the wait for the failure allows UPLOAD_WAIT_MS,
    so its slack is UPLOAD_WAIT_MS minus STALL_MS. The first request reaches
    the route after the page downscales the first file; the wait for it also
    allows UPLOAD_WAIT_MS, so its slack is UPLOAD_WAIT_MS minus that
    downscale, as in test_bulk_upload_retries_a_failed_file."""
    silent = f"http://localhost:{silent_port}/photos/head/upload/"
    page_errors.allow(rf"^request failed: {re.escape(silent)} net::ERR_ABORTED$")
    files = [jpeg(tmp_path / f"stall-{n}.jpg", (40 * n, 90, 160)) for n in range(2)]
    stalled = files[0].name
    page = login("RaceCrew")
    page.add_init_script(f"{UPLOAD_HOOKS}({STALL_MS})")
    open_photos(page)
    seen = []

    def handle(route):
        body = route.request.post_data_buffer
        name = re.search(rb'filename="([^"]+)"', body).group(1).decode()
        seen.append(name)
        if name == stalled and seen.count(name) == 1:
            route.continue_(url=silent)  # Never answered.
            return
        route.continue_()

    page.route("**/photos/head/upload/", handle)
    page.locator("[data-upload-input]").set_input_files([str(f) for f in files])
    # Playwright runs `handle` only while the test waits on the page.
    deadline = time.monotonic() + UPLOAD_WAIT_MS / 1000
    while not seen and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert seen == [stalled]
    page.evaluate(ending)
    failed = page.locator('[data-upload-item][data-state="failed"]')
    expect(failed).to_contain_text(stalled, timeout=UPLOAD_WAIT_MS)
    expect(failed).to_contain_text(status)
    # one read: its loadend ran in the task that marked the file failed. For
    # "aborted" (after_ms 0) this checks only that the loadend ran.
    assert page.evaluate("uploadTest.ended[0]") >= after_ms
    expect(page.locator('[data-upload-item][data-state="done"]')).to_contain_text(
        files[1].name
    )
    expect(page.locator("[data-upload-summary]")).to_have_text(
        "1 of 2 uploaded, 1 failed."
    )

    failed.get_by_role("button", name=f"Retry {stalled}").click()
    expect(page.locator('[data-upload-item][data-state="done"]')).to_have_count(2)
    assert seen.count(stalled) == 2
    assert seen.count(files[1].name) == 1
    # one read: each upload set its timeout before its send(), all done now
    assert page.evaluate("uploadTest.timeouts") == [UPLOAD_TIMEOUT_MS] * 3
    stored = sorted(p.name for p in (folders / "racers").glob("*.jpg"))
    assert stored == sorted(f.name for f in files)


@pytest.mark.sizes("phone", reason="this acceptance check is at 390x844")
def test_a_big_photo_is_downscaled_before_upload(login, event, folders, tmp_path):
    big = tmp_path / "big.jpg"
    Image.new("RGB", (4000, 3000), (10, 200, 10)).save(big, "JPEG")
    page = login("RaceCrew")
    open_photos(page)
    page.locator("[data-upload-input]").set_input_files(str(big))
    expect(page.locator('[data-upload-item][data-state="done"]')).to_have_count(1)
    with Image.open(folders / "racers" / "big.jpg") as uploaded:
        assert uploaded.size == (1600, 1200)


# ----- delete ----------------------------------------------------------------------


@pytest.mark.sizes("phone", reason="this acceptance check is at 390x844")
def test_delete_removes_the_photo_from_the_pool_and_the_racer(login, event, folders):
    racer = add_racers(event, "Scouts", 1, 101)[0]
    jpeg(folders / "racers" / "a.jpg")
    jpeg(folders / "racers" / "b.jpg")
    Racer.objects.filter(pk=racer.pk).update(headshot="a.jpg")
    page = login("RaceCrew")
    open_photos(page)
    card(page, racer).get_by_role(
        "button", name="Crop the photo of Scouts1 Racer"
    ).click()
    crop_sheet = sheet(page).locator("[data-crop-sheet]")
    expect(crop_sheet).to_be_visible()
    crop_sheet.get_by_role("button", name="Delete photo…").click()
    confirm = sheet(page).locator('[data-delete-photo="a.jpg"]')
    expect(confirm).to_be_visible()
    confirm.get_by_role("button", name="Cancel").click()
    expect(sheet(page).locator("[data-crop-sheet]")).to_be_visible()
    sheet(page).get_by_role("button", name="Delete photo…").click()
    sheet(page).get_by_role("button", name="Delete 1 photo").click()
    expect(sheet(page)).to_be_hidden()
    expect(toast(page, "a.jpg deleted.")).to_be_visible()
    expect(card(page, racer)).to_have_attribute("data-photo-state", "none")
    expect(pool(page)).to_have_count(1)
    racer.refresh_from_db()
    assert racer.headshot == ""
    assert not (folders / "racers" / "a.jpg").exists()

    pool(page).first.click()
    sheet(page).get_by_role("button", name="Crop, turn or delete").click()
    sheet(page).get_by_role("button", name="Delete photo…").click()
    sheet(page).get_by_role("button", name="Delete 1 photo").click()
    expect(page.locator("#photos-list [data-pool-empty]")).to_be_visible()
    assert not (folders / "racers" / "b.jpg").exists()


def test_deleting_from_the_crop_sheet_as_it_opens_aborts_no_request(
    login, event, folders
):
    """A photo deleted from the crop sheet while Cropper.js still reads it
    leaves no request to abort. With Cropper.js's default checkOrientation
    it read the work render again by XMLHttpRequest for its EXIF
    orientation, and the delete's swap destroyed the cropper and aborted
    that read: WebKit failed
    `test_delete_removes_the_photo_from_the_pool_and_the_racer` with it 2
    runs in 5 (#553). Here every such read is held until the delete."""
    racer = add_racers(event, "Scouts", 1, 101)[0]
    jpeg(folders / "racers" / "a.jpg")
    Racer.objects.filter(pk=racer.pk).update(headshot="a.jpg")
    page = login("RaceCrew")
    held = []
    page.route(
        "**/photo.php/head/file/work/**",
        lambda route: (
            held.append(route)
            if route.request.resource_type == "xhr"
            else route.fallback()
        ),
    )
    open_photos(page)
    card(page, racer).get_by_role(
        "button", name="Crop the photo of Scouts1 Racer"
    ).click()
    expect(sheet(page).locator("[data-crop-image]")).to_have_js_property(
        "complete", True
    )
    sheet(page).get_by_role("button", name="Delete photo…").click()
    sheet(page).get_by_role("button", name="Delete 1 photo").click()
    expect(toast(page, "a.jpg deleted.")).to_be_visible()


# ----- deep link, sort, search, states ------------------------------------------


def test_racerid_scrolls_to_and_highlights_the_racer(login, event, folders):
    racers = add_racers(event, "Scouts", 40, 101)
    target = racers[-1]
    page = open_photos(login("RaceCrew"), query=f"?racerid={target.pk}")
    marked = card(page, target)
    expect(marked).to_have_attribute("data-highlight", "")
    expect(marked).to_be_in_viewport()
    expect(page.locator("#photos-list [data-highlight]")).to_have_count(1)


def test_sort_search_and_the_repository_switch(login, event, folders):
    racers = add_racers(event, "Scouts", 3, 101)
    Racer.objects.filter(pk=racers[0].pk).update(last_name="Zimmer", car_number=1)
    page = open_photos(login("RaceCrew"))

    def ids():
        return [
            int(n)
            for n in page.locator("#photos-list [data-racer]").evaluate_all(
                "cards => cards.map((c) => c.dataset.racer)"
            )
        ]

    assert ids()[-1] == racers[0].pk
    with page.expect_response(lambda r: "/photos/head/list/" in r.url):
        page.locator("#photos-filters").get_by_text("Car", exact=True).click()
    htmx_settled(page)
    assert ids()[0] == racers[0].pk
    cars = page.get_by_role("link", name="Cars")
    expect(cars).to_have_attribute("href", "/photos/cars/?order=car")

    page.get_by_label("Find a racer by name or car number").fill("zimm")
    expect(page.locator("#photos-list [data-racer]")).to_have_count(1)
    cars.click()
    page.wait_for_url("**/photos/cars/?order=car")
    expect(page.get_by_role("link", name="Cars")).to_have_attribute(
        "aria-current", "page"
    )
    expect(page.locator('#photos-filters input[value="car"]')).to_be_checked()


def test_lost_and_no_photo_states(login, event, folders):
    lost, none = add_racers(event, "Scouts", 2, 101)
    Racer.objects.filter(pk=lost.pk).update(headshot="gone.jpg")
    page = open_photos(login("RaceCrew"))
    expect(card(page, lost)).to_have_attribute("data-photo-state", "lost")
    expect(card(page, lost).locator("[data-lost-photo]")).to_have_text(
        "Lost photo: gone.jpg"
    )
    expect(card(page, none).locator("[data-no-photo]")).to_be_visible()
    expect(page.locator('[data-status="empty"]')).to_contain_text("Empty")


def test_a_missing_folder_hides_upload(login, event, folders):
    (folders / "racers").rmdir()
    page = open_photos(login("RaceCoordinator"))
    expect(page.locator('[data-status="missing"]')).to_contain_text("does not exist")
    expect(page.locator("[data-upload]")).to_have_count(0)
    expect(page.locator("[data-not-writable]").get_by_role("link")).to_have_attribute(
        "href", "/settings/"
    )
    shoot(page, "photos-not-writable")


# ----- Take photo ------------------------------------------------------------------


@pytest.mark.sizes("phone", reason="this acceptance check is at 390x844")
def test_take_photo_from_a_racer_card(login, event, folders):
    racer = add_racers(event, "Scouts", 1, 101)[0]
    [photo] = placeholders(folders, [("Scouts1", "Racer")])
    page = login("RaceCrew")
    open_photos(page)
    card(page, racer).get_by_role(
        "button", name="Take a photo of Scouts1 Racer"
    ).click()
    capture = sheet(page).locator('[data-photo-sheet="head"]')
    expect(capture).to_be_visible()
    capture.locator("[data-pick]").set_input_files(str(photo))
    expect(capture.locator("[data-preview]")).to_be_visible()
    capture.get_by_label("Autocrop to the face").uncheck()
    capture.get_by_role("button", name="Save photo").click()
    crop_sheet = sheet(page).locator('[data-crop-sheet="head"]')
    expect(crop_sheet).to_be_visible()
    expect(crop_sheet.get_by_role("button", name="Crop", exact=True)).to_be_enabled()
    crop_sheet.get_by_role("button", name="Crop", exact=True).click()
    expect(sheet(page)).to_be_hidden()
    expect(card(page, racer)).to_have_attribute("data-photo-state", "assigned")
    racer.refresh_from_db()
    assert racer.headshot.startswith("0-cropped/")


# ----- screenshots and accessibility ------------------------------------------------


def test_screenshots_and_accessibility(login, event, folders):
    racers = add_racers(event, "Scouts", 4, 101)
    add_racers(event, "Siblings", 2, 201)
    photos = placeholders(
        folders / "racers",
        [(racer.first_name, racer.last_name) for racer in racers],
        (PORTRAIT, LANDSCAPE, PORTRAIT, PORTRAIT),
    )
    for racer, photo in zip(racers[:2], photos, strict=False):
        Racer.objects.filter(pk=racer.pk).update(headshot=photo.name)
    Racer.objects.filter(pk=racers[2].pk).update(headshot="gone.jpg")
    page = open_photos(login("RaceCrew"))
    photos_loaded(page)
    shoot(page, "photos-racer-list")
    assert_accessible(page)

    card(page, racers[3]).get_by_role(
        "button", name="Pick a photo for Scouts4 Racer"
    ).click()
    expect(sheet(page).locator("[data-photo-choices]")).to_be_visible()
    photos_loaded(page)
    shoot(page, "photos-assign-sheet", full_page=False)
    assert_accessible(page)
    sheet(page).get_by_role("button", name="Close").click()

    card(page, racers[0]).get_by_role(
        "button", name="Crop the photo of Scouts1 Racer"
    ).click()
    crop_sheet = sheet(page).locator("[data-crop-sheet]")
    expect(crop_sheet.get_by_role("button", name="Crop", exact=True)).to_be_enabled()
    # The plain photo hides, and the crop box lies over its copy, once
    # cropper.css is in too; the sheet does not wait for it.
    expect(crop_sheet.locator("[data-crop-image]")).to_be_hidden()
    expect(crop_sheet.locator(".cropper-crop-box")).to_be_visible()
    photos_loaded(page)
    shoot(page, "photos-crop-sheet", full_page=False)
    assert_accessible(page)


# ----- #866: crop box loading and failure recovery ----------------------------------


def test_crop_stays_disabled_until_cropper_css_loads(login, event, folders):
    racer = add_racers(event, "Scouts", 1, 101)[0]
    [photo] = placeholders(folders / "racers", [("Scouts1", "Racer")])
    Racer.objects.filter(pk=racer.pk).update(headshot=photo.name)
    page = open_photos(login("RaceCrew"))

    held = []
    holding = True

    def hold_css(route):
        if holding:
            held.append(route)
        else:
            route.continue_()

    page.route("**/cropper*.css*", hold_css)
    card(page, racer).get_by_role(
        "button", name="Crop the photo of Scouts1 Racer"
    ).click()
    crop_sheet = sheet(page).locator("[data-crop-sheet]")
    expect(crop_sheet).to_be_visible()
    expect(crop_sheet.locator("[data-crop-loading]")).to_have_text(
        "Loading the crop box…"
    )
    expect(crop_sheet.get_by_role("button", name="Crop", exact=True)).to_be_disabled()
    expect(crop_sheet.locator(".cropper-crop-box")).to_have_count(0)
    assert_accessible(page)

    holding = False
    for route in held:
        route.continue_()
    page.unroute("**/cropper*.css*", hold_css)
    expect(crop_sheet.locator(".cropper-crop-box")).to_be_visible()
    expect(crop_sheet.get_by_role("button", name="Crop", exact=True)).to_be_enabled()
    expect(crop_sheet.locator("[data-crop-loading]")).to_be_hidden()


@pytest.mark.parametrize("pattern", ["**/cropper*.css*", "**/cropper*.js*"])
def test_crop_sheet_recovers_after_cropper_asset_fails(
    login, event, folders, page_errors, pattern
):
    for err in (
        FAILED_UPLOAD,
        r"^static 503: .*/cropper-1\.6\.2\.min\.(css|js)$",
        r"^request failed: .*/cropper-1\.6\.2\.min\.(css|js) ",
    ):
        page_errors.allow(err)
    racer = add_racers(event, "Scouts", 1, 101)[0]
    [photo] = placeholders(folders / "racers", [("Scouts1", "Racer")])
    Racer.objects.filter(pk=racer.pk).update(headshot=photo.name)
    page = open_photos(login("RaceCrew"))

    failed_once = False

    def fail_first(route):
        nonlocal failed_once
        if not failed_once:
            failed_once = True
            route.fulfill(status=503, body="")
            return
        route.continue_()

    page.route(pattern, fail_first)
    card(page, racer).get_by_role(
        "button", name="Crop the photo of Scouts1 Racer"
    ).click()
    crop_sheet = sheet(page).locator("[data-crop-sheet]")
    alert = crop_sheet.get_by_role("alert")
    expect(alert).to_have_text("The crop box did not load. Close this and try again.")
    expect(crop_sheet.locator("[data-crop-loading]")).to_be_hidden()
    expect(crop_sheet.get_by_role("button", name="Crop", exact=True)).to_be_disabled()
    expect(crop_sheet.get_by_role("button", name="Turn left")).to_be_enabled()
    expect(crop_sheet.get_by_role("button", name="Turn right")).to_be_enabled()
    expect(crop_sheet.get_by_role("button", name="Done")).to_be_enabled()
    expect(crop_sheet.get_by_role("button", name="Delete photo…")).to_be_enabled()
    assert_accessible(page)

    crop_sheet.get_by_role("button", name="Done").click()
    expect(sheet(page)).to_be_hidden()

    card(page, racer).get_by_role(
        "button", name="Crop the photo of Scouts1 Racer"
    ).click()
    expect(crop_sheet.locator(".cropper-crop-box")).to_be_visible()
    expect(crop_sheet.get_by_role("button", name="Crop", exact=True)).to_be_enabled()
    expect(crop_sheet.get_by_role("alert")).to_have_count(0)


# ----- #897: last picked or captured photo wins -------------------------------------


DOWNSCALE_HOLD_INIT = """(() => {
  window.__heldDownscales = {};
  const install = () => {
    if (!window.photoSheets || window.__downscaleWrapped) return;
    window.__downscaleWrapped = true;
    const orig = window.photoSheets.downscale.bind(window.photoSheets);
    window.photoSheets.downscale = function (source, name) {
      if (name === 'slow.jpg') {
        return new Promise((resolve, reject) => {
          window.__heldDownscales[name] = {
            release: () => orig(source, name).then(resolve, reject).then(
              () => new Promise((r) => setTimeout(r, 0))
            ),
            fail: () => {
              reject(new Error('The photo could not be read.'));
              return new Promise((r) => setTimeout(r, 0));
            },
          };
        });
      }
      return orig(source, name);
    };
  };
  document.addEventListener('DOMContentLoaded', install);
})();"""


def _save_capture_and_assert_headshot(page, capture, racer, expected_name):
    capture.get_by_label("Autocrop to the face").uncheck()
    capture.get_by_role("button", name="Save photo").click()
    crop_sheet = sheet(page).locator('[data-crop-sheet="head"]')
    expect(crop_sheet).to_be_visible()
    crop_sheet.get_by_role("button", name="Done").click()
    expect(sheet(page)).to_be_hidden()
    racer.refresh_from_db()
    assert racer.headshot == expected_name


def test_later_photo_pick_wins_over_slow_earlier_pick(login, event, folders, tmp_path):
    racer = add_racers(event, "Scouts", 1, 101)[0]
    slow = jpeg(tmp_path / "slow.jpg", (200, 30, 30))
    fast = jpeg(tmp_path / "fast.jpg", (30, 120, 200))
    page = login("RaceCrew")
    page.add_init_script(DOWNSCALE_HOLD_INIT)
    open_photos(page)

    card(page, racer).get_by_role(
        "button", name="Take a photo of Scouts1 Racer"
    ).click()
    capture = sheet(page).locator('[data-photo-sheet="head"]')
    expect(capture).to_be_visible()

    capture.locator("[data-pick]").set_input_files(str(slow))
    page.wait_for_function("() => Boolean(window.__heldDownscales['slow.jpg'])")
    capture.locator("[data-pick]").set_input_files(str(fast))
    expect(capture.locator("[data-preview]")).to_be_visible()
    expect(capture.locator("[data-preview]")).to_contain_text("fast.jpg")
    expect(capture.get_by_role("button", name="Save photo")).to_be_enabled()

    page.evaluate("() => window.__heldDownscales['slow.jpg'].release()")
    expect(capture.locator("[data-preview]")).to_contain_text("fast.jpg")

    _save_capture_and_assert_headshot(page, capture, racer, "fast.jpg")


@pytest.mark.chromium_only(reason="canvas.captureStream is not supported in WebKit")
def test_camera_capture_wins_over_slow_earlier_pick(login, event, folders, tmp_path):
    racer = add_racers(event, "Scouts", 1, 101)[0]
    slow = jpeg(tmp_path / "slow.jpg", (200, 30, 30))
    page = login("RaceCrew")
    page.add_init_script(DOWNSCALE_HOLD_INIT)
    page.add_init_script("""(() => {
      const canvas = document.createElement('canvas');
      canvas.width = 320;
      canvas.height = 240;
      const ctx = canvas.getContext('2d');
      let n = 0;
      setInterval(() => {
        ctx.fillStyle = `hsl(${n++ % 360} 80% 50%)`;
        ctx.fillRect(0, 0, canvas.width, canvas.height);
      }, 33);
      Object.defineProperty(window, 'isSecureContext', { value: true });
      const fakeDevices = {
        getUserMedia: async () => canvas.captureStream(30),
        enumerateDevices: async () => [
          { kind: 'videoinput', deviceId: 'cam1', label: 'Fake Camera' },
        ],
      };
      Object.defineProperty(navigator, 'mediaDevices', {
        value: fakeDevices,
        configurable: true,
      });
    })();""")
    open_photos(page)

    card(page, racer).get_by_role(
        "button", name="Take a photo of Scouts1 Racer"
    ).click()
    capture = sheet(page).locator('[data-photo-sheet="head"]')
    expect(capture).to_be_visible()
    capture.get_by_role("button", name="Use the live camera").click()
    expect(capture.get_by_role("button", name="Capture")).to_be_enabled()

    capture.locator("[data-pick]").set_input_files(str(slow))
    page.wait_for_function("() => Boolean(window.__heldDownscales['slow.jpg'])")
    capture.get_by_role("button", name="Capture").click()
    expect(capture.locator("[data-preview]")).to_be_visible()
    expect(capture.locator("[data-preview]")).to_contain_text("camera.jpg")

    page.evaluate("() => window.__heldDownscales['slow.jpg'].release()")
    expect(capture.locator("[data-preview]")).to_contain_text("camera.jpg")

    _save_capture_and_assert_headshot(page, capture, racer, "camera.jpg")


@pytest.mark.parametrize("how", ["superseded", "closed"])
def test_dropped_unreadable_photo_shows_no_toast(login, event, folders, tmp_path, how):
    racer = add_racers(event, "Scouts", 1, 101)[0]
    slow = jpeg(tmp_path / "slow.jpg", (200, 30, 30))
    fast = jpeg(tmp_path / "fast.jpg", (30, 120, 200))
    page = login("RaceCrew")
    page.add_init_script(DOWNSCALE_HOLD_INIT)
    open_photos(page)

    card(page, racer).get_by_role(
        "button", name="Take a photo of Scouts1 Racer"
    ).click()
    capture = sheet(page).locator('[data-photo-sheet="head"]')
    capture.locator("[data-pick]").set_input_files(str(slow))
    page.wait_for_function("() => Boolean(window.__heldDownscales['slow.jpg'])")

    if how == "superseded":
        capture.locator("[data-pick]").set_input_files(str(fast))
        expect(capture.locator("[data-preview]")).to_contain_text("fast.jpg")
    else:
        sheet(page).get_by_role("button", name="Close").click()
        expect(sheet(page)).to_be_hidden()

    page.evaluate("() => window.__heldDownscales['slow.jpg'].fail()")
    expect(toast(page, "That photo could not be read. Try another one.")).to_have_count(
        0
    )


def test_closing_sheet_drops_pending_photo_for_next_racer(
    login, event, folders, tmp_path
):
    first, second = add_racers(event, "Scouts", 2, 101)
    slow = jpeg(tmp_path / "slow.jpg", (200, 30, 30))
    page = login("RaceCrew")
    page.add_init_script(DOWNSCALE_HOLD_INIT)
    open_photos(page)

    card(page, first).get_by_role(
        "button", name="Take a photo of Scouts1 Racer"
    ).click()
    capture = sheet(page).locator('[data-photo-sheet="head"]')
    capture.locator("[data-pick]").set_input_files(str(slow))
    page.wait_for_function("() => Boolean(window.__heldDownscales['slow.jpg'])")

    sheet(page).get_by_role("button", name="Close").click()
    expect(sheet(page)).to_be_hidden()

    card(page, second).get_by_role(
        "button", name="Take a photo of Scouts2 Racer"
    ).click()
    capture2 = sheet(page).locator('[data-photo-sheet="head"]')
    expect(capture2).to_be_visible()
    page.evaluate("() => window.__heldDownscales['slow.jpg'].release()")
    expect(capture2.locator("[data-preview]")).to_be_hidden()
    expect(capture2.get_by_role("button", name="Save photo")).to_be_disabled()
