"""What bumps the topics of `/events` (#818), sent as the clients send it.

Each site of `SITES` changes what a kiosk shows. Its topic's version moves
with the change, in the change's own transaction, so a rolled-back change
leaves the version as it was. `ui/tests/test_event_stream.py` tests the
stream that reads the versions."""

import json
from contextlib import contextmanager
from datetime import timedelta

import pytest
from django.db import connection, transaction
from django.test import Client
from django.utils import timezone

from accounts.permissions import SESSION_PERMISSIONS, SESSION_ROLE
from awards.tests.factories import AwardFactory
from core.models import RaceSettings, RaceState, SiteState
from core.services import EventReadOnly, lock_race_state, reset_event
from core.tests.factories import EventFactory
from kiosks import topics
from kiosks.models import Kiosk, Scene, Topic
from kiosks.topics import KIOSK, RACE
from legacy_api.tests.conftest import post
from racing.models import HeatLane, TimerStatus
from racing.services import audit
from roster.models import Racer
from ui.tests.race import add_racers, race_setup, run_heat, scheduled

pytestmark = pytest.mark.django_db


def version(event, name: str) -> int:
    return Topic.objects.get(event=event, name=name).version


def timer(client, message: str) -> None:
    response = post(client, f"action=timer-message&message={message}")
    assert response.status_code == 200
    assert b"<failure" not in response.content, response.content


def act(client, body: str) -> None:
    found = json.loads(post(client, f"action={body}").content)
    assert found["outcome"]["code"] == "success", found


@pytest.fixture
def client(event):
    """A client that may do anything, whatever the site."""
    client = Client()
    session = client.session
    session[SESSION_ROLE] = "RaceCoordinator"
    session[SESSION_PERMISSIONS] = -1
    session.save()
    return client


@pytest.fixture
def racing(event, client):
    """The Wolves racing heat 1, on a timer that has staged it, and a kiosk
    named Main."""
    round = scheduled(race_setup(event)["Wolves"])
    timer(client, "HELLO")
    timer(client, "IDENTIFIED&lane_count=4")
    assert TimerStatus.objects.get(event=event).state == TimerStatus.State.STAGING
    Kiosk.objects.create(event=event, address="K1", name="Main", page="kiosks/a.kiosk")
    return round


def scene_id(event, name="Awards") -> int:
    return Scene.objects.get(event=event, name=name).pk


# ----- the sites: each arranges the race and returns the change -----


def scene_apply(client, event, round):
    return lambda: act(client, f"scene.apply&sceneid={scene_id(event)}")


def dashboard_scene(client, event, round):
    def switch():
        response = client.post("/kiosks/scene/", {"scene": scene_id(event)})
        assert response.status_code == 200, response.content

    return switch


def due_scene(client, event, round):
    RaceState.objects.filter(event=event).update(
        playlist_scene_id=scene_id(event),
        playlist_scene_at=timezone.now() - timedelta(seconds=5),
    )

    def poll():
        response = client.get("/action.php?query=poll.kiosk&address=K1")
        page = json.loads(response.content)["kiosk-setting"]["page"]
        assert "award-presentations" in page

    return poll


def kiosk_assign(client, event, round):
    return lambda: act(client, "kiosk.assign&address=K1&page=kiosks/flag.kiosk")


def kiosk_reload(client, event, round):
    return lambda: act(client, "kiosk.reload&address=K1")


def reschedule(client, event, round):
    late = add_racers(event, "Wolves", 1, 199)[0]
    body = f"schedule.reschedule&roundid={round.pk}&racerid={late.pk}"

    def add():
        act(client, body)
        assert HeatLane.objects.filter(round=round, racer=late).exists()

    return add


def heat_select(client, event, round):
    return lambda: act(client, f"heat.select&roundid={round.pk}&heat=2")


def finished(client, event, round):
    def finish():
        timer(client, "FINISHED&lane1=3.1&lane2=3.2&lane3=3.3&lane4=3.4")
        assert RaceState.objects.get(event=event).current_heat == 2

    return finish


def malfunction(client, event, round):
    return lambda: timer(client, "MALFUNCTION&detectable=0&error=Gate+stuck")


def identified(client, event, round):
    """The timer was identified before, so its state stays as it is."""
    act(client, "heat.select&now_racing=0")
    HeatLane.objects.filter(event=event).delete()
    timer(client, "IDENTIFIED&lane_count=4")

    def identify():
        timer(client, "IDENTIFIED&lane_count=3")
        assert RaceSettings.objects.get(event=event).lane_count == 3

    return identify


def manual_result(client, event, round):
    return lambda: act(client, "result.write&lane1=3.1&lane2=3.2&lane3=3.3&lane4=3.4")


def rerun(client, event, round):
    run_heat(event)
    return lambda: act(client, "heat.rerun&heat=last")


def check_in(client, event, round):
    racer = add_racers(event, "Bears", 1, 299, passed=False)[0]

    def passed():
        act(client, f"racer.pass&racer={racer.pk}&value=1")
        assert Racer.objects.get(pk=racer.pk).passed_inspection

    return passed


def award_present(client, event, round):
    award = AwardFactory(event=event, award_type_id=1)
    return lambda: act(client, f"award.present&key=award-{award.pk}&reveal=1")


SITES = [
    (KIOSK, scene_apply),
    (KIOSK, dashboard_scene),
    (KIOSK, due_scene),
    (KIOSK, kiosk_assign),
    (KIOSK, kiosk_reload),
    (KIOSK, reschedule),
    (RACE, heat_select),
    (RACE, finished),
    (RACE, malfunction),
    (RACE, identified),
    (RACE, manual_result),
    (RACE, rerun),
    (RACE, check_in),
    (RACE, award_present),
]
each_site = pytest.mark.parametrize(
    ("topic", "site"), SITES, ids=[f"{t}-{s.__name__}" for t, s in SITES]
)


@each_site
def test_a_committed_change_bumps_its_topic(client, event, racing, topic, site):
    change = site(client, event, racing)
    before = version(event, topic)

    change()

    assert version(event, topic) > before


@each_site
def test_a_change_that_rolls_back_leaves_its_topic(
    client, event, racing, topic, site, monkeypatch
):
    """The audit's own transaction follows the change's (D26) and refuses to
    run inside this test's, so it is left out."""
    monkeypatch.setattr(audit, "write", lambda *args: None)
    change = site(client, event, racing)
    before = version(event, topic)

    with transaction.atomic():
        change()
        assert version(event, topic) > before
        transaction.set_rollback(True)

    assert version(event, topic) == before


# ----- what sends no notice -----


@contextmanager
def topic_writes():
    """The statements on the topic table, reads too: no site needs one."""
    touched = []

    def count(execute, sql, params, many, context):
        if "kiosks_topic" in sql:
            touched.append(sql)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(count):
        yield touched


def test_a_kiosk_s_own_poll_writes_no_topic(client, event, racing):
    with topic_writes() as writes:
        response = client.get("/action.php?query=poll.kiosk&address=K1")

    assert json.loads(response.content)["kiosk-setting"]["name"] == "Main"
    assert writes == []


def test_a_heartbeat_that_changes_nothing_writes_no_topic(client, event, racing):
    with topic_writes() as writes:
        timer(client, "HEARTBEAT&confirmed=1")

    assert writes == []


def test_a_malfunction_sends_a_notice_only_when_its_message_changes(
    client, event, racing
):
    """Each repeat moves the expiry, which no poll shows."""
    timer(client, "MALFUNCTION&detectable=0&error=Gate+stuck")
    with topic_writes() as repeated:
        timer(client, "MALFUNCTION&detectable=0&error=Gate+stuck")
    with topic_writes() as changed:
        timer(client, "MALFUNCTION&detectable=0&error=Gate+broken")

    assert repeated == []
    assert len(changed) == 1


def test_a_malfunction_that_needed_a_reset_is_the_same_trouble(client, event, racing):
    """The timer was in trouble before and is after, and its message is the
    same."""
    TimerStatus.objects.filter(event=event).update(
        malfunction_requires_reset=True, malfunction_message="Gate stuck"
    )
    with topic_writes() as writes:
        timer(client, "MALFUNCTION&detectable=0&error=Gate+stuck")

    assert writes == []


def test_the_end_of_a_malfunction_with_no_message_sends_a_notice(client, event, racing):
    """Only whether an expiry is set tells the rows before and after apart."""
    TimerStatus.objects.filter(event=event).update(
        malfunction_expires_at=timezone.now() - timedelta(seconds=5)
    )
    with topic_writes() as writes:
        timer(client, "HEARTBEAT&confirmed=1")

    assert len(writes) == 1


def test_a_timer_that_comes_back_sends_a_notice(client, event, racing):
    """`time_out` writes the lost contact first, so the new state is compared
    with what the polls have shown since."""
    act(client, "heat.select&now_racing=0")
    timer(client, "HEARTBEAT&confirmed=1")
    connected = TimerStatus.objects.get(event=event)
    TimerStatus.objects.filter(event=event).update(
        last_contact=connected.last_contact - timedelta(seconds=120)
    )
    with topic_writes() as writes:
        timer(client, "HEARTBEAT&confirmed=1")

    assert TimerStatus.objects.get(event=event).state == connected.state
    assert len(writes) == 1


def test_an_identified_with_the_same_lane_count_writes_no_topic(client, event, racing):
    change = identified(client, event, racing)
    change()
    with topic_writes() as writes:
        change()

    assert writes == []


def test_a_write_the_event_refuses_writes_no_topic(event):
    event.read_only = True
    event.save()
    with topic_writes() as writes, pytest.raises(EventReadOnly):
        with transaction.atomic():
            lock_race_state(event.pk)

    assert writes == []


def test_a_finished_of_zeroes_sends_a_notice_as_racing_stops(client, event, racing):
    """`heats.transition` alone sends it: no result is written, and the timer
    stages the heat again."""
    before = TimerStatus.objects.get(event=event).state
    with topic_writes() as writes:
        timer(client, "FINISHED&lane1=0&lane2=0&lane3=0&lane4=0")

    assert not RaceState.objects.get(event=event).racing
    assert TimerStatus.objects.get(event=event).state == before
    assert len(writes) == 1


def test_one_raced_heat_bumps_race_five_times(client, event, racing):
    """STARTED bumps it 1 time, for the timer's state. FINISHED bumps it 4
    times: for the heat, for the timer's state, and for the lock that each
    check of a waiting final takes again."""
    before = version(event, RACE)
    timer(client, "STARTED")
    started = version(event, RACE)
    timer(client, "FINISHED&lane1=3.1&lane2=3.2&lane3=3.3&lane4=3.4")

    assert (started - before, version(event, RACE) - started) == (1, 4)


# ----- the rows and the tokens -----


def test_a_new_event_starts_both_topics(event):
    assert dict(Topic.objects.filter(event=event).values_list("name", "version")) == {
        KIOSK: 1,
        RACE: 1,
    }


def test_the_tokens_are_the_active_event_s():
    first, second = EventFactory(), EventFactory()
    topics.bump(RaceState.objects.get(event=second), KIOSK)
    tokens = topics.current_tokens()

    SiteState.objects.update(active_event=second)

    assert tokens == {KIOSK: f"{first.pk}:1", RACE: f"{first.pk}:1"}
    assert topics.current_tokens() == {KIOSK: f"{second.pk}:2", RACE: f"{second.pk}:1"}


def test_with_no_event_open_there_is_no_token(event):
    SiteState.objects.all().delete()

    assert topics.current_tokens() == {}


def test_the_first_bump_of_an_event_with_no_rows_changes_the_token(event):
    """An event from before the table: its bump makes the row."""
    Topic.objects.filter(event=event).delete()
    before = topics.current_tokens()

    topics.bump(RaceState.objects.get(event=event), RACE)

    after = topics.current_tokens()
    assert before == {KIOSK: f"{event.pk}:0", RACE: f"{event.pk}:0"}
    assert after == {KIOSK: before[KIOSK], RACE: f"{event.pk}:1"}


def test_a_reset_leaves_another_event_s_topics(event):
    other = EventFactory()

    reset_event(event)

    assert (version(other, KIOSK), version(other, RACE)) == (1, 1)
