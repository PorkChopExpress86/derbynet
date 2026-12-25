"""The two topics of `/events`: how often what the kiosk pages poll for has
changed (ADR-15, #818).

- `kiosk` covers what `poll.kiosk` answers: a kiosk's page, parameters, name
  and pending reload.
- `race` covers what the content polls answer: the roster, the schedule, the
  current heat, results, awards, and the timer's state.

A change bumps its topic's version in its own transaction, so a rolled-back
change leaves no trace and no reader sees the new version before the change.
"""

from django.db.models import F

from core.models import RaceState, SiteState
from kiosks.models import Topic

KIOSK = "kiosk"
RACE = "race"
TOPICS = (KIOSK, RACE)


def create(event) -> None:
    """A new event's rows."""
    Topic.objects.bulk_create(Topic(event=event, name=name) for name in TOPICS)


def bump(state: RaceState, name: str) -> None:
    """Count one change to what the topic `name` covers.

    `state` is the event's `RaceState` row, locked by the caller in the
    change's own transaction. On Postgres every bump then takes that row
    before a topic's, so two changes cannot deadlock, and one transaction at
    a time creates the row that an event from before this table lacks."""
    rows = Topic.objects.filter(event_id=state.event_id, name=name)
    if not rows.update(version=F("version") + 1):
        Topic.objects.create(event_id=state.event_id, name=name)


def current_tokens() -> dict[str, str]:
    """Each topic's token for the active event, empty with no event open.

    A token names the event and the version, so an event switch changes it
    as a bump does. Compare two tokens for inequality, never for order. A
    topic with no row yet is at version 0, which its first bump leaves."""
    event_id = SiteState.objects.values_list("active_event_id", flat=True).first()
    if event_id is None:
        return {}
    versions = dict(
        Topic.objects.filter(event_id=event_id).values_list("name", "version")
    )
    return {name: f"{event_id}:{versions.get(name, 0)}" for name in TOPICS}
