from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("collection", "0003_annotation")]

    operations = [
        migrations.AddField("relationsizecursor", "catalog_tuples", models.FloatField(null=True)),
        migrations.AddField(
            "relationsizecursor", "catalog_pages", models.PositiveBigIntegerField(null=True)
        ),
        migrations.AddField(
            "relationsizecursor", "all_visible_pages", models.PositiveBigIntegerField(null=True)
        ),
    ]
