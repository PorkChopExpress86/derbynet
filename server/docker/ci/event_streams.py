"""checks.sh's client of the `/events` stream (#819).

    python3 -I server/docker/ci/event_streams.py [--fill] [--cacert FILE] \\
        SECONDS NAME=URL...

Each URL is the server's address by one way in, such as Caddy's HTTPS, and
NAME is what to call it. The client opens a stream by each, then:

- applies a scene three times, through the first URL, as RaceCoordinator;
- with `--fill`, opens streams by the first URL until the process holds
  `MAX_STREAMS`, asks for `/index.php`, and asks for one stream more, which
  has to answer 503;
- waits until the streams have been open for SECONDS, and applies a scene
  once more.

Every open stream has to hear of each scene within `NOTICE_SECONDS` of the
reply to `scene.apply`, which the server sends once the change is committed.
The server needs an event. Exits 1 with one line at the first that fails, a
connection refused among them. It uses the standard library alone.
"""

import argparse
import http.client
import http.cookiejar
import json
import runpy
import ssl
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.append(str(ROOT / "server/tools"))
from event_parity import password  # noqa: E402

MAX_STREAMS = runpy.run_path(str(ROOT / "server/kiosks/stream_limits.py"))[
    "MAX_STREAMS"
]
NOTICE_SECONDS = 1
PAGE_SECONDS = 1
SILENCE = 10
"""Seconds with not one byte that fail a stream: `alive` comes every 4 s."""


class Failed(Exception):
    pass


class Stream(threading.Thread):
    """One client: its thread reads the stream and dates each `kiosk` notice."""

    def __init__(self, name: str, url: str, context: ssl.SSLContext):
        super().__init__(daemon=True)
        self.name = name
        self.notices: list[float] = []
        self.ended = ""
        address = urllib.parse.urlsplit(url)
        if address.scheme == "https":
            self._http = http.client.HTTPSConnection(
                address.netloc, timeout=SILENCE, context=context
            )
        else:
            self._http = http.client.HTTPConnection(address.netloc, timeout=SILENCE)
        asked = time.monotonic()
        try:
            self._http.request("GET", f"{address.path}/events?topics=race,kiosk")
            self._reply = self._http.getresponse()
        except TimeoutError:
            raise Failed(f"{name}: /events sent nothing in {SILENCE} s") from None
        except OSError as error:
            raise Failed(f"{name}: /events gave no answer ({error!r})") from None
        self.opened = time.monotonic()
        self.took = self.opened - asked
        self.status = self._reply.status

    def run(self) -> None:
        try:
            while line := self._reply.readline():
                if line == b"event: kiosk\n":
                    self.notices.append(time.monotonic())
            what = "the stream ended"
        except OSError as error:
            what = f"the stream broke ({error!r})"
        self.ended = f"{what} after {time.monotonic() - self.opened:.1f} s"

    def notice(self, since: float, until: float) -> float | None:
        """When the first `kiosk` notice between the two moments came."""
        return next((t for t in list(self.notices) if since < t <= until), None)


def open_stream(name: str, url: str, context: ssl.SSLContext) -> Stream:
    stream = Stream(name, url, context)
    if stream.status != 200:
        raise Failed(f"{name}: /events answered {stream.status}, not a stream")
    stream.start()
    return stream


def wait_for_notice(streams: list[Stream], since: float, until: float) -> None:
    """Every stream hears a `kiosk` notice between the two moments."""
    waiting = streams
    while waiting := [s for s in waiting if s.notice(since, until) is None]:
        for stream in waiting:
            if stream.ended:
                raise Failed(f"{stream.name}: {stream.ended}")
        if time.monotonic() > until:
            names = ", ".join(dict.fromkeys(s.name for s in waiting))
            raise Failed(f"{names}: no kiosk notice in {until - since:.1f} s")
        time.sleep(0.005)


class Coordinator:
    """RaceCoordinator's session at the first URL."""

    def __init__(self, base: str, context: ssl.SSLContext):
        self._base = base
        self._open = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()),
            urllib.request.HTTPSHandler(context=context),
        ).open
        role = "RaceCoordinator"
        self.post(action="role.login", name=role, password=password(role))
        with self._open(f"{base}/action.php?query=scene.list", timeout=30) as reply:
            self._scenes = [s["name"] for s in json.load(reply)["scenes"]]
        self._turn = 0

    def post(self, **fields: str | int) -> None:
        data = urllib.parse.urlencode(fields).encode()
        with self._open(f"{self._base}/action.php", data, timeout=30) as reply:
            body = json.load(reply)
        if body["outcome"]["summary"] != "success":
            raise Failed(f"{fields['action']} failed: {body['outcome']}")

    def apply_scene(self, streams: list[Stream]) -> None:
        """Applies the next scene, and prints how long after its request was
        sent the reply and each way's last notice came."""
        scene = self._scenes[self._turn % len(self._scenes)]
        self._turn += 1
        sent = time.monotonic()
        self.post(action="scene.apply", name=scene)
        replied = time.monotonic()
        until = replied + NOTICE_SECONDS
        wait_for_notice(streams, sent, until)
        took: dict[str, list[float]] = {}
        for stream in streams:
            took.setdefault(stream.name, []).append(stream.notice(sent, until) - sent)
        print(
            f"scene.apply answered in {replied - sent:.2f} s; the notice came in",
            ", ".join(f"{max(t):.2f} s ({n})" for n, t in took.items()),
        )


def fill(name: str, url: str, streams: list[Stream], context: ssl.SSLContext) -> None:
    """With `MAX_STREAMS` open, a page still answers, and one stream more
    gets a 503."""
    while len(streams) < MAX_STREAMS:
        streams.append(open_stream(name, url, context))
    asked = time.monotonic()
    with urllib.request.urlopen(f"{url}/index.php", timeout=SILENCE) as reply:
        status = reply.status
    took = time.monotonic() - asked
    print(f"with {len(streams)} streams open, /index.php: {status} in {took:.2f} s")
    if took > PAGE_SECONDS:
        raise Failed(f"/index.php took {took:.2f} s with the streams open")
    more = Stream(name, url, context)
    print(f"one stream more: {more.status} in {more.took:.2f} s")
    if more.status != 503:
        raise Failed(f"stream {len(streams) + 1} answered {more.status}, not 503")


def check(args: argparse.Namespace) -> None:
    context = ssl.create_default_context(cafile=args.cacert)
    ways = dict(way.split("=", 1) for way in args.ways)
    began = time.monotonic()
    streams = [open_stream(name, url, context) for name, url in ways.items()]
    wait_for_notice(streams, began, time.monotonic() + SILENCE)
    print(f"streams open: {', '.join(ways)}")
    first, base = next(iter(ways.items()))
    coordinator = Coordinator(base, context)
    for _ in range(3):
        coordinator.apply_scene(streams)
    if args.fill:
        fill(first, base, streams, context)
    youngest = max(streams[: len(ways)], key=lambda s: s.opened)
    time.sleep(max(0, youngest.opened + args.seconds - time.monotonic()))
    print(f"after {time.monotonic() - youngest.opened:.1f} s:")
    coordinator.apply_scene(streams)


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--fill", action="store_true")
    parser.add_argument("--cacert")
    parser.add_argument("seconds", type=float)
    parser.add_argument("ways", nargs="+", metavar="NAME=URL")
    args = parser.parse_args()
    sys.stdout.reconfigure(line_buffering=True)
    try:
        check(args)
    except (Failed, OSError) as failed:
        print(failed, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
