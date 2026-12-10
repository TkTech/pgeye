from django.apps.registry import Apps
from django.db import migrations
from django.db.backends.base.schema import BaseDatabaseSchemaEditor


def convert_catalogs(
    apps: Apps, schema_editor: BaseDatabaseSchemaEditor, *, reverse: bool = False
) -> None:
    evidence = apps.get_model("advisors", "IndexRecommendationEvidence")
    rows = evidence.objects.using(schema_editor.connection.alias).only("catalogs")
    for row in rows.iterator():
        catalogs = []
        for catalog in row.catalogs:
            snapshot = catalog["snapshot"] if reverse else catalog
            old, new = ("schema", "schema_name") if reverse else ("schema_name", "schema")
            for relation in snapshot["relations"]:
                relation[new] = relation.pop(old)
                if parent := relation.get("partition_parent"):
                    parent[new] = parent.pop(old)
            if reverse:
                catalogs.append({**snapshot, "warnings": catalog["warnings"]})
            else:
                warnings = snapshot.pop("warnings", [])
                catalogs.append({"snapshot": snapshot, "warnings": warnings})
        row.catalogs = catalogs
        row.save(update_fields=["catalogs"])


def restore_catalogs(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    convert_catalogs(apps, schema_editor, reverse=True)


class Migration(migrations.Migration):
    dependencies = [("advisors", "0002_index_recommendation_evidence")]
    operations = [migrations.RunPython(convert_catalogs, restore_catalogs)]
