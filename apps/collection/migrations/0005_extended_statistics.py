from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("collection", "0004_planner_relation_sizes")]

    operations = [
        migrations.AddField(
            "relationcolumnstats",
            "extended_statistics",
            models.JSONField(default=list, db_default=[], blank=True),
        ),
        migrations.AddField(
            "relationcolumnstats", "extended_sampled_at", models.DateTimeField(null=True)
        ),
    ]
