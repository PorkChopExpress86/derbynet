"""What the page makes of a picked photo before the upload (#865):
`downscale` in `photo-sheets.js`, through check-in's photo sheet and the
photo page's bulk upload. Each photo here is drawn. See also
`test_photos.py::test_a_big_photo_is_downscaled_before_upload`, and for a
photo that keeps its size `test_checkin.py::test_an_exif_6_photo_renders_upright`."""

import base64
import io

import pytest
from PIL import ExifTags, Image, ImageChops, ImageOps, ImageStat
from playwright.sync_api import expect

from ui.tests.browser.conftest import dismiss_toasts
from ui.tests.browser.test_checkin import (
    ABORTED,
    card,
    open_checkin,
    sheet,
    take_photo,
)
from ui.tests.browser.test_photos import (  # noqa: F401
    UPLOAD_WAIT_MS,
    folders,
    open_photos,
)
from ui.tests.race import add_racers

# Before the page's scripts run: `photoTest.urls`, the object URLs not yet
# revoked, and `photoTest.read`, the picked photos the page is done reading.
# The page gets the photo `first.jpg` once `photoTest.hold` has settled.
PHOTO_HOOKS = """(() => {
  const hooks = window.photoTest = {urls: new Set(), read: []};
  const make = URL.createObjectURL, revoke = URL.revokeObjectURL;
  URL.createObjectURL = (blob) => {
    const url = make.call(URL, blob);
    hooks.urls.add(url);
    return url;
  };
  URL.revokeObjectURL = (url) => { hooks.urls.delete(url); revoke.call(URL, url); };
  document.addEventListener('alpine:init', () => {
    const downscale = photoSheets.downscale;
    photoSheets.downscale = async (file, name) => {
      try {
        const made = await downscale.call(photoSheets, file, name);
        if (name === 'first.jpg') await hooks.hold;
        return made;
      }
      finally { setTimeout(() => hooks.read.push(name)); }
    };
  });
})()"""


def drawn_photo(width, height):
    """A gray drawing with a corner each in red, green, blue and white."""
    drawn = Image.new("RGB", (width, height), (120, 120, 120))
    w, h = width // 3, height // 3
    drawn.paste((220, 20, 20), (0, 0, w, h))
    drawn.paste((20, 180, 20), (width - w, 0, width, h))
    drawn.paste((20, 20, 220), (0, height - h, w, height))
    drawn.paste((240, 240, 240), (width - w, height - h, width, height))
    return drawn


def as_jpeg(photo) -> bytes:
    out = io.BytesIO()
    photo.save(out, "JPEG")
    return out.getvalue()


# ----- the picture ------------------------------------------------------------------


# Before the page's scripts run: `madeSides`, the longer side of each bitmap.
BITMAP_SIDES = """(() => {
  window.madeSides = [];
  const real = window.createImageBitmap;
  window.createImageBitmap = async (...args) => {
    const bitmap = await real.apply(window, args);
    madeSides.push(Math.max(bitmap.width, bitmap.height));
    return bitmap;
  };
})()"""


def upload(page, path):
    """Uploads the photo through the photo page's bulk upload. The wait's
    slack is UPLOAD_WAIT_MS less the time the page takes to scale and send
    it."""
    open_photos(page)
    page.locator("[data-upload-input]").set_input_files(str(path))
    expect(page.locator('[data-upload-item][data-state="done"]')).to_have_count(
        1, timeout=UPLOAD_WAIT_MS
    )


def assert_uploaded(path, upright):
    """The stored upload is the photo `upright`, at 1600 px on its longer
    side, as a JPEG with no EXIF data."""
    expected = upright.copy()
    expected.thumbnail((1600, 1600))
    with Image.open(path) as uploaded:
        assert uploaded.format == "JPEG"
        assert uploaded.size == expected.size, path.name
        assert max(uploaded.size) == 1600
        assert not uploaded.getexif(), path.name
        apart = ImageChops.difference(uploaded.convert("RGB"), expected)
    assert max(ImageStat.Stat(apart).mean) < 5, path.name


@pytest.mark.sizes("phone", reason="a phone's camera stores its photos turned")
@pytest.mark.parametrize("orientation", range(1, 9))
def test_a_photo_of_each_exif_orientation_uploads_upright(
    login,
    event,
    folders,  # noqa: F811
    tmp_path,
    orientation,
):
    """The photo uploads as Pillow turns it, and the browser makes no bitmap
    of the whole photo, which is what took the memory (#865)."""
    exif = Image.Exif()
    exif[ExifTags.Base.Orientation] = orientation
    drawn_photo(1680, 1260).save(tmp_path / "turned.jpg", "JPEG", exif=exif)
    with Image.open(tmp_path / "turned.jpg") as stored:
        upright = ImageOps.exif_transpose(stored)
    page = login("RaceCrew")
    page.add_init_script(BITMAP_SIDES)
    upload(page, tmp_path / "turned.jpg")
    # one read: the photo is uploaded, so its bitmap is made
    assert page.evaluate("madeSides") == [1600]
    assert_uploaded(folders / "racers" / "turned.jpg", upright)


@pytest.mark.sizes("phone", reason="the browser at issue is an older one on a phone")
def test_a_browser_that_ignores_the_resize_options_uploads_the_whole_photo(
    login,
    event,
    folders,  # noqa: F811
    tmp_path,
):
    """createImageBitmap gives back the photo at its full size, as a browser
    would that does not know its resize options. The page scales the whole
    of it, rather than cut a corner out."""
    drawn = drawn_photo(1680, 1260)
    drawn.save(tmp_path / "whole.jpg", "JPEG")
    page = login("RaceCrew")
    page.add_init_script(
        """(() => {
          const real = window.createImageBitmap;
          window.createImageBitmap = (blob, {imageOrientation}) =>
            real.call(window, blob, {imageOrientation});
        })()"""
    )
    upload(page, tmp_path / "whole.jpg")
    assert_uploaded(folders / "racers" / "whole.jpg", drawn)


@pytest.mark.sizes("phone", reason="the size of the screen plays no part")
def test_a_photo_with_uneven_resolution_keeps_its_shape(
    login,
    event,
    folders,  # noqa: F811
    tmp_path,
):
    """Chromium takes a photo's size from its EXIF resolution once that
    agrees with its EXIF pixel size: this landscape photo is a portrait to
    an <img> there."""
    drawn = drawn_photo(1680, 1260)
    exif = Image.Exif()
    exif[ExifTags.Base.XResolution] = 144.0
    exif[ExifTags.Base.YResolution] = 72.0
    exif[ExifTags.Base.ResolutionUnit] = 2
    pixels = exif.get_ifd(ExifTags.IFD.Exif)
    pixels[ExifTags.Base.ExifImageWidth] = 1680 // 2
    pixels[ExifTags.Base.ExifImageHeight] = 1260
    drawn.save(tmp_path / "uneven.jpg", "JPEG", exif=exif)
    page = login("RaceCrew")
    upload(page, tmp_path / "uneven.jpg")
    assert_uploaded(folders / "racers" / "uneven.jpg", drawn)
    if page.context.browser.browser_type.name == "chromium":
        # one read: the size of a file that is all here
        wide, high = page.evaluate(
            """(photo) => photoSheets.uprightSize(new Blob(
              [Uint8Array.from(atob(photo), (c) => c.charCodeAt(0))]))""",
            base64.b64encode((tmp_path / "uneven.jpg").read_bytes()).decode(),
        )
        assert wide < high


# ----- the photo sheet --------------------------------------------------------------


def open_car_photo(login, racer, page_errors):
    """Check-in's car photo sheet for `racer`, with PHOTO_HOOKS in the page."""
    page_errors.allow(ABORTED)
    page = login("RaceCrew")
    page.add_init_script(PHOTO_HOOKS)
    open_checkin(page)
    card(page, racer).get_by_role("button", name="Car photo of Scouts1 Racer").click()
    expect(sheet(page).locator("[data-photo-sheet]")).to_be_visible()
    return page


def check_refused(login, event, folder, page_errors, name, content):
    """Picks a file. The page says that it could not read it, offers nothing
    to upload and keeps no object URL, and a photo picked next goes through."""
    racer = add_racers(event, "Scouts", 1, 101)[0]
    page = open_car_photo(login, racer, page_errors)
    (folder / name).write_bytes(content)
    (folder / "good.jpg").write_bytes(as_jpeg(drawn_photo(1680, 1260)))
    photo = sheet(page).locator("[data-photo-sheet]")
    photo.locator("[data-pick]").set_input_files(str(folder / name))
    expect(page.locator("#toasts [data-toast]")).to_contain_text(
        "That photo could not be read. Try another one."
    )
    expect(photo.locator("[data-preview]")).to_be_hidden()
    expect(photo.get_by_role("button", name="Capture only")).to_be_disabled()
    page.wait_for_function("photoTest.read.length === 1 && photoTest.urls.size === 0")
    dismiss_toasts(page)
    take_photo(page, folder / "good.jpg")
    expect(sheet(page).locator("[data-crop-sheet]")).to_be_visible()
    racer.refresh_from_db()
    assert racer.car_photo == "good.jpg"


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("words.jpg", b"This is no photo."),
        ("empty.jpg", b""),
        # An <img> takes a drawing, and createImageBitmap refuses it.
        (
            "drawing.svg",
            b'<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"/>',
        ),
    ],
    ids=["words", "empty", "svg"],
)
def test_a_file_that_is_no_photo_is_refused(
    login,
    event,
    folders,  # noqa: F811
    page_errors,
    name,
    content,
):
    check_refused(login, event, folders, page_errors, name, content)


@pytest.mark.chromium_only(
    reason="WebKit's createImageBitmap takes a photo cut off halfway (#865)"
)
def test_a_photo_cut_off_halfway_is_refused(login, event, folders, page_errors):  # noqa: F811
    whole = as_jpeg(drawn_photo(1680, 1260))
    check_refused(
        login, event, folders, page_errors, "cut.jpg", whole[: len(whole) // 2]
    )


# What happens in the page right after its own handler for the first photo.
# The second pick's preview is drawn before the first photo is let through:
# the page revokes that preview's URL then, and WebKit logs a failed request
# when it has yet to load the preview.
SECOND_PICK = """(input, small) => {
  const bytes = Uint8Array.from(atob(small), (c) => c.charCodeAt(0));
  const second = new DataTransfer();
  second.items.add(new File([bytes], 'second.jpg', {type: 'image/jpeg'}));
  document.addEventListener('change', () => {
    const preview = document.querySelector('[data-preview] img');
    photoTest.hold = new Promise((drawn) => {
      preview.addEventListener('load', drawn, {once: true});
    });
    input.files = second.files;
    input.dispatchEvent(new Event('change', {bubbles: true}));
  }, {once: true});
}"""
CLOSE = """() => document.addEventListener(
  'change', () => Alpine.store('ui').close(), {once: true})"""
SWAP_OUT = """(input) => document.addEventListener(
  'change', () => input.closest('[data-photo-sheet]').remove(), {once: true})"""


@pytest.mark.parametrize(
    ("meanwhile", "read", "previews"),
    [
        (SECOND_PICK, ["first.jpg", "second.jpg"], 1),
        (CLOSE, ["first.jpg"], 0),
        (SWAP_OUT, ["first.jpg"], 0),
    ],
    ids=["second-pick", "closed", "swapped-out"],
)
def test_a_picked_photos_object_url_is_revoked_whatever_comes_next(
    login,
    event,
    folders,  # noqa: F811
    page_errors,
    meanwhile,
    read,
    previews,
):
    """A second pick, the sheet closing or the sheet leaving the page while
    the page still reads the first photo. Closing or leaving drops the
    pending photo (#897), so no object URL is left but the second pick's
    preview, which goes with the sheet."""
    racer = add_racers(event, "Scouts", 1, 101)[0]
    page = open_car_photo(login, racer, page_errors)
    (folders / "first.jpg").write_bytes(as_jpeg(drawn_photo(1680, 1260)))
    small = base64.b64encode(as_jpeg(drawn_photo(60, 80))).decode()
    pick = sheet(page).locator("[data-pick]")
    pick.evaluate(meanwhile, small)
    pick.set_input_files(str(folders / "first.jpg"))
    page.wait_for_function(
        "(names) => photoTest.read.toSorted().join() === names", arg=",".join(read)
    )
    # one read: the page is done with each photo, its preview set
    assert page.evaluate("photoTest.urls.size") == previews
    page.evaluate("document.querySelector('[data-photo-sheet]')?.remove()")
    page.wait_for_function("photoTest.urls.size === 0")
