"""A WebKit page's renderer kept from taking the machine (#702).

Playwright's WebKit (WPE) plays a camera stream through GStreamer, and a
`<video>` that lets go of a live stream can deadlock its renderer: the main
thread and a GStreamer streaming thread each wait on the other, and the mock
camera's frames pile up behind them, 37 MB a second at 640 x 480 and 95 at
1280 x 720, until the kernel's OOM killer, which once took the host (#702,
`test_replay.py` under load).

`RendererGuard` watches the renderers (`WPEWebProcess`) under this test
process that started after the guard did: those of the test's own page,
never another test's, which were there first, nor another worker's or
another session's, which are not this process's descendants. From a thread
of its own, so a page stuck in a call is still seen, it kills a renderer
once its resident memory passes `cap_kb`, and every renderer of the test
once a `bounded()` block outlasts its seconds, which ends the call the page
left waiting. `report()` names what it killed, once, for the harness to
fail the test with.
"""

import os
import signal
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass

RENDERER = "WPEWebProcess"
# A healthy renderer stays well under this: the largest seen were 641 MB
# (test_docs.py) and 609 MB (test_replay.py's whole-file run under load).
# A hung one, growing 95 MB a second, is killed within POLL_S of passing
# it, by 900 + 95 x 0.5, about 950 MB, under 1 GB.
CAP_KB = 900_000
POLL_S = 0.5
# The fastest growth seen, in kB a second (1280 x 720 frames, #702).
GROWTH_KB_S = 95_000


def _children(pid: int) -> list[int]:
    """The processes `pid`'s threads started. A thread that ended meanwhile
    is skipped; its main thread's file missing raises, as it does once the
    process has gone, or on a kernel without CONFIG_PROC_CHILDREN, which the
    guard's first read then reports."""
    found = []
    for task in os.listdir(f"/proc/{pid}/task"):
        try:
            with open(f"/proc/{pid}/task/{task}/children") as f:
                found += map(int, f.read().split())
        except FileNotFoundError:
            if task == str(pid):
                raise
    return found


def _status(pid: int) -> dict[str, str]:
    with open(f"/proc/{pid}/status") as f:
        return dict(line.rstrip("\n").split(":\t", 1) for line in f if ":\t" in line)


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
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            return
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
        self._deadline = _Deadline(time.monotonic() + seconds, seconds, what)
        try:
            yield
        finally:
            self._deadline = None

    def stop(self):
        self._stop.set()
        self._thread.join()

    def report(self) -> str | None:
        """What the guard killed, the first time it is asked after a kill."""
        if not self.killed or self.reported:
            return None
        self.reported = True
        return "the renderer guard killed " + "; ".join(self.killed)
