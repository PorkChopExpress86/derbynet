"""D159: a replay clip gets a pre-roll before RACE_STARTS, and the post-roll
and the longest clip take new defaults (#665). A row that still holds an
old default takes the new one; a value the operator chose stays."""

from django.db import migrations, models

# (field, old default, new default)
NEW_DEFAULTS = (
    ("replay_post_roll_ms", 2000, 1000),
    ("replay_max_clip_ms", 10000, 12000),
)


def to_new_defaults(apps, schema_editor):
    RaceSettings = apps.get_model("core", "RaceSettings")
    for field, old, new in NEW_DEFAULTS:
        RaceSettings.objects.filter(**{field: old}).update(**{field: new})


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0006_track_length_fraction"),
    ]

    operations = [
        migrations.AddField(
            model_name="racesettings",
            name="replay_pre_roll_ms",
            field=models.PositiveIntegerField(default=1000),
        ),
        migrations.AlterField(
            model_name="racesettings",
            name="replay_post_roll_ms",
            field=models.PositiveIntegerField(default=1000),
        ),
        migrations.AlterField(
            model_name="racesettings",
            name="replay_max_clip_ms",
            field=models.PositiveIntegerField(default=12000),
        ),
        migrations.RunPython(to_new_defaults, migrations.RunPython.noop),
    ]
