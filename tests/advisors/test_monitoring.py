from __future__ import annotations

import datetime as dt
import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.models import Finding, RuleRunState
from apps.ingest.coverage import evidence_time, fresh_reads
from apps.ingest.jobs import _persist_envelope
from apps.ingest.proto.pgeye_pb2 import IngestEnvelope
from tests.advisors.rules.helpers import ctx_for, run, seed_backend, seed_db_sample
from tests.advisors.test_evidence import evaluate
from tests.seeds import seed_statement_delta

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def probe(
    target: Target,
    source: str,
    rows: Sequence[Mapping[str, object]],
    stamp: dt.datetime,
    db: str = "",
    truncated: bool = False,
) -> None:
    """Persist one diagnostic result with its source, timestamp and truncation flag."""
    envelope = IngestEnvelope()
    envelope.diagnostics.add(
        source=source,
        database=db,
        sampled_at_unix_micros=int(stamp.timestamp() * 1e6),
        records=[json.dumps(row) for row in rows],
        truncated=truncated,
    )
    _persist_envelope(target.pk, envelope, stamp)


@pytest.mark.parametrize(
    ("key", "source", "row", "db"),
    [
        (
            "vacuum.prepared_transaction_age",
            "prepared_transactions",
            {"database": "app", "xid": "123", "age_seconds": 4000},
            "",
        ),
        ("replication.archive_backlog", "archive_queue", {"ready": 2, "oldest_seconds": 4000}, ""),
        (
            "connections.role_limit",
            "role_connections",
            {"role": "app", "used": 9, "capacity": 10},
            "",
        ),
        ("vacuum.workers_busy", "vacuum_workers", {"used": 3, "capacity": 3}, ""),
        (
            "connections.root_blocker",
            "lock_waits",
            {"database": "app", "waiter": 1, "blocker": 0, "seconds": 4000, "wait_start": "1"},
            "",
        ),
        ("replication.replay_paused", "standby_replay", {"paused": True, "pending_bytes": 32}, ""),
        (
            "replication.subscription_worker",
            "subscription_workers",
            {"subscription": "east", "running": False},
            "app",
        ),
        (
            "index.exact_duplicate",
            "duplicate_indexes",
            {"schema": "public", "relation": "orders", "names": ["first", "second"]},
            "app",
        ),
        (
            "vacuum.no_observed_vacuum",
            "maintenance_history",
            {"schema": "public", "relation": "orders", "inserts": 100000, "unvacuumed": True},
            "app",
        ),
        (
            "vacuum.no_observed_analyze",
            "maintenance_history",
            {"schema": "public", "relation": "orders", "live_rows": 100000, "unanalyzed": True},
            "app",
        ),
        (
            "storage.missing_primary_key",
            "missing_primary_keys",
            {"schema": "public", "relation": "orders", "estimated_rows": 100000},
            "app",
        ),
        (
            "timescale.policy_overdue",
            "timescale_policies",
            {"job_id": 4, "policy": "policy_retention", "overdue_seconds": 4000},
            "app",
        ),
    ],
)
def test_real_diagnostic_positive_empty_and_reordered(
    target: Target, key: str, source: str, row: dict[str, object], db: str
) -> None:
    first = timezone.now() - dt.timedelta(seconds=5)
    probe(target, source, [row], first, db)
    assert len(run(target, key)) == 1
    probe(target, source, [], first + dt.timedelta(seconds=2), db)
    probe(target, source, [row], first + dt.timedelta(seconds=1), db)
    assert run(target, key) == []


def test_last_usable_preserved_across_partial_and_missing_scans(target: Target) -> None:
    """Compare the last usable observation before and after incomplete scans."""
    now = timezone.now()
    key = "replication.subscription_worker"
    row = {"subscription": "east", "running": False}
    for i in range(2):
        at = now + dt.timedelta(seconds=i)
        probe(target, "subscription_workers", [row], at, "app")
        evaluate(target, key, at)
    finding = Finding.objects.get(target=target, rule_key=key)
    assert finding.status == "open"
    last = RuleRunState.objects.get(target=target, rule_key=key).last_usable_at
    assert last == at
    at += dt.timedelta(seconds=1)
    probe(target, "subscription_workers", [], at, "app", True)
    evaluate(target, key, at)
    evaluate(target, key, at + dt.timedelta(days=1))
    finding.refresh_from_db()
    assert finding.clear_streak == 0 and finding.status == "open"
    assert RuleRunState.objects.get(target=target, rule_key=key).last_usable_at == last


def test_inventory_membership_recreation_and_outage(target: Target) -> None:
    """Change inventory membership and reachability between successive observations."""
    now = timezone.now() - dt.timedelta(days=2)

    def inventory(oid: int, at: dt.datetime, reachable: bool = True) -> None:
        """Record database inventory at the requested observation time."""
        env = IngestEnvelope()
        micros = int(at.timestamp() * 1e6)
        env.database_inventory.sampled_at_unix_micros = micros
        env.database_inventory.databases.add(
            name="app",
            oid=oid,
            reachable=reachable,
            xid_age=1_345_000_000,
            connection_limit=5,
            failed_collectors=["tables"] if reachable else [],
        )
        env.connection_probe.sampled_at_unix_micros = micros
        env.connection_probe.reachable = reachable
        if reachable:
            env.empty_reads.add(source="index_sizes", database="app", sampled_at_unix_micros=micros)
        _persist_envelope(target.pk, env, at)

    inventory(10, now)
    later = now + dt.timedelta(days=1)
    inventory(10, later)
    assert evidence_time(fresh_reads(target, later), ("index_sizes",), "app", later, 1440) == later
    assert run(target, "health.collector_failure") and run(target, "vacuum.database_freeze_age")
    inventory(11, later + dt.timedelta(seconds=1))
    assert evidence_time(fresh_reads(target, later), ("index_sizes",), "app", later, 1440) is None
    inventory(11, later + dt.timedelta(seconds=2), False)
    assert run(target, "health.postgres_unreachable") and run(target, "health.database_unreachable")
    assert not fresh_reads(target, later)["index_sizes", "app"]


def test_counter_intervals_require_same_epoch_and_statement_windows(target: Target) -> None:
    """Vary the source epoch and statement lifetime between counter samples."""
    now = timezone.now()
    keys = ("health.abnormal_session_endings", "replication.recovery_conflicts")
    seed_db_sample(target, at=now - dt.timedelta(minutes=2), source_epoch=1, sessions=10)
    seed_db_sample(
        target,
        at=now - dt.timedelta(minutes=1),
        source_epoch=2,
        sessions=110,
        sessions_fatal=20,
        conflicts=1,
    )
    for key in keys:
        assert run(target, key) == []
    seed_db_sample(target, at=now, source_epoch=2, sessions=210, sessions_fatal=40, conflicts=2)
    for key in keys:
        assert len(run(target, key)) == 1
    seed_statement_delta(
        target,
        fingerprint=17,
        at=now,
        calls=400,
        wal_bytes=2**31,
        total_plan_time_ms=5000,
        total_exec_time_ms=500,
    )
    for key in ("query.wal_heavy", "query.planning_dominated"):
        ref = run(target, key)[0].subject_ref
        assert ref is not None and ref["fingerprint"] == "17"


def test_idle_duration_uses_current_session_state_change(target: Target) -> None:
    """Change backend state after login and measure idle time from the transition."""
    rule, ctx = ctx_for(target, "connections.session_idle_in_transaction")
    at = ctx.now
    session = seed_backend(
        target, pid=27, at=at, state="idle in transaction", xact_start=at - dt.timedelta(hours=2)
    )
    ctx = replace(ctx, reads={("backend_activity", ""): at})
    session.state_change = at - dt.timedelta(minutes=59)
    session.save()
    assert list(rule.evaluate(ctx)) == []
    session.state_change = at - dt.timedelta(hours=1)
    session.save()
    assert list(rule.evaluate(ctx))[0].facts["seconds"] == 3600


def test_slot_headroom_distinguishes_absent_and_zero(target: Target) -> None:
    """Compare an unknown WAL allowance with a measured zero."""
    from apps.collection.models import ReplicationSlotSample

    now = timezone.now()
    env = IngestEnvelope()
    micros = int(now.timestamp() * 1e6)
    for name, allowance in [("unlimited", None), ("exhausted", 0)]:
        slot = env.replication_slots.add(
            slot_name=name, sampled_at_unix_micros=micros, wal_status="extended"
        )
        if allowance is not None:
            slot.safe_wal_size_bytes = allowance
    _persist_envelope(target.pk, env, now)
    assert dict(
        ReplicationSlotSample.objects.filter(target=target).values_list(
            "slot_name", "safe_wal_size_bytes"
        )
    ) == {"unlimited": None, "exhausted": 0}
    assert [obs.subject for obs in run(target, "replication.slot_headroom")] == ["exhausted"]


def test_failed_and_unknown_cluster_probes_and_pending_restart(target: Target) -> None:
    from tests.advisors.rules.helpers import seed_settings

    probe(
        target,
        "cluster_collectors",
        [
            {"collector": "activity", "ok": None},
            {"collector": "statements", "ok": False},
            {"collector": "settings", "ok": True},
        ],
        timezone.now(),
    )
    rule, ctx = ctx_for(target, "health.cluster_collector_failure")
    assert [obs.subject for obs in rule.evaluate(ctx)] == ["statements"]
    assert ctx.uncertain_subjects == {"activity"}
    seed_settings(
        target,
        [
            {"name": "max_connections", "pending_restart": True},
            {"name": "work_mem", "pending_restart": False},
        ],
    )
    assert [obs.subject for obs in run(target, "config.pending_restart")] == ["max_connections"]


def test_restricted_index_progress_is_skipped(target: Target) -> None:
    from apps.ingest.models import CollectorRead

    now = timezone.now()
    target.server_info = {"all_session_stats_visible": False}
    CollectorRead.objects.create(
        target=target, database="app", source="index_sizes", sampled_at=now
    )
    evaluate(target, "index.invalid", now)
    state = RuleRunState.objects.get(target=target, rule_key="index.invalid")
    assert state.last_status == "skipped" and "session statistics" in state.last_error


def test_explicit_healthy_measurement_recovers_even_if_catalog_is_capped(target: Target) -> None:
    """Report explicit healthy evidence for a subject in a truncated catalog."""
    key = "replication.subscription_worker"
    now = timezone.now()
    for step in range(5):
        at = now + dt.timedelta(seconds=step)
        probe(
            target,
            "subscription_workers",
            [{"subscription": "orders", "running": step >= 2}],
            at,
            "app",
            True,
        )
        evaluate(target, key, at)
    finding = Finding.objects.get(target=target, rule_key=key)
    assert finding.status == "resolved"
    state = RuleRunState.objects.get(target=target, rule_key=key)
    assert state.last_usable_at == at and state.last_status == "partial"


def test_ranked_catalog_can_confirm_absence_below_cutoff(target: Target) -> None:
    """Evaluate absent subjects against the final row in a bounded ranked result."""
    key = "storage.missing_primary_key"
    now = timezone.now()
    source = "missing_primary_keys"
    row = {"schema": "public", "relation": "orders", "estimated_rows": 150000}
    probe(target, source, [row], now, "app")
    evaluate(target, key, now)
    finding = Finding.objects.get(target=target, rule_key=key)
    assert finding.status == "open"
    for step, size in enumerate([120000, 90000, 90000], start=1):
        at = now + dt.timedelta(seconds=step)
        probe(
            target, source, [{**row, "relation": "other", "estimated_rows": size}], at, "app", True
        )
        evaluate(target, key, at)
        finding.refresh_from_db()
        if step == 1:
            assert finding.clear_streak == 0
    assert finding.status == "resolved"


def test_initial_inventory_preserves_measured_history_until_actual_db_replacement(
    target: Target,
) -> None:
    """Carry measured history through initial inventory and reset it on database replacement."""
    from apps.ingest.models import CollectorRead

    now = timezone.now()
    feed = CollectorRead.objects.create(
        target=target,
        database="app",
        source="tables",
        sampled_at=now,
        first_sampled_at=now - dt.timedelta(days=20),
    )
    for i, oid in enumerate([10, 10, 11]):
        stamp = now + dt.timedelta(seconds=i)
        micros = int(stamp.timestamp() * 1e6)
        env = IngestEnvelope()
        env.database_inventory.sampled_at_unix_micros = micros
        env.database_inventory.databases.add(name="app", oid=oid, reachable=True)
        env.empty_reads.add(source="tables", database="app", sampled_at_unix_micros=micros)
        _persist_envelope(target.pk, env, stamp)
        reads = fresh_reads(target, stamp)
        assert reads.starts["tables", "app"] == (stamp if i == 2 else feed.first_sampled_at)


def test_cluster_warmup_uses_measured_span(target: Target) -> None:
    from apps.ingest.models import CollectorRead

    now = timezone.now()
    first = now - dt.timedelta(hours=3)
    feed = CollectorRead.objects.create(
        target=target,
        source="statements",
        sampled_at=now - dt.timedelta(minutes=1),
        first_sampled_at=first,
    )
    assert evidence_time(fresh_reads(target, now), ("statements",), "app", now, 180) is None
    feed.sampled_at = now
    feed.save()
    assert evidence_time(fresh_reads(target, now), ("statements",), "app", now, 180) == now
