from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async
from django.utils import timezone

if TYPE_CHECKING:
    from django.test import AsyncClient

    from apps.collection.models import RelationSchemaSnapshot, TableStateSample
    from apps.targets.models import Target


async def _seed_schema(
    target: Target, *, relation: str, autovacuum_enabled: bool = True, **overrides: object
) -> RelationSchemaSnapshot:
    """Seed a relation's autovacuum settings in its schema snapshot."""
    from apps.collection.models import RelationSchemaSnapshot

    return await sync_to_async(RelationSchemaSnapshot.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        database="pgeye",
        schema="public",
        relation=relation,
        autovacuum_enabled=autovacuum_enabled,
        **overrides,
    )


async def _seed_bloat(
    target: Target,
    *,
    relation: str,
    n_live: int,
    n_dead: int,
    n_mod: int = 0,
    last_vacuum: dt.datetime | None = None,
) -> TableStateSample:
    from tests.seeds import seed_table_state

    return await sync_to_async(seed_table_state)(
        target,
        relation=relation,
        n_live_tup=n_live,
        n_dead_tup=n_dead,
        n_mod_since_analyze=n_mod,
        last_vacuum=last_vacuum,
    )


async def test_vacuum_endpoint_returns_relations(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_schema(target, relation="hot")
    await _seed_bloat(target, relation="hot", n_live=1000, n_dead=10)
    r = await authed_client.get(f"/api/collection/{target.id}/vacuum")
    assert r.status_code == 200, r.content
    body = r.json()
    assert "items" in body
    names = [i["relation"] for i in body["items"]]
    assert "hot" in names


async def test_vacuum_flags_vacuum_due(authed_client: AsyncClient, target: Target) -> None:
    await _seed_schema(
        target,
        relation="bloated",
        autovacuum_vacuum_threshold=10,
        autovacuum_vacuum_scale_factor=0.01,
    )
    await _seed_bloat(target, relation="bloated", n_live=1000, n_dead=5000)
    r = await authed_client.get(f"/api/collection/{target.id}/vacuum")
    assert r.status_code == 200
    rows = {i["relation"]: i for i in r.json()["items"]}
    assert rows["bloated"]["vacuum_due"] is True


async def test_vacuum_filter_in_progress(authed_client: AsyncClient, target: Target) -> None:
    """Filter vacuum candidates while a relation has a progress sample."""
    from apps.collection.models import VacuumProgressSample

    await _seed_schema(target, relation="busy")
    await _seed_bloat(target, relation="busy", n_live=100, n_dead=0)
    await _seed_schema(target, relation="idle")
    await _seed_bloat(target, relation="idle", n_live=100, n_dead=0)
    await sync_to_async(VacuumProgressSample.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        pid=1234,
        database="pgeye",
        schema="public",
        relation="busy",
        phase="scanning heap",
    )
    r = await authed_client.get(f"/api/collection/{target.id}/vacuum?in_progress=true")
    assert r.status_code == 200
    names = [i["relation"] for i in r.json()["items"]]
    assert "busy" in names
    assert "idle" not in names


async def test_vacuum_in_progress_endpoint(authed_client: AsyncClient, target: Target) -> None:
    from apps.collection.models import VacuumProgressSample

    await sync_to_async(VacuumProgressSample.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        pid=42,
        database="pgeye",
        schema="public",
        relation="orders",
        phase="vacuuming indexes",
        heap_blks_total=1000,
        heap_blks_scanned=750,
        num_dead_tuples=200,
    )
    r = await authed_client.get(f"/api/collection/{target.id}/vacuum/in-progress")
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 1
    assert items[0]["relation"] == "orders"
    assert items[0]["phase"] == "vacuuming indexes"
    assert items[0]["heap_blks_scanned"] == 750


async def test_vacuum_in_progress_ignores_stale_samples(
    authed_client: AsyncClient, target: Target
) -> None:
    """A 2-minute-old progress sample is already stale: the freshness horizon
    is 3x the activity cadence (30s), because the view only ever shows
    *currently running* vacuums."""
    from apps.collection.models import VacuumProgressSample

    await sync_to_async(VacuumProgressSample.objects.create)(
        target=target,
        sampled_at=timezone.now() - dt.timedelta(minutes=2),
        pid=1,
        database="pgeye",
        schema="public",
        relation="old",
        phase="done",
    )
    r = await authed_client.get(f"/api/collection/{target.id}/vacuum/in-progress")
    assert r.status_code == 200
    assert r.json()["items"] == []


async def test_vacuum_in_progress_answers_as_of_a_past_until(
    authed_client: AsyncClient, target: Target
) -> None:
    """With a past ``until``, the view shows what was running at that instant:
    not a vacuum that started after it, and not nothing because it is old."""
    from apps.collection.models import VacuumProgressSample

    until = timezone.now() - dt.timedelta(hours=2)
    for pid, relation, offset in ((1, "then", -10), (2, "later", 10)):
        await sync_to_async(VacuumProgressSample.objects.create)(
            target=target,
            sampled_at=until + dt.timedelta(seconds=offset),
            pid=pid,
            database="pgeye",
            schema="public",
            relation=relation,
            phase="scanning heap",
        )
    url = f"/api/collection/{target.id}/vacuum/in-progress"

    assert (await authed_client.get(url)).json()["items"] == []

    r = await authed_client.get(url, {"until": until.isoformat()})
    assert r.status_code == 200
    assert [i["relation"] for i in r.json()["items"]] == ["then"]


async def test_vacuum_analyzer_reads_state_as_of_a_past_until(
    authed_client: AsyncClient, target: Target
) -> None:
    """Change relation state after the requested historical cutoff."""
    from tests.seeds import seed_table_state

    now = timezone.now()
    await _seed_schema(target, relation="churn")
    for hours_ago, dead in ((3, 500), (1, 10)):
        await sync_to_async(seed_table_state)(
            target,
            relation="churn",
            at=now - dt.timedelta(hours=hours_ago),
            n_live_tup=1000,
            n_dead_tup=dead,
        )
    base = f"/api/collection/{target.id}/vacuum"
    past = {"until": (now - dt.timedelta(hours=2)).isoformat()}

    r = await authed_client.get(base, past)
    assert r.status_code == 200, r.content
    row = next(i for i in r.json()["items"] if i["relation"] == "churn")
    assert row["n_dead_tup"] == 500
    assert set(row["dead_tuple_history"]) == {500}
    summary = await authed_client.get(f"{base}/summary", past)
    assert summary.json()["tables_total"] == 1


async def test_vacuum_summary_counts(authed_client: AsyncClient, target: Target) -> None:
    """The summary tallies vacuum-due, never-vacuumed, and worst xid age."""
    await _seed_schema(
        target,
        relation="due",
        autovacuum_vacuum_threshold=10,
        autovacuum_vacuum_scale_factor=0.01,
        frozen_xid_age=1_500_000_000,
    )
    await _seed_bloat(target, relation="due", n_live=1000, n_dead=5000, last_vacuum=timezone.now())
    await _seed_schema(target, relation="fresh")
    await _seed_bloat(target, relation="fresh", n_live=100, n_dead=0)

    r = await authed_client.get(f"/api/collection/{target.id}/vacuum/summary")
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["tables_vacuum_due"] >= 1
    assert body["tables_never_vacuumed"] >= 1
    assert body["max_frozen_xid_age"] == 1_500_000_000


async def test_dropped_relation_absent_from_summary_and_list(
    authed_client: AsyncClient, target: Target
) -> None:
    """A relation whose schema snapshot lingers (never pruned) but whose last
    state row is older than the staleness bound - dropped or renamed - must
    not appear in the analyzer list or inflate the summary counts."""
    from tests.seeds import seed_table_state

    await _seed_schema(target, relation="live")
    await _seed_bloat(target, relation="live", n_live=100, n_dead=0)

    await _seed_schema(target, relation="ghost")
    await sync_to_async(seed_table_state)(
        target,
        relation="ghost",
        at=timezone.now() - dt.timedelta(hours=7),
        n_live_tup=1,
        n_dead_tup=0,
    )

    summary = (await authed_client.get(f"/api/collection/{target.id}/vacuum/summary")).json()
    assert summary["tables_total"] == 1

    rows = (await authed_client.get(f"/api/collection/{target.id}/vacuum")).json()
    names = {r["relation"] for r in rows["items"]}
    assert "live" in names
    assert "ghost" not in names


async def test_vacuum_dead_tuples_series(authed_client: AsyncClient, target: Target) -> None:
    """Cluster dead-tuple series sums the latest per-relation value per bucket."""

    from tests.seeds import seed_table_state

    at = timezone.now() - dt.timedelta(minutes=5)
    for rel, dead in (("a", 300), ("b", 200)):
        await sync_to_async(seed_table_state)(
            target, relation=rel, at=at, n_live_tup=1000, n_dead_tup=dead
        )

    r = await authed_client.get(
        f"/api/collection/{target.id}/vacuum/dead-tuples?minutes=60&bucket_seconds=600"
    )
    assert r.status_code == 200, r.content
    pts = [p for p in r.json()["points"] if p["dead_tuples"] is not None]
    assert pts, "expected at least one non-null bucket"
    assert max(p["dead_tuples"] for p in pts) == 500


async def test_vacuum_row_has_dead_tuple_sparkline(
    authed_client: AsyncClient, target: Target
) -> None:
    """Each analyzer row carries an hourly dead-tuple history for the sparkline."""
    await _seed_schema(target, relation="spark")
    await _seed_bloat(target, relation="spark", n_live=1000, n_dead=42)
    r = await authed_client.get(f"/api/collection/{target.id}/vacuum")
    assert r.status_code == 200, r.content
    row = next(i for i in r.json()["items"] if i["relation"] == "spark")
    assert isinstance(row["dead_tuple_history"], list)
    assert row["dead_tuple_history"] == [42]
