"""The columnar kiosks' "Best heat times" strip shows every time whole
(#812).

`query=poll` answers up to BEST times (query.poll.inc:24). The strip was a
flex row wider than its box, which hid what ran past its edge."""

import pytest
from playwright.sync_api import Error, expect

from racing.models import HeatLane, TimerStatus
from ui.tests.browser.conftest import shoot
from ui.tests.browser.test_kiosk_pages import open_kiosk, settled
from ui.tests.race import race_setup, run_heat, scheduled

PAGES = ("now-racing-columnar", "now-racing-columnar-reversed")
# The ticket's sizes, then a projector, a small laptop window, a 32:9 screen
# and a TV on its side.
WINDOWS = {
    "phone": ((390, 844),),
    "desktop": (
        (1920, 1080),
        (1366, 768),
        (1280, 800),
        (1024, 768),
        (960, 540),
        (3840, 1080),
        (800, 1280),
    ),
}
# How many of the best times the poll answers (query.poll.inc:24).
BEST = 15
# The least font in px a portrait window's times get, by its width.
LEAST_FONT = {390: 12, 800: 16}

# The strip's chips that do not show whole: a chip past the strip's or the
# window's edge, or its number or time past the chip's own edge.
NOT_WHOLE = """() => {
  const strip = document.querySelector('[data-best]').getBoundingClientRect();
  const past = (r, o) => r.left < o.left - 0.5 || r.right > o.right + 0.5
    || r.top < o.top - 0.5 || r.bottom > o.bottom + 0.5;
  const screen = {left: 0, top: 0, right: innerWidth, bottom: innerHeight};
  return [...document.querySelectorAll('[data-best] div')].filter(chip => {
    const c = chip.getBoundingClientRect();
    return past(c, strip) || past(c, screen)
      || [...chip.children].some(text => past(text.getBoundingClientRect(), c));
  }).map(chip => chip.textContent);
}"""


@pytest.fixture(params=(3, 10), ids=("3s", "10s"))
def raced(event, request):
    """More results than the poll answers, each of `param` seconds and four
    decimals, and a connected timer, so no overlay covers the page. Returns
    the chips' texts, fastest first."""
    rounds = race_setup(event, groups=(("Lions", 8),))
    scheduled(rounds["Lions"])
    for heat in range(1, 5):
        times = [request.param + heat / 10 + lane / 100 for lane in range(1, 5)]
        run_heat(event, times=[f"{time:.2f}89" for time in times])
    TimerStatus.objects.filter(event=event).update(
        state=TimerStatus.State.STAGING, assume_connected_for_test=True
    )
    results = HeatLane.objects.filter(event=event, finish_time__isnull=False)
    assert results.count() == BEST + 1
    return [
        f"{r.racer.car_number}{r.finish_time:.4f}"
        for r in results.order_by("finish_time").select_related("racer")[:BEST]
    ]


def open_strip(page, event, name, window, raced):
    """Open the kiosk in `window` and wait for the strip to hold `raced`,
    at rest."""
    page.set_viewport_size({"width": window[0], "height": window[1]})
    open_kiosk(page, event, f"kiosks/{name}.kiosk")
    expect(page.locator("[data-best] div")).to_have_text(raced)
    settled(page)


@pytest.mark.parametrize("name", PAGES)
def test_every_best_time_shows_whole(page, event, raced, name):
    """Every time, fastest first, each inside its chip, the strip and the
    window, at each size of WINDOWS."""
    for window in WINDOWS[page.size]:
        open_strip(page, event, name, window, raced)
        try:
            page.wait_for_function(f"({NOT_WHOLE})().length === 0", timeout=5000)
        except Error:
            pass
        # One read: the wait above has either seen every chip whole or given
        # up, and this read names the ones that are not.
        assert page.evaluate(NOT_WHOLE) == [], window
        if raced[0].startswith("1013."):
            shoot(page, f"kiosk-{name}-best-times-{window[0]}x{window[1]}")


def test_the_strip_leaves_the_lanes_their_height(page, event, raced):
    """In each landscape window of WINDOWS the strip stays at kiosk.css's
    7vh minimum, so the lanes above keep the height they had. In a portrait
    one the strip may grow, and its font is at least LEAST_FONT."""
    for width, height in WINDOWS[page.size]:
        open_strip(page, event, PAGES[0], (width, height), raced)
        # One read: the chips are in and settled() has seen no animation run.
        strip = page.evaluate("""() => {
          const strip = document.querySelector('[data-best]');
          return {height: strip.getBoundingClientRect().height,
            font: parseFloat(getComputedStyle(strip.querySelector('b')).fontSize)};
        }""")
        if width > height:
            assert strip["height"] <= 0.07 * height + 0.5, (width, height, strip)
        else:
            assert strip["font"] >= LEAST_FONT[width], (width, height, strip)
