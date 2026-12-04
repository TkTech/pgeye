from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.advisors.rules.indexes import CatalogIndex
from apps.collection.api.schemas import IndexInsightRow

if TYPE_CHECKING:
    from django.test import AsyncClient

    from apps.collection.models import IndexIdentity, IndexSizeState, IndexUsageDelta
    from apps.targets.models import Target


async def _seed_index_size(
    target: Target,
    *,
    relation: str,
    index_name: str,
    size_bytes: int,
    parent_schema: str = "",
    parent_relation: str = "",
    parent_index_name: str = "",
    **flags: object,
) -> IndexSizeState:
    from tests.seeds import seed_index_size_state

    return await sync_to_async(seed_index_size_state)(
        target,
        relation=relation,
        index_name=index_name,
        parents=(parent_schema, parent_relation, parent_index_name),
        size_bytes=size_bytes,
        is_unique=flags.get("is_unique", False),
        is_primary=flags.get("is_primary", False),
        is_valid=flags.get("is_valid", True),
    )


async def _seed_index_usage(
    target: Target,
    *,
    relation: str,
    index_name: str,
    idx_scan: int,
    parent_schema: str = "",
    parent_relation: str = "",
    parent_index_name: str = "",
) -> IndexIdentity | IndexUsageDelta:
    """One delta row carrying the whole scan increment for the window -
    increments are computed at ingest."""
    from tests.seeds import seed_index_identity, seed_index_usage_delta, seed_index_usage_history

    identity = await sync_to_async(seed_index_identity)(
        target,
        relation=relation,
        index_name=index_name,
        parents=(parent_schema, parent_relation, parent_index_name),
    )
    await sync_to_async(seed_index_usage_history)(identity, timezone.now())
    if idx_scan == 0:
        return identity
    return await sync_to_async(seed_index_usage_delta)(
        target,
        relation=relation,
        index_name=index_name,
        parents=(parent_schema, parent_relation, parent_index_name),
        idx_scan=idx_scan,
    )


async def _seed_partitioned_index(target: Target) -> None:
    """A partitioned 'events' table with a non-unique index. Postgres charges
    scans to the leaf partition indexes, so the parent index's own idx_scan
    stays 0 while the leaves accumulate 300 + 700 = 1000 scans and 4096 + 8192
    = 12288 bytes."""
    await _seed_index_size(target, relation="events", index_name="events_ts_idx", size_bytes=0)
    await _seed_index_usage(target, relation="events", index_name="events_ts_idx", idx_scan=0)
    for part, size, scans in [("events_2026_01", 4096, 300), ("events_2026_02", 8192, 700)]:
        await _seed_index_size(
            target,
            relation=part,
            index_name=f"{part}_ts_idx",
            size_bytes=size,
            parent_schema="public",
            parent_relation="events",
            parent_index_name="events_ts_idx",
        )
        await _seed_index_usage(
            target,
            relation=part,
            index_name=f"{part}_ts_idx",
            idx_scan=scans,
            parent_schema="public",
            parent_relation="events",
            parent_index_name="events_ts_idx",
        )


async def test_indexes_reports_per_index_scans(authed_client: AsyncClient, target: Target) -> None:
    await _seed_index_size(
        target,
        relation="users",
        index_name="users_pkey",
        size_bytes=8192,
        is_unique=True,
        is_primary=True,
    )
    await _seed_index_size(target, relation="users", index_name="users_email_idx", size_bytes=4096)
    await _seed_index_usage(target, relation="users", index_name="users_pkey", idx_scan=100)
    await _seed_index_usage(target, relation="users", index_name="users_email_idx", idx_scan=0)

    r = await authed_client.get(f"/api/collection/{target.id}/indexes")
    assert r.status_code == 200
    rows = {i["index_name"]: i for i in r.json()["items"]}
    assert rows["users_pkey"]["idx_scan"] == 100
    assert rows["users_email_idx"]["idx_scan"] == 0


async def test_indexes_unused_filter_excludes_pk_and_unique(
    authed_client: AsyncClient, target: Target
) -> None:
    """Keep primary and unique indexes out of the unused-index candidates."""
    await _seed_index_size(
        target,
        relation="orders",
        index_name="orders_pkey",
        size_bytes=8192,
        is_unique=True,
        is_primary=True,
    )
    await _seed_index_size(
        target,
        relation="orders",
        index_name="orders_email_uniq",
        size_bytes=4096,
        is_unique=True,
    )
    await _seed_index_size(
        target,
        relation="orders",
        index_name="orders_status_idx",
        size_bytes=4096,
    )
    await _seed_index_usage(target, relation="orders", index_name="orders_pkey", idx_scan=0)
    await _seed_index_usage(target, relation="orders", index_name="orders_email_uniq", idx_scan=0)
    await _seed_index_usage(target, relation="orders", index_name="orders_status_idx", idx_scan=0)

    r = await authed_client.get(f"/api/collection/{target.id}/indexes?unused=true")
    assert r.status_code == 200
    names = [i["index_name"] for i in r.json()["items"]]
    assert "orders_status_idx" in names
    assert "orders_pkey" not in names
    assert "orders_email_uniq" not in names


async def test_indexes_rolls_partition_leaf_scans_into_parent(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_partitioned_index(target)
    r = await authed_client.get(f"/api/collection/{target.id}/indexes")
    assert r.status_code == 200
    rows = {i["index_name"]: i for i in r.json()["items"]}
    assert "events_ts_idx" in rows
    assert "events_2026_01_ts_idx" not in rows
    assert "events_2026_02_ts_idx" not in rows
    assert rows["events_ts_idx"]["idx_scan"] == 1000
    assert rows["events_ts_idx"]["size_bytes"] == 12288


async def test_indexes_unused_filter_spares_used_partition_parent(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_partitioned_index(target)
    await _seed_index_size(
        target, relation="widgets", index_name="widgets_cold_idx", size_bytes=4096
    )
    await _seed_index_usage(target, relation="widgets", index_name="widgets_cold_idx", idx_scan=0)

    r = await authed_client.get(f"/api/collection/{target.id}/indexes?unused=true")
    assert r.status_code == 200
    names = [i["index_name"] for i in r.json()["items"]]
    assert "widgets_cold_idx" in names  # real dead index still flagged
    assert "events_ts_idx" not in names  # used partition parent spared
    assert "events_2026_01_ts_idx" not in names  # leaves never listed in rolled view


async def test_indexes_expanded_shows_leaves_not_the_parent(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_partitioned_index(target)
    r = await authed_client.get(f"/api/collection/{target.id}/indexes?expanded=true")
    assert r.status_code == 200
    rows = {i["index_name"]: i for i in r.json()["items"]}
    assert rows["events_2026_01_ts_idx"]["idx_scan"] == 300
    assert rows["events_2026_02_ts_idx"]["idx_scan"] == 700
    assert "events_ts_idx" not in rows


async def test_expanded_unused_never_lists_the_partition_parent(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_partitioned_index(target)
    r = await authed_client.get(f"/api/collection/{target.id}/indexes?expanded=true&unused=true")
    assert r.status_code == 200
    assert [i["index_name"] for i in r.json()["items"]] == []


async def test_indexes_invalid_filter(authed_client: AsyncClient, target: Target) -> None:
    await _seed_index_size(target, relation="t", index_name="bad", size_bytes=1024, is_valid=False)
    await _seed_index_size(target, relation="t", index_name="good", size_bytes=2048, is_valid=True)
    r = await authed_client.get(f"/api/collection/{target.id}/indexes?invalid=true")
    assert r.status_code == 200
    names = [i["index_name"] for i in r.json()["items"]]
    assert names == ["bad"]


async def test_index_detail_endpoint(authed_client: AsyncClient, target: Target) -> None:
    """The index detail page pulls latest size + 7d usage rollup + parent
    schema for the catalog metadata. Confirm it stitches all three sources."""
    from apps.collection.models import RelationSchemaSnapshot

    await _seed_index_size(
        target,
        relation="users",
        index_name="users_email_idx",
        size_bytes=4096,
    )
    await _seed_index_usage(
        target,
        relation="users",
        index_name="users_email_idx",
        idx_scan=100,
    )
    await sync_to_async(RelationSchemaSnapshot.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        database="pgeye",
        schema="public",
        relation="users",
        indexes=[
            {
                "index_name": "users_email_idx",
                "definition": "CREATE INDEX users_email_idx ON users (email)",
                "is_unique": False,
                "is_primary": False,
                "is_valid": True,
                "method": "btree",
                "columns": ["email"],
            }
        ],
    )
    r = await authed_client.get(
        f"/api/collection/{target.id}/indexes/pgeye/public/users/users_email_idx"
    )
    assert r.status_code == 200
    body = r.json()
    assert body["index_name"] == "users_email_idx"
    assert body["method"] == "btree"
    assert body["columns"] == ["email"]
    assert body["size_bytes"] == 4096
    assert body["idx_scan_7d"] == 100
    assert body["parent_exists"] is True


async def test_index_detail_missing_parent_still_returns(
    authed_client: AsyncClient, target: Target
) -> None:
    """Even without a RelationSchemaSnapshot, latest size + usage should
    surface, with parent_exists=False to flag the orphaned state."""
    await _seed_index_size(target, relation="orphan", index_name="orphan_idx", size_bytes=512)
    r = await authed_client.get(
        f"/api/collection/{target.id}/indexes/pgeye/public/orphan/orphan_idx"
    )
    assert r.status_code == 200
    body = r.json()
    assert body["parent_exists"] is False
    assert body["size_bytes"] == 512


async def test_index_usage_series(authed_client: AsyncClient, target: Target) -> None:
    await _seed_index_usage(
        target,
        relation="orders",
        index_name="orders_pkey",
        idx_scan=50,
    )
    r = await authed_client.get(
        f"/api/collection/{target.id}/indexes/pgeye/public/orders/orders_pkey/usage?minutes=60"
    )
    assert r.status_code == 200
    points = r.json()["points"]
    real = [p["idx_scan"] for p in points if p["idx_scan"] is not None]
    assert real == [50]


async def test_unused_filter_ignores_invalid_indexes(
    authed_client: AsyncClient, target: Target
) -> None:
    """The page and the advisor rule share one predicate.

    They used to differ: the API omitted ``AND is_valid``, so an invalid index
    showed up as unused here but never in the advisor.
    """
    await _seed_index_size(
        target, relation="t", index_name="idx_broken", size_bytes=1024, is_valid=False
    )
    await _seed_index_usage(target, relation="t", index_name="idx_broken", idx_scan=0)

    resp = await authed_client.get(f"/api/collection/{target.id}/indexes?unused=true")

    names = [i["index_name"] for i in resp.json()["items"]]
    assert "idx_broken" not in names


async def test_unused_filter_widens_a_narrow_window(
    authed_client: AsyncClient, target: Target
) -> None:
    """A 24h window cannot support an "unused" claim, so the server widens it.

    Measured on a real server, asking over an hour reported 347 unused where a
    day reported 267 - and the badge invites a DROP.
    """
    from apps.collection.api._common import UNUSED_MIN_WINDOW_MINUTES

    resp = await authed_client.get(f"/api/collection/{target.id}/indexes?unused=true&minutes=60")

    assert resp.status_code == 200
    body = resp.json()
    since = dt.datetime.fromisoformat(body["since"].replace("Z", "+00:00"))
    span_minutes = (timezone.now() - since).total_seconds() / 60
    assert span_minutes >= UNUSED_MIN_WINDOW_MINUTES * 0.95


async def test_narrow_window_still_allowed_without_the_unused_filter(
    authed_client: AsyncClient, target: Target
) -> None:
    """Only the unused claim needs the floor; plain browsing keeps its window."""
    resp = await authed_client.get(f"/api/collection/{target.id}/indexes?minutes=60")

    body = resp.json()
    since = dt.datetime.fromisoformat(body["since"].replace("Z", "+00:00"))
    span_minutes = (timezone.now() - since).total_seconds() / 60
    assert span_minutes < 120


def test_predicate_is_shared_between_the_page_and_the_rule() -> None:
    from apps.advisors.rules._helpers import UNUSED_INDEX_PREDICATE as rule_predicate
    from apps.collection.api._common import UNUSED_INDEX_PREDICATE as api_predicate

    assert rule_predicate is api_predicate
    assert "is_valid" in api_predicate


async def _usage_at(
    target: Target,
    *,
    relation: str,
    index_name: str,
    when: dt.datetime,
    idx_scan: int,
    parents: tuple[str, str, str] = ("", "", ""),
) -> IndexUsageDelta:
    from tests.seeds import seed_index_usage_delta

    return await sync_to_async(seed_index_usage_delta)(
        target,
        relation=relation,
        index_name=index_name,
        at=when,
        parents=parents,
        idx_scan=idx_scan,
    )


async def test_index_usage_series_counts_only_in_window_deltas(
    authed_client: AsyncClient, target: Target
) -> None:
    now = timezone.now()
    await _usage_at(
        target, relation="t", index_name="t_idx", when=now - dt.timedelta(minutes=62), idx_scan=25
    )
    await _usage_at(
        target, relation="t", index_name="t_idx", when=now - dt.timedelta(minutes=50), idx_scan=30
    )
    await _usage_at(
        target, relation="t", index_name="t_idx", when=now - dt.timedelta(minutes=20), idx_scan=70
    )

    r = await authed_client.get(
        f"/api/collection/{target.id}/indexes/pgeye/public/t/t_idx/usage?minutes=60"
    )
    assert r.status_code == 200
    total = sum(p["idx_scan"] for p in r.json()["points"] if p["idx_scan"] is not None)
    assert total == 100


async def _seed_index_size_at(
    target: Target,
    *,
    relation: str,
    index_name: str,
    size_bytes: int,
    when: dt.datetime,
    **parent: str,
) -> IndexSizeState:
    from tests.seeds import seed_index_size_state

    return await sync_to_async(seed_index_size_state)(
        target,
        relation=relation,
        index_name=index_name,
        at=when,
        parents=(
            parent.get("parent_schema", ""),
            parent.get("parent_relation", ""),
            parent.get("parent_index_name", ""),
        ),
        size_bytes=size_bytes,
    )


async def test_index_row_carries_a_size_sparkline(
    authed_client: AsyncClient, target: Target
) -> None:
    """Check the index size history attached to a paginated row."""
    now = timezone.now()
    for hours_ago, size in [(3, 1000), (2, 2000), (1, 3000)]:
        await _seed_index_size_at(
            target,
            relation="widgets",
            index_name="widgets_ts_idx",
            size_bytes=size,
            when=now - dt.timedelta(hours=hours_ago),
        )
    await _seed_index_usage(target, relation="widgets", index_name="widgets_ts_idx", idx_scan=5)

    r = await authed_client.get(f"/api/collection/{target.id}/indexes?minutes=1440")
    assert r.status_code == 200
    row = next(i for i in r.json()["items"] if i["index_name"] == "widgets_ts_idx")
    hist = row["size_history"]
    assert hist == sorted(hist)
    assert [v for i, v in enumerate(hist) if i == 0 or v != hist[i - 1]] == [1000, 2000, 3000]


async def test_size_sparkline_sums_partition_leaves_into_the_parent(
    authed_client: AsyncClient, target: Target
) -> None:
    """Give partition indexes separate size histories and read their parent sparkline."""
    now = timezone.now()
    await _seed_index_usage(target, relation="events", index_name="events_ts_idx", idx_scan=0)
    for hours_ago, jan, feb in [(3, 100, 200), (2, 300, 400)]:
        when = now - dt.timedelta(hours=hours_ago)
        await _seed_index_size_at(
            target, relation="events", index_name="events_ts_idx", size_bytes=0, when=when
        )
        for part, size in [("events_2026_01", jan), ("events_2026_02", feb)]:
            await _seed_index_size_at(
                target,
                relation=part,
                index_name=f"{part}_ts_idx",
                size_bytes=size,
                when=when,
                parent_schema="public",
                parent_relation="events",
                parent_index_name="events_ts_idx",
            )

    r = await authed_client.get(f"/api/collection/{target.id}/indexes?minutes=1440")
    assert r.status_code == 200
    row = next(i for i in r.json()["items"] if i["index_name"] == "events_ts_idx")
    hist = row["size_history"]
    assert hist == sorted(hist)
    assert [v for i, v in enumerate(hist) if i == 0 or v != hist[i - 1]] == [300, 700]


async def test_size_sparkline_is_empty_outside_the_window(
    authed_client: AsyncClient, target: Target
) -> None:
    now = timezone.now()
    await _seed_index_size_at(
        target,
        relation="widgets",
        index_name="widgets_old_idx",
        size_bytes=9999,
        when=now - dt.timedelta(days=20),
    )
    await _seed_index_size(target, relation="widgets", index_name="widgets_old_idx", size_bytes=1)

    r = await authed_client.get(f"/api/collection/{target.id}/indexes?minutes=60")
    assert r.status_code == 200
    row = next(i for i in r.json()["items"] if i["index_name"] == "widgets_old_idx")
    assert 9999 not in row["size_history"]


async def test_index_usage_series_carries_size(authed_client: AsyncClient, target: Target) -> None:
    """Pair index usage with the size observed for the same bucket."""
    now = timezone.now()
    await _seed_index_usage(target, relation="events", index_name="events_ts_idx", idx_scan=0)
    for minutes_ago, jan, feb in [(90, 100, 200), (30, 300, 400)]:
        when = now - dt.timedelta(minutes=minutes_ago)
        await _seed_index_size_at(
            target, relation="events", index_name="events_ts_idx", size_bytes=0, when=when
        )
        for part, size in [("events_2026_01", jan), ("events_2026_02", feb)]:
            await _seed_index_size_at(
                target,
                relation=part,
                index_name=f"{part}_ts_idx",
                size_bytes=size,
                when=when,
                parent_schema="public",
                parent_relation="events",
                parent_index_name="events_ts_idx",
            )

    r = await authed_client.get(
        f"/api/collection/{target.id}/indexes/pgeye/public/events/events_ts_idx"
        "/usage?minutes=180&bucket_seconds=600"
    )
    assert r.status_code == 200
    sizes = [p["size_bytes"] for p in r.json()["points"] if p["size_bytes"] is not None]
    assert sizes == sorted(sizes)
    assert [v for i, v in enumerate(sizes) if i == 0 or v != sizes[i - 1]] == [300, 700]


async def test_index_usage_series_leaves_size_null_in_empty_buckets(
    authed_client: AsyncClient, target: Target
) -> None:
    # A NULL gap must stay NULL: charting 0 would read as "the index vanished".
    now = timezone.now()
    await _seed_index_usage(target, relation="widgets", index_name="widgets_ts_idx", idx_scan=1)
    await _seed_index_size_at(
        target,
        relation="widgets",
        index_name="widgets_ts_idx",
        size_bytes=4096,
        when=now - dt.timedelta(minutes=10),
    )

    r = await authed_client.get(
        f"/api/collection/{target.id}/indexes/pgeye/public/widgets/widgets_ts_idx"
        "/usage?minutes=180&bucket_seconds=600"
    )
    assert r.status_code == 200
    points = r.json()["points"]
    assert any(p["size_bytes"] is None for p in points)
    assert any(p["size_bytes"] == 4096 for p in points)


async def test_index_summary_tiles(authed_client: AsyncClient, target: Target) -> None:
    """Compare the index summary with known usage and size samples."""
    await _seed_index_size(target, relation="widgets", index_name="widgets_hot_idx", size_bytes=100)
    await _seed_index_usage(target, relation="widgets", index_name="widgets_hot_idx", idx_scan=50)
    await _seed_index_size(
        target, relation="widgets", index_name="widgets_dead_idx", size_bytes=700
    )
    await _seed_index_usage(target, relation="widgets", index_name="widgets_dead_idx", idx_scan=0)
    await _seed_index_size(
        target, relation="widgets", index_name="widgets_bad_idx", size_bytes=5, is_valid=False
    )
    await _seed_index_usage(target, relation="widgets", index_name="widgets_bad_idx", idx_scan=0)

    r = await authed_client.get(f"/api/collection/{target.id}/indexes/summary")
    assert r.status_code == 200
    body = r.json()
    assert body["indexes_total"] == 3
    assert body["index_bytes"] == 805
    assert body["unused_count"] == 1
    assert body["unused_bytes"] == 700
    assert body["invalid_count"] == 1
    assert body["unused_window_minutes"] == 7 * 24 * 60


async def test_index_summary_counts_a_partition_family_once(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_partitioned_index(target)
    r = await authed_client.get(f"/api/collection/{target.id}/indexes/summary")
    assert r.status_code == 200
    body = r.json()
    assert body["indexes_total"] == 1
    assert body["index_bytes"] == 12288
    assert body["unused_count"] == 0


async def test_index_row_reports_block_hit_and_read(
    authed_client: AsyncClient, target: Target
) -> None:
    from tests.seeds import seed_index_usage_delta

    await _seed_index_size(target, relation="widgets", index_name="widgets_ts_idx", size_bytes=4096)
    await sync_to_async(seed_index_usage_delta)(
        target,
        relation="widgets",
        index_name="widgets_ts_idx",
        idx_scan=10,
        idx_blks_read=25,
        idx_blks_hit=75,
    )

    r = await authed_client.get(f"/api/collection/{target.id}/indexes?minutes=1440")
    assert r.status_code == 200
    row = next(i for i in r.json()["items"] if i["index_name"] == "widgets_ts_idx")
    assert row["idx_blks_read"] == 25
    assert row["idx_blks_hit"] == 75


async def test_block_counters_roll_up_partition_leaves(
    authed_client: AsyncClient, target: Target
) -> None:
    """Aggregate partition block reads and hits onto their parent index."""
    from tests.seeds import seed_index_usage_delta

    await _seed_index_size(target, relation="events", index_name="events_ts_idx", size_bytes=0)
    for part, hit in [("events_2026_01", 30), ("events_2026_02", 70)]:
        await _seed_index_size(
            target,
            relation=part,
            index_name=f"{part}_ts_idx",
            size_bytes=1,
            parent_schema="public",
            parent_relation="events",
            parent_index_name="events_ts_idx",
        )
        await sync_to_async(seed_index_usage_delta)(
            target,
            relation=part,
            index_name=f"{part}_ts_idx",
            parents=("public", "events", "events_ts_idx"),
            idx_scan=hit,
            idx_blks_hit=hit,
        )

    r = await authed_client.get(f"/api/collection/{target.id}/indexes?minutes=1440")
    assert r.status_code == 200
    row = next(i for i in r.json()["items"] if i["index_name"] == "events_ts_idx")
    assert row["idx_blks_hit"] == 100


def test_resolve_block_size_reads_the_snapshot(db: None, target: Target) -> None:
    """Use the server setting to interpret block counts on a nondefault block size."""
    from apps.collection.api._common import DEFAULT_BLOCK_SIZE, resolve_block_size
    from apps.collection.models import ServerSettingsSnapshot

    assert resolve_block_size(str(target.id)) == DEFAULT_BLOCK_SIZE  # no snapshot yet

    snap = ServerSettingsSnapshot.objects.create(
        target=target,
        sampled_at=timezone.now(),
        settings=[{"name": "block_size", "value": "16384"}],
    )
    assert resolve_block_size(str(target.id)) == 16384

    snap.settings = [{"name": "block_size", "value": "not-a-number"}]
    snap.save()
    assert resolve_block_size(str(target.id)) == DEFAULT_BLOCK_SIZE
    snap.settings = [{"name": "block_size", "value": "0"}]
    snap.save()
    assert resolve_block_size(str(target.id)) == DEFAULT_BLOCK_SIZE
    snap.settings = [{"name": "shared_buffers", "value": "128MB"}]
    snap.save()
    assert resolve_block_size(str(target.id)) == DEFAULT_BLOCK_SIZE


async def _seed_blocks(
    target: Target,
    *,
    relation: str,
    index_name: str,
    scans: int,
    blks_read: int,
    blks_hit: int = 0,
    **parent: str,
) -> None:
    """One delta row carrying the whole window's increments; an all-zero
    reading seeds only the identity, matching ingest's zero-suppression."""
    from tests.seeds import seed_index_identity, seed_index_usage_delta

    parents = (
        parent.get("parent_schema", ""),
        parent.get("parent_relation", ""),
        parent.get("parent_index_name", ""),
    )
    if not (scans or blks_read or blks_hit):
        await sync_to_async(seed_index_identity)(
            target, relation=relation, index_name=index_name, parents=parents
        )
        return
    await sync_to_async(seed_index_usage_delta)(
        target,
        relation=relation,
        index_name=index_name,
        parents=parents,
        idx_scan=scans,
        idx_blks_read=blks_read,
        idx_blks_hit=blks_hit,
    )


async def test_blocks_per_scan_is_the_cost_of_one_lookup(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_index_size(target, relation="widgets", index_name="w_idx", size_bytes=4096)
    await _seed_blocks(target, relation="widgets", index_name="w_idx", scans=4, blks_read=100)

    r = await authed_client.get(f"/api/collection/{target.id}/indexes?minutes=1440")
    row = next(i for i in r.json()["items"] if i["index_name"] == "w_idx")
    assert row["blks_per_scan"] == 25.0


async def test_blocks_per_scan_is_zero_when_never_scanned(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_index_size(target, relation="widgets", index_name="cold_idx", size_bytes=4096)
    await _seed_blocks(target, relation="widgets", index_name="cold_idx", scans=0, blks_read=0)

    r = await authed_client.get(f"/api/collection/{target.id}/indexes?minutes=1440")
    row = next(i for i in r.json()["items"] if i["index_name"] == "cold_idx")
    assert row["blks_per_scan"] == 0.0
    assert row["idx_scan"] == 0


async def test_blocks_per_scan_rolls_up_as_a_ratio_of_sums(
    authed_client: AsyncClient, target: Target
) -> None:
    """The trap: averaging the leaves' ratios. Leaf A is 100 blocks / 1 scan
    (100), leaf B is 100 blocks / 99 scans (~1.01). The family cost is
    200/100 = 2.0, not the 50.5 an average of ratios would report."""
    await _seed_index_size(target, relation="events", index_name="e_idx", size_bytes=0)
    await _seed_blocks(target, relation="events", index_name="e_idx", scans=0, blks_read=0)
    for part, scans in [("events_a", 1), ("events_b", 99)]:
        await _seed_index_size(
            target,
            relation=part,
            index_name=f"{part}_idx",
            size_bytes=1,
            parent_schema="public",
            parent_relation="events",
            parent_index_name="e_idx",
        )
        await _seed_blocks(
            target,
            relation=part,
            index_name=f"{part}_idx",
            scans=scans,
            blks_read=100,
            parent_schema="public",
            parent_relation="events",
            parent_index_name="e_idx",
        )

    r = await authed_client.get(f"/api/collection/{target.id}/indexes?minutes=1440")
    row = next(i for i in r.json()["items"] if i["index_name"] == "e_idx")
    assert row["blks_per_scan"] == 2.0


async def test_indexes_sortable_by_block_cost(authed_client: AsyncClient, target: Target) -> None:
    """Sort index rows by their computed block cost."""
    for name, scans, blks in [("cheap_idx", 100, 100), ("costly_idx", 2, 500)]:
        await _seed_index_size(target, relation="widgets", index_name=name, size_bytes=4096)
        await _seed_blocks(target, relation="widgets", index_name=name, scans=scans, blks_read=blks)

    r = await authed_client.get(
        f"/api/collection/{target.id}/indexes?minutes=1440&sort=blks_per_scan:desc"
    )
    assert r.status_code == 200
    names = [i["index_name"] for i in r.json()["items"]]
    assert names.index("costly_idx") < names.index("cheap_idx")

    r = await authed_client.get(
        f"/api/collection/{target.id}/indexes?minutes=1440&sort=idx_blks_read:desc"
    )
    assert [i["index_name"] for i in r.json()["items"]][0] == "costly_idx"


async def test_block_cost_cursor_preserves_fractional_ties(
    authed_client: AsyncClient, target: Target
) -> None:
    """Two indexes with the same fractional cost must appear on consecutive pages."""
    for name in ("a_idx", "b_idx"):
        await _seed_index_size(target, relation="widgets", index_name=name, size_bytes=4096)
        await _seed_blocks(target, relation="widgets", index_name=name, scans=3, blks_read=1)

    url = f"/api/collection/{target.id}/indexes?minutes=1440&sort=blks_per_scan:desc&limit=1"
    first = (await authed_client.get(url)).json()
    assert first["items"][0]["index_name"] == "a_idx"
    assert first["items"][0]["blks_per_scan"] == 1 / 3

    second = (await authed_client.get(url + "&cursor=" + first["next_cursor"])).json()
    assert [row["index_name"] for row in second["items"]] == ["b_idx"]
    assert second["next_cursor"] is None


async def test_index_series_carries_block_counters(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_index_size(target, relation="widgets", index_name="w_idx", size_bytes=4096)
    await _seed_blocks(
        target, relation="widgets", index_name="w_idx", scans=5, blks_read=10, blks_hit=90
    )

    r = await authed_client.get(
        f"/api/collection/{target.id}/indexes/pgeye/public/widgets/w_idx"
        "/usage?minutes=180&bucket_seconds=600"
    )
    assert r.status_code == 200
    pts = [p for p in r.json()["points"] if p["idx_blks_hit"]]
    assert sum(p["idx_blks_hit"] for p in pts) == 90
    assert sum(p["idx_blks_read"] for p in pts) == 10


async def _seed_schema_indexes(
    target: Target, *, relation: str, indexes: list[CatalogIndex]
) -> None:
    """A catalog snapshot carrying index definitions, which is where the access
    method lives - the size and usage samples do not have it."""
    from apps.collection.models import RelationSchemaSnapshot

    await sync_to_async(RelationSchemaSnapshot.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        database="pgeye",
        schema="public",
        relation=relation,
        indexes=indexes,
    )


async def test_index_row_reports_its_access_method(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_index_size(target, relation="widgets", index_name="w_btree", size_bytes=1)
    await _seed_index_size(target, relation="widgets", index_name="w_gin", size_bytes=1)
    await _seed_schema_indexes(
        target,
        relation="widgets",
        indexes=[
            {"index_name": "w_btree", "method": "btree"},
            {"index_name": "w_gin", "method": "gin"},
        ],
    )

    r = await authed_client.get(f"/api/collection/{target.id}/indexes")
    rows = {i["index_name"]: i["method"] for i in r.json()["items"]}
    assert rows["w_btree"] == "btree"
    assert rows["w_gin"] == "gin"


async def test_method_is_empty_not_guessed_when_uncatalogued(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_index_size(target, relation="widgets", index_name="w_unknown", size_bytes=1)

    r = await authed_client.get(f"/api/collection/{target.id}/indexes")
    row = next(i for i in r.json()["items"] if i["index_name"] == "w_unknown")
    assert row["method"] == ""


async def test_method_filter_is_exact(authed_client: AsyncClient, target: Target) -> None:
    await _seed_index_size(target, relation="widgets", index_name="w_gist", size_bytes=1)
    await _seed_index_size(target, relation="widgets", index_name="w_gin", size_bytes=1)
    await _seed_schema_indexes(
        target,
        relation="widgets",
        indexes=[
            {"index_name": "w_gist", "method": "gist"},
            {"index_name": "w_gin", "method": "gin"},
        ],
    )

    r = await authed_client.get(f"/api/collection/{target.id}/indexes?method=gin")
    assert [i["index_name"] for i in r.json()["items"]] == ["w_gin"]

    r = await authed_client.get(f"/api/collection/{target.id}/indexes?method=gi")
    assert r.json()["items"] == []


async def test_summary_lists_the_methods_actually_present(
    authed_client: AsyncClient, target: Target
) -> None:
    """Seed distinct access methods and inspect the summary's method list."""
    for name in ("w_a", "w_b", "w_c", "w_d"):
        await _seed_index_size(target, relation="widgets", index_name=name, size_bytes=1)
    await _seed_schema_indexes(
        target,
        relation="widgets",
        indexes=[
            {"index_name": "w_a", "method": "btree"},
            {"index_name": "w_b", "method": "btree"},
            {"index_name": "w_c", "method": "hnsw"},
        ],
    )

    r = await authed_client.get(f"/api/collection/{target.id}/indexes/summary")
    assert r.status_code == 200
    methods = r.json()["methods"]
    assert methods == [{"method": "btree", "count": 2}, {"method": "hnsw", "count": 1}]


async def test_method_rollup_uses_the_parent_index(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_partitioned_index(target)
    await _seed_schema_indexes(
        target, relation="events", indexes=[{"index_name": "events_ts_idx", "method": "brin"}]
    )

    r = await authed_client.get(f"/api/collection/{target.id}/indexes")
    row = next(i for i in r.json()["items"] if i["index_name"] == "events_ts_idx")
    assert row["method"] == "brin"


async def test_unobserved_leaf_withholds_unused_verdict_for_family(
    authed_client: AsyncClient, target: Target
) -> None:
    """Leave one family member without enough history to establish that the index is unused."""
    for relation, parent in [("orders", ""), ("orders_jan", "orders")]:
        await _seed_index_size(
            target,
            relation=relation,
            index_name=f"{relation}_idx",
            size_bytes=4096,
            parent_schema="public" if parent else "",
            parent_relation=parent,
            parent_index_name="orders_idx" if parent else "",
        )
    await _seed_index_usage(target, relation="orders", index_name="orders_idx", idx_scan=0)
    base = f"/api/collection/{target.id}/indexes"
    assert (await authed_client.get(f"{base}?unused=true")).json()["items"] == []
    assert (await authed_client.get(f"{base}/summary")).json()["unused_count"] == 0
    detail = await authed_client.get(f"{base}/pgeye/public/orders/orders_idx")
    assert detail.json()["has_usage_history"] is False


async def test_index_detail_usage_respects_plan(authed_client: AsyncClient, target: Target) -> None:
    """Ask for index usage outside the active plan's history window."""
    from apps.accounts.models import Organization
    from tests.seeds import seed_index_usage_delta

    for hours, count in ((12, 5), (48, 8)):
        await sync_to_async(seed_index_usage_delta)(
            target,
            relation="users",
            index_name="idx",
            at=timezone.now() - dt.timedelta(hours=hours),
            idx_scan=count,
            idx_tup_read=count * 2,
            idx_tup_fetch=count * 3,
        )
    for plan, days, total in (("trial", 7, 13), ("team", 7, 13)):
        await Organization.objects.filter(pk=target.organization_id).aupdate(plan_id=plan)
        response = await authed_client.get(
            f"/api/collection/{target.id}/indexes/pgeye/public/users/idx"
        )
        assert response.status_code == 200
        body = response.json()
        assert body["idx_scan_7d"] == total
        assert body["idx_tup_read_7d"] == total * 2
        assert body["idx_tup_fetch_7d"] == total * 3
        assert body["usage_window_minutes"] == days * 1440


async def _seed_two_hours(target: Target) -> dt.datetime:
    """hot_idx is scanned in both of the last two hours, new_idx only in the
    latest. Returns the boundary between them."""
    from tests.seeds import seed_index_usage_delta

    now = timezone.now()
    for name in ("hot_idx", "new_idx"):
        await _seed_index_size(target, relation="widgets", index_name=name, size_bytes=4096)
        await _usage_at(
            target,
            relation="widgets",
            index_name=name,
            when=now - dt.timedelta(minutes=30),
            idx_scan=70,
        )
    await sync_to_async(seed_index_usage_delta)(
        target,
        relation="widgets",
        index_name="hot_idx",
        at=now - dt.timedelta(minutes=90),
        idx_scan=25,
        idx_tup_read=50,
        idx_tup_fetch=40,
        idx_blks_read=5,
        idx_blks_hit=95,
    )
    return now - dt.timedelta(minutes=60)


async def _compared_rows(
    authed_client: AsyncClient, target: Target, compare_until: dt.datetime, **params: str | int
) -> dict[str, IndexInsightRow]:
    """Request index rows for both the current and comparison periods."""
    r = await authed_client.get(
        f"/api/collection/{target.id}/indexes",
        {"minutes": 60, "compare_until": compare_until.isoformat(), **params},
    )
    assert r.status_code == 200
    rows = (IndexInsightRow.model_validate(item) for item in r.json()["items"])
    return {row.index_name: row for row in rows}


async def test_indexes_compare_returns_the_earlier_window(
    authed_client: AsyncClient, target: Target
) -> None:
    rows = await _compared_rows(authed_client, target, await _seed_two_hours(target))
    assert rows["hot_idx"].idx_scan == 70
    assert rows["hot_idx"].was is not None
    assert rows["hot_idx"].was.model_dump() == {
        "idx_scan": 25,
        "idx_tup_read": 50,
        "idx_tup_fetch": 40,
        "idx_blks_read": 5,
        "idx_blks_hit": 95,
    }


async def test_indexes_compare_reads_an_idle_index_as_zeros(
    authed_client: AsyncClient, target: Target
) -> None:
    rows = await _compared_rows(authed_client, target, await _seed_two_hours(target))
    assert rows["new_idx"].idx_scan == 70
    assert rows["new_idx"].was is not None
    assert set(rows["new_idx"].was.model_dump().values()) == {0}


async def test_indexes_omit_was_without_a_comparison(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_two_hours(target)
    r = await authed_client.get(f"/api/collection/{target.id}/indexes?minutes=60")
    assert r.status_code == 200
    assert [i["was"] for i in r.json()["items"]] == [None, None]


async def test_indexes_compare_rolls_up_partition_leaves(
    authed_client: AsyncClient, target: Target
) -> None:
    """Combine partition index deltas separately for both comparison periods."""
    await _seed_partitioned_index(target)
    now = timezone.now()
    for part, scans in [("events_2026_01", 10), ("events_2026_02", 20)]:
        await _usage_at(
            target,
            relation=part,
            index_name=f"{part}_ts_idx",
            when=now - dt.timedelta(minutes=90),
            idx_scan=scans,
        )
    await _usage_at(
        target,
        relation="events_2025_12",
        index_name="events_2025_12_ts_idx",
        when=now - dt.timedelta(minutes=90),
        idx_scan=5,
        parents=("public", "events", "events_ts_idx"),
    )
    compare_until = now - dt.timedelta(minutes=60)

    rows = await _compared_rows(authed_client, target, compare_until)
    assert rows["events_ts_idx"].idx_scan == 1000
    assert rows["events_ts_idx"].was is not None
    assert rows["events_ts_idx"].was.idx_scan == 35

    rows = await _compared_rows(authed_client, target, compare_until, expanded="true")
    assert rows["events_2026_01_ts_idx"].was is not None
    assert rows["events_2026_01_ts_idx"].was.idx_scan == 10
    assert rows["events_2026_02_ts_idx"].was is not None
    assert rows["events_2026_02_ts_idx"].was.idx_scan == 20
    assert "events_2025_12_ts_idx" not in rows


async def test_indexes_unused_filter_ignores_the_comparison(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_index_size(target, relation="widgets", index_name="cold_idx", size_bytes=4096)
    await _seed_index_usage(target, relation="widgets", index_name="cold_idx", idx_scan=0)
    rows = await _compared_rows(
        authed_client, target, timezone.now() - dt.timedelta(minutes=60), unused="true"
    )
    assert rows["cold_idx"].was is None


async def test_past_until_reads_index_size_as_it_was(
    authed_client: AsyncClient, target: Target
) -> None:
    """Request the size before the latest index size change."""
    now = timezone.now()
    for hours_ago, size in [(3, 1000), (1, 3000)]:
        await _seed_index_size_at(
            target,
            relation="widgets",
            index_name="w_idx",
            size_bytes=size,
            when=now - dt.timedelta(hours=hours_ago),
        )
    base = f"/api/collection/{target.id}/indexes"
    past = {"until": (now - dt.timedelta(hours=2)).isoformat()}

    live = await authed_client.get(base, {"minutes": 60})
    assert [i["size_bytes"] for i in live.json()["items"]] == [3000]

    r = await authed_client.get(base, {"minutes": 60, **past})
    assert r.status_code == 200
    assert [i["size_bytes"] for i in r.json()["items"]] == [1000]
    summary = await authed_client.get(f"{base}/summary", past)
    assert summary.json()["index_bytes"] == 1000
    detail = await authed_client.get(f"{base}/pgeye/public/widgets/w_idx", past)
    assert detail.json()["size_bytes"] == 1000


async def test_index_that_stopped_reporting_is_listed_as_of_when_it_was_live(
    authed_client: AsyncClient, target: Target
) -> None:
    now = timezone.now()
    await _seed_index_size_at(
        target,
        relation="widgets",
        index_name="gone_idx",
        size_bytes=512,
        when=now - dt.timedelta(hours=8),
    )
    base = f"/api/collection/{target.id}/indexes"

    live = await authed_client.get(base, {"minutes": 60})
    assert live.json()["items"] == []

    until = now - dt.timedelta(hours=7)
    r = await authed_client.get(base, {"minutes": 60, "until": until.isoformat()})
    assert r.status_code == 200
    assert [i["index_name"] for i in r.json()["items"]] == ["gone_idx"]
