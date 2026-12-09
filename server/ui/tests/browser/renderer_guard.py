"""A WebKit page's renderer kept from taking the machine (#702).

Under load, a WebKit renderer in `test_replay.py` stopped answering and grew
without bound, until the kernel's OOM killer, which once took the host.
#702 holds what points to the cause, a deadlock in Playwright's WebKit
build, which this guard does not fix: it bounds what a hung renderer costs.

`RendererGuard` watches the renderers (`WPEWebProcess`) under this test
process that started after the guard did: those of the test's own page,
never another test's, which were there first, nor another worker's or
another session's, which are not this process's descendants. From a thread
of its own, so a page stuck in a call is still seen, it kills a renderer
once its resident memory passes `cap_kb`, and every renderer of the test
once a `bounded()` block outlasts its seconds, which ends the call the page
left waiting. `report()` names what it killed, each pid once, for the
harness to fail the test with. `stop()` kills every renderer of the test
still running and reports none: WebKit closes a context without waiting
for its renderers, and no later test's guard kills a renderer left over.
"""

import os
import signal
import threading
import time
from contextlib import contextmanager, suppress
from dataclasses import dataclass

RENDERER = "WPEWebProcess"
# #702 lets no renderer pass 1 GB. A hung renderer grows by GROWTH_KB_S, and
# a guard waits POLL_S after each check returns, so under load its next
# poll has come POLL_S + CHECK_DELAY_S after its last: killed at that poll,
# the renderer has reached CAP_KB + GROWTH_KB_S x (POLL_S + CHECK_DELAY_S),
# which test_the_cap_kills_a_hung_renderer_before_1_gb holds under that.
# The cap is over HEALTHY_KB. The measured numbers are read from the probe
# runs, whole-file runs of test_replay.py under load with every poll
# logged, whose patch, command and log lines this comment of #702 holds:
# https://github.com/PorkChopExpress86/derbynet/issues/702#issuecomment-7546267602
CAP_KB = 800_000
POLL_S = 0.5
# A hung renderer's growth under load, in kB a second.
GROWTH_KB_S = 100_000
# How much later than POLL_S a guard's next poll came at the latest: the
# check and the wait for a processor, with the probe's own logging.
CHECK_DELAY_S = 0.98
# The largest renderer of a page that still answered, in kB.
HEALTHY_KB = 608_364


def _children(pid: int) -> list[int]:
    """The processes `pid`'s threads started, skipping a thread that ended
    meanwhile, as the guard thread of the test before may have. It needs a
    kernel with CONFIG_PROC_CHILDREN."""
    found = []
    for task in os.listdir(f"/proc/{pid}/task"):
        try:
            with open(f"/proc/{pid}/task/{task}/children") as f:
                found += map(int, f.read().split())
        except FileNotFoundError:
            continue
    return found


def _status(pid: int) -> dict[str, str]:
    with open(f"/proc/{pid}/status") as f:
        return dict(line.rstrip("\n").split(":\t", 1) for line in f)


def renderers(root: int, name: str = RENDERER) -> dict[int, int]:
    """Each process named `name` under `root`, by pid, with its resident
    memory in kB."""
    found, todo = {}, _children(root)
    while todo:
        pid = todo.pop()
        try:
            status = _status(pid)
            todo += _children(pid)
        except OSError:  # gone meanwhile
            continue
        if status.get("Name") == name:
            found[pid] = int(status.get("VmRSS", "0 kB").split()[0])
    return found


@dataclass(frozen=True)
class _Deadline:
    at: float
    seconds: float
    what: str


class RendererGuard:
    def __init__(self, cap_kb: int = CAP_KB, name: str = RENDERER):
        self.cap_kb = cap_kb
        self.name = name
        self.root = os.getpid()
        self.before = set(renderers(self.root, name))
        self.killed: list[str] = []
        self.reported = False
        self._killed_pids: set[int] = set()
        self._deadline = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._watch, name="renderer-guard", daemon=True
        )
        self._thread.start()

    def _own(self) -> dict[int, int]:
        return {
            pid: rss
            for pid, rss in renderers(self.root, self.name).items()
            if pid not in self.before
        }

    def _kill(self, pid: int, why: str):
        # A pid killed once, by the cap or a bound, stays in `own` until its
        # parent reaps it, and a signal to it still succeeds meanwhile.
        if pid in self._killed_pids:
            return
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            return
        self._killed_pids.add(pid)
        self.killed.append(f"{self.name} {pid} {why}")

    def _watch(self):
        while not self._stop.wait(POLL_S):
            self.check()

    def check(self):
        with self._lock:
            own = self._own()
            for pid, rss in own.items():
                if rss > self.cap_kb:
                    self._kill(
                        pid,
                        f"passed {self.cap_kb // 1000} MB ({rss // 1000} MB): a hung "
                        "renderer piling up camera frames, as #702's deadlock of "
                        "Playwright's WebKit in GStreamer does",
                    )
            deadline = self._deadline
            if deadline and time.monotonic() > deadline.at:
                self._deadline = None
                for pid in own:
                    self._kill(
                        pid,
                        f"stopped answering for {deadline.seconds} s "
                        f"({deadline.what}); #702's deadlock of Playwright's "
                        "WebKit in GStreamer is one known cause",
                    )

    @contextmanager
    def bounded(self, seconds: float, what: str):
        """Kills the test's renderers if the block outlasts `seconds`."""
        # Under the lock, so a check() that read an earlier block's deadline
        # never clears this one.
        with self._lock:
            self._deadline = _Deadline(time.monotonic() + seconds, seconds, what)
        try:
            yield
        finally:
            self._deadline = None

    def stop(self):
        """Ends the watch, and with it every renderer the test started.
        WebKit closes a context without waiting for its renderers, and a
        renderer still running then lives on under the later tests' guards,
        each of which takes it for an earlier test's and never kills it."""
        self._stop.set()
        self._thread.join()
        for pid in self._own():
            with suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)

    def report(self) -> str | None:
        """What the guard killed, the first time it is asked after a kill."""
        if not self.killed or self.reported:
            return None
        self.reported = True
        return "the renderer guard killed " + "; ".join(self.killed)
