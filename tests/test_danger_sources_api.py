from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from django.db.backends.utils import CursorWrapper

import datetime as dt
from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async
from django.utils import timezone

if TYPE_CHECKING:
    from collections.abc import Callable

    from django.test import AsyncClient

    from apps.targets.models import Target


async def test_replication_slots_empty(authed_client: AsyncClient, target: Target) -> None:
    r = await authed_client.get(f"/api/collection/{target.id}/replication-slots")
    assert r.status_code == 200
    assert r.json()["items"] == []


async def test_replication_slots_returns_latest_per_slot(
    authed_client: AsyncClient, target: Target
) -> None:
    """Give each slot more than one observation and inspect the returned state."""
    from apps.collection.models import ReplicationSlotSample

    now = timezone.now()
    await sync_to_async(ReplicationSlotSample.objects.create)(
        target=target,
        sampled_at=now - dt.timedelta(minutes=2),
        slot_name="slot_a",
        slot_type="logical",
        database="pgeye",
        active=True,
        wal_status="reserved",
        retained_wal_bytes=1024,
    )
    await sync_to_async(ReplicationSlotSample.objects.create)(
        target=target,
        sampled_at=now,
        slot_name="slot_a",
        slot_type="logical",
        database="pgeye",
        active=True,
        wal_status="reserved",
        retained_wal_bytes=2048,
    )
    await sync_to_async(ReplicationSlotSample.objects.create)(
        target=target,
        sampled_at=now,
        slot_name="slot_b",
        slot_type="physical",
        database="",
        active=False,
        wal_status="lost",
        retained_wal_bytes=10 * 1024 * 1024 * 1024,
    )

    r = await authed_client.get(f"/api/collection/{target.id}/replication-slots")
    assert r.status_code == 200
    items = {i["slot_name"]: i for i in r.json()["items"]}
    assert items["slot_a"]["retained_wal_bytes"] == 2048
    assert items["slot_b"]["wal_status"] == "lost"


async def test_replication_slots_as_of_a_past_instant(
    authed_client: AsyncClient, target: Target
) -> None:
    """Read slot history before its newest sample."""
    from apps.collection.models import ReplicationSlotSample

    now = timezone.now()
    for minutes_ago, retained in [(31, 1024), (20, 2048)]:
        await sync_to_async(ReplicationSlotSample.objects.create)(
            target=target,
            sampled_at=now - dt.timedelta(minutes=minutes_ago),
            slot_name="slot_a",
            slot_type="logical",
            database="pgeye",
            active=True,
            wal_status="reserved",
            retained_wal_bytes=retained,
        )
    url = f"/api/collection/{target.id}/replication-slots"
    until = now - dt.timedelta(minutes=30)

    r = await authed_client.get(url, {"until": until.isoformat()})

    assert r.status_code == 200
    assert [i["retained_wal_bytes"] for i in r.json()["items"]] == [1024]
    assert (await authed_client.get(url)).json()["items"] == []


async def test_replication_slots_series_empty(authed_client: AsyncClient, target: Target) -> None:
    """Empty window: every slot gets an empty ``items`` list and the response
    still carries ``since`` + ``bucket_seconds`` so the chart can render the
    zero-state without crashing."""
    r = await authed_client.get(f"/api/collection/{target.id}/replication-slots/series?minutes=60")
    assert r.status_code == 200
    body = r.json()
    assert body["items"] == []
    assert body["bucket_seconds"] > 0
    assert body["since"]


async def test_replication_slots_series_buckets_per_slot(
    authed_client: AsyncClient, target: Target
) -> None:
    """Two samples per slot at distinct timestamps should produce two
    distinct points per slot when the bucket is small enough to keep
    them apart. Also: zero-fill works - slots only sampled in one
    half of the window still appear across every bucket."""
    from apps.collection.models import ReplicationSlotSample

    now = timezone.now()

    async def _seed(slot_name: str, ago_seconds: int, retained_bytes: int) -> None:
        """Seed a replication slot observation at the requested time."""
        await sync_to_async(ReplicationSlotSample.objects.create)(
            target=target,
            sampled_at=now - dt.timedelta(seconds=ago_seconds),
            slot_name=slot_name,
            slot_type="logical",
            database="pgeye",
            active=True,
            wal_status="reserved",
            retained_wal_bytes=retained_bytes,
        )

    await _seed("slot_a", 600, 1_000_000)
    await _seed("slot_a", 60, 5_000_000)
    await _seed("slot_b", 300, 16_777_216)

    r = await authed_client.get(
        f"/api/collection/{target.id}/replication-slots/series?minutes=60&bucket_seconds=60"
    )
    assert r.status_code == 200
    body = r.json()
    by_slot = {s["slot_name"]: s for s in body["items"]}
    assert set(by_slot) == {"slot_a", "slot_b"}

    slot_a_values = [
        p["retained_wal_bytes"]
        for p in by_slot["slot_a"]["points"]
        if p["retained_wal_bytes"] is not None
    ]
    assert slot_a_values == [1_000_000, 5_000_000]

    slot_b_values = [
        p["retained_wal_bytes"]
        for p in by_slot["slot_b"]["points"]
        if p["retained_wal_bytes"] is not None
    ]
    assert slot_b_values == [16_777_216]


async def test_archiver_empty_returns_zero(authed_client: AsyncClient, target: Target) -> None:
    r = await authed_client.get(f"/api/collection/{target.id}/archiver")
    assert r.status_code == 200
    body = r.json()
    assert body["archived_count"] == 0
    assert body["failing"] is False
    assert body["sampled_at"] is None


async def test_archiver_failing_flag(authed_client: AsyncClient, target: Target) -> None:
    from apps.collection.models import ArchiverSample

    now = timezone.now()
    await sync_to_async(ArchiverSample.objects.create)(
        target=target,
        sampled_at=now,
        archived_count=100,
        failed_count=2,
        last_archived_wal="000000010000000000000010",
        last_archived_time=now - dt.timedelta(minutes=20),
        last_failed_wal="000000010000000000000012",
        last_failed_time=now - dt.timedelta(minutes=2),
    )
    r = await authed_client.get(f"/api/collection/{target.id}/archiver")
    assert r.status_code == 200
    body = r.json()
    assert body["failing"] is True
    assert body["archived_count"] == 100
    assert body["failed_count"] == 2


async def test_archiver_as_of_a_past_instant(authed_client: AsyncClient, target: Target) -> None:
    """Read the archiver state on the earlier side of a change."""
    from apps.collection.models import ArchiverSample

    now = timezone.now()
    earlier = now - dt.timedelta(minutes=50)
    await sync_to_async(ArchiverSample.objects.create)(
        target=target,
        sampled_at=earlier,
        archived_count=10,
        failed_count=1,
        last_archived_time=earlier - dt.timedelta(minutes=20),
        last_failed_time=earlier - dt.timedelta(minutes=2),
    )
    await sync_to_async(ArchiverSample.objects.create)(
        target=target,
        sampled_at=now - dt.timedelta(minutes=10),
        archived_count=20,
        failed_count=1,
        last_archived_time=now - dt.timedelta(minutes=11),
        last_failed_time=earlier - dt.timedelta(minutes=2),
    )
    until = now - dt.timedelta(minutes=30)

    r = await authed_client.get(
        f"/api/collection/{target.id}/archiver", {"until": until.isoformat()}
    )

    assert r.status_code == 200
    body = r.json()
    assert body["archived_count"] == 10
    assert body["failing"] is True


async def test_xmin_horizon_as_of_a_past_instant(
    authed_client: AsyncClient, target: Target
) -> None:
    """Choose the horizon measurement available at the historical cutoff."""
    from apps.collection.models import XminHorizonSample

    now = timezone.now()
    for minutes_ago, age, holder in [(50, 100, "pid=11"), (10, 999_999, "pid=22")]:
        await sync_to_async(XminHorizonSample.objects.create)(
            target=target,
            sampled_at=now - dt.timedelta(minutes=minutes_ago),
            oldest_xmin_age=age,
            oldest_xmin_source="backend",
            oldest_xmin_holder=holder,
        )
    until = now - dt.timedelta(minutes=30)

    r = await authed_client.get(
        f"/api/collection/{target.id}/xmin-horizon", {"until": until.isoformat()}
    )

    assert r.status_code == 200
    body = r.json()
    assert body["oldest_xmin_age"] == 100
    assert body["oldest_xmin_holder"] == "pid=11"


async def test_xmin_horizon_empty(authed_client: AsyncClient, target: Target) -> None:
    r = await authed_client.get(f"/api/collection/{target.id}/xmin-horizon")
    assert r.status_code == 200
    body = r.json()
    assert body["sampled_at"] is None
    assert body["oldest_xmin_age"] == 0
    assert body["oldest_xmin_source"] == ""


async def test_xmin_horizon_returns_latest_sample(
    authed_client: AsyncClient, target: Target
) -> None:
    """Supply competing horizon samples and identify the current holder."""
    from apps.collection.models import XminHorizonSample

    now = timezone.now()
    await sync_to_async(XminHorizonSample.objects.create)(
        target=target,
        sampled_at=now - dt.timedelta(minutes=2),
        oldest_xmin_age=100,
        oldest_xmin_source="backend",
        oldest_xmin_holder="pid=11",
    )
    await sync_to_async(XminHorizonSample.objects.create)(
        target=target,
        sampled_at=now,
        oldest_xmin_age=999_999,
        oldest_xmin_source="replication_slot",
        oldest_xmin_holder="stale_logical",
        backend_xmin_age=500,
        replication_slot_xmin_age=999_999,
        prepared_xact_xmin_age=0,
    )
    r = await authed_client.get(f"/api/collection/{target.id}/xmin-horizon")
    assert r.status_code == 200
    body = r.json()
    assert body["oldest_xmin_age"] == 999_999
    assert body["oldest_xmin_source"] == "replication_slot"
    assert body["oldest_xmin_holder"] == "stale_logical"
    assert body["backend_xmin_age"] == 500


async def test_archiver_healthy_when_success_newer(
    authed_client: AsyncClient, target: Target
) -> None:
    from apps.collection.models import ArchiverSample

    now = timezone.now()
    await sync_to_async(ArchiverSample.objects.create)(
        target=target,
        sampled_at=now,
        archived_count=1000,
        failed_count=5,
        last_archived_wal="x",
        last_archived_time=now - dt.timedelta(seconds=10),
        last_failed_wal="y",
        last_failed_time=now - dt.timedelta(hours=2),
    )
    r = await authed_client.get(f"/api/collection/{target.id}/archiver")
    assert r.status_code == 200
    assert r.json()["failing"] is False


def test_xmin_lookup_fetches_one_activity_sample_per_holder(target: Target) -> None:
    """Count activity rows fetched to resolve several horizon holders."""
    from django.db import connection

    from apps.collection.api.xmin import HorizonHolder, _enrich_backend_holders
    from apps.collection.models import BackendActivitySample, StatementText

    now = timezone.now()
    since = now - dt.timedelta(minutes=2)
    for minutes in (0, 1, 2, 3):
        BackendActivitySample.objects.create(
            target=target,
            pid=51,
            sampled_at=now - dt.timedelta(minutes=minutes),
            application_name=f"app-{minutes}",
            fingerprint=7,
        )
    StatementText.objects.create(target=target, fingerprint=7, query_text="SELECT $1")
    holders: list[HorizonHolder] = [
        {
            "oldest_xmin_source": "backend",
            "oldest_xmin_holder": name,
            "last_seen": seen,
            "peak_age": 0,
        }
        for name, seen in (
            ("pid=51", now - dt.timedelta(seconds=30)),
            ("pid=051", since),
            ("pid=52", now),
        )
    ]
    fetched = []

    def count_samples(
        execute: Callable[..., object],
        sql: str,
        params: list[object],
        many: bool,
        context: dict[str, CursorWrapper],
    ) -> object:
        """Count backend activity rows fetched while resolving horizon holders."""
        result = execute(sql, params, many, context)
        if "collection_backendactivitysample" in sql:
            fetched.append(context["cursor"].rowcount)
        return result

    with connection.execute_wrapper(count_samples), connection.cursor() as cur:
        _enrich_backend_holders(cur, str(target.pk), since, holders)
    assert [h.get("application_name") for h in holders] == ["app-1", "app-2", None]
    assert holders[0]["query_text"] == "SELECT $1"
    assert sum(fetched) == 2
