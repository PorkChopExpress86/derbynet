"""The flag kiosk keeps the whole flag in the window while it waves (#815).

The wave turns the flag about its left edge, which brings the right end
nearer and draws past where the still flag ends."""

from ui.tests.browser.test_kiosk_pages import open_kiosk

# The ticket's sizes, each with the least width in px the still flag may show
# there: the width it had before #815 where the wave was whole, and the width
# #815 gave it where the window cut it.
WINDOWS = {
    "phone": {(390, 844): 292},
    "desktop": {
        (1920, 1080): 1436,
        (1366, 768): 1021,
        (1280, 800): 960,
        (1024, 768): 768,
    },
}
# Pauses the wave and steps it from its start to its end. Each step's edges are
# the flag's box as drawn; `past` holds the steps whose box leaves the window
# or covers the banner.
STEP_THE_WAVE = """() => {
  const img = document.querySelector('.k-flag img');
  const main = document.querySelector('.k-main').getBoundingClientRect();
  const [wave] = img.getAnimations();
  const {duration, iterations} = wave.effect.getComputedTiming();
  const running = wave.playState === 'running' && iterations === Infinity;
  wave.pause();
  const steps = [];
  for (let at = 0; at < duration; at += 10) {
    wave.currentTime = at;
    const box = img.getBoundingClientRect();
    steps.push({at, left: box.left, right: box.right, top: box.top,
      bottom: box.bottom, width: box.width});
  }
  return {
    running, count: steps.length, still: img.offsetWidth,
    widest: Math.max(...steps.map(s => s.width)),
    past: steps.filter(s => s.left < 0 || s.right > innerWidth
      || s.top < main.top || s.bottom > innerHeight),
  };
}"""


def test_the_whole_flag_shows_through_the_wave(page, event):
    """At each size of WINDOWS no step of the wave draws the flag past the
    window's edge or over the banner, and the still flag is as wide as
    WINDOWS asks. The flag still waves: its widest step is over 1.1 times as
    wide as the still flag."""
    for (width, height), least in WINDOWS[page.size].items():
        page.set_viewport_size({"width": width, "height": height})
        open_kiosk(page, event, "kiosks/flag.kiosk")
        page.wait_for_function(
            "(() => { const img = document.querySelector('.k-flag img');"
            " return img.complete && img.naturalWidth > 0; })()"
        )

        # one read: the script pauses the wave and sets each step itself, so
        # nothing it reads is still to come.
        wave = page.evaluate(STEP_THE_WAVE)

        assert wave["past"] == [], (width, height)
        assert wave["running"], (width, height)
        assert wave["count"] == 400, (width, height)
        assert wave["widest"] > 1.1 * wave["still"], (width, height)
        assert wave["still"] >= least, (width, height)
