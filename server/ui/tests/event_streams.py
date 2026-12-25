"""Ending the `/events` streams a test opened on the live server (#818,
#820). The server finds that a client left only when it writes to its stream,
up to two `ALIVE_SECONDS` later, and until then the reader thread reads the
database, past the end of the test."""

import itertools
import threading
import time

import pytest

from kiosks import topics

WAIT = 30
"""Seconds a test waits for what is not timed, on a busy machine too."""


def readers() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "events-reader"]


def wait_until(true) -> None:
    end = time.monotonic() + WAIT
    while not true():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


def end_streams() -> None:
    """Return once every stream whose client left has ended, and the reader
    with the last of them. Each read gives the streams something to write."""
    fresh = itertools.count()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            topics,
            "current_tokens",
            lambda: dict.fromkeys(topics.TOPICS, next(fresh)),
        )
        wait_until(lambda: readers() == [])
