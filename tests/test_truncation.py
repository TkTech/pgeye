from __future__ import annotations

from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async
from django.utils import timezone

if TYPE_CHECKING:
    from django.test import AsyncClient

    from apps.targets.models import Target


async def test_relation_schema_columns_truncated_at_cap(target: Target) -> None:
    """When the proto carries more columns than MAX_COLUMNS_PER_RELATION,
    ingest persists only the cap and records the dropped count."""
    from apps.collection.models import RelationSchemaSnapshot
    from apps.ingest.jobs import (
        MAX_COLUMNS_PER_RELATION,
        _persist_envelope,
    )
    from apps.ingest.proto import pgeye_pb2

    env = pgeye_pb2.IngestEnvelope()
    schema = env.relation_schemas.add()
    schema.database = "pgeye"
    schema.schema = "public"
    schema.relation = "wide"
    schema.sampled_at_unix_micros = int(timezone.now().timestamp() * 1_000_000)
    for i in range(MAX_COLUMNS_PER_RELATION + 50):
        col = schema.columns.add()
        col.ordinal = i
        col.name = f"col_{i}"
        col.data_type = "int4"

    await sync_to_async(_persist_envelope)(target.id, env, timezone.now())

    row = await RelationSchemaSnapshot.objects.aget(
        target=target, database="pgeye", schema="public", relation="wide"
    )
    assert len(row.columns) == MAX_COLUMNS_PER_RELATION
    assert row.columns_truncated == 50
    assert row.indexes_truncated == 0
    assert row.partitions_truncated == 0


async def test_foreign_key_truncation_tracks_the_latest_schema(
    authed_client: AsyncClient, target: Target
) -> None:
    """Replace a truncated foreign-key catalog with a fresh schema snapshot."""
    from apps.collection.models import RelationSchemaSnapshot
    from apps.ingest.jobs import MAX_FOREIGN_KEYS_PER_RELATION, _persist_envelope
    from apps.ingest.proto import pgeye_pb2

    relation = {"database": "app", "schema": "public", "relation": "orders"}
    row = await RelationSchemaSnapshot.objects.acreate(
        target=target, sampled_at=timezone.now(), **relation
    )
    url = f"/api/collection/{target.id}/tables/app/public/orders"
    response = await authed_client.get(url)
    assert response.status_code == 200
    assert response.json()["foreign_keys_truncated"] is None

    for omitted in (1, 0):
        env = pgeye_pb2.IngestEnvelope()
        schema = env.relation_schemas.add(**relation)
        for i in range(MAX_FOREIGN_KEYS_PER_RELATION + omitted):
            schema.foreign_keys.add(name=f"fk_{i}")
        await sync_to_async(_persist_envelope)(target.id, env, timezone.now())

        await row.arefresh_from_db()
        assert len(row.foreign_keys) == MAX_FOREIGN_KEYS_PER_RELATION
        assert row.foreign_keys[-1]["name"] == f"fk_{MAX_FOREIGN_KEYS_PER_RELATION - 1}"
        assert row.foreign_keys_truncated == omitted
        response = await authed_client.get(url)
        assert response.status_code == 200
        assert response.json()["foreign_keys_truncated"] == omitted


async def test_lock_snapshot_entries_truncated_at_cap(target: Target) -> None:
    """Send more lock entries than the allowed snapshot capacity."""
    from apps.collection.models import LockSnapshot
    from apps.ingest.jobs import MAX_LOCK_ENTRIES_PER_SNAPSHOT, _persist_envelope
    from apps.ingest.proto import pgeye_pb2

    env = pgeye_pb2.IngestEnvelope()
    snap = env.locks.add()
    snap.sampled_at_unix_micros = int(timezone.now().timestamp() * 1_000_000)
    for i in range(MAX_LOCK_ENTRIES_PER_SNAPSHOT + 20):
        e = snap.entries.add()
        e.pid = i
        e.locktype = "relation"
        e.mode = "AccessShareLock"
        e.granted = True

    await sync_to_async(_persist_envelope)(target.id, env, timezone.now())

    row = await LockSnapshot.objects.filter(target=target).afirst()
    assert row is not None
    assert len(row.entries) == MAX_LOCK_ENTRIES_PER_SNAPSHOT
    assert row.entries_truncated == 20


async def test_locks_endpoint_surfaces_truncation(
    authed_client: AsyncClient, target: Target
) -> None:
    from apps.collection.models import LockSnapshot

    await sync_to_async(LockSnapshot.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        entries=(
            [{"pid": 1, "locktype": "relation", "mode": "AccessShareLock", "granted": True}] * 5
        ),
        entries_truncated=42,
    )
    r = await authed_client.get(f"/api/collection/{target.id}/locks?minutes=60")
    assert r.status_code == 200
    snaps = r.json()["snapshots"]
    assert len(snaps) == 1
    assert snaps[0]["entries_truncated"] == 42


async def test_locks_endpoint_response_cap(authed_client: AsyncClient, target: Target) -> None:
    from apps.collection.models import LockSnapshot

    big = [
        {"pid": i, "locktype": "relation", "mode": "AccessShareLock", "granted": True}
        for i in range(100)
    ]
    await sync_to_async(LockSnapshot.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        entries=big,
        entries_truncated=0,
    )
    r = await authed_client.get(f"/api/collection/{target.id}/locks")
    assert r.status_code == 200
    snap = r.json()["snapshots"][0]
    assert len(snap["entries"]) == 50
    assert snap["entries_truncated"] == 50


async def test_locks_endpoint_respects_entries_limit_param(
    authed_client: AsyncClient, target: Target
) -> None:
    from apps.collection.models import LockSnapshot

    big = [
        {"pid": i, "locktype": "relation", "mode": "AccessShareLock", "granted": True}
        for i in range(80)
    ]
    await sync_to_async(LockSnapshot.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        entries=big,
        entries_truncated=0,
    )
    r = await authed_client.get(f"/api/collection/{target.id}/locks?entries_limit=10")
    assert r.status_code == 200
    snap = r.json()["snapshots"][0]
    assert len(snap["entries"]) == 10
    assert snap["entries_truncated"] == 70


def test_long_display_labels_do_not_discard_other_telemetry(target: Target) -> None:
    """Include an oversized label alongside valid measurements in the same envelope."""
    from apps.collection.models import BackendActivitySample, DatabaseSample, RelationSchemaSnapshot
    from apps.ingest.jobs import _persist_envelope
    from apps.ingest.proto import pgeye_pb2

    label = "é" * 240
    env = pgeye_pb2.IngestEnvelope()
    env.server_info.server_version = label
    env.server_info.hostname_hint = label
    env.backend_activity.add().backends.add(pid=42, backend_type=label, application_name=label)
    env.databases.add(database="sales")
    env.relation_schemas.add(
        database="sales", schema="public", relation="orders", partition_strategy=label
    )
    _persist_envelope(target.pk, env, timezone.now())
    target.refresh_from_db()
    assert target.server_version == label[:64]
    assert target.hostname_hint == label[:200]
    backend = BackendActivitySample.objects.get(target=target, pid=42)
    assert backend.backend_type == label[:64]
    assert backend.application_name == label[:128]
    assert DatabaseSample.objects.filter(target=target, database="sales").exists()
    assert (
        RelationSchemaSnapshot.objects.get(target=target, relation="orders").partition_strategy
        == label[:16]
    )


def test_statement_dictionary_uses_agents_utf8_byte_cap(target: Target) -> None:
    """Exercise dictionary truncation with multibyte characters at the byte limit."""
    from apps.collection.models import StatementText
    from apps.ingest.jobs import _persist_envelope
    from apps.ingest.proto import pgeye_pb2

    cap = 32 * 1024
    marker = " /* truncated */"
    boundary = "é" * (cap // 2)
    prefix = "x" * (cap - len(marker) - 1)
    env = pgeye_pb2.IngestEnvelope()
    env.statement_dictionary.add(fingerprint=1, normalized_text=boundary)
    env.statement_dictionary.add(fingerprint=2, normalized_text=prefix + "東京" * 10)
    _persist_envelope(target.id, env, timezone.now())
    assert dict(
        StatementText.objects.filter(target=target).values_list("fingerprint", "query_text")
    ) == {
        1: boundary,
        2: prefix + marker,
    }
