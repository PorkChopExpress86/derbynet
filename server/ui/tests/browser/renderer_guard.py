"""A WebKit page's renderer kept from taking the machine (#702).

Playwright's WebKit (WPE) plays a camera stream through GStreamer, and a
`<video>` that lets go of a live stream can deadlock its renderer: the main
thread and a GStreamer streaming thread each wait on the other, and the mock
camera's frames pile up behind them, 37 MB a second at 640 x 480 and 95 at
1280 x 720, until the kernel's OOM killer, which once took the host (#702,
`test_replay.py` under load). Safari plays a stream through AVFoundation, not
GStreamer, so this is the test engine's fault, not the replay page's.

`RendererGuard` watches the renderers (`WPEWebProcess`) that this test
process's browser starts after the guard does: those of the test's own
page, never another test's, another worker's or another session's, which
are not this process's descendants or were there first. From a thread of
its own, so a page stuck in a call is still seen, it kills a renderer once
its resident memory passes `cap_kb`, and every renderer of the test once a
`bounded()` block outlasts its seconds, which ends the call the page left
waiting. `failure()` names what it killed, for the harness to fail the test
with.
"""

import os
import signal
import threading
import time
from contextlib import contextmanager

RENDERER = "WPEWebProcess"
# A healthy renderer stays well under this: the largest seen were 641 MB
# (test_docs.py) and 609 MB (test_replay.py's whole-file run under load).
# A hung one, growing 95 MB a second, is killed within POLL_S of passing
# it, by 900 + 95 x 0.5, about 950 MB, under 1 GB.
CAP_KB = 900_000
POLL_S = 0.5


def _status(pid: int) -> dict[str, str]:
    with open(f"/proc/{pid}/status") as f:
        return dict(line.rstrip("\n").split(":\t", 1) for line in f if ":\t" in line)


def renderers(root: int, name: str = RENDERER) -> dict[int, int]:
    """Each process named `name` under `root`, by pid, with its resident
    memory in kB."""
    found, parents = {}, {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            status = _status(int(entry))
        except OSError:  # gone meanwhile
            continue
        parents[int(entry)] = int(status.get("PPid", "0"))
        if status.get("Name") == name:
            found[int(entry)] = int(status.get("VmRSS", "0 kB").split()[0])
    mine = {}
    for pid, rss in found.items():
        up = parents.get(pid, 0)
        while up and up != root:
            up = parents.get(up, 0)
        if up == root:
            mine[pid] = rss
    return mine


class RendererGuard:
    def __init__(self, cap_kb: int = CAP_KB, name: str = RENDERER):
        self.cap_kb = cap_kb
        self.name = name
        self.root = os.getpid()
        self.before = set(renderers(self.root, name))
        self.killed: list[str] = []
        self._deadline = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)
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
                        pid, f"passed {self.cap_kb // 1000} MB ({rss // 1000} MB)"
                    )
            deadline = self._deadline
            if deadline and time.monotonic() > deadline[0]:
                self._deadline = None
                for pid in own:
                    self._kill(
                        pid, f"stopped answering for {deadline[1]} s ({deadline[2]})"
                    )

    @contextmanager
    def bounded(self, seconds: float, what: str):
        """Kills the test's renderers if the block outlasts `seconds`."""
        self._deadline = (time.monotonic() + seconds, seconds, what)
        try:
            yield
        finally:
            self._deadline = None

    def stop(self):
        self._stop.set()
        self._thread.join()

    def failure(self) -> str | None:
        if not self.killed:
            return None
        return (
            "killed a hung WebKit renderer (#702: Playwright's WebKit deadlocks "
            "a <video> playing a camera stream, in GStreamer, and its frames "
            "pile up): " + "; ".join(self.killed)
        )
