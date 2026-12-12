"""How late a camera's RTMP livestream reaches the replay page (#744)."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0008_replay_livestream_key"),
    ]

    operations = [
        migrations.AddField(
            model_name="racesettings",
            name="replay_livestream_delay_ms",
            field=models.PositiveIntegerField(default=0),
        ),
    ]
