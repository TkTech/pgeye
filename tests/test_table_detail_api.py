from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from asgiref.sync import sync_to_async
from django.utils import timezone

if TYPE_CHECKING:
    from django.test import AsyncClient

    from apps.collection.models import RelationSchemaSnapshot, TableStateSample
    from apps.targets.models import Target


def _scoped(
    target: Target, relation: str, schema_name: str = "public", database: str = "pgeye"
) -> str:
    """The statements list scoped to one table - what the table detail page's
    related-queries card requests. Same endpoint the Queries page uses."""
    return (
        f"/api/collection/{target.id}/statements?minutes=60"
        f"&database={database}&schema_name={schema_name}&relation={relation}"
    )


async def _seed_schema(
    target: Target, *, relation: str, **fields: object
) -> RelationSchemaSnapshot:
    """Seed the relation definition used by its detail page."""
    from apps.collection.models import RelationSchemaSnapshot

    return await sync_to_async(RelationSchemaSnapshot.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        database="pgeye",
        schema="public",
        relation=relation,
        **fields,
    )


async def _seed_bloat(
    target: Target, *, relation: str, n_live: int, n_dead: int, n_mod: int = 0
) -> TableStateSample:
    from tests.seeds import seed_table_state

    return await sync_to_async(seed_table_state)(
        target,
        relation=relation,
        n_live_tup=n_live,
        n_dead_tup=n_dead,
        n_mod_since_analyze=n_mod,
    )


async def test_table_detail_exposes_vacuum_analyzer_fields(
    authed_client: AsyncClient, target: Target
) -> None:
    """Compare relation detail with the vacuum measurements used by the analyzer."""
    await _seed_schema(
        target,
        relation="users",
        autovacuum_enabled=True,
        autovacuum_vacuum_threshold=100,
        autovacuum_vacuum_scale_factor=0.25,
        autovacuum_analyze_threshold=50,
        autovacuum_analyze_scale_factor=0.1,
        autovacuum_freeze_max_age=200_000_000,
        frozen_xid_age=12_345,
    )
    await _seed_bloat(target, relation="users", n_live=1000, n_dead=10, n_mod=20)

    r = await authed_client.get(f"/api/collection/{target.id}/tables/pgeye/public/users")
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["autovacuum_enabled"] is True
    assert body["autovacuum_vacuum_threshold"] == 100
    assert body["autovacuum_vacuum_scale_factor"] == 0.25
    assert body["autovacuum_analyze_threshold"] == 50
    assert body["autovacuum_analyze_scale_factor"] == 0.1
    assert body["autovacuum_freeze_max_age"] == 200_000_000
    assert body["frozen_xid_age"] == 12_345
    assert body["n_mod_since_analyze"] == 20
    assert body["vacuum_due"] is False
    assert body["analyze_due"] is False
    assert body["in_progress"] is False


async def test_table_detail_and_vacuum_list_use_server_settings(
    authed_client: AsyncClient, target: Target
) -> None:
    """Exercise both views with server-specific autovacuum configuration."""
    from apps.collection.models import ServerSettingsSnapshot

    await ServerSettingsSnapshot.objects.acreate(
        target=target,
        sampled_at=timezone.now(),
        settings=[
            {"name": "autovacuum_vacuum_threshold", "value": "10"},
            {"name": "autovacuum_vacuum_scale_factor", "value": "0.01"},
            {"name": "autovacuum_analyze_threshold", "value": "7"},
            {"name": "autovacuum_analyze_scale_factor", "value": "0.02"},
        ],
    )
    await _seed_schema(target, relation="inherited")
    await _seed_schema(
        target,
        relation="overridden",
        autovacuum_vacuum_threshold=80,
        autovacuum_analyze_scale_factor=0.1,
    )
    for relation in ("inherited", "overridden"):
        await _seed_bloat(target, relation=relation, n_live=1000, n_dead=25, n_mod=30)

    root = f"/api/collection/{target.id}"
    listing = await authed_client.get(f"{root}/vacuum")
    assert listing.status_code == 200
    rows = {row["relation"]: row for row in listing.json()["items"]}
    for relation, due in [("inherited", True), ("overridden", False)]:
        response = await authed_client.get(f"{root}/tables/pgeye/public/{relation}")
        assert response.status_code == 200
        detail = response.json()
        for flag in ("vacuum_due", "analyze_due"):
            assert rows[relation][flag] is due
            assert detail[flag] is due


async def test_explicit_zero_scale_factor_is_honoured(
    authed_client: AsyncClient, target: Target
) -> None:
    """Provide an explicit zero override next to a nonzero cluster default."""
    await _seed_schema(
        target,
        relation="zero",
        autovacuum_vacuum_threshold=10,
        autovacuum_vacuum_scale_factor=0.0,
    )
    await _seed_schema(target, relation="inherited")
    for relation in ("zero", "inherited"):
        await _seed_bloat(target, relation=relation, n_live=1000, n_dead=25)

    root = f"/api/collection/{target.id}"
    rows = {
        row["relation"]: row for row in (await authed_client.get(f"{root}/vacuum")).json()["items"]
    }
    zero = (await authed_client.get(f"{root}/tables/pgeye/public/zero")).json()
    inherited = (await authed_client.get(f"{root}/tables/pgeye/public/inherited")).json()

    assert zero["autovacuum_vacuum_scale_factor"] == 0
    assert zero["effective_vacuum_threshold"] == 10
    assert zero["vacuum_due"] is True
    assert rows["zero"]["vacuum_due"] is True
    assert inherited["autovacuum_vacuum_scale_factor"] is None
    assert rows["inherited"]["autovacuum_vacuum_scale_factor"] is None
    assert inherited["effective_vacuum_threshold"] == 50 + 0.2 * 1000
    assert inherited["vacuum_due"] is False
    assert rows["inherited"]["vacuum_due"] is False


async def test_table_detail_flags_vacuum_due(authed_client: AsyncClient, target: Target) -> None:
    await _seed_schema(
        target,
        relation="bloated",
        autovacuum_enabled=True,
        autovacuum_vacuum_threshold=10,
        autovacuum_vacuum_scale_factor=0.01,
    )
    await _seed_bloat(target, relation="bloated", n_live=1000, n_dead=5000)
    r = await authed_client.get(f"/api/collection/{target.id}/tables/pgeye/public/bloated")
    assert r.status_code == 200
    assert r.json()["vacuum_due"] is True


async def test_table_detail_flags_analyze_due(authed_client: AsyncClient, target: Target) -> None:
    await _seed_schema(
        target,
        relation="stale_stats",
        autovacuum_enabled=True,
        autovacuum_analyze_threshold=10,
        autovacuum_analyze_scale_factor=0.01,
    )
    await _seed_bloat(target, relation="stale_stats", n_live=1000, n_dead=0, n_mod=5000)
    r = await authed_client.get(f"/api/collection/{target.id}/tables/pgeye/public/stale_stats")
    assert r.status_code == 200
    assert r.json()["analyze_due"] is True


async def test_table_detail_in_progress_when_recent_sample(
    authed_client: AsyncClient, target: Target
) -> None:
    from apps.collection.models import VacuumProgressSample

    await _seed_schema(target, relation="busy")
    await _seed_bloat(target, relation="busy", n_live=100, n_dead=0)
    await sync_to_async(VacuumProgressSample.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        pid=4242,
        database="pgeye",
        schema="public",
        relation="busy",
        phase="scanning heap",
    )
    r = await authed_client.get(f"/api/collection/{target.id}/tables/pgeye/public/busy")
    assert r.status_code == 200
    assert r.json()["in_progress"] is True


async def test_table_detail_partition_family_visible_on_child(
    authed_client: AsyncClient, target: Target
) -> None:
    """Viewing a partition child should show the parent's whole family list,
    not an empty ``partitions`` array. This regressed when the proto switched
    from a single ``partition_of`` string to structured fields."""
    partitions = [
        {"schema": "public", "relation": "events_2026w20", "bounds": "FROM (...) TO (...)"},
        {"schema": "public", "relation": "events_2026w21", "bounds": "FROM (...) TO (...)"},
    ]
    await _seed_schema(
        target,
        relation="events",
        is_partitioned=True,
        partition_strategy="range",
        partition_key=["created_at"],
        partitions=partitions,
    )
    await _seed_schema(
        target,
        relation="events_2026w20",
        is_partitioned=False,
        partition_of_schema="public",
        partition_of_relation="events",
        partition_bounds="FROM (...) TO (...)",
    )

    r = await authed_client.get(f"/api/collection/{target.id}/tables/pgeye/public/events_2026w20")
    assert r.status_code == 200
    body = r.json()
    assert body["partition_parent"] is not None
    assert body["partition_parent"]["relation"] == "events"
    assert body["partition_parent"]["strategy"] == "range"
    names = [p["relation"] for p in body["partitions"]]
    assert "events_2026w20" in names
    assert "events_2026w21" in names


async def _seed_related(
    target: Target,
    *,
    fingerprint: int,
    query_text: str,
    schema_name: str,
    relation: str,
    is_write: bool,
    calls: int,
    exec_ms: int,
    database: str = "pgeye",
) -> None:
    """Tie a statement reference and its measured activity to the same relation."""
    from apps.collection.models import StatementTableRef, StatementText
    from tests.seeds import seed_statement_delta

    await sync_to_async(StatementText.objects.create)(
        target=target,
        fingerprint=fingerprint,
        query_text=query_text,
    )
    await sync_to_async(StatementTableRef.objects.create)(
        target=target,
        fingerprint=fingerprint,
        schema_name=schema_name,
        relation=relation,
        is_write=is_write,
    )
    await sync_to_async(seed_statement_delta)(
        target,
        fingerprint=fingerprint,
        database=database,
        calls=calls,
        total_exec_time_ms=exec_ms,
    )


async def test_statements_scoped_to_table_truncates_long_text(
    authed_client: AsyncClient, target: Target
) -> None:
    from apps.collection.api._common import STATEMENT_TEXT_LIST_MAX

    long_text = "SELECT " + ", ".join(f"col_{i}" for i in range(500)) + " FROM orders"
    await _seed_schema(target, relation="orders")
    await _seed_related(
        target,
        fingerprint=9,
        query_text=long_text,
        schema_name="",
        relation="orders",
        is_write=False,
        calls=2,
        exec_ms=5,
    )
    r = await authed_client.get(_scoped(target, "orders"))
    assert r.status_code == 200
    assert r.json()["items"][0]["query_text"] == long_text[:STATEMENT_TEXT_LIST_MAX]


async def test_statements_scoped_to_table_ranks_by_total_time(
    authed_client: AsyncClient, target: Target
) -> None:
    """Order the relation's referenced statements by measured execution time."""
    await _seed_schema(target, relation="orders")
    await _seed_related(
        target,
        fingerprint=1,
        query_text="SELECT * FROM orders",
        schema_name="",
        relation="orders",
        is_write=False,
        calls=10,
        exec_ms=50,
    )
    await _seed_related(
        target,
        fingerprint=2,
        query_text="UPDATE orders SET x = 1",
        schema_name="",
        relation="orders",
        is_write=True,
        calls=5,
        exec_ms=500,
    )
    r = await authed_client.get(_scoped(target, "orders"))
    assert r.status_code == 200
    body = r.json()
    assert body["name_unambiguous"] is True
    fps = [i["fingerprint"] for i in body["items"]]
    assert fps == ["2", "1"]  # by total_exec desc
    assert body["items"][0]["is_write"] is True
    assert body["items"][0]["schema_exact"] is True


async def test_statements_scoped_to_table_sums_per_user_series(
    authed_client: AsyncClient, target: Target
) -> None:
    """Measure the same table-related fingerprint under multiple users."""
    from apps.collection.models import StatementTableRef, StatementText
    from tests.seeds import seed_statement_delta

    await _seed_schema(target, relation="orders")
    await sync_to_async(StatementText.objects.create)(
        target=target, fingerprint=7, query_text="SELECT * FROM orders"
    )
    await sync_to_async(StatementTableRef.objects.create)(
        target=target, fingerprint=7, schema_name="", relation="orders", is_write=False
    )
    now = timezone.now()
    for mins, user, calls, exec_ms in [
        (20, "app_user", 200, 300.0),
        (0, "admin", 10, 200.0),
    ]:
        await sync_to_async(seed_statement_delta)(
            target,
            fingerprint=7,
            database="pgeye",
            username=user,
            at=now - dt.timedelta(minutes=mins),
            calls=calls,
            total_exec_time_ms=exec_ms,
        )

    r = await authed_client.get(_scoped(target, "orders"))
    assert r.status_code == 200
    items = r.json()["items"]
    assert {i["username"] for i in items} == {"app_user", "admin"}
    assert sum(i["calls"] for i in items) == 210


async def test_statements_scoped_to_table_flags_ambiguous_name(
    authed_client: AsyncClient, target: Target
) -> None:
    # Same relation name in two schemas → unqualified refs are ambiguous.
    await _seed_schema(target, relation="audit")
    from apps.collection.models import RelationSchemaSnapshot

    await sync_to_async(RelationSchemaSnapshot.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        database="pgeye",
        schema="billing",
        relation="audit",
    )
    await _seed_related(
        target,
        fingerprint=3,
        query_text="SELECT * FROM audit",
        schema_name="",
        relation="audit",
        is_write=False,
        calls=1,
        exec_ms=10,
    )
    r = await authed_client.get(_scoped(target, "audit"))
    assert r.status_code == 200
    body = r.json()
    assert body["name_unambiguous"] is False
    assert body["items"][0]["schema_exact"] is False


async def test_statements_scoped_to_table_excludes_other_database(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_schema(target, relation="orders")
    await _seed_related(
        target,
        fingerprint=4,
        query_text="SELECT * FROM orders",
        schema_name="",
        relation="orders",
        is_write=False,
        calls=1,
        exec_ms=10,
        database="otherdb",
    )
    r = await authed_client.get(_scoped(target, "orders"))
    assert r.status_code == 200
    assert r.json()["items"] == []


async def test_family_size_series_seeds_then_expires_each_leaf(target: Target) -> None:
    """Start leaf measurements before the window and let them expire at different times."""
    from apps.collection.api.table_detail import _fetch_size_series
    from tests.seeds import seed_relation_size

    now = timezone.now()
    for leaf, hours, size in [("a", 25, 100), ("b", 14, 70), ("a", 4, 100)]:
        await sync_to_async(seed_relation_size)(
            target,
            relation=leaf,
            parents=("public", "family"),
            at=now - dt.timedelta(hours=hours),
            total_bytes=size,
        )
    points = await sync_to_async(_fetch_size_series)(
        str(target.id), "pgeye", "public", "family", now - dt.timedelta(hours=24), now, 3600
    )
    sizes = [point.total_bytes for point in points]
    assert sizes[0] == 100
    assert 70 in sizes
    assert None in sizes
    assert sizes[-1] == 100


async def test_table_detail_reads_state_as_of_a_past_instant(
    authed_client: AsyncClient, target: Target
) -> None:
    """Read an earlier relation snapshot while a newer definition exists."""
    from tests.seeds import seed_relation_size, seed_table_state

    now = timezone.now()
    for hours, size, live in [(3, 100, 10), (0.5, 500, 50)]:
        at = now - dt.timedelta(hours=hours)
        await sync_to_async(seed_relation_size)(target, relation="orders", at=at, total_bytes=size)
        await sync_to_async(seed_table_state)(target, relation="orders", at=at, n_live_tup=live)

    r = await authed_client.get(
        f"/api/collection/{target.id}/tables/pgeye/public/orders",
        {"until": (now - dt.timedelta(hours=2)).isoformat()},
    )
    assert r.status_code == 200, r.content
    body = r.json()
    assert (body["total_bytes"], body["n_live_tup"]) == (100, 10)


async def test_table_detail_lookbacks_end_at_the_as_of_instant(
    authed_client: AsyncClient, target: Target
) -> None:
    """Place related observations past the end of the historical request."""
    from tests.seeds import seed_table_activity, seed_table_state

    now = timezone.now()
    await sync_to_async(seed_table_state)(target, relation="orders", at=now - dt.timedelta(hours=3))
    for hours, updates in [(3, 5), (1, 100)]:
        await sync_to_async(seed_table_activity)(
            target, relation="orders", at=now - dt.timedelta(hours=hours), n_tup_upd=updates
        )

    r = await authed_client.get(
        f"/api/collection/{target.id}/tables/pgeye/public/orders",
        {"until": (now - dt.timedelta(hours=2)).isoformat()},
    )
    assert r.status_code == 200, r.content
    assert r.json()["upd_24h"] == 5


async def test_table_detail_distinguishes_missing_from_empty(
    authed_client: AsyncClient, target: Target
) -> None:
    """Compare a missing relation with a relation whose observed state is empty."""
    from tests.seeds import seed_relation_size

    base = f"/api/collection/{target.id}/tables/pgeye/public"
    assert (await authed_client.get(f"{base}/absent")).status_code == 404
    await sync_to_async(seed_relation_size)(target, relation="size_only", total_bytes=0)
    await _seed_bloat(target, relation="state_only", n_live=0, n_dead=0)
    await _seed_schema(target, relation="schema_only")
    for relation in ("size_only", "state_only", "schema_only"):
        response = await authed_client.get(f"{base}/{relation}")
        assert response.status_code == 200
        assert response.json()["total_bytes"] == 0


@pytest.mark.parametrize(
    ("version", "global_max", "table_max", "trigger"),
    [
        (170000, None, None, 200_000_050),
        (180000, None, None, 100_000_000),
        (180000, "160000000", None, 160_000_000),
        (180000, "-1", None, 200_000_050),
        (180000, "-1", 90_000_000, 90_000_000),
        (180000, "50000000", -1, 200_000_050),
        (180000, None, 0, 0),
    ],
)
async def test_vacuum_max_threshold_across_views(
    authed_client: AsyncClient,
    target: Target,
    version: int,
    global_max: str | None,
    table_max: int | None,
    trigger: int,
) -> None:
    """Compare the maximum effective vacuum threshold across the table and vacuum views."""
    from apps.collection.models import ServerSettingsSnapshot

    target.server_version_num = version
    await target.asave(update_fields=["server_version_num"])
    if global_max is not None:
        await ServerSettingsSnapshot.objects.acreate(
            target=target,
            sampled_at=timezone.now(),
            settings=[{"name": "autovacuum_vacuum_max_threshold", "value": global_max}],
        )
    await _seed_schema(target, relation="large", autovacuum_vacuum_max_threshold=table_max)
    await _seed_bloat(target, relation="large", n_live=1_000_000_000, n_dead=150_000_000)
    root = f"/api/collection/{target.id}"
    detail = (await authed_client.get(f"{root}/tables/pgeye/public/large")).json()
    assert detail["effective_vacuum_threshold"] == trigger
    due = 150_000_000 > trigger
    assert detail["vacuum_due"] is due
    assert (await authed_client.get(f"{root}/vacuum")).json()["items"][0]["vacuum_due"] is due
    assert (await authed_client.get(f"{root}/vacuum/summary")).json()["tables_vacuum_due"] == int(
        due
    )
