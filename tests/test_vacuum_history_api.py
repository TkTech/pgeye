from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async
from django.utils import timezone

if TYPE_CHECKING:
    from django.test import AsyncClient

    from apps.collection.models import VacuumProgressSample
    from apps.targets.models import Target


async def _seed(
    target: Target, *, sampled_at: dt.datetime, pid: int, relation: str = "t", **fields: object
) -> VacuumProgressSample:
    """Record one progress sample for a vacuum at the requested instant."""
    from apps.collection.models import VacuumProgressSample

    return await sync_to_async(VacuumProgressSample.objects.create)(
        target=target,
        sampled_at=sampled_at,
        pid=pid,
        database="pgeye",
        schema="public",
        relation=relation,
        phase=fields.pop("phase", "scanning heap"),
        **fields,
    )


async def test_vacuum_history_empty(authed_client: AsyncClient, target: Target) -> None:
    r = await authed_client.get(
        f"/api/collection/{target.id}/vacuum/runs?database=pgeye&schema_name=public&relation=t"
    )
    assert r.status_code == 200
    assert r.json()["items"] == []


async def test_vacuum_history_single_run(authed_client: AsyncClient, target: Target) -> None:
    """Reconstruct one run from its individual progress samples."""
    now = timezone.now()
    await _seed(
        target,
        sampled_at=now - dt.timedelta(seconds=60),
        pid=1234,
        phase="scanning heap",
        num_dead_tuples=100,
        heap_blks_total=1000,
    )
    await _seed(
        target,
        sampled_at=now - dt.timedelta(seconds=30),
        pid=1234,
        phase="vacuuming indexes",
        num_dead_tuples=500,
        heap_blks_total=1000,
        index_vacuum_count=1,
    )
    await _seed(
        target,
        sampled_at=now,
        pid=1234,
        phase="vacuuming heap",
        num_dead_tuples=500,
        heap_blks_total=1000,
        heap_blks_vacuumed=800,
        index_vacuum_count=1,
    )

    r = await authed_client.get(
        f"/api/collection/{target.id}/vacuum/runs?database=pgeye&schema_name=public&relation=t"
    )
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 1
    item = items[0]
    assert item["pid"] == 1234
    assert item["samples"] == 3
    assert set(item["phases"]) == {"scanning heap", "vacuuming indexes", "vacuuming heap"}
    assert item["peak_dead_tuples"] == 500
    assert item["heap_blks_total"] == 1000
    assert item["heap_blks_vacuumed_max"] == 800
    assert item["index_vacuum_passes"] == 1
    assert 55.0 <= item["duration_seconds"] <= 65.0


async def test_vacuum_history_splits_runs_by_gap(
    authed_client: AsyncClient, target: Target
) -> None:
    """Same pid samples separated by more than the run-gap threshold (60s -
    six missed activity samples) are two runs: the progress view is empty
    between vacuums, so a hole means the previous vacuum ended."""
    now = timezone.now()
    await _seed(
        target, sampled_at=now - dt.timedelta(hours=4, minutes=1), pid=999, phase="scanning heap"
    )
    await _seed(target, sampled_at=now - dt.timedelta(hours=4), pid=999, phase="vacuuming heap")
    await _seed(
        target, sampled_at=now - dt.timedelta(hours=3, minutes=49), pid=999, phase="scanning heap"
    )
    await _seed(
        target, sampled_at=now - dt.timedelta(hours=3, minutes=48), pid=999, phase="vacuuming heap"
    )

    r = await authed_client.get(
        f"/api/collection/{target.id}/vacuum/runs?database=pgeye&schema_name=public&relation=t"
    )
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 2, "expected two distinct runs from gap > 60s"
    assert items[0]["pid"] == items[1]["pid"] == 999
    assert items[0]["started_at"] > items[1]["started_at"]


async def test_vacuum_history_scopes_to_table(authed_client: AsyncClient, target: Target) -> None:
    now = timezone.now()
    await _seed(target, sampled_at=now, pid=1, relation="wanted")
    await _seed(target, sampled_at=now, pid=2, relation="other")
    r = await authed_client.get(
        f"/api/collection/{target.id}/vacuum/runs?database=pgeye&schema_name=public&relation=wanted"
    )
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 1
    assert items[0]["pid"] == 1


async def test_vacuum_history_sorts_and_paginates(
    authed_client: AsyncClient, target: Target
) -> None:
    """The per-relation history is keyset-paginated and sortable server-side."""
    from urllib.parse import quote_plus

    now = timezone.now()
    await _seed(target, sampled_at=now - dt.timedelta(hours=3, seconds=60), pid=1)
    await _seed(target, sampled_at=now - dt.timedelta(hours=3), pid=1)
    await _seed(target, sampled_at=now - dt.timedelta(hours=2), pid=2)
    await _seed(target, sampled_at=now - dt.timedelta(hours=1, seconds=30), pid=3)
    await _seed(target, sampled_at=now - dt.timedelta(hours=1), pid=3)

    base = f"/api/collection/{target.id}/vacuum/runs?database=pgeye&schema_name=public&relation=t"

    r = await authed_client.get(f"{base}&sort=duration:asc")
    assert r.status_code == 200
    assert [i["pid"] for i in r.json()["items"]] == [2, 3, 1]

    seen: list[int] = []
    cursor: str | None = None
    for _ in range(6):
        url = f"{base}&limit=1"
        if cursor:
            url += f"&cursor={quote_plus(cursor)}"
        r = await authed_client.get(url)
        assert r.status_code == 200
        body = r.json()
        seen.extend(i["pid"] for i in body["items"])
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert seen == [3, 2, 1]


async def test_vacuum_history_respects_days_window(
    authed_client: AsyncClient, target: Target
) -> None:
    """Place runs on both sides of the requested history boundary."""

    org = target.organization
    org.plan_id = "team"
    await sync_to_async(org.save)(update_fields=["plan"])

    now = timezone.now()
    await _seed(target, sampled_at=now - dt.timedelta(days=60), pid=1)
    await _seed(target, sampled_at=now - dt.timedelta(days=2), pid=2)
    r = await authed_client.get(
        f"/api/collection/{target.id}/vacuum/runs?database=pgeye&schema_name=public&relation=t&minutes=10080"
    )
    assert r.status_code == 200
    pids = [i["pid"] for i in r.json()["items"]]
    assert pids == [2]


async def test_vacuum_history_window_is_clamped_to_the_plan(
    authed_client: AsyncClient, target: Target
) -> None:
    """A trial can read historical runs throughout the Team history window."""

    org = target.organization
    org.plan_id = "trial"
    await sync_to_async(org.save)(update_fields=["plan"])

    now = timezone.now()
    await _seed(target, sampled_at=now - dt.timedelta(days=2), pid=1)
    await _seed(target, sampled_at=now - dt.timedelta(minutes=30), pid=2)

    r = await authed_client.get(
        f"/api/collection/{target.id}/vacuum/runs?database=pgeye&schema_name=public&relation=t&minutes=43200"
    )

    assert r.status_code == 200
    assert [i["pid"] for i in r.json()["items"]] == [2, 1]


async def test_vacuum_history_splits_on_nullable_query_start(
    authed_client: AsyncClient, target: Target
) -> None:
    """List and detail agree when a worker gains or loses its query timestamp."""
    start = timezone.now().replace(microsecond=0) - dt.timedelta(minutes=1)
    for offset, query_start in enumerate((None, None, start, start, None)):
        await _seed(
            target,
            sampled_at=start + dt.timedelta(seconds=offset),
            pid=42,
            query_start=query_start,
            heap_blks_scanned=offset,
        )
    path = f"/api/collection/{target.id}/vacuum/runs"
    runs = await authed_client.get(path)
    assert [row["samples"] for row in runs.json()["items"]] == [1, 2, 2]
    for offset, count in ((0, 2), (2, 2), (4, 1)):
        detail = await authed_client.get(
            f"{path}/pgeye/public/t/42/{int(start.timestamp()) + offset}"
        )
        assert detail.json()["samples"] == count


async def test_vacuum_history_splits_runs_on_pid_reuse(
    authed_client: AsyncClient, target: Target
) -> None:
    """PIDs are recycled: same pid with a different backend_start is a
    different session, hence a different run, even inside the gap window."""
    now = timezone.now()
    session_a = now - dt.timedelta(hours=1)
    session_b = now - dt.timedelta(seconds=30)
    await _seed(
        target,
        sampled_at=now - dt.timedelta(seconds=40),
        pid=777,
        backend_start=session_a,
        phase="vacuuming heap",
    )
    await _seed(
        target,
        sampled_at=now - dt.timedelta(seconds=10),
        pid=777,
        backend_start=session_b,
        phase="scanning heap",
    )

    r = await authed_client.get(
        f"/api/collection/{target.id}/vacuum/runs?database=pgeye&schema_name=public&relation=t"
    )
    assert r.status_code == 200
    assert len(r.json()["items"]) == 2, "expected pid reuse to split runs"


async def test_vacuum_history_splits_runs_on_progress_regression(
    authed_client: AsyncClient, target: Target
) -> None:
    """Back-to-back `VACUUM t; VACUUM t;` in one session never leaves a gap;
    the restart shows up as heap_blks_scanned going backwards."""
    now = timezone.now()
    session = now - dt.timedelta(minutes=5)
    await _seed(
        target,
        sampled_at=now - dt.timedelta(seconds=30),
        pid=555,
        backend_start=session,
        heap_blks_total=1000,
        heap_blks_scanned=900,
    )
    await _seed(
        target,
        sampled_at=now - dt.timedelta(seconds=20),
        pid=555,
        backend_start=session,
        heap_blks_total=1000,
        heap_blks_scanned=1000,
    )
    await _seed(
        target,
        sampled_at=now - dt.timedelta(seconds=10),
        pid=555,
        backend_start=session,
        heap_blks_total=1000,
        heap_blks_scanned=50,
    )

    r = await authed_client.get(
        f"/api/collection/{target.id}/vacuum/runs?database=pgeye&schema_name=public&relation=t"
    )
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 2, "expected scanned-regression to split runs"
    assert items[0]["samples"] == 1
    assert items[1]["samples"] == 2


async def test_vacuum_run_within_the_stitch_gap_is_still_running(
    authed_client: AsyncClient, target: Target
) -> None:
    """A run whose last sample is inside the 60s stitch gap may still be in
    progress, so it must not read as finished at the 30s activity horizon."""
    now = timezone.now()
    await _seed(
        target,
        sampled_at=now - dt.timedelta(seconds=45),
        pid=7,
        relation="events",
        heap_blks_total=500,
        heap_blks_scanned=200,
    )

    r = await authed_client.get(f"/api/collection/{target.id}/vacuum/runs?minutes=1440")

    assert r.status_code == 200
    by_rel = {i["relation"]: i for i in r.json()["items"]}
    assert by_rel["events"]["running"] is True


async def test_vacuum_run_in_progress_at_a_past_window_end_is_running(
    authed_client: AsyncClient, target: Target
) -> None:
    """For a past window, ``running`` is judged at the window end: a run sampled
    right up to it was still going, however long ago that was."""
    until = timezone.now() - dt.timedelta(hours=2)
    for seconds in (-40, -20, 10):
        await _seed(
            target, sampled_at=until + dt.timedelta(seconds=seconds), pid=7, relation="events"
        )
    await _seed(target, sampled_at=until - dt.timedelta(minutes=30), pid=8, relation="orders")

    r = await authed_client.get(
        f"/api/collection/{target.id}/vacuum/runs", {"minutes": 60, "until": until.isoformat()}
    )

    assert r.status_code == 200
    by_rel = {i["relation"]: i for i in r.json()["items"]}
    assert by_rel["events"]["running"] is True
    assert by_rel["events"]["samples"] == 2
    assert by_rel["orders"]["running"] is False


async def test_vacuum_runs_target_wide(authed_client: AsyncClient, target: Target) -> None:
    """/vacuum/runs stitches across every relation and flags live runs."""
    now = timezone.now()
    await _seed(
        target,
        sampled_at=now - dt.timedelta(minutes=30),
        pid=1,
        relation="orders",
        heap_blks_total=100,
        heap_blks_scanned=100,
    )
    await _seed(
        target,
        sampled_at=now - dt.timedelta(seconds=15),
        pid=2,
        relation="events",
        heap_blks_total=500,
        heap_blks_scanned=100,
    )
    await _seed(
        target,
        sampled_at=now - dt.timedelta(seconds=5),
        pid=2,
        relation="events",
        heap_blks_total=500,
        heap_blks_scanned=300,
    )

    r = await authed_client.get(f"/api/collection/{target.id}/vacuum/runs?minutes=1440")
    assert r.status_code == 200
    items = r.json()["items"]
    assert len(items) == 2
    by_rel = {i["relation"]: i for i in items}
    assert by_rel["events"]["running"] is True
    assert by_rel["events"]["samples"] == 2
    assert by_rel["events"]["heap_blks_scanned_max"] == 300
    assert by_rel["orders"]["running"] is False
    assert by_rel["events"]["schema_name"] == "public"
    assert items[0]["relation"] == "events"


async def test_vacuum_runs_search_sort_and_paginate(
    authed_client: AsyncClient, target: Target
) -> None:
    """The target-wide runs table is searchable by relation and keyset-paginated."""
    from urllib.parse import quote_plus

    now = timezone.now()
    for i, rel in enumerate(("orders", "events", "shipments")):
        await _seed(
            target,
            sampled_at=now - dt.timedelta(minutes=10 * (i + 1)),
            pid=100 + i,
            relation=rel,
            heap_blks_total=100,
            heap_blks_scanned=100,
        )

    r = await authed_client.get(f"/api/collection/{target.id}/vacuum/runs?minutes=1440&q=event")
    assert r.status_code == 200
    assert [i["relation"] for i in r.json()["items"]] == ["events"]

    seen: list[str] = []
    cursor: str | None = None
    for _ in range(5):
        url = f"/api/collection/{target.id}/vacuum/runs?minutes=1440&limit=1"
        if cursor:
            url += f"&cursor={quote_plus(cursor)}"
        r = await authed_client.get(url)
        assert r.status_code == 200
        body = r.json()
        seen.extend(i["relation"] for i in body["items"])
        cursor = body["next_cursor"]
        if not cursor:
            break
    assert seen == ["orders", "events", "shipments"]


async def test_vacuum_runs_org_scoped(authed_client: AsyncClient, target: Target) -> None:
    """Another org's target must 404, mirroring every collection endpoint."""
    from apps.accounts.models import Membership, Organization, User
    from apps.targets.models import Target, generate_ingest_token

    other_user = await sync_to_async(User.objects.create_user)(
        email="vruns@z.com", password="otherpass99"
    )
    other_org = await sync_to_async(Organization.objects.create)(
        name="Other", slug="other-org-vruns", created_by=other_user
    )
    await sync_to_async(Membership.objects.create)(
        user=other_user, organization=other_org, role=Membership.Role.OWNER
    )
    _, digest = generate_ingest_token()
    other_target = await sync_to_async(Target.objects.create)(
        organization=other_org, name="other-target", ingest_token_hash=digest
    )
    await _seed(other_target, sampled_at=timezone.now(), pid=9)

    r = await authed_client.get(f"/api/collection/{other_target.id}/vacuum/runs")
    assert r.status_code == 404


async def test_vacuum_run_detail_returns_sample_series(
    authed_client: AsyncClient, target: Target
) -> None:
    """The run-detail endpoint returns one run's full per-sample series."""
    now = timezone.now()
    started = now - dt.timedelta(seconds=60)
    await _seed(
        target,
        sampled_at=started,
        pid=42,
        phase="scanning heap",
        heap_blks_total=1000,
        heap_blks_scanned=200,
        num_dead_tuples=100,
    )
    await _seed(
        target,
        sampled_at=now - dt.timedelta(seconds=30),
        pid=42,
        phase="scanning heap",
        heap_blks_total=1000,
        heap_blks_scanned=600,
        num_dead_tuples=400,
    )
    await _seed(
        target,
        sampled_at=now,
        pid=42,
        phase="vacuuming heap",
        heap_blks_total=1000,
        heap_blks_scanned=1000,
        heap_blks_vacuumed=800,
        index_vacuum_count=1,
        num_dead_tuples=400,
    )

    epoch = int(started.timestamp())
    r = await authed_client.get(
        f"/api/collection/{target.id}/vacuum/runs/pgeye/public/t/42/{epoch}"
    )
    assert r.status_code == 200
    body = r.json()
    assert body["pid"] == 42
    assert body["relation"] == "t"
    assert body["block_size"] == 8192
    assert body["heap_blks_total"] == 1000
    assert body["peak_dead_tuples"] == 400
    assert body["index_vacuum_passes"] == 1
    assert set(body["phases"]) == {"scanning heap", "vacuuming heap"}
    pts = body["points"]
    assert len(pts) == 3
    assert pts[0]["heap_blks_scanned"] == 200
    assert pts[-1]["heap_blks_vacuumed"] == 800
    assert pts[-1]["phase"] == "vacuuming heap"
    assert 55.0 <= body["duration_seconds"] <= 65.0


async def test_vacuum_run_detail_404_for_unknown_run(
    authed_client: AsyncClient, target: Target
) -> None:
    now = timezone.now()
    r = await authed_client.get(
        f"/api/collection/{target.id}/vacuum/runs/pgeye/public/t/999/{int(now.timestamp())}"
    )
    assert r.status_code == 404


async def test_vacuum_run_detail_reports_the_servers_real_block_size(
    authed_client: AsyncClient, target: Target
) -> None:
    """The heap-progress chart converts blocks to bytes with this number, so on
    a --with-blocksize=16 build it has to be 16384, not the common default."""
    from apps.collection.models import ServerSettingsSnapshot

    await sync_to_async(ServerSettingsSnapshot.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        settings=[{"name": "block_size", "value": "16384"}],
    )
    now = timezone.now()
    started = now - dt.timedelta(seconds=30)
    await _seed(
        target,
        sampled_at=started,
        pid=77,
        phase="scanning heap",
        heap_blks_total=10,
        heap_blks_scanned=4,
    )
    await _seed(
        target,
        sampled_at=now,
        pid=77,
        phase="scanning heap",
        heap_blks_total=10,
        heap_blks_scanned=9,
    )

    epoch = int(started.timestamp())
    r = await authed_client.get(
        f"/api/collection/{target.id}/vacuum/runs/pgeye/public/t/77/{epoch}"
    )
    assert r.status_code == 200
    assert r.json()["block_size"] == 16384


async def test_vacuum_detail_selects_back_to_back_run(
    authed_client: AsyncClient, target: Target
) -> None:
    """Use consecutive runs on one backend to check detail selection."""
    start = timezone.now().replace(microsecond=700000) - dt.timedelta(minutes=2)
    for offset, blocks, backend in (
        (0, 80, 0),
        (10, 100, 0),
        (20, 2, 0),
        (30, 12, 0),
        (40, 40, 40),
    ):
        await _seed(
            target,
            pid=42,
            sampled_at=start + dt.timedelta(seconds=offset),
            backend_start=start + dt.timedelta(seconds=backend - 1),
            heap_blks_scanned=blocks,
        )

    base = f"/api/collection/{target.id}/vacuum/runs/pgeye/public/t/42"
    epoch = int(start.timestamp())
    response = await authed_client.get(f"{base}/{epoch + 20}")
    assert response.status_code == 200
    body = response.json()
    assert [p["heap_blks_scanned"] for p in body["points"]] == [2, 12]
    assert body["heap_blks_scanned_max"] == 12
    assert (await authed_client.get(f"{base}/{epoch - 5}")).status_code == 404


async def test_vacuum_run_detail_rejects_unrepresentable_epoch(
    authed_client: AsyncClient, target: Target
) -> None:
    """Pass a timestamp outside the supported epoch range to the detail endpoint."""
    base = f"/api/collection/{target.id}/vacuum/runs/pgeye/public/t/42"
    for epoch in (10**20, -(10**20), 253402300800):
        assert (await authed_client.get(f"{base}/{epoch}")).status_code == 400
