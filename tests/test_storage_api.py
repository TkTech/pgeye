from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async
from django.utils import timezone

if TYPE_CHECKING:
    from django.test import AsyncClient

    from apps.collection.models import DatabaseSizeSnapshot, RelationSizeState
    from apps.targets.models import Target


async def _seed_db_size(
    target: Target, *, database: str, size_bytes: int, ago_seconds: int = 0
) -> DatabaseSizeSnapshot:
    from apps.collection.models import DatabaseSizeSnapshot

    return await sync_to_async(DatabaseSizeSnapshot.objects.create)(
        target=target,
        sampled_at=timezone.now() - dt.timedelta(seconds=ago_seconds),
        database=database,
        size_bytes=size_bytes,
    )


async def _seed_rel_size(
    target: Target,
    *,
    database: str,
    schema: str,
    relation: str,
    total: int,
    ago_seconds: int = 0,
    parent_schema: str = "",
    parent_relation: str = "",
    heap: int | None = None,
    toast: int = 0,
    indexes: int | None = None,
) -> RelationSizeState:
    from tests.seeds import seed_relation_size

    return await sync_to_async(seed_relation_size)(
        target,
        database=database,
        schema=schema,
        relation=relation,
        at=timezone.now() - dt.timedelta(seconds=ago_seconds),
        parents=(parent_schema, parent_relation),
        total_bytes=total,
        heap_bytes=heap if heap is not None else total // 2,
        toast_bytes=toast,
        indexes_bytes=indexes if indexes is not None else total // 2,
    )


async def test_storage_databases_empty(authed_client: AsyncClient, target: Target) -> None:
    r = await authed_client.get(f"/api/collection/{target.id}/storage/databases")
    assert r.status_code == 200
    body = r.json()
    assert body["items"] == []
    assert body["total_bytes"] == 0


async def test_current_family_size_excludes_stale_leaves(
    authed_client: AsyncClient, target: Target
) -> None:
    """Leave stale partition measurements beside fresh family members."""
    common = {"database": "app", "schema": "public"}
    await _seed_rel_size(target, **common, relation="events", total=10)
    family = {**common, "parent_schema": "public", "parent_relation": "events"}
    await _seed_rel_size(target, **family, relation="live_leaf", total=100)
    await _seed_rel_size(target, **family, relation="old_leaf", total=70, ago_seconds=14 * 3600)

    base = f"/api/collection/{target.id}"
    detail = await authed_client.get(f"{base}/tables/app/public/events")
    assert detail.json()["total_bytes"] == 110
    storage = await authed_client.get(f"{base}/storage/databases/app/relations")
    assert [(r["relation"], r["total_bytes"]) for r in storage.json()["items"]] == [("events", 110)]
    assert storage.json()["total_bytes"] == 110


async def test_storage_databases_returns_latest_per_db(
    authed_client: AsyncClient, target: Target
) -> None:
    """Record multiple measurements for each database and inspect the selected sizes."""
    await _seed_db_size(target, database="app", size_bytes=1000, ago_seconds=60)
    await _seed_db_size(target, database="app", size_bytes=2000)
    await _seed_db_size(target, database="billing", size_bytes=500)
    await _seed_rel_size(target, database="app", schema="public", relation="users", total=400)
    await _seed_rel_size(target, database="app", schema="public", relation="orders", total=600)

    r = await authed_client.get(f"/api/collection/{target.id}/storage/databases")
    assert r.status_code == 200
    body = r.json()
    items = {i["database"]: i for i in body["items"]}
    assert items["app"]["size_bytes"] == 2000
    assert items["app"]["relation_count"] == 2
    assert items["billing"]["size_bytes"] == 500
    assert items["billing"]["relation_count"] == 0
    assert body["total_bytes"] == 2500


async def test_storage_databases_respects_7_day_window(
    authed_client: AsyncClient, target: Target
) -> None:
    """The 7-day partition-pruning bound: snapshots older than 7 days
    shouldn't appear in the response."""
    await _seed_db_size(
        target,
        database="ancient",
        size_bytes=1000,
        ago_seconds=int(dt.timedelta(days=10).total_seconds()),
    )
    await _seed_db_size(target, database="fresh", size_bytes=2000)

    r = await authed_client.get(f"/api/collection/{target.id}/storage/databases")
    assert r.status_code == 200
    dbs = [i["database"] for i in r.json()["items"]]
    assert "ancient" not in dbs
    assert "fresh" in dbs


async def test_storage_databases_read_as_of_a_past_instant(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_db_size(target, database="app", size_bytes=1000, ago_seconds=3 * 3600)
    await _seed_db_size(target, database="app", size_bytes=2000)
    rel = {"database": "app", "schema": "public", "total": 400}
    await _seed_rel_size(target, **rel, relation="users", ago_seconds=3 * 3600)
    await _seed_rel_size(target, **rel, relation="orders", ago_seconds=1800)

    r = await authed_client.get(
        f"/api/collection/{target.id}/storage/databases",
        {"until": (timezone.now() - dt.timedelta(hours=2)).isoformat()},
    )
    assert r.status_code == 200, r.content
    (app,) = r.json()["items"]
    assert (app["size_bytes"], app["relation_count"]) == (1000, 1)


async def test_storage_relations_read_sizes_as_of_a_past_instant(
    authed_client: AsyncClient, target: Target
) -> None:
    """Change a relation's size after the requested cutoff."""
    rel = {"database": "app", "schema": "public", "relation": "orders"}
    await _seed_rel_size(target, **rel, total=100, ago_seconds=3 * 3600)
    await _seed_rel_size(target, **rel, total=500, ago_seconds=1800)
    params = {"until": (timezone.now() - dt.timedelta(hours=2)).isoformat()}

    base = f"/api/collection/{target.id}/storage/databases/app"
    listing = await authed_client.get(f"{base}/relations", params)
    assert listing.status_code == 200, listing.content
    assert [(r["relation"], r["total_bytes"]) for r in listing.json()["items"]] == [("orders", 100)]
    assert listing.json()["total_bytes"] == 100
    detail = await authed_client.get(f"{base}/public/orders", params)
    assert detail.status_code == 200, detail.content
    assert detail.json()["heap_bytes"] == 50


async def test_storage_relations_for_database(authed_client: AsyncClient, target: Target) -> None:
    """Request relation sizes with multiple databases present."""
    await _seed_rel_size(
        target,
        database="app",
        schema="public",
        relation="users",
        total=10_000,
        heap=6_000,
        indexes=4_000,
    )
    await _seed_rel_size(
        target,
        database="app",
        schema="public",
        relation="orders",
        total=20_000,
        heap=15_000,
        indexes=5_000,
    )
    await _seed_rel_size(
        target,
        database="other",
        schema="public",
        relation="should_not_appear",
        total=99,
    )

    r = await authed_client.get(f"/api/collection/{target.id}/storage/databases/app/relations")
    assert r.status_code == 200
    body = r.json()
    names = [i["relation"] for i in body["items"]]
    assert "users" in names
    assert "orders" in names
    assert "should_not_appear" not in names


async def test_storage_pagination_pins_sizes_and_treats_search_literally(
    authed_client: AsyncClient, target: Target
) -> None:
    """Mutate sizes between pages and search for characters with SQL pattern semantics."""
    from apps.api.pagination import encode_cursor

    url = f"/api/collection/{target.id}/storage/databases/app/relations"
    opts = {"database": "app", "schema": "public"}
    for name, size in [("item_a", 30), ("item_b", 20), ("itemXc", 10)]:
        await _seed_rel_size(target, **opts, relation=name, total=size, ago_seconds=120)
    first = (await authed_client.get(url, {"limit": 1, "q": "item_"})).json()
    assert [r["relation"] for r in first["items"]] == ["item_a"]
    await _seed_rel_size(target, **opts, relation="item_b", total=100)
    second = (await authed_client.get(url, {"q": "item_", "cursor": first["next_cursor"]})).json()
    assert [(r["relation"], r["total_bytes"]) for r in second["items"]] == [("item_b", 20)]
    bad_values: tuple[list[object], dict[str, object], bool, str, float] = (
        [],
        {},
        True,
        "abc",
        float("nan"),
    )
    for bad in bad_values:
        response = await authed_client.get(url, {"cursor": encode_cursor(bad, "key")})
        assert response.status_code == 400
    response = await authed_client.get(url, {"sort": "relation", "cursor": encode_cursor(1, "key")})
    assert response.status_code == 400
