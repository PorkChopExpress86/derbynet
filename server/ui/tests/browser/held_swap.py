"""A press that spans a section's swap (D102, #646): the timer status
card's poll and the photo racer sheet's search. `HeldReplies` holds the
section's requests at their route until the test lets one through, and
`SWAP_LOG` records, in the order the page saw them, each pointerdown (at its
event's timeStamp), click, htmx request sent, reply the section's request
got, and swap of the section's children."""

from contextlib import contextmanager

from ui.tests.browser.helpers import bound, dismiss_toasts

SWAP_LOG = """(id) => {
  const log = window.swapLog = [];
  const now = () => performance.now();
  new MutationObserver(() => log.push({what: 'swap', at: now()}))
    .observe(document.getElementById(id), {childList: true});
  document.addEventListener(
    'pointerdown', (e) => log.push({what: 'down', at: e.timeStamp}), true);
  document.addEventListener('click', () => log.push({what: 'click', at: now()}), true);
  document.addEventListener('htmx:beforeSend', (e) => log.push({
    what: 'send', at: now(), verb: e.detail.requestConfig.verb,
    path: e.detail.requestConfig.path}), true);
  document.addEventListener('htmx:afterRequest', (e) => {
    if (e.detail.target && e.detail.target.id === id) {
      log.push({what: 'reply', at: now(), status: e.detail.xhr.status});
    }
  });
}"""


class HeldReplies:
    """Records the section `section_id` (`SWAP_LOG`) and holds each request
    to a URL matching `pattern` until `answer()` lets it through. `end()`
    lets every request through; a test that passes calls it."""

    def __init__(self, page, section_id: str, pattern: str):
        self.page = page
        self.held = []
        self.answered = 0
        self.ended = False
        self.section_id = section_id
        page.evaluate(SWAP_LOG, section_id)
        page.route(pattern, self.route)

    def route(self, route):
        if self.ended:
            route.continue_()
        else:
            self.held.append(route)

    def wait_for(self, count):
        """Wait until `count` requests are held."""
        for _ in range(500):
            if len(self.held) >= count:
                return
            self.page.wait_for_timeout(20)
        raise AssertionError(f"{len(self.held)} of {count} requests held within 10 s")

    def answer(self, index):
        """Let request `index` through, and wait until htmx has handled its
        reply."""
        self.held[index].continue_()
        self.answered = index + 1
        self.page.wait_for_function(
            "n => window.swapLog.filter((r) => r.what === 'reply').length >= n",
            arg=index + 1,
        )

    def settled(self):
        """`htmx_settled()`, less the section's own request, which a poll
        held here keeps out with its `.htmx-request` until it is answered."""
        self.page.wait_for_function(
            "id => !document.querySelector("
            "`.htmx-request:not(#${id}), .htmx-swapping, .htmx-settling`)",
            arg=self.section_id,
        )

    @contextmanager
    def post(self, path: str):
        """`htmx_post()`, with `settled()` for its settle."""
        with self.page.expect_response(
            lambda r: r.request.method == "POST" and path in r.url
        ) as reply:
            yield
        assert reply.value.ok, reply.value.status
        self.settled()

    def end(self):
        self.ended = True
        for route in self.held[self.answered :]:
            route.continue_()

    def log(self) -> list[dict]:
        return self.page.evaluate("window.swapLog")


def press(page, control, at=None):
    """Put the mouse down on `control`, at its middle or on the middle of
    the element `at` inside it, and leave it down."""
    bound(page, control)
    dismiss_toasts(page)
    box = (at or control).bounding_box()  # one read: the press point
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()


def after(log, what, start=0) -> int:
    """The index of the first `what` in `log` from `start` on."""
    return next(i for i, r in enumerate(log) if i >= start and r["what"] == what)


def swaps_since(log, start, end=None) -> list[dict]:
    return [r for r in log[start:end] if r["what"] == "swap"]
