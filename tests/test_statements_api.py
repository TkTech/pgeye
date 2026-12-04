from __future__ import annotations

import base64
import datetime as dt
import json
from typing import TYPE_CHECKING

import pytest
from asgiref.sync import sync_to_async
from django.utils import timezone

from tests.seeds import seed_statement_delta

if TYPE_CHECKING:
    from django.test import AsyncClient
    from django.test.client import _MonkeyPatchedASGIResponse as ClientResponse

    from apps.collection.models import StatementDelta, StatementText
    from apps.targets.models import Target

pytestmark = pytest.mark.usefixtures("transactional_db")


async def _seed_text(target: Target, *, fingerprint: int, text: str) -> StatementText:
    from apps.collection.models import StatementText

    return await sync_to_async(StatementText.objects.create)(
        target=target,
        fingerprint=fingerprint,
        query_text=text,
    )


async def _seed_stmt(
    target: Target,
    *,
    fingerprint: int,
    database: str = "pgeye",
    username: str = "alice",
    calls: int = 10,
    total_exec: float = 100.0,
    wal_bytes: int = 0,
    wal_records: int = 0,
    wal_fpi: int = 0,
    ago_seconds: int = 30,
    **counters: object,
) -> StatementDelta:
    return await sync_to_async(seed_statement_delta)(
        target,
        fingerprint=fingerprint,
        database=database,
        username=username,
        at=timezone.now() - dt.timedelta(seconds=ago_seconds),
        calls=calls,
        total_exec_time_ms=total_exec,
        rows=calls,
        shared_blks_hit=100,
        shared_blks_read=10,
        wal_bytes=wal_bytes,
        wal_records=wal_records,
        wal_fpi=wal_fpi,
        **counters,
    )


def test_hourly_refresh_includes_late_materialized_deltas(target: Target) -> None:
    from django.db import connection

    now = dt.datetime(2001, 1, 10, tzinfo=dt.UTC)
    hour = now - dt.timedelta(hours=30)
    seed_statement_delta(target, fingerprint=42, at=hour, calls=5)
    with connection.cursor() as cur:
        refresh = "CALL refresh_continuous_aggregate('statement_hourly', %s, %s)"
        cur.execute(refresh, [hour, hour + dt.timedelta(hours=1)])
        seed_statement_delta(target, fingerprint=42, at=hour + dt.timedelta(minutes=1), calls=7)
        cur.execute(
            """
            SELECT j.proc_name, (j.config->>'start_offset')::interval,
                   (j.config->>'end_offset')::interval, (j.config->>'compress_after')::interval
            FROM timescaledb_information.continuous_aggregates AS a
            JOIN timescaledb_information.jobs AS j
              ON (j.hypertable_schema, j.hypertable_name) IN (
                  (a.view_schema, a.view_name),
                  (a.materialization_hypertable_schema, a.materialization_hypertable_name)
              )
            WHERE a.view_schema = 'public' AND a.view_name = 'statement_hourly'
              AND j.proc_name IN ('policy_compression', 'policy_refresh_continuous_aggregate')
            ORDER BY j.proc_name
            """
        )
        policies = cur.fetchall()
        assert [row[0] for row in policies] == [
            "policy_compression",
            "policy_refresh_continuous_aggregate",
        ]
        (_, _, _, compress_after), (_, start, end, _) = policies
        cur.execute(refresh, [now - start, now - end])
        cur.execute(
            "SELECT calls FROM statement_hourly WHERE target_id=%s AND bucket=%s", [target.pk, hour]
        )
        assert cur.fetchone() == (12,)
        assert start >= dt.timedelta(days=7, hours=1, minutes=30)
        assert compress_after > start


async def test_statements_empty(authed_client: AsyncClient, target: Target) -> None:
    r = await authed_client.get(f"/api/collection/{target.id}/statements")
    assert r.status_code == 200
    assert r.json()["items"] == []


async def test_statements_list_aggregates(authed_client: AsyncClient, target: Target) -> None:
    await _seed_text(target, fingerprint=42, text="SELECT * FROM users")
    await _seed_stmt(target, fingerprint=42, calls=10, ago_seconds=120)
    await _seed_stmt(target, fingerprint=42, calls=15, ago_seconds=30)

    r = await authed_client.get(f"/api/collection/{target.id}/statements")
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 1
    assert items[0]["calls"] == 25
    assert "users" in items[0]["query_text"]


async def test_statements_search_only_returns_active_fingerprints(
    authed_client: AsyncClient, target: Target
) -> None:
    """The icontains search should restrict to fingerprints with current
    activity in the window - old text shouldn't bleed through."""
    await _seed_text(target, fingerprint=1, text="SELECT * FROM matching_table")
    await _seed_stmt(target, fingerprint=1, calls=5)
    await _seed_text(target, fingerprint=2, text="UPDATE matching_table SET x = 1")

    r = await authed_client.get(f"/api/collection/{target.id}/statements?q=matching_table")
    assert r.status_code == 200
    fps = [int(i["fingerprint"]) for i in r.json()["items"]]
    assert 1 in fps
    assert 2 not in fps  # inactive in current window


async def test_statement_detail_exposes_wal_fields(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_text(target, fingerprint=7, text="INSERT INTO t VALUES (1)")
    await _seed_stmt(
        target,
        fingerprint=7,
        calls=100,
        wal_bytes=512_000,
        wal_records=300,
        wal_fpi=50,
    )
    r = await authed_client.get(f"/api/collection/{target.id}/statements/7")
    assert r.status_code == 200
    body = r.json()
    assert body["wal_bytes"] == 512_000
    assert body["wal_records"] == 300
    assert body["wal_fpi"] == 50
    assert body["last_seen"] is not None


async def test_statement_detail_404_unknown_fingerprint(
    authed_client: AsyncClient, target: Target
) -> None:
    r = await authed_client.get(f"/api/collection/{target.id}/statements/99999")
    assert r.status_code == 404


async def test_statement_detail_exposes_temp_and_write_counters(
    authed_client: AsyncClient, target: Target
) -> None:
    """Read temporary and write counters for the selected statement fingerprint."""
    await _seed_text(target, fingerprint=71, text="SELECT big FROM sorty ORDER BY big")
    await _seed_stmt(
        target,
        fingerprint=71,
        calls=10,
        temp_blks_read=100,
        temp_blks_written=250,
        shared_blks_dirtied=40,
        shared_blks_written=15,
    )
    r = await authed_client.get(f"/api/collection/{target.id}/statements/71")
    assert r.status_code == 200
    body = r.json()
    assert body["temp_blks_read"] == 100
    assert body["temp_blks_written"] == 250
    assert body["shared_blks_dirtied"] == 40
    assert body["shared_blks_written"] == 15
    assert body["block_size"] == 8192


async def test_statement_detail_resolves_referenced_tables(
    authed_client: AsyncClient, target: Target
) -> None:
    """Resolve qualified and ambiguous relation names from statement references."""
    from apps.collection.models import RelationSchemaSnapshot, StatementTableRef

    await _seed_text(target, fingerprint=73, text="UPDATE orders SET x = 1")
    await _seed_stmt(target, fingerprint=73, calls=5, database="appdb")

    def seed_refs() -> None:
        """Create table references that share the selected statement fingerprint."""
        StatementTableRef.objects.create(
            target=target, fingerprint=73, schema_name="billing", relation="ledger", is_write=False
        )
        StatementTableRef.objects.create(
            target=target, fingerprint=73, schema_name="", relation="orders", is_write=True
        )
        StatementTableRef.objects.create(
            target=target, fingerprint=73, schema_name="", relation="audit", is_write=False
        )
        StatementTableRef.objects.create(
            target=target, fingerprint=73, schema_name="", relation="ghost_cte", is_write=False
        )
        now = timezone.now()
        for schema, relation in [
            ("public", "orders"),
            ("public", "audit"),
            ("billing", "audit"),
        ]:
            RelationSchemaSnapshot.objects.create(
                target=target, sampled_at=now, database="appdb", schema=schema, relation=relation
            )

    await sync_to_async(seed_refs)()

    r = await authed_client.get(f"/api/collection/{target.id}/statements/73")
    assert r.status_code == 200
    tables = r.json()["tables"]
    assert tables[0]["relation"] == "orders"
    assert tables[0] == {
        "database": "appdb",
        "schema_name": "public",
        "relation": "orders",
        "is_write": True,
        "schema_exact": True,
    }
    audit = [t for t in tables if t["relation"] == "audit"]
    assert [(t["schema_name"], t["schema_exact"]) for t in audit] == [
        ("billing", False),
        ("public", False),
    ]
    ledger = [t for t in tables if t["relation"] == "ledger"]
    assert [(t["schema_name"], t["schema_exact"]) for t in ledger] == [("billing", True)]
    assert [t for t in tables if t["relation"] == "ghost_cte"] == []


async def test_statement_tables_resolve_for_idle_statements(
    authed_client: AsyncClient, target: Target
) -> None:
    """No calls in the window means no per-database breakdown, but the
    identity dictionary still names the one database this fingerprint has
    ever run in - table refs must resolve and link through it. A fingerprint
    known in two databases has no honest pick and stays unresolved."""
    from apps.collection.models import RelationSchemaSnapshot, StatementTableRef
    from tests.seeds import seed_statement_identity

    await _seed_text(target, fingerprint=81, text="SELECT * FROM orders")
    await _seed_stmt(target, fingerprint=81, calls=5, database="appdb", ago_seconds=3 * 3600)

    await _seed_text(target, fingerprint=83, text="SELECT * FROM orders")
    await _seed_stmt(target, fingerprint=83, calls=5, database="appdb", ago_seconds=3 * 3600)

    def seed_refs() -> None:
        """Seed multiple fingerprints with relation references for the scoped list."""
        now = timezone.now()
        for fp in (81, 83):
            StatementTableRef.objects.create(
                target=target, fingerprint=fp, schema_name="", relation="orders", is_write=False
            )
        RelationSchemaSnapshot.objects.create(
            target=target, sampled_at=now, database="appdb", schema="public", relation="orders"
        )
        # fp 83 also ran in a second database: no unambiguous home.
        seed_statement_identity(target, fingerprint=83, database="otherdb")

    await sync_to_async(seed_refs)()

    r = await authed_client.get(f"/api/collection/{target.id}/statements/81")
    assert r.status_code == 200
    (tbl,) = r.json()["tables"]
    assert tbl["database"] == "appdb"
    assert tbl["schema_name"] == "public"
    assert tbl["schema_exact"] is True

    r = await authed_client.get(f"/api/collection/{target.id}/statements/83")
    assert r.status_code == 200
    assert r.json()["tables"] == []


async def test_statement_detail_scopes_to_the_navigating_database(
    authed_client: AsyncClient, target: Target
) -> None:
    """A fingerprint is a per-database row in pg_stat_statements; the list
    links carry the row's database and the detail must scope to it - never
    collapse the same shape across databases."""
    from apps.collection.models import RelationSchemaSnapshot, StatementTableRef

    await _seed_text(target, fingerprint=91, text="SELECT * FROM orders")
    await _seed_stmt(target, fingerprint=91, calls=100, total_exec=1000.0, database="appdb")
    await _seed_stmt(target, fingerprint=91, calls=7, total_exec=70.0, database="stagingdb")

    def seed_refs() -> None:
        """Create references for the table-scoped comparison."""
        now = timezone.now()
        StatementTableRef.objects.create(
            target=target, fingerprint=91, schema_name="", relation="orders", is_write=False
        )
        for db, schema in [("appdb", "public"), ("stagingdb", "sales")]:
            RelationSchemaSnapshot.objects.create(
                target=target, sampled_at=now, database=db, schema=schema, relation="orders"
            )

    await sync_to_async(seed_refs)()

    r = await authed_client.get(f"/api/collection/{target.id}/statements/91?database=stagingdb")
    assert r.status_code == 200
    body = r.json()
    assert body["calls"] == 7
    assert body["total_exec_time_ms"] == 70.0
    assert body["databases"] == [{"database": "stagingdb", "calls": 7}]
    (tbl,) = body["tables"]
    assert tbl["database"] == "stagingdb"
    assert tbl["schema_name"] == "sales"

    r = await authed_client.get(
        f"/api/collection/{target.id}/statements/91/series?minutes=60&database=stagingdb"
    )
    assert r.status_code == 200
    points = [p for p in r.json()["points"] if p["calls"] is not None]
    assert sum(p["calls"] for p in points) == 7

    r = await authed_client.get(f"/api/collection/{target.id}/statements/91")
    assert r.status_code == 200
    assert r.json()["calls"] == 107


async def test_statement_series_exposes_temp_and_write_counters(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_text(target, fingerprint=75, text="x")
    await _seed_stmt(
        target,
        fingerprint=75,
        calls=4,
        ago_seconds=90,
        temp_blks_written=64,
        shared_blks_dirtied=8,
        shared_blks_written=2,
    )
    r = await authed_client.get(f"/api/collection/{target.id}/statements/75/series?minutes=60")
    assert r.status_code == 200
    points = [p for p in r.json()["points"] if p["calls"] is not None]
    assert sum(p["temp_blks_written"] for p in points) == 64
    assert sum(p["shared_blks_dirtied"] for p in points) == 8
    assert sum(p["shared_blks_written"] for p in points) == 2


async def test_statements_list_truncates_long_text_detail_keeps_it(
    authed_client: AsyncClient, target: Target
) -> None:
    """pg_stat_statements texts are unbounded (batched writes normalize past
    1MB); the list ships a bounded head per row, the detail the whole text."""
    from apps.collection.api._common import STATEMENT_TEXT_LIST_MAX

    long_text = "SELECT " + ", ".join(f"col_{i}" for i in range(500)) + " FROM wide"
    assert len(long_text) > STATEMENT_TEXT_LIST_MAX
    await _seed_text(target, fingerprint=61, text=long_text)
    await _seed_stmt(target, fingerprint=61, calls=3)

    r = await authed_client.get(f"/api/collection/{target.id}/statements")
    assert r.status_code == 200
    listed = r.json()["items"][0]["query_text"]
    assert listed == long_text[:STATEMENT_TEXT_LIST_MAX]

    r = await authed_client.get(f"/api/collection/{target.id}/statements/61")
    assert r.status_code == 200
    assert r.json()["query_text"] == long_text


async def test_statement_series_returns_points(authed_client: AsyncClient, target: Target) -> None:
    await _seed_text(target, fingerprint=11, text="x")
    await _seed_stmt(target, fingerprint=11, calls=8, ago_seconds=120)
    await _seed_stmt(target, fingerprint=11, calls=5, ago_seconds=60)
    r = await authed_client.get(f"/api/collection/{target.id}/statements/11/series?minutes=60")
    assert r.status_code == 200
    points = r.json()["points"]
    assert sum(p["calls"] for p in points if p["calls"] is not None) == 13


async def _widen_read_window(target: Target) -> None:
    """Extend the plan's history window for the historical statement read."""
    from apps.accounts.models import Organization

    await Organization.objects.filter(pk=target.organization_id).aupdate(plan_id="team")


async def test_statements_list_wide_window_reads_the_hourly_tier(
    authed_client: AsyncClient, target: Target
) -> None:
    """Past the 48h cutover the list reads statement_hourly. The aggregate
    is real-time, so deltas that no refresh has materialized - including
    ones far older than the refresh window - still count."""
    await _widen_read_window(target)
    await _seed_text(target, fingerprint=21, text="SELECT wide")
    await _seed_stmt(target, fingerprint=21, calls=40, ago_seconds=50 * 3600)
    await _seed_stmt(target, fingerprint=21, calls=2, ago_seconds=60)

    r = await authed_client.get(f"/api/collection/{target.id}/statements?minutes={48 * 60}")
    assert r.status_code == 200
    assert r.json()["items"][0]["calls"] == 2

    r = await authed_client.get(f"/api/collection/{target.id}/statements?minutes={72 * 60}")
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 1
    assert items[0]["calls"] == 42


async def test_statement_series_wide_window_hourly_buckets(
    authed_client: AsyncClient, target: Target
) -> None:
    """Request a range long enough to use hourly statement aggregates."""
    await _widen_read_window(target)
    await _seed_text(target, fingerprint=23, text="SELECT hourly")
    await _seed_stmt(target, fingerprint=23, calls=40, total_exec=400.0, ago_seconds=50 * 3600)
    await _seed_stmt(target, fingerprint=23, calls=2, total_exec=20.0, ago_seconds=90)

    r = await authed_client.get(
        f"/api/collection/{target.id}/statements/23/series?minutes={72 * 60}"
    )
    assert r.status_code == 200
    body = r.json()
    assert body["bucket_seconds"] == 3600
    points = body["points"]
    assert sum(p["calls"] for p in points if p["calls"] is not None) == 42


async def test_long_statement_charts_use_whole_hour_buckets(
    authed_client: AsyncClient, target: Target
) -> None:
    """Compare requested chart resolution with the underlying hourly buckets."""
    await _widen_read_window(target)
    await _seed_stmt(target, fingerprint=22, calls=4)
    for path in ("statements/series", "statements/22/series"):
        response = await authed_client.get(
            f"/api/collection/{target.id}/{path}?minutes=20160&bucket_seconds=3701"
        )
        assert response.status_code == 200
        assert response.json()["bucket_seconds"] == 7200


async def test_statement_series_window_start_aligns_to_bucket(
    authed_client: AsyncClient, target: Target
) -> None:
    """The window start floors to the bucket boundary so the leading bucket is
    whole on both tiers. Without it the hourly tier drops its partial first hour
    (h.bucket >= an unaligned since) and the chart shows a seam at the 48h
    cutover. Check the raw and hourly tiers both start on an aligned bucket."""
    await _widen_read_window(target)
    await _seed_text(target, fingerprint=77, text="SELECT aligned")
    await _seed_stmt(target, fingerprint=77, calls=3, ago_seconds=60)
    for minutes in (24 * 60, 72 * 60):  # raw tier, then hourly tier
        r = await authed_client.get(
            f"/api/collection/{target.id}/statements/77/series?minutes={minutes}"
        )
        assert r.status_code == 200, r.content
        body = r.json()
        bs = body["bucket_seconds"]
        since_dt = dt.datetime.fromisoformat(body["since"])
        assert since_dt.timestamp() % bs == 0
        assert dt.datetime.fromisoformat(body["points"][0]["bucket"]) == since_dt


async def test_statement_cluster_series_sums_the_window(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_stmt(target, fingerprint=31, calls=4, total_exec=40.0, ago_seconds=90)
    await _seed_stmt(target, fingerprint=32, calls=6, total_exec=60.0, ago_seconds=60)

    r = await authed_client.get(f"/api/collection/{target.id}/statements/series?minutes=60")
    assert r.status_code == 200
    points = r.json()["points"]
    total = sum(
        (p["exec_in_memory_ms"] or 0) + (p["blk_read_time_ms"] or 0) + (p["blk_write_time_ms"] or 0)
        for p in points
        if p["exec_in_memory_ms"] is not None
    )
    assert total == pytest.approx(100.0)


@pytest.mark.parametrize(("minutes", "calls", "exec_ms"), [(60, 10, 100.0), (72 * 60, 50, 500.0)])
async def test_statement_cluster_series_reports_calls(
    authed_client: AsyncClient, target: Target, minutes: int, calls: int, exec_ms: float
) -> None:
    """The raw tier, then the hourly tier past the 48h cutover."""
    await _widen_read_window(target)
    await _seed_stmt(target, fingerprint=33, calls=40, total_exec=400.0, ago_seconds=50 * 3600)
    await _seed_stmt(target, fingerprint=33, calls=4, total_exec=40.0, ago_seconds=90)
    await _seed_stmt(target, fingerprint=34, calls=6, total_exec=60.0, ago_seconds=90)

    r = await authed_client.get(f"/api/collection/{target.id}/statements/series?minutes={minutes}")
    assert r.status_code == 200, r.content
    points = r.json()["points"]
    sampled = [p for p in points if p["calls"] is not None]
    assert sum(p["calls"] for p in sampled) == calls
    assert sum(p["total_exec_time_ms"] for p in sampled) == pytest.approx(exec_ms)
    gaps = [p for p in points if p["calls"] is None]
    assert gaps
    assert all(p["total_exec_time_ms"] is None for p in gaps)


async def test_statement_list_pagination_pins_window(
    authed_client: AsyncClient, target: Target
) -> None:
    """Keyset pages pin the window's as-of time in the cursor. A surge that
    lands mid-pagination must not slide a not-yet-seen row above the keyset
    boundary and get it skipped."""
    for fp, exec_ms in ((1, 1000.0), (2, 800.0), (3, 500.0)):
        await _seed_stmt(target, fingerprint=fp, calls=10, total_exec=exec_ms, ago_seconds=120)

    r1 = await authed_client.get(f"/api/collection/{target.id}/statements?minutes=60&limit=2")
    assert r1.status_code == 200, r1.content
    body1 = r1.json()
    assert [i["fingerprint"] for i in body1["items"]] == ["1", "2"]
    cursor = body1["next_cursor"]
    assert cursor

    await _seed_stmt(target, fingerprint=3, calls=10, total_exec=100_000.0, ago_seconds=0)

    r2 = await authed_client.get(
        f"/api/collection/{target.id}/statements?minutes=60&limit=2&cursor={cursor}"
    )
    assert r2.status_code == 200, r2.content
    assert [i["fingerprint"] for i in r2.json()["items"]] == ["3"]


async def test_statement_list_kind_filter_splits_reads_from_writes(
    authed_client: AsyncClient, target: Target
) -> None:
    """The read/write chips filter server-side off the agent's table parse."""
    from apps.collection.models import StatementTableRef

    for fp, is_write in ((1, True), (2, False), (4, True)):
        await _seed_text(target, fingerprint=fp, text="other" if fp == 4 else "orders")
        await _seed_stmt(target, fingerprint=fp, calls=10, total_exec=100.0)
        await sync_to_async(StatementTableRef.objects.create)(
            target=target,
            fingerprint=fp,
            schema_name="public",
            relation="orders",
            is_write=is_write,
        )
    await _seed_stmt(target, fingerprint=3, calls=10, total_exec=100.0)

    async def fps(query: str) -> set[str]:
        """Request a page of statement fingerprints using the selected ordering."""
        r = await authed_client.get(f"/api/collection/{target.id}/statements?minutes=60{query}")
        assert r.status_code == 200, r.content
        return {i["fingerprint"] for i in r.json()["items"]}

    assert await fps("") == {"1", "2", "3", "4"}
    assert await fps("&kind=write") == {"1", "4"}
    assert await fps("&q=orders&kind=write") == {"1"}
    assert await fps("&q=orders&kind=read") == {"2"}
    # The unattributed statement is in neither: NULL is "unknown", not "read".
    assert await fps("&kind=read") == {"2"}

    r = await authed_client.get(f"/api/collection/{target.id}/statements?minutes=60&kind=sideways")
    assert r.status_code == 400


async def test_statement_list_is_write_spans_every_table_it_touches(
    authed_client: AsyncClient, target: Target
) -> None:
    """Unfiltered, is_write asks whether the statement writes to anything."""
    from apps.collection.models import StatementTableRef

    await _seed_stmt(target, fingerprint=5, calls=1, total_exec=10.0)
    for relation, is_write in (("orders", False), ("audit", True)):
        await sync_to_async(StatementTableRef.objects.create)(
            target=target,
            fingerprint=5,
            schema_name="public",
            relation=relation,
            is_write=is_write,
        )

    r = await authed_client.get(f"/api/collection/{target.id}/statements?minutes=60")
    assert r.status_code == 200, r.content
    row = next(i for i in r.json()["items"] if i["fingerprint"] == "5")
    assert row["is_write"] is True
    assert row["schema_exact"] is None


async def test_statement_cursor_respects_current_plan(
    authed_client: AsyncClient, target: Target
) -> None:
    """Reuse a cursor after changing the plan's available history."""
    from apps.accounts.models import Organization

    await Organization.objects.filter(pk=target.organization_id).aupdate(plan_id="trial")
    now = timezone.now()
    await _seed_stmt(target, fingerprint=1, ago_seconds=36 * 86400)
    await _seed_stmt(target, fingerprint=2, ago_seconds=3 * 3600)

    async def page(pin: int | str) -> ClientResponse:
        raw_cursor = base64.urlsafe_b64encode(json.dumps([9999, "z", pin]).encode()).decode()
        return await authed_client.get(
            f"/api/collection/{target.id}/statements",
            {"minutes": 1440, "cursor": raw_cursor},
        )

    result = await page((now - dt.timedelta(hours=2)).isoformat())
    assert result.status_code == 200
    assert [item["fingerprint"] for item in result.json()["items"]] == ["2"]
    for pin in (
        (now - dt.timedelta(days=36)).isoformat(),
        (now + dt.timedelta(hours=1)).isoformat(),
        "invalid",
        "2025-01-01",
        123,
        "",
    ):
        assert (await page(pin)).status_code == 400


@pytest.mark.parametrize("suffix", ["", "/series"])
async def test_statement_fingerprint_validation(
    authed_client: AsyncClient, target: Target, suffix: str
) -> None:
    """Try invalid and out-of-range fingerprint representations."""
    base = f"/api/collection/{target.id}/statements"
    for fingerprint in (-(2**63), 2**63 - 1):
        await _seed_stmt(target, fingerprint=fingerprint)
        assert (await authed_client.get(f"{base}/{fingerprint}{suffix}")).status_code == 200
    for invalid in ("invalid", 2**63, -(2**63) - 1):
        assert (await authed_client.get(f"{base}/{invalid}{suffix}")).status_code == 400


_WAS_AGO = 150 * 60


def _compare_params(**extra: str | int) -> dict[str, str | int]:
    """Return adjacent measurement and comparison windows for the request."""
    compare_until = timezone.now() - dt.timedelta(hours=2)
    return {"minutes": 60, "compare_until": compare_until.isoformat(), **extra}


async def test_statement_list_compares_with_an_earlier_window(
    authed_client: AsyncClient, target: Target
) -> None:
    """Compare statement totals for two distinct measurement windows."""
    await _seed_stmt(target, fingerprint=1, calls=10, total_exec=100.0, wal_bytes=500)
    await _seed_stmt(
        target, fingerprint=1, calls=4, total_exec=80.0, wal_bytes=200, ago_seconds=_WAS_AGO
    )
    await _seed_stmt(target, fingerprint=2, calls=3, total_exec=30.0)
    await _seed_stmt(target, fingerprint=3, calls=9, ago_seconds=_WAS_AGO)

    r = await authed_client.get(f"/api/collection/{target.id}/statements", _compare_params())
    assert r.status_code == 200, r.content
    by_fp = {i["fingerprint"]: i for i in r.json()["items"]}
    assert set(by_fp) == {"1", "2"}
    assert by_fp["1"]["calls"] == 10
    assert by_fp["1"]["was"] == {
        "calls": 4,
        "total_exec_time_ms": 80.0,
        "mean_exec_time_ms": 20.0,
        "rows": 4,
        "shared_blks_read": 10,
        "wal_bytes": 200,
    }
    assert by_fp["2"]["was"] == {
        "calls": 0,
        "total_exec_time_ms": 0,
        "mean_exec_time_ms": 0,
        "rows": 0,
        "shared_blks_read": 0,
        "wal_bytes": 0,
    }


async def test_statement_list_has_no_comparison_unless_asked(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_stmt(target, fingerprint=1, calls=10)
    await _seed_stmt(target, fingerprint=1, calls=4, ago_seconds=_WAS_AGO)

    r = await authed_client.get(f"/api/collection/{target.id}/statements?minutes=60")
    assert r.status_code == 200, r.content
    (item,) = r.json()["items"]
    assert item["was"] is None


async def test_statement_list_compares_when_filtered_to_a_table(
    authed_client: AsyncClient, target: Target
) -> None:
    """Apply the table reference filter in both comparison windows."""
    from apps.collection.models import StatementTableRef

    for fp in (1, 2):
        await _seed_stmt(target, fingerprint=fp, calls=10)
        await _seed_stmt(target, fingerprint=fp, calls=4, ago_seconds=_WAS_AGO)
    await sync_to_async(StatementTableRef.objects.create)(
        target=target, fingerprint=1, schema_name="public", relation="orders", is_write=False
    )

    r = await authed_client.get(
        f"/api/collection/{target.id}/statements",
        _compare_params(database="pgeye", schema_name="public", relation="orders"),
    )
    assert r.status_code == 200, r.content
    (item,) = r.json()["items"]
    assert item["fingerprint"] == "1"
    assert item["was"]["calls"] == 4


async def test_statement_list_sorts_by_change_across_pages(
    authed_client: AsyncClient, target: Target
) -> None:
    """Follow a cursor while ordering by change between periods."""
    for fp, now_ms, was_ms in ((1, 1000.0, 900.0), (2, 500.0, None), (3, 200.0, 800.0)):
        await _seed_stmt(target, fingerprint=fp, total_exec=now_ms)
        if was_ms is not None:
            await _seed_stmt(target, fingerprint=fp, total_exec=was_ms, ago_seconds=_WAS_AGO)

    url = f"/api/collection/{target.id}/statements"
    params = _compare_params(sort="total_time_change:desc", limit=2)
    r1 = await authed_client.get(url, params)
    assert r1.status_code == 200, r1.content
    body1 = r1.json()
    assert [i["fingerprint"] for i in body1["items"]] == ["2", "1"]

    r2 = await authed_client.get(url, params | {"cursor": body1["next_cursor"]})
    assert r2.status_code == 200, r2.content
    assert [i["fingerprint"] for i in r2.json()["items"]] == ["3"]

    r = await authed_client.get(url, params | {"sort": "total_time_change:asc", "limit": 10})
    assert [i["fingerprint"] for i in r.json()["items"]] == ["3", "1", "2"]


async def test_statement_list_change_sort_needs_a_comparison(
    authed_client: AsyncClient, target: Target
) -> None:
    """Request a change-based sort without supplying a comparison period."""
    for sort in ("calls_change", "total_time_change:asc", "mean_time_change"):
        r = await authed_client.get(f"/api/collection/{target.id}/statements", {"sort": sort})
        assert r.status_code == 400, sort
