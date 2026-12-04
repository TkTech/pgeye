from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.collection.api.schemas import IoObjectsOut
from tests.seeds import seed_index_usage_delta, seed_table_io_delta

if TYPE_CHECKING:
    from django.test import AsyncClient

    from apps.targets.models import Target


async def _objects(authed_client: AsyncClient, target: Target, **params: str | int) -> IoObjectsOut:
    """Fetch the I/O object breakdown for the selected target."""
    qs = "&".join(f"{k}={v}" for k, v in params.items())
    r = await authed_client.get(f"/api/collection/{target.id}/io/objects?{qs}")
    assert r.status_code == 200
    return IoObjectsOut.model_validate(r.json())


async def test_attributes_reads_to_named_tables_and_indexes(
    authed_client: AsyncClient, target: Target
) -> None:
    """Match measured I/O to the named table and index identities."""
    await sync_to_async(seed_table_io_delta)(
        target, relation="orders", heap_blks_read=5000, heap_blks_hit=1000
    )
    await sync_to_async(seed_index_usage_delta)(
        target, relation="orders", index_name="orders_pkey", idx_blks_read=800, idx_blks_hit=200
    )

    body = await _objects(authed_client, target, minutes=1440)
    objs = {(o.kind, o.relation, o.index_name): o for o in body.objects}

    heap = objs[("table", "orders", "")]
    assert heap.blks_read == 5000
    assert heap.blks_hit == 1000
    idx = objs[("index", "orders", "orders_pkey")]
    assert idx.blks_read == 800

    order = [(o.kind, o.index_name) for o in body.objects]
    assert order.index(("table", "")) < order.index(("index", "orders_pkey"))


async def test_table_object_folds_heap_toast_and_toast_index(
    authed_client: AsyncClient, target: Target
) -> None:
    await sync_to_async(seed_table_io_delta)(
        target,
        relation="docs",
        heap_blks_read=100,
        toast_blks_read=40,
        tidx_blks_read=10,
        heap_blks_hit=1,
        toast_blks_hit=2,
        tidx_blks_hit=3,
    )

    body = await _objects(authed_client, target, minutes=1440)
    row = next(o for o in body.objects if o.relation == "docs")
    assert row.blks_read == 150
    assert row.blks_hit == 6


async def test_does_not_double_count_table_index_reads(
    authed_client: AsyncClient, target: Target
) -> None:
    await sync_to_async(seed_table_io_delta)(
        target, relation="orders", heap_blks_read=1000, idx_blks_read=300
    )
    await sync_to_async(seed_index_usage_delta)(
        target, relation="orders", index_name="orders_pkey", idx_blks_read=300
    )

    body = await _objects(authed_client, target, minutes=1440)
    total = sum(o.blks_read for o in body.objects)
    assert total == 1300  # 1000 heap + 300 index, NOT + another 300


async def test_rolls_partition_children_into_their_parent(
    authed_client: AsyncClient, target: Target
) -> None:
    """Seed I/O on partition leaves and request the parent relation's totals."""
    for chunk, reads in [("events_2026_01", 400), ("events_2026_02", 600)]:
        await sync_to_async(seed_table_io_delta)(
            target,
            relation=chunk,
            schema="_timescaledb_internal",
            parents=("public", "events"),
            heap_blks_read=reads,
        )
        await sync_to_async(seed_index_usage_delta)(
            target,
            relation=chunk,
            index_name=f"{chunk}_ts_idx",
            schema="_timescaledb_internal",
            parents=("public", "events", "events_ts_idx"),
            idx_blks_read=reads // 2,
        )

    body = await _objects(authed_client, target, minutes=1440)
    tables = [o for o in body.objects if o.kind == "table"]
    indexes = [o for o in body.objects if o.kind == "index"]
    assert len(tables) == 1
    assert tables[0].relation == "events"
    assert tables[0].schema_name == "public"
    assert tables[0].blks_read == 1000
    assert len(indexes) == 1
    assert indexes[0].index_name == "events_ts_idx"
    assert indexes[0].blks_read == 500


async def test_fully_cached_objects_are_excluded(
    authed_client: AsyncClient, target: Target
) -> None:
    await sync_to_async(seed_table_io_delta)(
        target, relation="hot", heap_blks_read=0, heap_blks_hit=999999
    )
    await sync_to_async(seed_table_io_delta)(target, relation="cold", heap_blks_read=50)

    body = await _objects(authed_client, target, minutes=1440)
    names = [o.relation for o in body.objects]
    assert "cold" in names
    assert "hot" not in names


async def test_envelope_carries_resolved_block_size(
    authed_client: AsyncClient, target: Target
) -> None:
    from apps.collection.models import ServerSettingsSnapshot

    await sync_to_async(ServerSettingsSnapshot.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        settings=[{"name": "block_size", "value": "16384"}],
    )
    await sync_to_async(seed_table_io_delta)(target, relation="orders", heap_blks_read=10)

    body = await _objects(authed_client, target, minutes=1440)
    assert body.block_size == 16384


async def test_limit_is_clamped(authed_client: AsyncClient, target: Target) -> None:
    """Request an object count beyond the endpoint's supported range."""
    for i in range(5):
        await sync_to_async(seed_table_io_delta)(
            target, relation=f"t{i}", heap_blks_read=(i + 1) * 10
        )

    body = await _objects(authed_client, target, minutes=1440, limit=2)
    assert len(body.objects) == 2
    assert [o.relation for o in body.objects] == ["t4", "t3"]


async def test_window_excludes_older_deltas(authed_client: AsyncClient, target: Target) -> None:
    now = timezone.now()
    await sync_to_async(seed_table_io_delta)(
        target, relation="recent", at=now - dt.timedelta(minutes=30), heap_blks_read=100
    )
    await sync_to_async(seed_table_io_delta)(
        target, relation="ancient", at=now - dt.timedelta(days=20), heap_blks_read=9999
    )

    body = await _objects(authed_client, target, minutes=60)
    names = [o.relation for o in body.objects]
    assert names == ["recent"]
