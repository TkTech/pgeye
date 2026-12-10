from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("collection", "0005_extended_statistics")]

    operations = [
        migrations.AddField(
            "relationschemasnapshot",
            "planner_metadata",
            models.JSONField(default=dict, db_default={}, blank=True),
        ),
    ]
