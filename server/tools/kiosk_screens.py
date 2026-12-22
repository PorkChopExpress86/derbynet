"""Screenshots and recordings of the 15 kiosk pages (#52), against PHP or
Django, for the PR's evidence (D170).

Each page loads by preview, `kiosk.php?page=kiosks/<name>.kiosk`, which
registers no kiosk on either server, at 1920x1080, 1280x800 and 390x844.
The script fails a page that scrolls, clips text, cuts text or a picture off
at the edge of a box around it (#812 retro), cuts text short with an
ellipsis, or draws text over another element (#256; CLIPPED, CUT_OFF,
ELLIPSIS and OVERLAPS below say what each counts), and with `--video`
records each page at 1920x1080 for `--seconds`, or for as long as the page
takes to show itself (SECONDS). `--jobs` pages are shot at once, each in a
browser of its own. The cut-off and overlap checks skip an element while it
or an ancestor runs an animation of a set length, such as a slide's
crossfade or the scale-MPH car's drive, and judge it once it rests. So a
problem that exists only in the middle of such an animation is never
reported. The screenshot check runs
once, 2.5 s after load; with `--video` the recording's tab is checked every
second too, because a page draws some of what it shows later (a heat's
times, an award's reveal), and a problem at any point fails the page. A
check that a reload interrupts is tried again once the page loads, and a
page that never stays loaded is reported unchecked (#239,
`ui/tests/test_kiosk_screens_tool.py`). The problems also go to
`problems.txt` in `--out`, or "no problems", so the run's report sits with
the shots it judged (#239 retro).

For the same fixture database on both servers, pass `--fixture`, which runs
`testing/reset-database.sh`, `testing/import-roster.sh` and
`testing/test-den-changes.sh` against the server first, as `server.yml`
does. Then, for example:

    tools/dev.sh --network host uv run python tools/kiosk_screens.py \
        http://127.0.0.1:8000 --out var/kiosk-django --fixture --video
    tools/dev.sh --network host uv run python tools/kiosk_screens.py \
        http://127.0.0.1:8080 --out var/kiosk-php --fixture

Django serves its static files itself only with DERBYNET_DEBUG=1.

For recordings with a race going on, run it through `tools/kiosk_demo.py`,
whose docstring has the command (#812 retro).

The recordings posted on #52 come from this script. The owner looks at the
same pages on a real kiosk laptop and compares (D170), by the steps in
`plan/notes/37-hardware-checklist.md`.
"""

import argparse
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PAGES = (
    "award-presentations",
    "derbynet",
    "flag",
    "identify",
    "now-racing",
    "now-racing-columnar",
    "now-racing-columnar-reversed",
    "ondeck",
    "please-check-in",
    "qrcode",
    "results-by-racer",
    "scale-MPH",
    "slideshow",
    "standings",
    "welcome",
)
# How long a recording takes to show what its page does, where that is longer
# than 12 s, with the race `tools/kiosk_demo.py` runs: a list scrolls through
# its 82 racers, two heats are raced 18 s apart, each slide shows (#52).
SECONDS = {
    "award-presentations": 32,
    "now-racing": 40,
    "now-racing-columnar": 40,
    "now-racing-columnar-reversed": 40,
    "ondeck": 40,
    "results-by-racer": 240,
    "scale-MPH": 20,
    "slideshow": 75,
    "standings": 195,
}
SHORTEST = 12
SIZES = {"tv": (1920, 1080), "laptop": (1280, 800), "phone": (390, 844)}
REPO = Path(__file__).resolve().parents[2]
FIXTURE = ("reset-database.sh", "import-roster.sh", "test-den-changes.sh")
PARAMETERS = {"qrcode": '{"title":"Scan for results","content":"https://example.org"}'}

# Elements whose text is cut off: wider or taller content than their box,
# where the box does not scroll on purpose. Text cut with an ellipsis is
# left to ELLIPSIS (#256).
CLIPPED = """() => [...document.querySelectorAll('body *')].filter(el => {
  if (!el.offsetParent || !el.childElementCount && !el.textContent.trim()) return false;
  const style = getComputedStyle(el);
  if (style.textOverflow === 'ellipsis') return false;
  const hides = /hidden|clip/.test(style.overflowX + style.overflowY);
  return hides && el.childElementCount === 0
    && (el.scrollWidth > el.clientWidth + 1 || el.scrollHeight > el.clientHeight + 1);
}).map(el => el.outerHTML.slice(0, 80))"""

# What ELLIPSIS and OVERLAPS call visible (#256): an element with a box,
# not `visibility: hidden`, whose own and ancestors' opacity are all above
# 0, and whose box keeps some area once cut to the window and to each
# ancestor that hides its overflow. `seen(el)` is the list of those cut
# boxes, one per fragment (`getClientRects()`: an inline element's line, a
# block's piece in each column of a multi-column list). An inline
# fragment's height is cut to its `line-height`, centred, as CSS lays it
# out: its own box is the font's taller content area, so two lines with a
# tight line-height would otherwise overlap. A table's `<col>` and
# `<colgroup>` hold no content and are left out. `seen(el, skip)` also
# leaves out an element when `skip` holds for it or an ancestor. `moving`
# holds the elements that run an animation of a set length now, and
# `textLines(el, style)` is the box of each line of the element's own text.
VISIBLE = """
const cut = (a, b) => ({left: Math.max(a.left, b.left), top: Math.max(a.top, b.top),
  right: Math.min(a.right, b.right), bottom: Math.min(a.bottom, b.bottom)});
const area = r => r.right > r.left && r.bottom > r.top;
const line = (r, style) => {
  const height = parseFloat(style.lineHeight);
  if (!(height < r.bottom - r.top)) return r;
  const middle = (r.top + r.bottom) / 2;
  return {left: r.left, right: r.right,
    top: middle - height / 2, bottom: middle + height / 2};
};
const moving = new Set(document.getAnimations().filter(a => a.playState === 'running'
  && isFinite(a.effect.getComputedTiming().endTime)).map(a => a.effect.target));
const textLines = (el, style) => {
  const found = [];
  for (const node of el.childNodes) {
    if (node.nodeType !== Node.TEXT_NODE || !node.textContent.trim()) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    found.push(...[...range.getClientRects()].map(r => line(r, style)));
  }
  return found;
};
const seen = (el, skip = () => false) => {
  const style = getComputedStyle(el);
  if (style.visibility !== 'visible' || /^table-column/.test(style.display)) return [];
  let clip = {left: 0, top: 0, right: innerWidth, bottom: innerHeight};
  for (let a = el; a && a !== document.documentElement; a = a.parentElement) {
    const s = a === el ? style : getComputedStyle(a);
    if (parseFloat(s.opacity) === 0 || skip(a)) return [];
    const hides = s.overflowX + s.overflowY !== 'visiblevisible';
    if (a !== el && hides) clip = cut(clip, a.getBoundingClientRect());
  }
  const inline = style.display === 'inline';
  return [...el.getClientRects()]
    .map(r => cut(inline ? line(r, style) : r, clip)).filter(area);
};
"""

# Text cut short with "…": a visible element whose `text-overflow` is
# `ellipsis` and whose content is wider than its box (#256). An inline
# element, which text-overflow does not apply to, is never reported, since
# its scrollWidth and clientWidth are both 0 (the near misses in
# `ui/tests/test_kiosk_screens_tool.py`).
ELLIPSIS = (
    "() => {"
    + VISIBLE
    + """
return [...document.querySelectorAll('body *')].filter(el => {
  const style = getComputedStyle(el);
  return style.textOverflow === 'ellipsis' && el.scrollWidth > el.clientWidth
    && seen(el).length;
}).map(el => el.outerHTML.slice(0, 80));
}"""
)

# Text or a picture cut off, in part or whole, at the edge of a box around
# it that hides its overflow (#812 retro): a line of an element's own text,
# or an `img`, `svg`, `video` or `canvas`, more than 1 px of which lies
# outside the padding box of an ancestor below `body`, on an axis that box
# hides. CLIPPED judges only an element with no children, by its own
# overflow, so it passed the columnar pages' strip of best heat times, whose
# box cut half of its tiles away (#812); an element with children is judged
# against its own box here. Left out are an element that is hidden,
# see-through or `moving`; an ancestor that an absolute or fixed element is
# placed outside of, which cuts nothing of it; and the sides of a box that
# ends its text with an ellipsis, which ELLIPSIS judges.
#
# SCROLLED lists the boxes whose list moves up through them, so that rows
# leave at the top and come in at the foot, as (the box's selector, why). They
# are judged at their sides alone, and a box further out judges only what
# shows through them:
SCROLLED = (
    (".k-deck", "The chart glides to the running heat (kiosk-ondeck.js)."),
    (".k-results", "The rounds scroll in a loop (kiosk-results.js)."),
    (".k-rows", "The standings scroll a row every 2 s (kiosk-standings.js)."),
)
# The elements that wait outside their box on purpose:
WAITS_OUTSIDE = (
    (
        ".k-scale [data-car]",
        "The car waits off the screen between drives "
        "(test_kiosk_scale_mph.py, test_the_car_waits_off_screen_between_drives).",
    ),
)
CUT_OFF = (
    "() => {"
    + VISIBLE
    + """
const scrolled = SCROLLED, waitsOutside = WAITS_OUTSIDE;
const shows = el => {
  for (let a = el; a && a !== document.documentElement; a = a.parentElement) {
    if (parseFloat(getComputedStyle(a).opacity) === 0 || moving.has(a)) return false;
  }
  return getComputedStyle(el).visibility === 'visible';
};
const cutBy = el => {
  const picture = /^(img|svg|video|canvas)$/i.test(el.tagName);
  let boxes = (picture ? [...el.getClientRects()]
    : textLines(el, getComputedStyle(el))).filter(area);
  if (waitsOutside.some(w => el.matches(w)) || !shows(el)) return null;
  let position = 'static';
  for (let a = el; a && a !== document.body; a = a.parentElement) {
    const s = getComputedStyle(a);
    const holds = s.transform !== 'none'
      || (position === 'absolute' && s.position !== 'static');
    if (/^(absolute|fixed)$/.test(position) && !holds) continue;
    position = s.position;
    if (a === el && (picture || !el.childElementCount)) continue;
    if (s.display === 'inline') continue;
    const r = a.getBoundingClientRect();
    // A box squeezed to 0, or an svg, has no offset size to scale by.
    const scaleX = a.offsetWidth ? r.width / a.offsetWidth : 1;
    const scaleY = a.offsetHeight ? r.height / a.offsetHeight : 1;
    const left = r.left + a.clientLeft * scaleX, top = r.top + a.clientTop * scaleY;
    const right = left + a.clientWidth * scaleX;
    const bottom = top + a.clientHeight * scaleY;
    if (s.overflowX !== 'visible' && s.textOverflow !== 'ellipsis'
      && boxes.some(b => b.left < left - 1 || b.right > right + 1)) return a;
    if (s.overflowY === 'visible') continue;
    if (scrolled.some(o => a.matches(o))) {
      boxes = boxes.map(b => cut(b, {left: b.left, right: b.right, top, bottom}))
        .filter(area);
    } else if (boxes.some(b => b.top < top - 1 || b.bottom > bottom + 1)) return a;
  }
  return null;
};
return [...document.querySelectorAll('body *')].map(el => [el, cutBy(el)])
  .filter(([, by]) => by)
  .map(([el, by]) => el.outerHTML.slice(0, 80) + ' by ' + by.outerHTML.slice(0, 60));
}""".replace("SCROLLED", json.dumps([box for box, _ in SCROLLED])).replace(
        "WAITS_OUTSIDE", json.dumps([element for element, _ in WAITS_OUTSIDE])
    )
)

# Text drawn over another element (#256): a visible element's own text
# (each line of each text node it holds, cut to its line-height and to its
# visible boxes) that overlaps one of another visible element's boxes,
# leaving out the element's ancestors and descendants. Boxes that only
# touch do not overlap. Each pair is reported once, text first.
#
# It leaves out an element while it or an ancestor runs an animation of a
# set length (`moving`), such as a slide's crossfade or the scale-MPH car's
# drive: it is judged once it rests, filled at its end or not. An endless
# animation, such as the flag's wave, never rests, so it is judged as it
# moves. ELLIPSIS judges every element as it is.
#
# DRAWN_OVER lists the pairs drawn over each other on purpose, as (the
# text's selector, the other element's selector, why):
DRAWN_OVER = (
    (
        ".k-award *",
        ".k-award > video[data-confetti]",
        "The award's confetti plays over the whole award, text included, as "
        "PHP's `video.confetti` does (award-presentations-kiosk.css:54-61).",
    ),
)
OVERLAPS = (
    "() => {"
    + VISIBLE
    + """
const drawnOver = DRAWN_OVER;
const lines = (el, boxes) => textLines(el, getComputedStyle(el))
  .flatMap(text => boxes.map(box => cut(text, box)).filter(area));
const shown = [...document.querySelectorAll('body *')]
  .map(el => [el, seen(el, a => moving.has(a))]).filter(e => e[1].length);
const found = [], pairs = new Set();
shown.forEach(([el, boxes], i) => {
  const text = lines(el, boxes);
  if (!text.length) return;
  shown.forEach(([other, otherBoxes], j) => {
    if (other === el || other.contains(el) || el.contains(other)) return;
    if (pairs.has(j + ' ' + i)) return;
    if (drawnOver.some(([t, o]) => el.matches(t) && other.matches(o))) return;
    if (text.some(t => otherBoxes.some(box => area(cut(t, box))))) {
      pairs.add(i + ' ' + j);
      found.push(el.outerHTML.slice(0, 60) + ' and ' + other.outerHTML.slice(0, 60));
    }
  });
});
return found;
}""".replace("DRAWN_OVER", json.dumps([pair[:2] for pair in DRAWN_OVER]))
)
SCROLLS = """() => {
  const root = document.documentElement;
  return root.scrollWidth > innerWidth || root.scrollHeight > innerHeight;
}"""


def url(base: str, page: str) -> str:
    from urllib.parse import urlencode

    query = {"page": f"kiosks/{page}.kiosk"}
    if page in PARAMETERS:
        query["parameters"] = PARAMETERS[page]
    return f"{base.rstrip('/')}/kiosk.php?{urlencode(query)}"


# How many times a check that a reload interrupts is tried.
TRIES = 3


def check(tab) -> list[str]:
    """Scrollbars, and up to 3 each of clipped elements, elements cut off by a
    box around them, elements cut short with an ellipsis and overlapping
    pairs, on `tab` now. A reload or
    navigation that destroys the page's script context in the middle of the
    check (`kiosk-now-racing.js` reloads every 5 s with no lane count) is
    waited out and the check tried again, up to `TRIES` times; a page that
    never stays loaded is reported unchecked, never passed."""
    from playwright.sync_api import Error

    for _ in range(TRIES):
        try:
            found = ["scrollbars"] if tab.evaluate(SCROLLS) else []
            found += [f"clipped {el}" for el in tab.evaluate(CLIPPED)[:3]]
            found += [f"cut off {el}" for el in tab.evaluate(CUT_OFF)[:3]]
            found += [f"cut with an ellipsis {el}" for el in tab.evaluate(ELLIPSIS)[:3]]
            return found + [f"overlaps {pair}" for pair in tab.evaluate(OVERLAPS)[:3]]
        except Error as error:
            if "context was destroyed" not in str(error):
                raise
            tab.wait_for_load_state()
    return [f"not checked, the page reloaded through {TRIES} tries"]


def watch(tab, page_name: str, seconds: float) -> list[str]:
    """Waits `seconds` on the recording's tab, checking it every second,
    and returns each distinct problem seen, with the second it first
    showed."""
    problems, seen = [], set()
    for second in range(int(seconds) + 1):
        wait = min(1.0, seconds - second)
        if wait > 0:
            tab.wait_for_timeout(wait * 1000)
        for problem in check(tab):
            if problem not in seen:
                seen.add(problem)
                at = min(second + 1, seconds)
                problems.append(f"{page_name} in the recording at {at:g} s: {problem}")
    return problems


def fixture(base: str) -> None:
    for script in FIXTURE:
        subprocess.run(["bash", f"testing/{script}", base], cwd=REPO, check=True)


def shoot(page_name: str, args) -> list[str]:
    """Shoots one page at each size, and records it with `--video`, in a
    browser of its own: Playwright's sync API stays on the thread that
    started it. Returns the page's problems."""
    from playwright.sync_api import sync_playwright

    problems = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        for size, (width, height) in SIZES.items():
            context = browser.new_context(viewport={"width": width, "height": height})
            tab = context.new_page()
            tab.goto(url(args.base, page_name))
            tab.wait_for_timeout(2500)
            tab.screenshot(path=args.out / f"{page_name}-{size}.png")
            problems += [f"{page_name} at {size}: {found}" for found in check(tab)]
            context.close()
        if args.video:
            context = browser.new_context(
                viewport={"width": 1920, "height": 1080},
                record_video_dir=args.out / "video",
                record_video_size={"width": 1920, "height": 1080},
            )
            tab = context.new_page()
            tab.goto(url(args.base, page_name))
            problems += watch(tab, page_name, recorded_for(page_name, args.seconds))
            video = tab.video
            context.close()
            video.save_as(args.out / f"{page_name}-1920x1080.webm")
            video.delete()
        browser.close()
    return problems


def recorded_for(page_name: str, seconds: float | None) -> float:
    return SECONDS.get(page_name, SHORTEST) if seconds is None else seconds


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("base", help="the server, such as http://127.0.0.1:8000")
    parser.add_argument("--out", type=Path, default=Path("var/kiosk-screens"))
    parser.add_argument("--fixture", action="store_true")
    parser.add_argument("--video", action="store_true")
    parser.add_argument("--seconds", type=float, help="default: SECONDS, by page")
    parser.add_argument("--jobs", type=int, default=4, help="pages shot at once")
    parser.add_argument("--headed", action="store_true")
    parser.add_argument("--page", action="append", choices=PAGES)
    args = parser.parse_args(argv)

    if args.fixture:
        fixture(args.base)
    args.out.mkdir(parents=True, exist_ok=True)
    pages = args.page or PAGES
    # The longest recording first, so none starts as the others end.
    longest_first = sorted(pages, key=lambda name: -recorded_for(name, args.seconds))
    with ThreadPoolExecutor(args.jobs) as pool:
        shots = {name: pool.submit(shoot, name, args) for name in longest_first}
        problems = [problem for name in pages for problem in shots[name].result()]
    report = "".join(f"{problem}\n" for problem in problems)
    sys.stderr.write(report)
    (args.out / "problems.txt").write_text(report or "no problems\n")
    print(f"wrote {args.out}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
