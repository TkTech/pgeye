from urllib.parse import quote

import django.contrib.postgres.fields
import django.contrib.postgres.indexes
import django.db.models.deletion
from django.apps.registry import Apps
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor


def scope(*parts: str) -> str:
    return "/".join(quote(p, safe="") for p in parts)


def seed_vacuum_ranges(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Initialize vacuum annotations and active workers from retained collector samples."""
    annotations = apps.get_model("collection", "Annotation")
    reads = apps.get_model("ingest", "CollectorRead")
    snapshots = apps.get_model("ingest", "MonitoringSnapshot")
    alias = schema_editor.connection.alias
    databases = (
        reads.objects.using(alias)
        .filter(source="vacuum_progress")
        .values_list("target_id", "database")
    )
    for target_id, db in databases.iterator():
        active = {}
        with schema_editor.connection.cursor() as cur:
            cur.execute(
                """
                WITH samples AS (
                    SELECT *, lag(sampled_at) OVER w AS prev, lag(query_start) OVER w AS prev_query,
                        lag(heap_blks_scanned) OVER w AS scanned,
                        lag(index_vacuum_count) OVER w AS passes
                    FROM collection_vacuumprogresssample WHERE target_id=%s AND database=%s
                    WINDOW w AS (PARTITION BY pid, backend_start, schema, relation
                                 ORDER BY sampled_at)
                ), runs AS (
                    SELECT *, SUM(CASE WHEN prev IS NULL OR sampled_at-prev > interval '60 seconds'
                        OR query_start IS DISTINCT FROM prev_query OR heap_blks_scanned < scanned
                        OR index_vacuum_count < passes
                        THEN 1 ELSE 0 END) OVER w AS run
                    FROM samples WINDOW w AS (PARTITION BY pid, backend_start, schema, relation
                                              ORDER BY sampled_at)
                ) SELECT DISTINCT ON (pid,backend_start,schema,relation,run)
                    pid,backend_start,schema,relation,min(sampled_at) OVER w,sampled_at,
                    query_start,heap_blks_scanned,index_vacuum_count,
                    (SELECT sampled_at FROM ingest_collectorread WHERE target_id=%s
                     AND database=%s AND source='vacuum_progress') AS watermark
                    FROM runs
                    WINDOW w AS (PARTITION BY pid,backend_start,schema,relation,run)
                    ORDER BY pid,backend_start,schema,relation,run,sampled_at DESC
                """,
                [target_id, db, target_id, db],
            )
            for pid, backend, ns, rel, start, last, query, scanned, passes, watermark in cur:
                ongoing = last == watermark
                item = annotations.objects.using(alias).create(
                    target_id=target_id,
                    at=start,
                    end=None if ongoing else last,
                    last_observed_at=last,
                    key=str(pid),
                    kind="vacuum",
                    priority="normal",
                    scopes=[
                        scope("database", db),
                        scope("table", db, ns, rel),
                        scope("maintenance", db, ns, rel),
                    ],
                    payload={"database": db, "schema_name": ns, "relation": rel},
                )
                if ongoing:
                    active[str(pid)] = {
                        "id": item.pk,
                        "identity": [
                            ns,
                            rel,
                            backend.isoformat() if backend else "",
                            query.isoformat() if query else "",
                        ],
                        "scanned": scanned,
                        "passes": passes,
                    }
        if active:
            snapshots.objects.using(alias).create(
                target_id=target_id,
                database=db,
                source="annotation_vacuums",
                sampled_at=watermark,
                data=active,
            )


def clear_vacuum_snapshots(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Discard worker references when the annotation table is removed."""
    snapshots = apps.get_model("ingest", "MonitoringSnapshot")
    snapshots.objects.using(schema_editor.connection.alias).filter(
        source="annotation_vacuums"
    ).delete()


class Migration(migrations.Migration):
    replaces = [
        ("collection", "0003_timeline_events"),
        ("collection", "0004_annotation_store"),
        ("collection", "0005_annotation_range_index"),
        ("collection", "0006_annotation_last_observed_at"),
    ]
    dependencies = [
        ("collection", "0002_table_cursor_frozen_xid_age"),
        ("ingest", "0001_baseline"),
        ("targets", "0001_baseline"),
    ]

    operations = [
        migrations.CreateModel(
            name="Annotation",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("at", models.DateTimeField()),
                ("end", models.DateTimeField(null=True)),
                ("last_observed_at", models.DateTimeField(null=True)),
                ("kind", models.CharField(max_length=100)),
                ("key", models.CharField(max_length=128)),
                ("priority", models.CharField(default="normal", max_length=6)),
                (
                    "scopes",
                    django.contrib.postgres.fields.ArrayField(
                        base_field=models.TextField(), default=list, size=None
                    ),
                ),
                ("payload", models.JSONField(default=dict)),
                (
                    "target",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, to="targets.target"
                    ),
                ),
            ],
        ),
        migrations.AddIndex(
            model_name="annotation",
            index=models.Index(fields=["target", "end"], name="collection__target__38285b_idx"),
        ),
        migrations.AddIndex(
            model_name="annotation",
            index=django.contrib.postgres.indexes.GinIndex(
                fields=["scopes"], name="collection__scopes_dd0ac0_gin"
            ),
        ),
        migrations.AddConstraint(
            model_name="annotation",
            constraint=models.UniqueConstraint(
                fields=("target", "at", "kind", "key"), name="annotation_identity"
            ),
        ),
        migrations.AddConstraint(
            model_name="annotation",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("end__isnull", True), ("end__gte", models.F("at")), _connector="OR"
                ),
                name="annotation_end_order",
            ),
        ),
        migrations.AddConstraint(
            model_name="annotation",
            constraint=models.CheckConstraint(
                condition=models.Q(("priority__in", ("low", "normal", "high"))),
                name="annotation_priority",
            ),
        ),
        migrations.AddIndex(
            model_name="annotation",
            index=models.Index(
                condition=models.Q(
                    ("end__isnull", True), ("end__gt", models.F("at")), _connector="OR"
                ),
                fields=["target", "end"],
                name="annotation_ranges",
            ),
        ),
        migrations.RunPython(seed_vacuum_ranges, clear_vacuum_snapshots),
    ]
