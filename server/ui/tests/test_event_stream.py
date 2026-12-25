"""`GET /events` against a threaded live server (#818). The bump sites are in
`kiosks/tests/test_topics.py`.

`server` puts `alive` past the end of every test, so only the reader can wake
a stream, and a notice it does not deliver never comes. `quick_alive` is for
the tests of `alive` itself, and of what finds that a client left. `server`
waits at the end for every stream it opened and for the reader: a reader left
running holds the Postgres test database open."""

import http.client
import itertools
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

import pytest
from django.conf import settings
from django.db import OperationalError, connection, connections, transaction
from django.test import Client, RequestFactory

from core.events import make_active
from core.models import RaceState, SiteState
from core.services import reset_event
from core.tests.factories import EventFactory
from kiosks import services, stream, stream_limits, topics
from kiosks.models import Scene, Topic
from ui.kiosk_pages.events import event_stream
from ui.tests.roles import PASSWORDS

live = pytest.mark.django_db(transaction=True, serialized_rollback=True)

BOTH = "race,kiosk"
WAIT = 30
"""Seconds a test waits for what is not timed, on a busy machine too."""


def readers() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "events-reader"]


def wait_until(true) -> None:
    end = time.monotonic() + WAIT
    while not true():
        assert time.monotonic() < end, "timed out"
        time.sleep(0.02)


class Listener:
    """A client, which reads the stream a block at a time."""

    def __init__(self, url: str, topics: str, method="GET", **headers):
        self._http = http.client.HTTPConnection(urlsplit(url).netloc, timeout=WAIT)
        self._http.request(method, f"/events?topics={topics}", headers=headers)
        self.response = self._http.getresponse()
        self.status = self.response.status

    def next(self) -> dict[str, str]:
        """The next block's fields. A comment's field has no name."""
        lines = iter(lambda: self.response.readline().decode().rstrip("\n"), "")
        return dict(line.split(": ", 1) for line in lines)

    def notice(self) -> str:
        """The next event that names a topic, as `<topic> <token>`."""
        end = time.monotonic() + WAIT
        while (found := self.next())["event"] == "alive":
            assert time.monotonic() < end, "no notice"
        return f"{found['event']} {found['data']}"

    def tokens(self) -> dict[str, str]:
        """A notice of each topic."""
        found = dict(self.notice().split() for _ in topics.TOPICS)
        assert set(found) == set(topics.TOPICS)
        return found

    def close(self) -> None:
        self.response.close()
        self._http.close()


@pytest.fixture
def server(request, monkeypatch):
    """`server(topics)` opens a stream on the live server, with an event
    open."""
    monkeypatch.setattr(stream_limits, "ALIVE_SECONDS", 2 * WAIT)
    url = request.getfixturevalue("live_server").url
    opened = []

    def listen(topics=BOTH, **kwargs) -> Listener:
        opened.append(Listener(url, topics, **kwargs))
        return opened[-1]

    yield listen
    for listener in opened:
        listener.close()
    # A stream finds that its client left when it writes, so each read gives
    # it something to write.
    fresh = itertools.count()
    monkeypatch.setattr(
        topics, "current_tokens", lambda: dict.fromkeys(topics.TOPICS, next(fresh))
    )
    wait_until(lambda: readers() == [])


@pytest.fixture
def quick_alive(server, monkeypatch):
    monkeypatch.setattr(stream_limits, "ALIVE_SECONDS", 0.1)


@pytest.fixture
def reads(monkeypatch):
    """The reader's database connection object, once for each read, added as
    the read begins."""
    current = topics.current_tokens
    seen = []

    def current_tokens():
        seen.append(connections["default"])
        return current()

    monkeypatch.setattr(topics, "current_tokens", current_tokens)
    return seen


def let_it_read(reads) -> None:
    """Return once a read that began after the call has ended."""
    begun = len(reads)
    wait_until(lambda: len(reads) >= begun + 2)


def apply_scene(event, name="Awards") -> None:
    services.choose_scene(event, Scene.objects.get(event=event, name=name))


# ----- notices -----


@live
def test_a_scene_reaches_the_client_within_a_second(event, server):
    """Counted from the commit. The slack is 1 s less the wait for the next
    read: 1 - `READ_SECONDS` = 0.8 s."""
    client = server("kiosk")
    before = client.notice()

    apply_scene(event)
    committed = time.monotonic()
    notice = client.notice()

    assert time.monotonic() - committed < 1
    assert 1 - stream_limits.READ_SECONDS == 0.8
    assert before == f"kiosk {event.pk}:1"
    assert notice == f"kiosk {event.pk}:2"


@live
def test_the_reply_is_an_event_stream_no_proxy_holds_back(event, server):
    response = server().response

    assert response.status == 200
    assert response.headers["Content-Type"] == "text/event-stream"
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["X-Accel-Buffering"] == "no"


@live
def test_a_change_that_rolled_back_sends_nothing(event, server, reads):
    """Neither while its transaction is open nor after: the next notice is
    the later change's."""
    client = server("kiosk")
    client.notice()

    with transaction.atomic():
        apply_scene(event)
        let_it_read(reads)
        transaction.set_rollback(True)
    let_it_read(reads)
    apply_scene(event, "Racing")

    assert client.notice() == f"kiosk {event.pk}:2"


@live
def test_a_client_hears_only_the_topics_it_asked_for(event, server, reads):
    client = server("race")
    client.notice()

    topics.bump(RaceState.objects.get(event=event), topics.KIOSK)
    let_it_read(reads)
    topics.bump(RaceState.objects.get(event=event), topics.RACE)

    assert client.notice() == f"race {event.pk}:2"


@live
def test_a_new_client_starts_from_the_versions_as_it_opened(event, server, monkeypatch):
    """The reader's last answer is older than the change, and is not sent."""
    monkeypatch.setattr(stream_limits, "READ_SECONDS", 1)
    server("kiosk").notice()
    topics.bump(RaceState.objects.get(event=event), topics.KIOSK)

    assert server("kiosk").notice() == f"kiosk {event.pk}:2"


@live
def test_a_second_client_gets_its_tokens_with_no_change(event, server):
    """The reader's next read wakes it. The slack is 2 s less the wait for
    that read: 2 - `READ_SECONDS` = 1.8 s."""
    server().tokens()

    asked = time.monotonic()
    server().tokens()

    assert time.monotonic() - asked < 2
    assert 2 - stream_limits.READ_SECONDS == 1.8


@live
@pytest.mark.parametrize("version", [None, 1, 7], ids=["no row", "first", "seventh"])
def test_a_stream_gets_new_tokens_from_a_reset_and_a_switch(event, server, version):
    Topic.objects.filter(event=event).update(version=version or 1)
    if version is None:
        Topic.objects.filter(event=event).delete()
    client = server()
    before = client.tokens()

    reset_event(event)
    after_reset = client.tokens()
    other = EventFactory()
    with transaction.atomic():
        make_active(other)
    after_switch = client.tokens()

    first = f"{event.pk}:{version or 0}"
    assert before == {"race": first, "kiosk": first}
    for name in topics.TOPICS:
        assert after_reset[name] != before[name]
        assert after_reset[name].startswith(f"{event.pk}:")
        assert after_switch[name] == f"{other.pk}:1"


# ----- the line that keeps a stream open -----


def test_a_stream_says_it_is_alive_at_least_every_5_s():
    assert stream_limits.ALIVE_SECONDS < 5


@live
def test_the_alive_event_comes_with_a_comment(event, server, quick_alive):
    client = server("race")
    client.notice()

    assert client.next() == {"": "alive", "event": "alive", "data": "alive"}


class BusyHub:
    """A hub with a new token at each wait, and the clock those waits move."""

    def __init__(self):
        self.version = 0

    def monotonic(self) -> float:
        return self.version

    def join(self) -> float:
        return self.monotonic()

    def wait(self, names, sent, since, timeout):
        self.version += 1
        return {"race": f"1:{self.version}"}


def test_a_busy_race_does_not_silence_the_alive_event(monkeypatch):
    hub = BusyHub()
    monkeypatch.setattr(stream, "HUB", hub)
    monkeypatch.setattr(stream, "time", hub)
    monkeypatch.setattr(stream_limits, "ALIVE_SECONDS", 2)
    chunks = iter(stream.Stream.open(("race",)))

    race = [f"event: race\ndata: 1:{n}\n\n" for n in range(1, 5)]
    expected = [*race[:2], stream.ALIVE, *race[2:], stream.ALIVE]
    assert [next(chunks) for _ in range(6)] == expected


# ----- who gets a stream -----


@pytest.mark.django_db
@pytest.mark.parametrize("query", ["", "?topics=", "?topics=zzz", "?topics=race,zzz"])
def test_a_name_that_is_no_topic_answers_400(event, query):
    response = Client().get(f"/events{query}")

    assert response.status_code == 400
    assert b"kiosk, race" in response.content


@pytest.mark.django_db
def test_with_no_event_open_it_answers_404():
    SiteState.objects.all().delete()

    assert Client().get("/events?topics=race").status_code == 404


@pytest.mark.django_db
@pytest.mark.parametrize("method", ["get", "head"])
def test_a_server_with_no_threads_answers_204(event, method):
    """Django's test client says `wsgi.multithread` False, as gunicorn's sync
    worker does."""
    response = getattr(Client(), method)(f"/events?topics={BOTH}")

    assert response.status_code == 204
    assert readers() == []


@live
def test_past_the_limit_it_answers_503_until_a_stream_closes(
    event, server, quick_alive, monkeypatch
):
    monkeypatch.setattr(stream_limits, "MAX_STREAMS", 2)
    first = server()
    first.tokens()
    server().tokens()

    refused = server()
    first.close()
    wait_until(lambda: stream.HUB._open == 1)

    assert refused.status == 503
    assert server().status == 200


@live
def test_a_head_answers_and_takes_no_slot(event, server, monkeypatch):
    monkeypatch.setattr(stream_limits, "MAX_STREAMS", 0)

    head = server(method="HEAD")

    assert head.status == 200
    assert head.response.headers["Content-Type"] == "text/event-stream"
    assert head.response.read() == b""
    assert readers() == []


@live
def test_a_reply_that_never_started_gives_its_slot_back(event):
    """The client left before the first line, so nothing iterated it."""
    request = RequestFactory().get("/events?topics=race")
    request.META["wsgi.multithread"] = True

    response = event_stream(request)
    opened = stream.HUB._open
    response.close()
    response.close()

    assert opened == 1
    assert stream.HUB._open == 0
    wait_until(lambda: readers() == [])


# ----- the reader -----


@live
def test_the_reader_ends_with_the_last_stream_and_starts_again(
    event, server, quick_alive, reads
):
    first, second = server(), server()
    first.tokens()
    second.tokens()
    (running,) = readers()
    held = reads[-1].connection
    let_it_read(reads)

    first.close()
    wait_until(lambda: stream.HUB._open == 1)
    apply_scene(event)
    # The writable lock's notice comes with the scene's.
    assert second.tokens()["kiosk"] == f"{event.pk}:2"
    assert reads[-1].connection is held
    second.close()
    running.join(WAIT)

    assert not running.is_alive()
    assert reads[-1].connection is None
    later = server("kiosk")
    later.notice()
    apply_scene(event, "Racing")
    assert later.notice() == f"kiosk {event.pk}:3"
    assert running not in readers()


@live
@pytest.mark.parametrize("close_fails", [False, True])
def test_a_connection_lost_under_the_reader_costs_no_notice(
    event, server, reads, close_fails
):
    """What a Postgres restart leaves: a connection each query fails on, until
    the reader closes it and opens another. A close that fails too does not
    end the reader."""
    client = server("kiosk")
    client.notice()
    failed = []

    def lose(execute, sql, params, many, context):
        if not failed:
            failed.append(sql)
            connection.connection.close()
        return execute(sql, params, many, context)

    close, closes = reads[-1].close, []

    def close_it():
        closes.append(close_fails)
        close()
        if closes == [True]:
            raise OperationalError("the connection is gone")

    reads[-1].close = close_it
    reads[-1].execute_wrappers.append(lose)
    wait_until(lambda: closes)
    apply_scene(event)

    assert client.notice() == f"kiosk {event.pk}:2"
    assert "sitestate" in failed[0]


@live
def test_a_backend_killed_under_the_reader_costs_no_notice(event, server, reads):
    if connection.vendor != "postgresql":
        pytest.skip("SQLite has no backend")
    client = server("kiosk")
    client.notice()
    killed = reads[-1].connection.info.backend_pid

    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_terminate_backend(%s)", [killed])
    apply_scene(event)

    assert client.notice() == f"kiosk {event.pk}:2"
    assert killed not in backends()


@live
def test_a_run_of_failed_reads_is_logged_once(event, server, monkeypatch, caplog):
    current, failures = topics.current_tokens, []

    def fail_three_times():
        if len(failures) < 3:
            failures.append(OperationalError("the database is starting up"))
            raise failures[-1]
        return current()

    client = server("kiosk")
    client.notice()
    monkeypatch.setattr(topics, "current_tokens", fail_three_times)
    wait_until(lambda: len(failures) == 3)
    apply_scene(event)

    assert client.notice() == f"kiosk {event.pk}:2"
    failures.clear()
    wait_until(lambda: len(failures) == 3)
    messages = [r.getMessage() for r in caplog.records if r.name == "kiosks.stream"]
    assert messages == ["events: a read failed; trying again"] * 2


def backends() -> dict[int, str]:
    """The last query of each connection to the test's Postgres database."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pid, query FROM pg_stat_activity WHERE datname = current_database()"
        )
        return dict(cursor.fetchall())


@live
def test_five_streams_hold_one_connection_on_postgres(event, server):
    """The reader's. A view's own ends a moment after its stream begins, so
    the count is waited for."""
    if connection.vendor != "postgresql":
        pytest.skip("SQLite lists no connections")
    coordinator, name = Client(), "RaceCoordinator"
    coordinator.post("/login/", {"name": name, "password": PASSWORDS[name]})
    session = coordinator.cookies[settings.SESSION_COOKIE_NAME]
    before = backends()

    def opened() -> list[str]:
        return [query for pid, query in backends().items() if pid not in before]

    clients = [server(Cookie=f"{settings.SESSION_COOKIE_NAME}={session.value}")]
    clients += [server() for _ in range(4)]
    for client in clients:
        client.tokens()
    wait_until(lambda: len(opened()) == 1)

    (query,) = opened()
    assert "core_sitestate" in query or "kiosks_topic" in query
    assert stream.HUB._open == len(clients) == 5


# ----- the constants -----


def test_a_script_with_no_django_reads_the_limit():
    """The image's entrypoint checks its thread count against it (#819)."""
    found = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from kiosks.stream_limits import MAX_STREAMS;"
            " print(MAX_STREAMS, 'django' in sys.modules)",
        ],
        cwd=settings.BASE_DIR,
        capture_output=True,
        text=True,
        check=True,
    )

    assert found.stdout == f"{stream_limits.MAX_STREAMS} False\n"
