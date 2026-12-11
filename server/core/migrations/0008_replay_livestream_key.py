"""The stream key of a camera's RTMP livestream (#736); empty turns it off."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0007_replay_pre_roll"),
    ]

    operations = [
        migrations.AddField(
            model_name="racesettings",
            name="replay_livestream_key",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
    ]
