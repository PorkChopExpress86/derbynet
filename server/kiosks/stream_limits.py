"""The numbers of the `/events` stream (#818).

This module imports nothing, so a script with no Django set up, such as the
Docker image's entrypoint, can read them.
"""

MAX_STREAMS = 48
"""The streams one process holds open; past it, `/events` answers 503. A
threaded server needs more threads than this, or a stream too many hangs
with no reply, and so does every other request; the Docker image checks
`GUNICORN_EVENT_THREADS` against it. #37's load profile has 10 kiosks."""

ALIVE_SECONDS = 4
"""How often each stream says it is alive. Under 5 s with room to spare: a
client that has heard nothing for longer than that lost its connection. It is
also how the server finds a client that left, and it keeps a proxy's read
timeout from ending the stream."""

READ_SECONDS = 0.2
"""How often the reader thread reads the topics' versions."""
