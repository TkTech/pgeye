from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from django.db import transaction
from django.utils import timezone

from apps.collection.models import Annotation
from apps.ingest.jobs import _persist_envelope, _upsert_relation_schemas
from apps.ingest.proto import pgeye_pb2 as pb
from apps.ingest.vacuums import VacuumObservations

if TYPE_CHECKING:
    from django.test import AsyncClient

    from apps.targets.models import Target


def test_counter_events_and_recovery(target: Target) -> None:
    """A reset shared by two statements produces one marker and a fresh baseline."""
    from apps.collection.api.statements import _fetch_statement_series

    start = timezone.now().replace(second=0, microsecond=0) - dt.timedelta(minutes=10)
    reset = start + dt.timedelta(seconds=90)
    for minute, count in enumerate((9900, 10000, 50, 80, 5, 15)):
        at = start + dt.timedelta(minutes=minute)
        stamp = int(at.timestamp() * 1e6)
        envelope = pb.IngestEnvelope(protocol_version=9)
        for fp in (17, 23):
            envelope.statements.add(
                sampled_at_unix_micros=stamp,
                calls=count,
                fingerprint=fp,
                database="app",
                username="reader",
                stats_reset_unix_micros=int(reset.timestamp() * 1e6) if minute >= 2 else 0,
            )
        _persist_envelope(target.pk, envelope, at)
        _persist_envelope(target.pk, envelope, at)
    events = Annotation.objects.filter(target=target)
    assert list(events.filter(kind="stats_reset").values_list("at", flat=True)) == [reset]
    assert set(events.filter(kind="query_gap").values_list("payload__object_name", flat=True)) == {
        "17",
        "23",
    }
    reset_event = events.get(kind="stats_reset")
    assert (reset_event.priority, reset_event.scopes) == ("high", ["statement-counters"])
    gap = events.get(kind="query_gap", payload__object_name="17")
    assert gap.scopes == ["database/app", "query/17", "query/app/17"]
    assert gap.priority == "high"
    rows = _fetch_statement_series(
        str(target.pk), 17, start, start + dt.timedelta(minutes=6), 60, hourly=False
    )
    assert [r["calls"] for r in rows] == [None, 100, None, 30, None, 10]


@pytest.mark.parametrize("source", ["statements", "info", "both"])
def test_first_future_reset_marker_is_one_gap(target: Target, source: str) -> None:
    """Skip the uncertain interval, then resume deltas without repeating the marker."""
    from apps.collection.api.statements import _fetch_statement_series

    start = timezone.now().replace(second=0, microsecond=0) - dt.timedelta(minutes=10)
    reported = start + dt.timedelta(seconds=85)
    for minute, calls in enumerate((100, 120, 130)):
        at = start + dt.timedelta(minutes=minute)
        stamp = int(at.timestamp() * 1e6)
        marker = int(reported.timestamp() * 1e6) if minute else 0
        batch = pb.IngestEnvelope()
        if source in {"statements", "both"}:
            for fp in (17, 23):
                batch.statements.add(
                    database="app",
                    fingerprint=fp,
                    calls=calls,
                    sampled_at_unix_micros=stamp,
                    stats_reset_unix_micros=marker,
                )
        if source in {"info", "both"}:
            batch.statements_info.sampled_at_unix_micros = stamp
            batch.statements_info.stats_reset_unix_micros = marker
        _persist_envelope(target.pk, batch, at)
        _persist_envelope(target.pk, batch, at)

    event = Annotation.objects.get(target=target)
    assert (event.kind, event.scopes, event.at) == (
        "query_gap",
        ["statement-counters"],
        start + dt.timedelta(minutes=1),
    )
    assert event.payload["reported_at"] == reported.isoformat()
    if source != "info":
        rows = _fetch_statement_series(
            str(target.pk), 17, start, start + dt.timedelta(minutes=3), 60, hourly=False
        )
        assert [row["calls"] for row in rows] == [None, None, 10]


def test_later_statement_evidence_confirms_a_shared_gap(target: Target) -> None:
    """A statement with a prior marker can confirm an ambiguous cluster-wide observation."""
    start = timezone.now().replace(microsecond=0) - dt.timedelta(minutes=10)
    reported = start + dt.timedelta(minutes=5)
    for minute in range(3):
        at = start + dt.timedelta(minutes=minute)
        stamp = int(at.timestamp() * 1e6)
        batch = pb.IngestEnvelope()
        if minute != 1:
            marker = reported if minute else start - dt.timedelta(days=1)
            batch.statements.add(
                database="app",
                fingerprint=17,
                calls=100 + minute,
                sampled_at_unix_micros=stamp,
                stats_reset_unix_micros=int(marker.timestamp() * 1e6),
            )
        batch.statements_info.sampled_at_unix_micros = stamp
        batch.statements_info.stats_reset_unix_micros = (
            int(reported.timestamp() * 1e6) if minute else 0
        )
        _persist_envelope(target.pk, batch, at)
        if minute == 1:
            assert Annotation.objects.get(target=target).kind == "query_gap"
    event = Annotation.objects.get(target=target)
    assert event.kind == "stats_reset"
    assert event.payload["reported_at"] == reported.isoformat()


def test_missing_info_marker_does_not_erase_the_baseline(target: Target) -> None:
    """An unchanged database timestamp remains the baseline across a missing info marker."""
    start = timezone.now().replace(microsecond=0) - dt.timedelta(minutes=10)
    marker = int((start + dt.timedelta(minutes=5)).timestamp() * 1e6)
    for minute, reported in enumerate((marker, 0, marker)):
        at = start + dt.timedelta(minutes=minute)
        batch = pb.IngestEnvelope()
        batch.statements_info.sampled_at_unix_micros = int(at.timestamp() * 1e6)
        batch.statements_info.stats_reset_unix_micros = reported
        _persist_envelope(target.pk, batch, at)
    assert not Annotation.objects.filter(target=target).exists()


def test_index_observations_require_two_complete_ordered_catalogs(target: Target) -> None:
    """Replays, older scans and truncated inventories cannot manufacture DDL events."""
    start = timezone.now()

    def observe(minute: int, names: list[str]) -> None:
        at = start + dt.timedelta(minutes=minute)
        row = pb.RelationSchemaSnapshot(
            database="app",
            schema="public",
            relation="orders",
            sampled_at_unix_micros=int(at.timestamp() * 1e6),
        )
        for name in names:
            row.indexes.add(index_name=name)
        with transaction.atomic():
            _upsert_relation_schemas(target.pk, [row], at)

    observe(0, ["pk"])
    observe(2, ["pk", "new"])
    observe(1, ["stale"])
    observe(2, ["pk", "new"])
    observe(3, ["pk"])
    observe(4, [str(i) for i in range(201)])
    observe(5, ["pk"])
    events = Annotation.objects.filter(target=target).order_by("at")
    assert list(events.values_list("kind", "payload__object_name", "payload__observed_after")) == [
        ("index_added", "new", start.isoformat()),
        ("index_removed", "new", (start + dt.timedelta(minutes=2)).isoformat()),
    ]

    for event in events:
        assert event.priority == "high"
        assert event.scopes == [
            "database/app",
            "table/app/public/orders",
            "index/app/public/orders/new",
        ]


def test_conflicting_schema_replay_preserves_first_snapshot(target: Target) -> None:
    """A same-time replay must not change the baseline used by the next catalog scan."""
    from apps.collection.models import RelationSchemaSnapshot

    start = timezone.now()

    def snapshot(at: dt.datetime, name: str) -> pb.RelationSchemaSnapshot:
        row = pb.RelationSchemaSnapshot(
            database="app",
            schema="public",
            relation="orders",
            sampled_at_unix_micros=int(at.timestamp() * 1e6),
        )
        row.indexes.add(index_name=name)
        return row

    for name in ("new", "stale"):
        _upsert_relation_schemas(target.pk, [snapshot(start, name)], start)
    stored = RelationSchemaSnapshot.objects.get(target=target)
    assert [index["index_name"] for index in stored.indexes] == ["new"]
    later = start + dt.timedelta(minutes=1)
    _upsert_relation_schemas(target.pk, [snapshot(later, "new")], later)
    assert not Annotation.objects.filter(target=target).exists()


@pytest.mark.usefixtures("transactional_db")
async def test_one_feed_filters_unknown_kinds_and_overlapping_ranges(
    authed_client: AsyncClient, target: Target
) -> None:
    """Point, closed and unfinished ranges share one scoped feed with inline subjects."""
    until = timezone.now() - dt.timedelta(minutes=3)
    start = until - dt.timedelta(hours=1)
    rows = [
        Annotation(
            target=target,
            at=start - dt.timedelta(minutes=1),
            end=end,
            key=str(i),
            kind="deployment",
            scopes=["service/app"],
            payload={"build": i},
            priority="high",
        )
        for i, end in enumerate(
            [
                None,
                until + dt.timedelta(minutes=1),
                start + dt.timedelta(minutes=5),
                start - dt.timedelta(seconds=1),
            ]
        )
    ]
    stamp = start + dt.timedelta(minutes=20)
    rows.extend(
        Annotation(
            target=target,
            at=stamp,
            end=stamp,
            kind="service.notice",
            key=str(i),
            priority="low",
            scopes=["service/api" if i < 45 else "service/worker"],
            payload={"label": "Service notice", "description": f"Build {i}"},
        )
        for i in range(52)
    )
    await Annotation.objects.abulk_create(rows)
    path = f"/api/collection/{target.pk}/annotations"
    params = {"until": until.isoformat(), "minutes": 60}
    complete = (await authed_client.get(path, params)).json()
    assert len(complete) == 55
    scoped = (
        await authed_client.get(
            path, {**params, "scopes": "service/app", "priority": "high", "kinds": "deployment"}
        )
    ).json()
    assert sorted(item["payload"]["build"] for item in scoped) == [0, 1, 2]
    assert sum(item["end"] is None for item in scoped) == 2
    compact = (
        await authed_client.get(path, {**params, "compact": "true", "scopes": "service/api"})
    ).json()
    assert len(compact) == 4 and sum(item["count"] for item in compact) == 45
    assert all(
        item["payload"]["label"] == "Service notice" for item in compact if item["count"] == 1
    )
    summary = next(item for item in compact if item["count"] > 1)
    assert summary["scopes"] == [] and summary["payload"] == {}
    assert summary["kind"] == "service.notice" and summary["priority"] == "low"
    assert (await authed_client.get(f"/api/collection/{uuid4()}/annotations")).status_code == 404


def test_vacuum_annotation_consumes_complete_database_reads(target: Target) -> None:
    """Multipart, missing, replayed and unrelated scans cannot close another worker's range."""
    start = timezone.now() - dt.timedelta(minutes=10)

    def send(
        second: int,
        pids: tuple[int, ...] = (),
        empty: str = "",
        scan: VacuumObservations | None = None,
        query: int = 0,
    ) -> None:
        at = start + dt.timedelta(seconds=second)
        micros = int(at.timestamp() * 1e6)
        envelope = pb.IngestEnvelope(protocol_version=9)
        for pid in pids:
            envelope.vacuum_progress.add(
                database="app",
                schema="public",
                relation="orders",
                sampled_at_unix_micros=micros,
                pid=pid,
                query_start_unix_micros=query,
            )
        if empty:
            envelope.empty_reads.add(
                source="vacuum_progress", database=empty, sampled_at_unix_micros=micros
            )
        _persist_envelope(target.pk, envelope, at, vacuum_scan=scan)

    scan = VacuumObservations()
    send(0, (11,), scan=scan)
    send(0, (12,), scan=scan)
    scan.publish(target.pk)
    send(5, empty="other")
    send(10)
    runs = Annotation.objects.filter(target=target, kind="vacuum")
    assert runs.filter(end__isnull=True).count() == 2
    assert set(runs.values_list("last_observed_at", flat=True)) == {start}
    send(20, (11,))
    send(20, (11,))
    send(15, empty="app")
    assert runs.get(key="11").last_observed_at == start + dt.timedelta(seconds=20)
    assert runs.get(key="12").last_observed_at == start
    open_run = runs.get(key="11")
    assert open_run.end is None
    assert open_run.priority == "normal"
    assert open_run.scopes == [
        "database/app",
        "table/app/public/orders",
        "maintenance/app/public/orders",
    ]
    assert runs.get(key="12").end == start + dt.timedelta(seconds=20)
    send(25, (11,), query=int((start + dt.timedelta(seconds=23)).timestamp() * 1e6))
    assert runs.filter(key="11").count() == 2
    send(30, empty="app")
    assert not runs.filter(end__isnull=True).exists()
    assert list(runs.filter(key="11").order_by("at").values_list("last_observed_at", "end")) == [
        (start + dt.timedelta(seconds=20), start + dt.timedelta(seconds=25)),
        (start + dt.timedelta(seconds=25), start + dt.timedelta(seconds=30)),
    ]


@pytest.mark.usefixtures("transactional_db")
@pytest.mark.parametrize("compact", ["true", "false"])
async def test_sampled_range_only_returns_evidence_known_by_cutoff(
    authed_client: AsyncClient, target: Target, compact: str
) -> None:
    """Both feeds distinguish a positive sample, a later absence, and a reporting gap."""
    start = timezone.now().replace(microsecond=0) - dt.timedelta(hours=1)
    last = start + dt.timedelta(seconds=10)
    finish = start + dt.timedelta(seconds=30)
    for key, end in [("completed", finish), ("disconnected", None), ("last-sample-only", last)]:
        await Annotation.objects.acreate(
            target=target,
            key=key,
            kind="sampled",
            payload={"key": key},
            at=start,
            last_observed_at=last,
            end=end,
        )
    for offset in [5, 20, 30, 45]:
        until = start + dt.timedelta(seconds=offset)
        response = await authed_client.get(
            f"/api/collection/{target.pk}/annotations",
            {"until": until.isoformat(), "compact": compact},
        )
        assert response.status_code == 200
        rows = response.json()
        assert len(rows) == 3
        for row in rows:
            seen = row["last_observed_at"]
            assert (dt.datetime.fromisoformat(seen) if seen else None) == (
                last if last <= until else None
            )
            if until < last:
                assert row["coverage"] == []
            else:
                assert [
                    [dt.datetime.fromisoformat(bound) for bound in span] for span in row["coverage"]
                ] == [[start, last]]
            closed = row["payload"]["key"] == "completed" and finish <= until
            assert row["observed_before_end"] is closed
            end = row["end"]
            if closed:
                assert dt.datetime.fromisoformat(end) == finish
            elif row["payload"]["key"] != "last-sample-only" or until < last:
                assert end is None


def test_analyze_events_use_reported_times_once(target: Target) -> None:
    start = timezone.now() - dt.timedelta(minutes=5)
    for minute in range(3):
        at = start + dt.timedelta(minutes=minute)
        sample = pb.IngestEnvelope(protocol_version=9)
        sample.tables.add(
            database="app",
            schema="public",
            relation="orders",
            sampled_at_unix_micros=int(at.timestamp() * 1e6),
            last_analyze_unix_micros=int(
                (start + dt.timedelta(seconds=15 if minute else -120)).timestamp() * 1e6
            ),
            last_autoanalyze_unix_micros=int(
                (start + dt.timedelta(seconds=35 if minute else -60)).timestamp() * 1e6
            ),
        )
        _persist_envelope(target.pk, sample, at)
    assert list(
        Annotation.objects.filter(target=target).order_by("at").values_list("kind", "at")
    ) == [
        ("analyze", start + dt.timedelta(seconds=15)),
        ("autoanalyze", start + dt.timedelta(seconds=35)),
    ]


@pytest.mark.usefixtures("transactional_db")
async def test_timeline_respects_retention_and_target_access(
    authed_client: AsyncClient, target: Target
) -> None:
    from apps.accounts.models import Organization
    from apps.targets.models import Target as MonitoredTarget

    other = await Organization.objects.acreate(slug="unrelated-org", name="Other", plan_id="team")
    foreign = await MonitoredTarget.objects.acreate(
        organization=other, name="Other target", ingest_token_hash="separate-token"
    )
    until = timezone.now() - dt.timedelta(days=40)
    for suffix in ("", "?compact=true"):
        assert (
            await authed_client.get(f"/api/collection/{foreign.pk}/annotations{suffix}")
        ).status_code == 404
    assert (
        await authed_client.get(
            f"/api/collection/{target.pk}/annotations", {"until": until.isoformat()}
        )
    ).status_code == 400


def test_retention_preserves_open_and_recently_finished_ranges(target: Target) -> None:
    """An interval can begin before the retention cutoff and still overlap the visible window."""
    from apps.collection.jobs import CATALOG_RETENTION, _prune_target

    now = timezone.now()
    old = now - dt.timedelta(days=40)
    for key, end in [
        ("point", old),
        ("finished", old + dt.timedelta(days=1)),
        ("recent", now - dt.timedelta(days=1)),
        ("open", None),
    ]:
        Annotation.objects.create(target=target, at=old, end=end, kind="test", key=key)
    _prune_target(target.pk, now - CATALOG_RETENTION)
    assert set(Annotation.objects.filter(target=target).values_list("key", flat=True)) == {
        "recent",
        "open",
    }


@pytest.mark.parametrize("skew", [-30, 75])
def test_database_clock_skew_produces_one_reset_and_analyze(target: Target, skew: int) -> None:
    """Detect database-clock changes once across both collectors and repeated samples."""
    start = timezone.now().replace(microsecond=0) - dt.timedelta(hours=1)
    reported = start + dt.timedelta(seconds=10 + skew)
    for minute, calls in enumerate([10000, 50, 75, 90]):
        at = start + dt.timedelta(minutes=minute)
        marker = reported if minute else start - dt.timedelta(days=1)
        stamp, reset = (int(when.timestamp() * 1e6) for when in (at, marker))
        batch = pb.IngestEnvelope()
        batch.statements_info.sampled_at_unix_micros = stamp
        batch.statements_info.stats_reset_unix_micros = reset
        for fp in [1, 2]:
            if fp == 2 and minute == 1:
                continue
            batch.statements.add(
                database="app",
                fingerprint=fp,
                sampled_at_unix_micros=stamp,
                calls=calls,
                stats_reset_unix_micros=reset,
            )
        batch.tables.add(
            database="app",
            schema="public",
            relation="orders",
            sampled_at_unix_micros=stamp,
            last_analyze_unix_micros=reset,
        )
        _persist_envelope(target.pk, batch, at)
    rows = list(Annotation.objects.filter(target=target).order_by("kind"))
    assert [r.kind for r in rows] == ["analyze", "stats_reset"]
    assert all(r.at == start + dt.timedelta(minutes=1) for r in rows)
    assert all(r.payload["reported_at"] == reported.isoformat() for r in rows)


def test_recreated_database_establishes_a_new_index_baseline(target: Target) -> None:
    """Use the new incarnation for every relation even if catalog parts arrive later."""
    start = timezone.now().replace(microsecond=0)
    scans: list[tuple[int, int, list[str]]] = [
        (0, 10, ["old"]),
        (8, 11, []),
        (10, 11, ["new"]),
        (12, 11, ["new", "next"]),
    ]
    for second, oid, indexes in scans:
        at = start + dt.timedelta(seconds=second)
        stamp = int(at.timestamp() * 1e6)
        batch = pb.IngestEnvelope()
        batch.database_inventory.sampled_at_unix_micros = stamp
        batch.database_inventory.databases.add(name="app", oid=oid)
        if indexes:
            table = batch.relation_schemas.add(
                database="app", schema="public", relation="orders", sampled_at_unix_micros=stamp
            )
            for name in indexes:
                table.indexes.add(index_name=name)
        _persist_envelope(target.pk, batch, at)
    assert list(
        Annotation.objects.filter(target=target).values_list("payload__object_name", flat=True)
    ) == ["next"]


@pytest.mark.usefixtures("transactional_db")
async def test_range_compaction_preserves_disjoint_activity_and_evidence(
    target: Target, authed_client: AsyncClient
) -> None:
    """Dense range examples cannot hide another period or shade an unobserved tail."""
    start = (timezone.now() - dt.timedelta(hours=3)).replace(minute=0, second=0, microsecond=0)
    path = f"/api/collection/{target.pk}/annotations"
    spans = [(0, 1000), (0, 990), (0, 980), (1100, 1500), (2000, 2300), (2200, 2400)]
    for i, (lo, hi) in enumerate(spans):
        await Annotation.objects.acreate(
            target=target,
            key=str(i),
            kind="sampled",
            at=start + dt.timedelta(seconds=lo),
            end=start + dt.timedelta(seconds=hi),
            last_observed_at=start + dt.timedelta(seconds=lo + 30),
        )
    response = await authed_client.get(
        path,
        {"minutes": 2880, "compact": "true", "until": (start + dt.timedelta(hours=1)).isoformat()},
    )
    rows = response.json()
    assert response.status_code == 200
    assert sum(row["count"] for row in rows) == len(spans)
    assert len(rows) == 5
    merged = next(row for row in rows if row["count"] == 2)
    assert dt.datetime.fromisoformat(merged["at"]) == start + dt.timedelta(seconds=2000)
    assert dt.datetime.fromisoformat(merged["end"]) == start + dt.timedelta(seconds=2400)
    assert len(merged["coverage"]) == 2
    assert any(
        dt.datetime.fromisoformat(row["at"]) == start + dt.timedelta(seconds=1100)
        and row["count"] == 1
        for row in rows
    )


def test_vacuum_reporting_gap_and_expired_worker_state(target: Target) -> None:
    """A returning worker cannot retroactively establish activity across an outage."""
    from apps.collection.jobs import CATALOG_RETENTION, _prune_target
    from apps.ingest.models import MonitoringSnapshot

    start = timezone.now() - dt.timedelta(days=40)
    for hour in [0, 6]:
        at = start + dt.timedelta(hours=hour)
        batch = pb.IngestEnvelope()
        batch.vacuum_progress.add(
            sampled_at_unix_micros=int(at.timestamp() * 1e6),
            database="app",
            schema="public",
            relation="orders",
            pid=123,
        )
        _persist_envelope(target.pk, batch, at)
    runs = Annotation.objects.filter(target=target, kind="vacuum").order_by("at")
    assert list(runs.values_list("at", "end")) == [(start, start), (at, None)]
    _prune_target(target.pk, timezone.now() - CATALOG_RETENTION)
    assert not runs.exists()
    assert not MonitoringSnapshot.objects.filter(
        target=target, source="annotation_vacuums"
    ).exists()


def test_settings_changes_group_observed_differences_once(target: Target) -> None:
    """An ordered settings scan publishes only the configuration differences since its baseline."""
    from apps.collection.models import ServerSettingsSnapshot

    start = timezone.now().replace(microsecond=0)
    baseline = [
        pb.Setting(name="work_mem", value="4", reset_val="4", unit="MB"),
        pb.Setting(name="custom.empty", value=""),
        pb.Setting(name="custom.secret", value="*******", reset_val="*******"),
        pb.Setting(name="max_connections", value="100"),
        pb.Setting(name="statement_timeout", value="10", reset_val="20", unit="s"),
        pb.Setting(name="custom.source", value="on", source="default"),
    ]

    def send(minute: int, settings: list[pb.Setting]) -> None:
        at = start + dt.timedelta(minutes=minute)
        batch = pb.IngestEnvelope()
        batch.settings.sampled_at_unix_micros = int(at.timestamp() * 1e6)
        batch.settings.settings.extend(settings)
        _persist_envelope(target.pk, batch, at)

    send(0, baseline)
    send(1, list(reversed(baseline)))
    assert not Annotation.objects.filter(target=target).exists()
    changed = [
        pb.Setting(name="work_mem", value="8", reset_val="8", unit="MB"),
        pb.Setting(name="custom.new", value=""),
        pb.Setting(
            name="custom.secret", value="*******", reset_val="*******", short_desc="New help"
        ),
        pb.Setting(name="max_connections", value="100", pending_restart=True),
        pb.Setting(name="statement_timeout", value="10", reset_val="30", unit="s"),
        pb.Setting(name="custom.source", value="on", source="configuration file"),
    ]
    send(3, changed)
    send(3, baseline)
    send(2, baseline)
    send(4, changed)
    event = Annotation.objects.get(target=target)
    assert event.at == event.end == start + dt.timedelta(minutes=3)
    assert event.kind == "settings_changed" and event.scopes == ["server-settings"]
    assert event.payload["changes"] == [
        {"name": "custom.empty", "value": ["", None]},
        {"name": "custom.new", "value": [None, ""]},
        {"name": "max_connections", "pending_restart": True},
        {"name": "statement_timeout", "reset": ["20 s", "30 s"]},
        {"name": "work_mem", "value": ["4 MB", "8 MB"]},
    ]
    assert ServerSettingsSnapshot.objects.get(target=target).sampled_at == start + dt.timedelta(
        minutes=4
    )
    changed[3].pending_restart = False
    send(5, changed)
    assert Annotation.objects.filter(target=target).latest("at").payload["changes"] == [
        {"name": "max_connections", "pending_restart": False}
    ]
    changed[-1].source = "default"
    send(6, changed)
    assert not Annotation.objects.filter(target=target, at=start + dt.timedelta(minutes=6)).exists()
