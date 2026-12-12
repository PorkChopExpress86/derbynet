"""D159's migration (#665): a row at the old replay defaults takes the new
ones, and a value the operator chose stays."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.tests.factories import EventFactory

BEFORE = [("core", "0006_track_length_fraction")]
AFTER = [("core", "0007_replay_pre_roll")]


@pytest.mark.django_db(transaction=True, serialized_rollback=True)
@pytest.mark.parametrize(
    ("stored", "migrated"),
    [
        ((2000, 10000), (1000, 12000)),
        ((2000, 8000), (1000, 8000)),
        ((1500, 10000), (1500, 12000)),
    ],
    ids=["both-defaults", "longest-chosen", "post-roll-chosen"],
)
def test_old_defaults_take_the_new_ones_and_chosen_values_stay(stored, migrated):
    event = EventFactory()
    executor = MigrationExecutor(connection)
    executor.migrate(BEFORE)
    Old = executor.loader.project_state(BEFORE).apps.get_model("core", "RaceSettings")
    Old.objects.filter(event_id=event.pk).update(
        replay_post_roll_ms=stored[0], replay_max_clip_ms=stored[1]
    )

    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(AFTER)
    # The model as 0007 left it, since later migrations add columns the
    # current model reads, which are put back after (#736).
    New = executor.loader.project_state(AFTER).apps.get_model("core", "RaceSettings")
    row = New.objects.get(event_id=event.pk)
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(executor.loader.graph.leaf_nodes())
    assert row.replay_post_roll_ms == migrated[0]
    assert row.replay_max_clip_ms == migrated[1]
    assert row.replay_pre_roll_ms == 1000
