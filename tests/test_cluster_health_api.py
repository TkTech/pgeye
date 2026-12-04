from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from asgiref.sync import sync_to_async
from django.utils import timezone

if TYPE_CHECKING:
    from django.test import AsyncClient

    from apps.targets.models import Target


async def test_bgwriter_empty_endpoint(authed_client: AsyncClient, target: Target) -> None:
    r = await authed_client.get(f"/api/collection/{target.id}/bgwriter")
    assert r.status_code == 200
    body = r.json()
    assert "bucket_seconds" in body
    assert all(p["checkpoints_timed"] is None for p in body["points"])


async def test_bgwriter_returns_time_series(authed_client: AsyncClient, target: Target) -> None:
    """Compare bucketed writer statistics with the cumulative samples that produced them."""
    from apps.collection.models import BgwriterSample

    now = timezone.now()
    create = sync_to_async(BgwriterSample.objects.create)
    await create(
        target=target,
        sampled_at=now - dt.timedelta(minutes=55),
        checkpoints_timed=0,
        checkpoints_req=0,
        buffers_checkpoint=0,
    )
    await create(
        target=target,
        sampled_at=now,
        checkpoints_timed=2,
        checkpoints_req=1,
        buffers_checkpoint=100,
    )
    r = await authed_client.get(f"/api/collection/{target.id}/bgwriter?minutes=60")
    assert r.status_code == 200
    points = r.json()["points"]
    populated = [p for p in points if p["checkpoints_timed"] is not None]
    assert len(populated) == 1
    assert populated[0]["checkpoints_timed"] == 2
    assert populated[0]["checkpoints_req"] == 1


async def test_replication_endpoint(authed_client: AsyncClient, target: Target) -> None:
    from apps.collection.models import ReplicationSample

    await sync_to_async(ReplicationSample.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        pid=99,
        application_name="walreceiver",
        state="streaming",
        sync_state="async",
        replay_lag_bytes=4096,
    )
    r = await authed_client.get(f"/api/collection/{target.id}/replication")
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 1
    assert items[0]["application_name"] == "walreceiver"
    assert items[0]["replay_lag_bytes"] == 4096


@pytest.mark.parametrize(
    ("role", "applies", "met"), [("replica", False, True), ("primary", True, False)]
)
async def test_replication_sync_quorum_does_not_apply_on_a_standby(
    authed_client: AsyncClient, target: Target, role: str, applies: bool, met: bool
) -> None:
    """A standby carrying the primary's policy must not read as an unmet guarantee,
    and the page must agree with replication.sync_quorum_unmet."""
    from apps.collection.models import ServerSettingsSnapshot
    from apps.ingest.models import CollectorRead
    from tests.advisors.rules.helpers import run

    await CollectorRead.objects.acreate(
        target=target, source="replication", sampled_at=timezone.now()
    )
    target.server_info = {"primary_or_replica": role}
    await sync_to_async(target.save)(update_fields=["server_info"])
    await ServerSettingsSnapshot.objects.acreate(
        target=target,
        sampled_at=timezone.now(),
        settings=[{"name": "synchronous_standby_names", "value": "FIRST 1 (a)"}],
    )

    r = await authed_client.get(f"/api/collection/{target.id}/replication")
    assert r.status_code == 200
    quorum = r.json()["sync_quorum"]
    assert quorum["raw"] == "FIRST 1 (a)"
    assert quorum["applies"] is applies
    assert quorum["met"] is met
    alarms = await sync_to_async(run)(target, "replication.sync_quorum_unmet")
    assert bool(alarms) is not quorum["met"]


async def test_replication_ignores_stale_samples(
    authed_client: AsyncClient, target: Target
) -> None:
    from apps.collection.models import ReplicationSample

    await sync_to_async(ReplicationSample.objects.create)(
        target=target,
        sampled_at=timezone.now() - dt.timedelta(minutes=30),
        pid=1,
        application_name="old",
        state="streaming",
        sync_state="async",
    )
    r = await authed_client.get(f"/api/collection/{target.id}/replication")
    assert r.status_code == 200
    assert r.json()["items"] == []


async def test_replication_freshness_tracks_metrics_cadence(
    authed_client: AsyncClient, target: Target
) -> None:
    """The walsender freshness horizon is 3x the metrics cadence (180s), so a
    2-minute-old sample is current and a 4-minute-old one is stale. Pins the
    horizon to the cadence contract - a cadence change that starves this view
    must show up here."""
    from apps.collection.models import ReplicationSample

    for pid, age_min, app in [(1, 2, "fresh"), (2, 4, "stale")]:
        await sync_to_async(ReplicationSample.objects.create)(
            target=target,
            sampled_at=timezone.now() - dt.timedelta(minutes=age_min),
            pid=pid,
            application_name=app,
            state="streaming",
            sync_state="async",
        )
    r = await authed_client.get(f"/api/collection/{target.id}/replication")
    assert r.status_code == 200
    apps_seen = [i["application_name"] for i in r.json()["items"]]
    assert apps_seen == ["fresh"]


async def test_replication_as_of_a_past_instant(authed_client: AsyncClient, target: Target) -> None:
    """Add a later replica sample and read the earlier snapshot."""
    from apps.collection.models import ReplicationSample

    now = timezone.now()
    for minutes_ago, lag in [(31, 100), (20, 900)]:
        await sync_to_async(ReplicationSample.objects.create)(
            target=target,
            sampled_at=now - dt.timedelta(minutes=minutes_ago),
            pid=7,
            application_name="standby",
            state="streaming",
            sync_state="async",
            replay_lag_bytes=lag,
        )
    url = f"/api/collection/{target.id}/replication"
    until = now - dt.timedelta(minutes=30)

    r = await authed_client.get(url, {"until": until.isoformat()})

    assert r.status_code == 200
    assert [i["replay_lag_bytes"] for i in r.json()["items"]] == [100]
    assert (await authed_client.get(url)).json()["items"] == []


async def test_io_breakdown_aggregates_by_source(
    authed_client: AsyncClient, target: Target
) -> None:
    """Compare I/O counters across the reported sources."""
    from tests.seeds import seed_io_delta

    now = timezone.now()
    seed = sync_to_async(seed_io_delta)
    await seed(target, at=now - dt.timedelta(minutes=30), reads=40, writes=20)
    await seed(target, at=now, reads=60, writes=30)
    await seed(target, at=now, context="vacuum", reads=5, writes=0)

    r = await authed_client.get(f"/api/collection/{target.id}/io/breakdown?minutes=60")
    assert r.status_code == 200
    rows = r.json()["rows"]
    assert len(rows) == 2
    normal = next(row for row in rows if row["context"] == "normal")
    assert normal["backend_type"] == "client backend"
    assert normal["reads"] == 100
    assert normal["writes"] == 50


async def test_io_breakdown_carries_the_headline(
    authed_client: AsyncClient, target: Target
) -> None:
    """Headline and breakdown were separate endpoints running the identical
    aggregate. One response now carries both, so the page pays once."""
    from tests.seeds import seed_io_delta

    await sync_to_async(seed_io_delta)(target, reads=100, writes=50, hits=900)

    r = await authed_client.get(f"/api/collection/{target.id}/io/breakdown?minutes=60")
    assert r.status_code == 200
    headline = r.json()["headline"]
    assert headline["has_data"] is True
    assert headline["cache_hit_ratio"] == pytest.approx(0.9, abs=0.001)


async def test_io_breakdown_headline_empty_window(
    authed_client: AsyncClient, target: Target
) -> None:
    r = await authed_client.get(f"/api/collection/{target.id}/io/breakdown?minutes=60")
    assert r.status_code == 200
    body = r.json()
    assert body["rows"] == []
    assert body["headline"]["has_data"] is False
    assert body["headline"]["reads_per_sec"] == 0.0
    assert body["headline"]["cache_hit_ratio"] is None


async def test_io_series_gaps_agent_downtime_instead_of_zero(target: Target) -> None:
    """A bucket with no delta row anywhere must read NULL (a chart gap), not a
    real zero that looks like the database went quiet."""
    from apps.collection.api.io import _io_series
    from tests.seeds import seed_io_delta

    base = timezone.now().replace(second=0, microsecond=0)
    await sync_to_async(seed_io_delta)(target, at=base - dt.timedelta(minutes=4), reads=100)

    rows = await sync_to_async(_io_series)(
        str(target.id), base - dt.timedelta(minutes=10), timezone.now(), 60
    )
    reads = [r.reads for r in rows if r.backend_type == "client backend"]

    assert any(v == 100 for v in reads)  # the bucket that reported
    assert any(v is None for v in reads)  # an agent-down bucket gaps, not zero


async def test_io_series_endpoint_serializes_gap_buckets(
    authed_client: AsyncClient, target: Target
) -> None:
    """The gap NULLs must survive the response schema - a window containing
    agent downtime used to 500 on serialization."""
    from tests.seeds import seed_io_delta

    base = timezone.now().replace(second=0, microsecond=0)
    await sync_to_async(seed_io_delta)(target, at=base - dt.timedelta(minutes=4), reads=100)

    r = await authed_client.get(
        f"/api/collection/{target.id}/io/series?minutes=60&bucket_seconds=60"
    )
    assert r.status_code == 200
    points = r.json()["points"]
    assert any(p["reads"] == 100 for p in points)
    assert any(p["reads"] is None for p in points)


async def test_io_headline_rate_uses_observed_span_not_window(
    authed_client: AsyncClient, target: Target
) -> None:
    """Space observations inside a longer request window to exercise the rate denominator."""
    from tests.seeds import seed_io_delta

    now = timezone.now()
    seed = sync_to_async(seed_io_delta)
    for i in range(10):
        await seed(target, at=now - dt.timedelta(minutes=i), reads=60, writes=30)

    r = await authed_client.get(f"/api/collection/{target.id}/io/breakdown?minutes=60")
    assert r.status_code == 200
    headline = r.json()["headline"]
    assert headline["reads_per_sec"] == pytest.approx(1.0, abs=0.01)
    assert headline["writes_per_sec"] == pytest.approx(0.5, abs=0.01)


async def test_io_headline_single_delta_rates_over_one_cadence(
    authed_client: AsyncClient, target: Target
) -> None:
    from tests.seeds import seed_io_delta

    await sync_to_async(seed_io_delta)(target, reads=120, writes=60)

    r = await authed_client.get(f"/api/collection/{target.id}/io/breakdown?minutes=60")
    assert r.status_code == 200
    headline = r.json()["headline"]
    assert headline["reads_per_sec"] == pytest.approx(2.0, abs=0.01)
    assert headline["writes_per_sec"] == pytest.approx(1.0, abs=0.01)


async def test_locks_endpoint_returns_snapshots(authed_client: AsyncClient, target: Target) -> None:
    from apps.collection.models import LockSnapshot

    await sync_to_async(LockSnapshot.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        entries=[
            {
                "pid": 7,
                "locktype": "relation",
                "database": "pgeye",
                "schema": "public",
                "relation": "users",
                "mode": "AccessShareLock",
                "granted": True,
                "wait_event_type": "",
                "wait_event": "",
            }
        ],
    )
    r = await authed_client.get(f"/api/collection/{target.id}/locks?minutes=60")
    assert r.status_code == 200
    snaps = r.json()["snapshots"]
    assert len(snaps) == 1
    assert len(snaps[0]["entries"]) == 1
    assert snaps[0]["entries"][0]["relation"] == "users"
    assert snaps[0]["entries"][0]["granted"] is True


async def test_locks_endpoint_returns_blocking_pids(
    authed_client: AsyncClient, target: Target
) -> None:
    """When the agent observed a Lock wait, pg_blocking_pids populates the
    chain. The endpoint surfaces it so the UI can render 'pid 42 is
    blocking pids 7 and 9'."""
    from apps.collection.models import LockSnapshot

    await sync_to_async(LockSnapshot.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        entries=[
            {
                "pid": 7,
                "locktype": "relation",
                "database": "pgeye",
                "schema": "public",
                "relation": "users",
                "mode": "RowExclusiveLock",
                "granted": False,
                "wait_event_type": "Lock",
                "wait_event": "relation",
                "blocking_pids": [42, 99],
            },
            {
                "pid": 42,
                "locktype": "relation",
                "database": "pgeye",
                "schema": "public",
                "relation": "users",
                "mode": "AccessExclusiveLock",
                "granted": True,
                "wait_event_type": "",
                "wait_event": "",
                "blocking_pids": [],
            },
        ],
    )
    r = await authed_client.get(f"/api/collection/{target.id}/locks?minutes=60")
    assert r.status_code == 200
    entries = {e["pid"]: e for e in r.json()["snapshots"][0]["entries"]}
    assert entries[7]["blocking_pids"] == [42, 99]
    assert entries[42]["blocking_pids"] == []


async def test_lock_chains_enriches_every_node(authed_client: AsyncClient, target: Target) -> None:
    """The chain walk reaches the root holder, and every node is enriched
    from the same-sample BackendActivitySample (query text via fingerprint,
    transaction age, state)."""
    from apps.collection.models import (
        BackendActivitySample,
        LockSnapshot,
        StatementText,
    )

    now = timezone.now()
    await sync_to_async(LockSnapshot.objects.create)(
        target=target,
        sampled_at=now,
        entries=[
            {
                "pid": 7,
                "locktype": "relation",
                "database": "pgeye",
                "schema": "public",
                "relation": "users",
                "mode": "RowExclusiveLock",
                "granted": False,
                "wait_event_type": "Lock",
                "wait_event": "relation",
                "blocking_pids": [42],
            },
            {
                "pid": 42,
                "locktype": "relation",
                "database": "pgeye",
                "schema": "public",
                "relation": "users",
                "mode": "AccessExclusiveLock",
                "granted": True,
                "wait_event_type": "",
                "wait_event": "",
                "blocking_pids": [],
            },
        ],
    )
    await sync_to_async(StatementText.objects.create)(
        target=target,
        fingerprint=555,
        query_text="ALTER TABLE users ADD COLUMN x int",
    )
    await sync_to_async(BackendActivitySample.objects.create)(
        target=target,
        sampled_at=now,
        pid=42,
        database="pgeye",
        backend_type="client backend",
        state="idle in transaction",
        fingerprint=555,
        application_name="migrator",
        xact_start=now - dt.timedelta(minutes=5),
    )

    r = await authed_client.get(f"/api/collection/{target.id}/lock-chains?minutes=60")
    assert r.status_code == 200
    body = r.json()
    assert len(body["chains"]) == 1
    path = body["chains"][0]["path"]
    assert [n["pid"] for n in path] == [7, 42]
    root = path[1]
    assert root["granted"] is True
    assert root["query_text"] == "ALTER TABLE users ADD COLUMN x int"
    assert root["state"] == "idle in transaction"
    assert root["application_name"] == "migrator"
    assert root["xact_started_at"] is not None


async def test_prepared_lock_rows_are_visible_without_attributing_a_session(
    authed_client: AsyncClient, target: Target
) -> None:
    """Represent a prepared holder without assigning its lock to a live backend."""
    from apps.collection.models import LockSnapshot

    base = {"locktype": "relation", "database": "db", "schema": "public", "relation": "orders"}
    await LockSnapshot.objects.acreate(
        target=target,
        sampled_at=timezone.now(),
        entries=[
            {
                **base,
                "pid": 11,
                "granted": False,
                "mode": "AccessExclusiveLock",
                "blocking_pids": [0],
            },
            {**base, "pid": 0, "granted": True, "mode": "AccessShareLock"},
            {**base, "pid": 0, "granted": True, "mode": "RowShareLock"},
        ],
    )
    url = f"/api/collection/{target.pk}"
    raw = (await authed_client.get(f"{url}/locks")).json()["snapshots"][0]["entries"]
    assert {e["mode"] for e in raw if e["pid"] == 0} == {"AccessShareLock", "RowShareLock"}
    contention = (await authed_client.get(f"{url}/lock-contention")).json()
    assert contention["sessions"] == []
    (waiter,) = contention["waiters"]
    assert waiter["blocking_pids"] == [0]
    assert waiter["blocker_held_modes"] == {}
    (chain,) = (await authed_client.get(f"{url}/lock-chains")).json()["chains"]
    assert [(node["pid"], node["mode"]) for node in chain["path"]] == [
        (11, "AccessExclusiveLock"),
        (0, ""),
    ]


async def test_lock_chains_empty_when_no_contention(
    authed_client: AsyncClient, target: Target
) -> None:
    r = await authed_client.get(f"/api/collection/{target.id}/lock-chains?minutes=60")
    assert r.status_code == 200
    assert r.json()["chains"] == []


async def test_lock_contention_lists_direct_blockers_at_sample_time(
    authed_client: AsyncClient, target: Target
) -> None:
    """Resolve blockers using backend activity from the same observation as the locks."""
    from apps.collection.models import BackendActivitySample, LockSnapshot

    sampled = timezone.now() - dt.timedelta(hours=1)
    entries = [
        {
            "pid": 10,
            "mode": "AccessExclusiveLock",
            "locktype": "relation",
            "database": "store",
            "schema": "public",
            "relation": "inventory",
            "blocking_pids": [20, 30, 20],
        },
        {"pid": 20, "blocking_pids": [40]},
        {"pid": 50, "blocking_pids": [20, 0]},
        {
            "pid": 20,
            "granted": True,
            "locktype": "relation",
            "database": "store",
            "schema": "public",
            "relation": "inventory",
            "mode": "RowExclusiveLock",
        },
        {
            "pid": 20,
            "granted": True,
            "locktype": "relation",
            "database": "store",
            "schema": "public",
            "relation": "other_table",
            "mode": "AccessShareLock",
        },
        {"pid": 40, "granted": True},
    ]
    await LockSnapshot.objects.acreate(
        target=target, sampled_at=sampled, entries=entries, entries_truncated=3
    )
    await LockSnapshot.objects.acreate(target=target, sampled_at=timezone.now(), entries=[])
    for ts, name in [(sampled, "original"), (timezone.now(), "later")]:
        await BackendActivitySample.objects.acreate(
            target=target, sampled_at=ts, pid=20, application_name=name, client_addr="127.0.0.1"
        )

    url = f"/api/collection/{target.id}/lock-contention"
    response = await authed_client.get(
        url, {"until": (sampled + dt.timedelta(seconds=1)).isoformat()}
    )
    assert response.status_code == 200
    body = response.json()
    assert {w["pid"]: w["blocking_pids"] for w in body["waiters"]} == {
        10: [20, 30],
        20: [40],
        50: [0, 20],
    }
    assert body["waiters"][0]["relation"] == "inventory"
    assert body["waiters"][0]["blocker_held_modes"] == {"20": ["RowExclusiveLock"]}
    assert body["entries_truncated"] == 3
    assert [(s["pid"], s["application_name"], s["client_addr"]) for s in body["sessions"]] == [
        (20, "original", "127.0.0.1"),
    ]

    latest = (await authed_client.get(url)).json()
    assert latest["sampled_at"] and latest["waiters"] == []
    absent = (await authed_client.get(url, {"until": sampled.isoformat()})).json()
    assert absent == {"sampled_at": None, "waiters": [], "sessions": [], "entries_truncated": 0}

    exact = await authed_client.get(url, {"sampled_at": sampled.isoformat()})
    assert exact.json() == body
    missing = await authed_client.get(
        url, {"sampled_at": (sampled + dt.timedelta(microseconds=1)).isoformat()}
    )
    assert missing.json() == absent


async def test_lock_history_counts_simultaneous_client_waiters_and_preserves_gaps(
    authed_client: AsyncClient, target: Target
) -> None:
    """Count simultaneous client waiters and keep the gap where the agent supplied no sample."""
    from apps.collection.models import ActivitySample

    start = timezone.now().replace(second=0, microsecond=0) - dt.timedelta(hours=1)

    def event(kind: str, name: str, count: int) -> dict[str, str | int]:
        return {"wait_event_type": kind, "wait_event": name, "count": count}

    samples: list[tuple[int, list[dict[str, str | int]]]] = [
        (-1, [event("Lock", "relation", 90)]),
        (0, [event("Lock", "relation", 5)]),
        (10, [event("Lock", "relation", 1), event("Lock", "transactionid", 4)]),
        (20, [event("Lock", "transactionid", 2), event("IO", "DataFileRead", 12)]),
        (40, []),
        (65, [event("LWLock", "BufferMapping", 6)]),
        (180, [event("Lock", "tuple", 90)]),
    ]
    for seconds, events in samples:
        await ActivitySample.objects.acreate(
            target=target, sampled_at=start + dt.timedelta(seconds=seconds), wait_events=events
        )
    response = await authed_client.get(
        f"/api/collection/{target.id}/locks/history",
        {"minutes": 3, "until": (start + dt.timedelta(minutes=3)).isoformat()},
    )
    assert response.status_code == 200
    assert response.json()["bucket_seconds"] == 60
    busy, quiet, gap = response.json()["points"]
    assert (
        busy["samples"],
        busy["contended_samples"],
        busy["peak_waiters"],
        busy["latest_waiters"],
    ) == (4, 3, 5, 0)
    assert dt.datetime.fromisoformat(busy["latest_at"]) == start + dt.timedelta(seconds=40)
    assert dt.datetime.fromisoformat(busy["peak_at"]) == start + dt.timedelta(seconds=10)
    assert (
        quiet["samples"],
        quiet["contended_samples"],
        quiet["peak_waiters"],
        quiet["peak_at"],
    ) == (1, 0, 0, None)
    assert (gap["samples"], gap["peak_waiters"], gap["latest_waiters"], gap["peak_at"]) == (
        0,
        None,
        None,
        None,
    )


async def test_historical_replication_keeps_sampled_state_with_unknown_policy(
    authed_client: AsyncClient, target: Target
) -> None:
    """Read historical replica state without applying an unobserved synchronous standby policy."""
    from apps.collection.models import ReplicationSample, ServerSettingsSnapshot

    until = timezone.now() - dt.timedelta(minutes=10)
    await ReplicationSample.objects.acreate(
        target=target,
        sampled_at=until,
        pid=42,
        application_name="peer",
        sync_state="sync",
    )
    target.server_info = {"primary_or_replica": "replica"}
    await target.asave(update_fields=["server_info"])
    await ServerSettingsSnapshot.objects.acreate(
        target=target,
        sampled_at=timezone.now(),
        settings=[{"name": "synchronous_standby_names", "value": "FIRST 2 (*)"}],
    )

    response = await authed_client.get(
        f"/api/collection/{target.id}/replication", {"until": until.isoformat()}
    )
    assert response.status_code == 200
    body = response.json()
    assert body["sync_quorum"] is None
    assert [(r["sync_state"], r["in_quorum"]) for r in body["items"]] == [("sync", None)]
