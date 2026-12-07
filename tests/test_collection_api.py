from __future__ import annotations

import datetime as dt
import uuid
from typing import TYPE_CHECKING

import pytest
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.collection.api.schemas import TableRow
from apps.collection.models import (
    ActivitySample,
    BackendActivitySample,
    DatabaseSample,
    DatabaseSizeSnapshot,
    StatementText,
)
from tests.seeds import seed_statement_delta

if TYPE_CHECKING:
    from collections.abc import Iterator

    from _pytest.mark.structures import ParameterSet
    from django.test import AsyncClient

    from apps.collection.models import StatementDelta
    from apps.targets.models import Target


async def _seed_statement(
    target: Target,
    *,
    fingerprint: int,
    query_text: str,
    calls: int,
    exec_ms: float,
    when: dt.datetime | None = None,
) -> StatementDelta:
    """Insert one delta row carrying the whole increment; the visible
    counter on the API equals the requested ``calls`` / ``exec_ms``."""
    await sync_to_async(StatementText.objects.get_or_create)(
        target=target,
        fingerprint=fingerprint,
        defaults={"query_text": query_text},
    )
    return await sync_to_async(seed_statement_delta)(
        target,
        fingerprint=fingerprint,
        database="pgeye",
        username="pgeye",
        at=when or timezone.now(),
        calls=calls,
        total_exec_time_ms=exec_ms,
        rows=calls,
        shared_blks_hit=900,
        shared_blks_read=100,
        wal_bytes=1024,
    )


def test_search_params_accept_only_postgres_text() -> None:
    from pydantic import ValidationError

    from apps.api.pagination import PageParams

    assert PageParams(q="orders_50%").q == "orders_50%"
    with pytest.raises(ValidationError):
        PageParams(q="a\x00b")


@pytest.mark.parametrize("endpoint", ["tables", "indexes", "statements"])
async def test_invalid_search_returns_validation_error(
    authed_client: AsyncClient, target: Target, endpoint: str
) -> None:
    response = await authed_client.get(f"/api/collection/{target.id}/{endpoint}", {"q": "a\x00b"})
    assert response.status_code == 422


async def test_statements_orders_by_total_time(authed_client: AsyncClient, target: Target) -> None:
    await _seed_statement(target, fingerprint=1, query_text="A", calls=5, exec_ms=10)
    await _seed_statement(target, fingerprint=2, query_text="B", calls=10, exec_ms=200)
    await _seed_statement(target, fingerprint=3, query_text="C", calls=2, exec_ms=50)

    r = await authed_client.get(f"/api/collection/{target.id}/statements?minutes=60&limit=10")
    assert r.status_code == 200
    items = r.json()["items"]
    assert [i["query_text"] for i in items] == ["B", "C", "A"]
    assert items[0]["mean_exec_time_ms"] == 20.0  # 200 / 10
    assert items[0]["cache_hit_ratio"] == 0.9


async def test_statements_window_excludes_old_rows(
    authed_client: AsyncClient, target: Target
) -> None:
    long_ago = timezone.now() - dt.timedelta(hours=3)
    await _seed_statement(
        target,
        fingerprint=1,
        query_text="old",
        calls=1,
        exec_ms=1,
        when=long_ago,
    )
    await _seed_statement(target, fingerprint=2, query_text="recent", calls=1, exec_ms=1)

    r = await authed_client.get(f"/api/collection/{target.id}/statements?minutes=60")
    texts = [i["query_text"] for i in r.json()["items"]]
    assert texts == ["recent"]


async def test_statements_aggregates_repeated_fingerprint(
    authed_client: AsyncClient, target: Target
) -> None:
    """Successive delta rows on the same fingerprint sum across the window."""
    now = timezone.now()
    await _seed_statement(
        target,
        fingerprint=7,
        query_text="repeat",
        calls=3,
        exec_ms=10,
        when=now - dt.timedelta(seconds=120),
    )
    await _seed_statement(
        target,
        fingerprint=7,
        query_text="repeat",
        calls=10,
        exec_ms=60,
        when=now - dt.timedelta(seconds=30),
    )
    r = await authed_client.get(f"/api/collection/{target.id}/statements?minutes=60")
    items = r.json()["items"]
    assert len(items) == 1
    assert items[0]["calls"] == 13
    assert items[0]["total_exec_time_ms"] == 70.0


def _collection_operations() -> Iterator[ParameterSet]:
    """Yield a test case for each collection endpoint declared in the OpenAPI schema."""
    from config.api import api

    for path, operations in api.get_openapi_schema()["paths"].items():
        if path.startswith("/api/collection/"):
            for method, operation in operations.items():
                yield pytest.param(method, path, id=operation["operationId"])


@pytest.mark.parametrize(("method", "path"), _collection_operations())
async def test_collection_target_hidden_across_orgs(
    authed_client: AsyncClient, method: str, path: str
) -> None:
    """Every collection operation must reject an existing target outside the active org."""
    from apps.accounts.models import Membership, Organization, User
    from apps.targets.models import Target, generate_ingest_token

    other_user = await sync_to_async(User.objects.create_user)(
        email="z2@z.com", password="otherpass99"
    )
    other_org = await sync_to_async(Organization.objects.create)(
        name="Other", slug="other-org-2", created_by=other_user
    )
    await sync_to_async(Membership.objects.create)(
        user=other_user, organization=other_org, role=Membership.Role.OWNER
    )
    _, digest = generate_ingest_token()
    other_target = await sync_to_async(Target.objects.create)(
        organization=other_org, name="other-target", ingest_token_hash=digest
    )
    await _seed_statement(
        other_target,
        fingerprint=99,
        query_text="leak",
        calls=99,
        exec_ms=999,
    )

    url = path.format(
        target_id=other_target.id,
        database="pgeye",
        schema_name="public",
        relation="users",
        index_name="users_pkey",
        recommendation_id=uuid.uuid4(),
        fingerprint="99",
        pid=123,
        started=1_700_000_000,
    )
    if path.endswith("/planner/completions"):
        response = await authed_client.get(url, {"database": "pgeye"})
    elif path.endswith("/planner/catalog"):
        response = await authed_client.post(
            url,
            {"database": "pgeye", "references": [{"name": "users"}]},
            content_type="application/json",
        )
    else:
        response = await getattr(authed_client, method)(url)
    assert response.status_code == 404, response.content
    assert response.json() == {"detail": "Target not found."}


async def test_activity_latest_returns_most_recent(
    authed_client: AsyncClient, target: Target
) -> None:
    older = timezone.now() - dt.timedelta(minutes=5)
    newer = timezone.now()
    await sync_to_async(ActivitySample.objects.create)(
        target=target,
        sampled_at=older,
        backends_active=1,
    )
    await sync_to_async(ActivitySample.objects.create)(
        target=target,
        sampled_at=newer,
        backends_active=42,
    )
    r = await authed_client.get(f"/api/collection/{target.id}/activity/latest")
    assert r.json()["sample"]["backends_active"] == 42


async def test_activity_latest_as_of_a_past_instant(
    authed_client: AsyncClient, target: Target
) -> None:
    """Place samples on either side of the requested cutoff."""
    now = timezone.now()
    for minutes_ago, active in [(50, 3), (10, 9)]:
        await sync_to_async(ActivitySample.objects.create)(
            target=target,
            sampled_at=now - dt.timedelta(minutes=minutes_ago),
            backends_active=active,
        )
    until = now - dt.timedelta(minutes=30)

    r = await authed_client.get(
        f"/api/collection/{target.id}/activity/latest", {"until": until.isoformat()}
    )

    assert r.status_code == 200
    assert r.json()["sample"]["backends_active"] == 3


async def test_activity_latest_empty(authed_client: AsyncClient, target: Target) -> None:
    r = await authed_client.get(f"/api/collection/{target.id}/activity/latest")
    assert r.json()["sample"] is None


@pytest.mark.parametrize(("value", "expected"), [("200", 200), ("lots", None), (None, None)])
async def test_activity_latest_reports_max_connections(
    authed_client: AsyncClient, target: Target, value: str | None, expected: int | None
) -> None:
    from apps.collection.models import ServerSettingsSnapshot

    url = f"/api/collection/{target.id}/activity/latest"
    r = await authed_client.get(url)
    assert r.json() == {"sample": None, "max_connections": None}

    await ServerSettingsSnapshot.objects.acreate(
        target=target,
        sampled_at=timezone.now(),
        settings=[{"name": "max_connections", "value": value}],
    )
    await sync_to_async(ActivitySample.objects.create)(
        target=target, sampled_at=timezone.now(), backends_active=7
    )
    body = (await authed_client.get(url)).json()
    assert body["max_connections"] == expected
    assert body["sample"]["backends_active"] == 7


async def test_wait_events_series_buckets_are_timezone_aware(
    authed_client: AsyncClient, target: Target
) -> None:
    """Compare wait-event bucket timestamps with timezone-aware instants."""
    now = timezone.now()
    for secs in (300, 60):
        await sync_to_async(ActivitySample.objects.create)(
            target=target,
            sampled_at=now - dt.timedelta(seconds=secs),
            backends_waiting=1,
            wait_events=[{"wait_event_type": "Lock", "wait_event": "relation", "count": 1}],
        )
    r = await authed_client.get(f"/api/collection/{target.id}/activity/series?minutes=60")
    series = r.json()["wait_events_series"]
    assert series, "expected a wait-events bucket"
    # Aware (carries a UTC offset), else the browser parses it as local and shifts.
    assert dt.datetime.fromisoformat(series[0]["bucket"]).tzinfo is not None


async def test_activity_series_bounds_long_window(
    authed_client: AsyncClient, target: Target
) -> None:
    """A 35-day query with 10-second buckets stays within the point budget."""
    from apps.accounts.models import Organization

    await Organization.objects.filter(pk=target.organization_id).aupdate(plan_id="team")
    minutes = 35 * 24 * 60
    response = await authed_client.get(
        f"/api/collection/{target.id}/activity/series?minutes={minutes}&bucket_seconds=10"
    )
    assert response.status_code == 200
    body = response.json()
    assert 1 < len(body["points"]) <= 1_200
    whole_intervals = minutes * 60 // body["bucket_seconds"]
    assert len(body["points"]) in (whole_intervals + 1, whole_intervals + 2)


def test_odd_activity_bucket_uses_same_instant_as_grid_in_any_session_timezone(
    target: Target,
) -> None:
    from django.db import connection, transaction

    from apps.collection.api._common import Window
    from apps.collection.api.activity import _fetch_activity_series

    now = timezone.now()
    ActivitySample.objects.create(target=target, sampled_at=now, backends_active=7)
    window = Window(
        since=now - dt.timedelta(minutes=5),
        until=now + dt.timedelta(seconds=1),
        minutes=5,
        live=True,
    )
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute("SET LOCAL TIME ZONE 'America/Montreal'")
        data = _fetch_activity_series(str(target.pk), window, 61)
    values = [p.backends_active for p in data.points if p.backends_active is not None]
    assert values == [7]


async def test_activity_series_reads_a_past_window(
    authed_client: AsyncClient, target: Target
) -> None:
    """Select an earlier activity window while newer samples exist."""
    now = timezone.now()
    for minutes_ago, active in [(50, 3), (10, 9)]:
        await sync_to_async(ActivitySample.objects.create)(
            target=target,
            sampled_at=now - dt.timedelta(minutes=minutes_ago),
            backends_active=active,
        )
    until = now - dt.timedelta(minutes=30)

    response = await authed_client.get(
        f"/api/collection/{target.id}/activity/series",
        {"minutes": 30, "until": until.isoformat()},
    )

    assert response.status_code == 200
    points = response.json()["points"]
    active = [p["backends_active"] for p in points]
    assert [value for value in active if value is not None] == [3]
    assert all(dt.datetime.fromisoformat(p["bucket"]) < until for p in points)


async def test_activity_series_share_one_bucket_grid(
    authed_client: AsyncClient, target: Target
) -> None:
    now = timezone.now()
    await sync_to_async(ActivitySample.objects.create)(
        target=target,
        sampled_at=now - dt.timedelta(minutes=50),
        backends_waiting=1,
        wait_events=[{"wait_event_type": "Lock", "wait_event": "relation", "count": 1}],
    )
    await sync_to_async(BackendActivitySample.objects.create)(
        target=target, sampled_at=now - dt.timedelta(minutes=50), pid=100, application_name="web"
    )

    series = (
        await authed_client.get(
            f"/api/collection/{target.id}/activity/series?minutes=60&bucket_seconds=300"
        )
    ).json()
    by_app = (
        await authed_client.get(
            f"/api/collection/{target.id}/activity/by-app/series?minutes=60&bucket_seconds=300"
        )
    ).json()

    points = [p["bucket"] for p in series["points"]]
    waits = sorted({w["bucket"] for w in series["wait_events_series"]})
    apps = sorted({p["bucket"] for p in by_app["points"]})
    assert points == waits == apps, "activity series must share one bucket grid"


async def test_activity_breakdowns_use_one_snapshot_per_bucket(
    authed_client: AsyncClient, target: Target
) -> None:
    """Put competing activity samples in one bucket to detect mixed snapshots."""
    now = timezone.now()
    base = now.replace(minute=now.minute // 5 * 5, second=0, microsecond=0) - dt.timedelta(
        minutes=5
    )
    for seconds, active, idle, event, waiting, app in (
        (0, 3, 5, "Lock", 2, "web"),
        (10, 4, 1, "IO", 4, "worker"),
    ):
        at = base + dt.timedelta(seconds=seconds)
        await ActivitySample.objects.acreate(
            target=target,
            sampled_at=at,
            backends_active=active,
            backends_idle=idle,
            backends_waiting=waiting,
            wait_events=[{"wait_event_type": event, "wait_event": event, "count": waiting}],
        )
        await BackendActivitySample.objects.abulk_create(
            [
                BackendActivitySample(target=target, sampled_at=at, pid=i, application_name=app)
                for i in range(active + idle)
            ]
        )

    path = f"/api/collection/{target.id}/activity"
    params = "?minutes=60&bucket_seconds=300"
    series = (await authed_client.get(f"{path}/series{params}")).json()
    [state] = [p for p in series["points"] if p["backends_active"] is not None]
    assert (state["backends_active"], state["backends_idle"], state["backends_waiting"]) == (
        3,
        5,
        2,
    )
    assert [(w["wait_event"], w["count"]) for w in series["wait_events_series"] if w["count"]] == [
        ("IO", 4)
    ]
    apps = (await authed_client.get(f"{path}/by-app/series{params}")).json()
    assert [(p["application_name"], p["count"]) for p in apps["points"] if p["count"]] == [
        ("web", 8)
    ]


async def test_wait_events_gap_where_the_agent_never_reported(
    authed_client: AsyncClient, target: Target
) -> None:
    # A bucket with no receipts is NULL (charts as a gap); a bucket the agent
    # reported with nothing blocked is a real 0. Collapsing the two would draw a
    # confident zero across an outage.
    now = timezone.now()
    await sync_to_async(ActivitySample.objects.create)(
        target=target,
        sampled_at=now - dt.timedelta(minutes=50),
        backends_waiting=1,
        wait_events=[{"wait_event_type": "Lock", "wait_event": "relation", "count": 1}],
    )
    await sync_to_async(ActivitySample.objects.create)(
        target=target, sampled_at=now - dt.timedelta(minutes=20), backends_waiting=0
    )

    r = await authed_client.get(
        f"/api/collection/{target.id}/activity/series?minutes=60&bucket_seconds=300"
    )
    counts = {w["bucket"]: w["count"] for w in r.json()["wait_events_series"]}
    assert 1 in counts.values(), "the blocked bucket keeps its count"
    assert 0 in counts.values(), "a reported bucket with nothing blocked is a real 0"
    assert None in counts.values(), "a bucket with no receipts stays NULL"


async def test_top_wait_events_ranks_by_peak_not_sum(
    authed_client: AsyncClient, target: Target
) -> None:
    """Rank a short peak against a wait event with a larger cumulative count."""
    now = timezone.now()
    for secs, count in ((300, 2), (120, 5), (60, 3)):
        await sync_to_async(ActivitySample.objects.create)(
            target=target,
            sampled_at=now - dt.timedelta(seconds=secs),
            backends_waiting=count,
            wait_events=[{"wait_event_type": "Lock", "wait_event": "relation", "count": count}],
        )
    r = await authed_client.get(f"/api/collection/{target.id}/activity/series?minutes=60")
    top = r.json()["top_wait_events"]
    assert top, "expected a top wait event"
    assert top[0]["wait_event"] == "relation"
    assert top[0]["count"] == 5


async def test_activity_backends_returns_enriched_latest(
    authed_client: AsyncClient, target: Target
) -> None:
    """Per-backend endpoint returns the most-recent sample's rows with query
    text joined from the fingerprint dictionary."""
    older = timezone.now() - dt.timedelta(minutes=5)
    newer = timezone.now()
    await sync_to_async(BackendActivitySample.objects.create)(
        target=target,
        sampled_at=older,
        pid=1,
        backend_type="client backend",
        state="active",
    )
    await sync_to_async(StatementText.objects.create)(
        target=target,
        fingerprint=777,
        query_text="x" * 900,
    )
    await sync_to_async(BackendActivitySample.objects.create)(
        target=target,
        sampled_at=newer,
        pid=10,
        database="pgeye",
        backend_type="client backend",
        state="active",
        fingerprint=777,
        application_name="api",
    )
    await sync_to_async(BackendActivitySample.objects.create)(
        target=target,
        sampled_at=newer,
        pid=11,
        backend_type="autovacuum worker",
        state="active",
    )

    r = await authed_client.get(f"/api/collection/{target.id}/activity/backends")
    assert r.status_code == 200
    body = r.json()
    pids = {b["pid"] for b in body["backends"]}
    assert pids == {10, 11}  # only the latest sample
    by_pid = {b["pid"]: b for b in body["backends"]}
    assert by_pid[10]["query_text"] == "x" * 500
    assert by_pid[11]["backend_type"] == "autovacuum worker"
    assert by_pid[11]["query_text"] is None


async def test_activity_backends_as_of_a_past_instant(
    authed_client: AsyncClient, target: Target
) -> None:
    """Choose backend activity from the requested historical snapshot."""
    now = timezone.now()
    for minutes_ago, pid in [(50, 1), (10, 2)]:
        await sync_to_async(BackendActivitySample.objects.create)(
            target=target,
            sampled_at=now - dt.timedelta(minutes=minutes_ago),
            pid=pid,
            backend_type="client backend",
            state="active",
        )
    until = now - dt.timedelta(minutes=30)

    r = await authed_client.get(
        f"/api/collection/{target.id}/activity/backends", {"until": until.isoformat()}
    )

    assert r.status_code == 200
    body = r.json()
    assert [b["pid"] for b in body["backends"]] == [1]
    sampled_at = dt.datetime.fromisoformat(body["sampled_at"])
    assert abs(sampled_at - (now - dt.timedelta(minutes=50))) < dt.timedelta(milliseconds=1)


async def test_activity_backends_empty(authed_client: AsyncClient, target: Target) -> None:
    r = await authed_client.get(f"/api/collection/{target.id}/activity/backends")
    assert r.status_code == 200
    body = r.json()
    assert body["sampled_at"] is None
    assert body["backends"] == []


async def test_databases_aggregates_per_database(
    authed_client: AsyncClient, target: Target
) -> None:
    """Three successive cumulative readings per database. Total
    increment over the baseline equals the most-recent counter value."""
    now = timezone.now()
    base_ts = now - dt.timedelta(minutes=55)
    create = sync_to_async(DatabaseSample.objects.create)
    await create(target=target, database="pgeye", sampled_at=base_ts)
    await create(target=target, database="postgres", sampled_at=base_ts)
    for i, secs in enumerate([300, 200, 60], start=1):
        await create(
            target=target,
            database="pgeye",
            xact_commit=10 * i,
            blks_hit=90 * i,
            blks_read=10 * i,
            sampled_at=now - dt.timedelta(seconds=secs),
        )
        await create(
            target=target,
            database="postgres",
            xact_commit=1 * i,
            blks_hit=8 * i,
            blks_read=2 * i,
            sampled_at=now - dt.timedelta(seconds=secs),
        )
    await DatabaseSizeSnapshot.objects.acreate(
        target=target, database="pgeye", sampled_at=now - dt.timedelta(days=4), size_bytes=1000
    )
    r = await authed_client.get(f"/api/collection/{target.id}/databases?minutes=60")
    items = {x["database"]: x for x in r.json()["items"]}
    assert items["pgeye"]["size_bytes"] is None
    assert items["pgeye"]["xact_commit"] == 30
    assert items["pgeye"]["cache_hit_ratio"] == 0.9
    assert items["postgres"]["xact_commit"] == 3


async def test_databases_size_is_as_of_the_window_end(
    authed_client: AsyncClient, target: Target
) -> None:
    """Measure a database before and after the requested window ends."""
    now = timezone.now()
    for minutes_ago, commits, size in [(50, 0, 100), (10, 5, 200)]:
        at = now - dt.timedelta(minutes=minutes_ago)
        await sync_to_async(DatabaseSample.objects.create)(
            target=target, database="app", xact_commit=commits, sampled_at=at
        )
        await sync_to_async(DatabaseSizeSnapshot.objects.create)(
            target=target, database="app", size_bytes=size, sampled_at=at
        )
    until = now - dt.timedelta(minutes=30)

    r = await authed_client.get(
        f"/api/collection/{target.id}/databases", {"minutes": 30, "until": until.isoformat()}
    )

    assert r.status_code == 200
    items = {x["database"]: x for x in r.json()["items"]}
    assert items["app"]["size_bytes"] == 100


async def test_databases_window_is_clamped_to_the_plan(
    authed_client: AsyncClient, target: Target
) -> None:
    """Request more database history than the organization's plan permits."""

    org = target.organization
    org.plan_id = "trial"
    await sync_to_async(org.save)(update_fields=["plan"])

    now = timezone.now()
    create = sync_to_async(DatabaseSample.objects.create)
    await create(target=target, database="app", sampled_at=now - dt.timedelta(days=40))
    await create(
        target=target, database="app", xact_commit=1000, sampled_at=now - dt.timedelta(days=39)
    )
    await create(
        target=target, database="app", xact_commit=1000, sampled_at=now - dt.timedelta(minutes=30)
    )
    await create(
        target=target, database="app", xact_commit=1005, sampled_at=now - dt.timedelta(minutes=10)
    )

    r = await authed_client.get(f"/api/collection/{target.id}/databases?minutes=50400")
    items = {x["database"]: x for x in r.json()["items"]}
    assert items["app"]["xact_commit"] == 5


async def test_backends_by_app_counts_concurrency_not_pid_churn(target: Target) -> None:
    """A pool that churns pids across samples is one backend, not many."""
    from apps.collection.api._common import Window
    from apps.collection.api.activity import _backends_by_app_series

    now = timezone.now()
    base = now.replace(second=0, microsecond=0) - dt.timedelta(minutes=2)
    create = sync_to_async(BackendActivitySample.objects.create)
    await create(target=target, sampled_at=base, pid=100, application_name="web")
    await create(
        target=target, sampled_at=base + dt.timedelta(seconds=10), pid=200, application_name="web"
    )

    window = Window(since=now - dt.timedelta(minutes=5), until=now, minutes=5, live=True)
    rows = await sync_to_async(_backends_by_app_series)(str(target.id), window, 300)

    web = [r for r in rows if r.application_name == "web"]
    reported = [r for r in web if r.count is not None]
    assert len(reported) == 1
    assert reported[0].count == 1


async def test_tables_top_by_activity(authed_client: AsyncClient, target: Target) -> None:
    """Order table activity using counters from the requested window."""
    from tests.seeds import seed_table_activity, seed_table_state

    for relation, scans in [("hot", 1000), ("cold", 5), ("warm", 100)]:
        await sync_to_async(seed_table_activity)(target, relation=relation, idx_scan=scans)
        await sync_to_async(seed_table_state)(
            target,
            relation=relation,
            n_live_tup=1000,
            n_dead_tup=200 if relation == "hot" else 5,
        )
    r = await authed_client.get(
        f"/api/collection/{target.id}/tables?minutes=60&limit=10&sort=idx_scan:desc"
    )
    items = r.json()["items"]
    assert [i["relation"] for i in items] == ["hot", "warm", "cold"]
    assert items[0]["dead_ratio"] > 0.1


async def test_target_404_for_unknown_id(authed_client: AsyncClient) -> None:
    r = await authed_client.get(f"/api/collection/{uuid.uuid4()}/statements")
    assert r.status_code == 404


async def test_tables_hide_orphan_timescale_internal_rows(
    authed_client: AsyncClient, target: Target
) -> None:
    """Seed internal relations without a visible TimescaleDB parent."""
    from apps.collection.models import RelationIdentity, RelationSizeState

    now = timezone.now()

    async def seed(
        schema: str, relation: str, total: int, parents: tuple[str, ...] = ("", "")
    ) -> None:
        """Create a size measurement with the supplied parent attribution."""
        ident, _ = await sync_to_async(RelationIdentity.objects.get_or_create)(
            target=target,
            database="pgeye",
            schema=schema,
            relation=relation,
            defaults={"parent_schema": parents[0], "parent_relation": parents[1]},
        )
        await sync_to_async(RelationSizeState.objects.create)(
            target=target, identity=ident, sampled_at=now, total_bytes=total
        )

    await seed("public", "events", 1000)
    await seed("_timescaledb_internal", "_hyper_1_1_chunk", 500, parents=("public", "events"))
    await seed("_timescaledb_internal", "compress_hyper_2_7_chunk", 800)

    r = await authed_client.get(f"/api/collection/{target.id}/tables?minutes=60")
    rolled = {i["relation"]: i for i in r.json()["items"]}
    assert "compress_hyper_2_7_chunk" not in rolled
    assert rolled["events"]["total_bytes"] == 1500

    r = await authed_client.get(f"/api/collection/{target.id}/tables?minutes=60&expanded=true")
    expanded = [i["relation"] for i in r.json()["items"]]
    assert "_hyper_1_1_chunk" in expanded
    assert "compress_hyper_2_7_chunk" not in expanded


async def test_rolled_growth_includes_retired_and_new_leaves(
    authed_client: AsyncClient, target: Target
) -> None:
    """Change family membership between size measurements and compare the resulting growth."""
    from tests.seeds import seed_relation_size

    now = timezone.now()
    for name, age_hours, size in [
        ("family", 25, 10),
        ("old", 25, 100),
        ("family", 0, 10),
        ("new", 0, 60),
    ]:
        await sync_to_async(seed_relation_size)(
            target,
            relation=name,
            parents=("", "") if name == "family" else ("public", "family"),
            at=now - dt.timedelta(hours=age_hours),
            total_bytes=size,
        )
    response = await authed_client.get(f"/api/collection/{target.id}/tables?minutes=1440")
    family = next(row for row in response.json()["items"] if row["relation"] == "family")
    assert family["total_bytes"] == 70
    assert family["growth_bytes"] == -40


async def _past_tables(
    authed_client: AsyncClient, target: Target, until: dt.datetime, **params: str | int
) -> dict[str, TableRow]:
    """Fetch the table page as of a past snapshot."""
    r = await authed_client.get(
        f"/api/collection/{target.id}/tables",
        {"minutes": 60, "until": until.isoformat(), **params},
    )
    assert r.status_code == 200, r.content
    rows = (TableRow.model_validate(item) for item in r.json()["items"])
    return {row.relation: row for row in rows}


async def test_tables_read_state_as_of_a_past_range(
    authed_client: AsyncClient, target: Target
) -> None:
    """Read a previous table state while a newer gauge exists."""
    from tests.seeds import seed_relation_size, seed_table_state

    now = timezone.now()
    for hours, size, live, dead in [(3, 100, 10, 1), (0.5, 500, 50, 5)]:
        at = now - dt.timedelta(hours=hours)
        await sync_to_async(seed_relation_size)(target, relation="orders", at=at, total_bytes=size)
        await sync_to_async(seed_table_state)(
            target, relation="orders", at=at, n_live_tup=live, n_dead_tup=dead
        )

    rows = await _past_tables(authed_client, target, now - dt.timedelta(hours=2))
    row = rows["orders"]
    assert (row.total_bytes, row.n_live_tup, row.n_dead_tup) == (100, 10, 1)


async def test_tables_list_a_relation_that_was_live_as_of_a_past_range(
    authed_client: AsyncClient, target: Target
) -> None:
    from tests.seeds import seed_table_state

    now = timezone.now()
    await sync_to_async(seed_table_state)(
        target, relation="retired", at=now - dt.timedelta(hours=8)
    )

    assert "retired" in await _past_tables(authed_client, target, now - dt.timedelta(hours=7))
    r = await authed_client.get(f"/api/collection/{target.id}/tables?minutes=60")
    assert r.json()["items"] == []


async def test_past_growth_ignores_growth_after_the_window(
    authed_client: AsyncClient, target: Target
) -> None:
    """Place growth beyond the historical upper bound."""
    from tests.seeds import seed_relation_size

    now = timezone.now()
    for name, hours, size in [
        ("family", 4, 10),
        ("part", 4, 100),
        ("part", 2.5, 130),
        ("part", 1, 900),
    ]:
        await sync_to_async(seed_relation_size)(
            target,
            relation=name,
            parents=("", "") if name == "family" else ("public", "family"),
            at=now - dt.timedelta(hours=hours),
            total_bytes=size,
        )
    until = now - dt.timedelta(hours=2)

    rolled = await _past_tables(authed_client, target, until)
    assert (rolled["family"].total_bytes, rolled["family"].growth_bytes) == (140, 30)
    expanded = await _past_tables(authed_client, target, until, expanded="true")
    assert (expanded["part"].total_bytes, expanded["part"].growth_bytes) == (130, 30)


async def _seed_compared_tables(target: Target) -> dt.datetime:
    """Two tables active in the current hour, one of them in the hour before
    too. Returns the end of that earlier hour."""
    from tests.seeds import seed_table_activity, seed_table_state

    now = timezone.now()
    for relation in ("steady", "fresh"):
        await sync_to_async(seed_table_state)(target, relation=relation)
        await sync_to_async(seed_table_activity)(
            target, relation=relation, at=now - dt.timedelta(minutes=30), seq_scan=7, idx_scan=70
        )
    await sync_to_async(seed_table_activity)(
        target,
        relation="steady",
        at=now - dt.timedelta(minutes=90),
        seq_scan=1,
        idx_scan=2,
        n_tup_ins=3,
        n_tup_upd=4,
        n_tup_del=5,
    )
    return now - dt.timedelta(minutes=60)


async def _compared_tables(
    authed_client: AsyncClient, target: Target, compare_until: dt.datetime, **params: str | int
) -> dict[str, TableRow]:
    """Request the table list with both measurement windows."""
    r = await authed_client.get(
        f"/api/collection/{target.id}/tables",
        {"minutes": 60, "compare_until": compare_until.isoformat(), **params},
    )
    assert r.status_code == 200
    rows = (TableRow.model_validate(item) for item in r.json()["items"])
    return {row.relation: row for row in rows}


async def test_tables_compare_returns_the_earlier_window(
    authed_client: AsyncClient, target: Target
) -> None:
    rows = await _compared_tables(authed_client, target, await _seed_compared_tables(target))
    assert rows["steady"].idx_scan == 70
    assert rows["steady"].was is not None
    assert rows["steady"].was.model_dump() == {
        "seq_scan": 1,
        "idx_scan": 2,
        "n_tup_ins": 3,
        "n_tup_upd": 4,
        "n_tup_del": 5,
    }


async def test_tables_compare_reads_an_idle_table_as_zeros(
    authed_client: AsyncClient, target: Target
) -> None:
    rows = await _compared_tables(authed_client, target, await _seed_compared_tables(target))
    assert rows["fresh"].idx_scan == 70
    assert rows["fresh"].was is not None
    assert set(rows["fresh"].was.model_dump().values()) == {0}


async def test_tables_omit_was_without_a_comparison(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_compared_tables(target)
    r = await authed_client.get(f"/api/collection/{target.id}/tables?minutes=60")
    assert r.status_code == 200
    assert [i["was"] for i in r.json()["items"]] == [None, None]


async def test_tables_compare_rolls_up_partitions(
    authed_client: AsyncClient, target: Target
) -> None:
    """Compare the same partition family across measurement windows."""
    from tests.seeds import seed_table_activity, seed_table_state

    now = timezone.now()
    earlier = now - dt.timedelta(minutes=90)
    parents = ("public", "events")
    await sync_to_async(seed_table_state)(target, relation="events")
    for part, scans in [("events_2026_01", 10), ("events_2026_02", 20)]:
        await sync_to_async(seed_table_state)(target, relation=part, parents=parents)
        await sync_to_async(seed_table_activity)(
            target, relation=part, parents=parents, at=earlier, idx_scan=scans
        )
    await sync_to_async(seed_table_activity)(
        target, relation="events_2025_12", parents=parents, at=earlier, idx_scan=400
    )
    await sync_to_async(seed_table_activity)(
        target,
        relation="events_2026_02",
        parents=parents,
        at=now - dt.timedelta(minutes=30),
        idx_scan=1000,
    )
    compare_until = now - dt.timedelta(minutes=60)

    rows = await _compared_tables(authed_client, target, compare_until)
    assert rows["events"].idx_scan == 1000
    assert rows["events"].was is not None
    assert rows["events"].was.idx_scan == 430

    rows = await _compared_tables(authed_client, target, compare_until, expanded="true")
    assert rows["events"].was is not None
    assert rows["events"].was.idx_scan == 0
    assert rows["events_2026_01"].was is not None
    assert rows["events_2026_01"].was.idx_scan == 10
    assert rows["events_2026_02"].was is not None
    assert rows["events_2026_02"].was.idx_scan == 20


_MIB = 1024 * 1024


async def _seed_summary_table(
    target: Target,
    relation: str,
    *,
    opened: int | None = None,
    size: int,
    seq: int = 0,
    idx: int = 0,
    live: int = 0,
    dead: int = 0,
    parents: tuple[str, str] = ("", ""),
) -> None:
    """Seed matching size and activity records for the same table."""
    from tests.seeds import seed_relation_size, seed_table_activity, seed_table_state

    now = timezone.now()
    if opened is not None:
        await sync_to_async(seed_relation_size)(
            target,
            relation=relation,
            parents=parents,
            at=now - dt.timedelta(hours=25),
            total_bytes=opened,
        )
    await sync_to_async(seed_relation_size)(
        target, relation=relation, parents=parents, at=now, total_bytes=size
    )
    await sync_to_async(seed_table_activity)(
        target, relation=relation, parents=parents, at=now, seq_scan=seq, idx_scan=idx
    )
    await sync_to_async(seed_table_state)(
        target, relation=relation, parents=parents, at=now, n_live_tup=live, n_dead_tup=dead
    )


async def test_table_summary_totals_and_top_rows_agree_with_the_list(
    authed_client: AsyncClient, target: Target
) -> None:
    """Compare the summary's totals and leaders with rows from the table list."""
    await _seed_summary_table(
        target, "orders", opened=20 * _MIB, size=30 * _MIB, seq=50, idx=5, live=1000, dead=10
    )
    await _seed_summary_table(target, "events", size=0)
    await _seed_summary_table(
        target,
        "events_p1",
        opened=40 * _MIB,
        size=41 * _MIB,
        seq=7,
        idx=100,
        live=100,
        dead=900,
        parents=("public", "events"),
    )
    await _seed_summary_table(target, "tiny", size=_MIB, seq=9999)

    root = f"/api/collection/{target.id}"
    r = await authed_client.get(f"{root}/tables/summary", {"minutes": 1440})
    assert r.status_code == 200, r.content
    body = r.json()

    def ref(relation: str, value: int) -> dict[str, str | int]:
        return {"database": "pgeye", "schema_name": "public", "relation": relation, "value": value}

    assert body == {
        "tables_total": 3,
        "total_bytes": 72 * _MIB,
        "growth_bytes": 11 * _MIB,
        "seq_scan": 10056,
        "idx_scan": 105,
        "live_tuples": 1100,
        "dead_tuples": 910,
        "top_growth": ref("orders", 10 * _MIB),
        "top_seq_scan": ref("orders", 50),
        "top_dead": ref("events", 900),
    }

    r = await authed_client.get(f"{root}/tables", {"minutes": 1440, "sort": "growth_bytes:desc"})
    items = r.json()["items"]
    assert body["tables_total"] == len(items)
    for field, column in [
        ("total_bytes", "total_bytes"),
        ("growth_bytes", "growth_bytes"),
        ("seq_scan", "seq_scan"),
        ("idx_scan", "idx_scan"),
        ("live_tuples", "n_live_tup"),
        ("dead_tuples", "n_dead_tup"),
    ]:
        assert body[field] == sum(item[column] for item in items)
    assert (items[0]["relation"], items[0]["growth_bytes"]) == ("orders", 10 * _MIB)


async def test_table_summary_names_no_top_row_without_a_candidate(
    authed_client: AsyncClient, target: Target
) -> None:
    url = f"/api/collection/{target.id}/tables/summary"
    body = (await authed_client.get(url)).json()
    assert body["tables_total"] == 0
    assert body["total_bytes"] == 0

    await _seed_summary_table(target, "tiny", size=_MIB, seq=9999)
    body = (await authed_client.get(url)).json()
    assert body["tables_total"] == 1
    assert body["seq_scan"] == 9999
    assert (body["top_growth"], body["top_seq_scan"], body["top_dead"]) == (None, None, None)


async def test_table_total_size_series_sums_live_relations(
    authed_client: AsyncClient, target: Target
) -> None:
    """Aggregate only relations with live size measurements at each sample time."""
    from tests.seeds import seed_relation_size

    now = timezone.now()
    for relation, schema, minutes_ago, size in [
        ("orders", "public", 90, 100),
        ("events", "public", 30, 50),
        ("compress_hyper_2_7_chunk", "_timescaledb_internal", 90, 800),
    ]:
        await sync_to_async(seed_relation_size)(
            target,
            relation=relation,
            schema=schema,
            at=now - dt.timedelta(minutes=minutes_ago),
            total_bytes=size,
        )

    root = f"/api/collection/{target.id}"
    r = await authed_client.get(f"{root}/tables/size-series", {"minutes": 60})
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["bucket_seconds"] == 600
    sizes = [point["total_bytes"] for point in body["points"]]
    assert (sizes[0], sizes[-1]) == (100, 150)

    summary = (await authed_client.get(f"{root}/tables/summary", {"minutes": 60})).json()
    assert summary["total_bytes"] == sizes[-1]


async def test_timescale_overview_counts_both_failure_statuses(
    authed_client: AsyncClient, target: Target
) -> None:
    """Include both failure statuses when counting unsuccessful TimescaleDB jobs."""
    from apps.collection.models import TimescaleJobStat

    for job_id, status in enumerate(("Error", "FAILED", "Success", "")):
        await TimescaleJobStat.objects.acreate(
            target=target,
            database="db",
            job_id=job_id,
            last_run_status=status,
            sampled_at=timezone.now(),
        )
    response = await authed_client.get(f"/api/collection/{target.id}/timescale/overview")
    assert response.status_code == 200
    assert response.json()["failing_job_count"] == 2


async def test_disabled_target_telemetry_is_hidden_until_reenabled(
    authed_client: AsyncClient, target: Target
) -> None:
    from apps.targets.models import Target

    url = f"/api/collection/{target.id}/activity/latest"
    await Target.objects.filter(pk=target.pk).aupdate(status=Target.Status.DISABLED)
    assert (await authed_client.get(url)).status_code == 404
    await Target.objects.filter(pk=target.pk).aupdate(status=Target.Status.ACTIVE)
    assert (await authed_client.get(url)).status_code == 200
