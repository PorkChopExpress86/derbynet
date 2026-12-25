"""The change notices one process streams to its `/events` clients (#818).

One reader thread reads the topics every `READ_SECONDS` while a stream is
open, and wakes the streams, which send the tokens that changed. They read
nothing themselves, so they hold no database connection.
"""

import logging
import threading
import time
from collections.abc import Iterator, Sequence

from django.db import connection, connections

from kiosks import stream_limits, topics

logger = logging.getLogger(__name__)

ALIVE = ": alive\nevent: alive\ndata: alive\n\n"
"""A comment line for the proxies and an event for the page: an
`EventSource` never tells its page about a comment (#829)."""


class Hub:
    """The open streams of this process and the thread that reads for them."""

    def __init__(self):
        self._woken = threading.Condition()
        self._open = 0
        self._reader: threading.Thread | None = None
        self._tokens: dict[str, str] = {}
        # When the last read that succeeded began.
        self._read_at = 0.0

    def join(self) -> float | None:
        """Take a slot, and start the reader for the first stream. Returns
        the moment, for `wait`, or None when no slot is free."""
        with self._woken:
            if self._open >= stream_limits.MAX_STREAMS:
                return None
            if self._reader is None:
                reader = threading.Thread(
                    target=self._read, name="events-reader", daemon=True
                )
                reader.start()
                self._reader = reader
            self._open += 1
            return time.monotonic()

    def leave(self) -> None:
        with self._woken:
            self._open -= 1

    def wait(
        self, names: Sequence[str], sent: dict[str, str], since: float, timeout: float
    ) -> dict[str, str]:
        """The tokens of `names` that differ from `sent`, once there are any,
        or none after `timeout`. They come from a read that began after
        `since`, so a new stream never starts from an older one."""

        def changed() -> dict[str, str]:
            if self._read_at < since:
                return {}
            return {
                name: token
                for name, token in self._tokens.items()
                if name in names and token != sent.get(name)
            }

        with self._woken:
            return self._woken.wait_for(changed, timeout)

    def _read(self) -> None:
        failing = False
        try:
            while True:
                began = time.monotonic()
                try:
                    if failing:
                        # A lost connection fails every query until it is
                        # closed, and the close can fail too.
                        connection.close()
                    tokens = topics.current_tokens()
                except Exception:
                    # Whatever it is: a dead reader leaves each stream alive
                    # and silent, which no client can tell from a quiet race.
                    if not failing:
                        logger.exception("events: a read failed; trying again")
                    failing = True
                else:
                    failing = False
                    with self._woken:
                        self._tokens, self._read_at = tokens, began
                        self._woken.notify_all()
                with self._woken:
                    if self._woken.wait_for(
                        lambda: not self._open, stream_limits.READ_SECONDS
                    ):
                        self._reader = None
                        return
        finally:
            connection.close()


HUB = Hub()


class Stream:
    """One client's stream, as `StreamingHttpResponse` takes it: iterated in
    the request's thread, and closed with the response. A class around the
    generator, since closing a generator that never started runs none of it,
    and the slot would stay taken."""

    def __init__(self, names: Sequence[str], since: float):
        self._names = names
        self._since = since
        self._closed = False

    @classmethod
    def open(cls, names: Sequence[str]) -> Stream | None:
        """A stream of the topics `names`, or None at `MAX_STREAMS`."""
        since = HUB.join()
        return None if since is None else cls(names, since)

    def __iter__(self) -> Iterator[str]:
        # The session middleware or the view opened one, and Django closes it
        # only once the response ends. Here every middleware is done with it.
        connections.close_all()
        sent: dict[str, str] = {}
        alive_at = time.monotonic() + stream_limits.ALIVE_SECONDS
        while True:
            left = alive_at - time.monotonic()
            changed = HUB.wait(self._names, sent, self._since, left)
            sent |= changed
            for name, token in changed.items():
                yield f"event: {name}\ndata: {token}\n\n"
            if time.monotonic() >= alive_at:
                alive_at = time.monotonic() + stream_limits.ALIVE_SECONDS
                yield ALIVE

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            HUB.leave()
