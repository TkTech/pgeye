from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.engine import _run_one, resolve_rule
from apps.advisors.models import Finding, RuleRunState
from apps.advisors.rules import REGISTRY
from apps.collection.api.replication import parse_sync_standby
from apps.collection.models import DatabaseSizeSnapshot
from apps.ingest.models import CollectorRead
from tests.advisors.rules.helpers import run, seed_backend, seed_settings, seed_walsender, setting

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def record(target: Target, source: str, at: dt.datetime) -> None:
    CollectorRead.objects.update_or_create(
        target=target, database="", source=source, defaults={"sampled_at": at}
    )


def evaluate(target: Target, key: str, at: dt.datetime) -> None:
    """Run the rule against its saved state and the supplied observation time."""
    state = RuleRunState.objects.filter(target=target, rule_key=key).first()
    _run_one(target, resolve_rule(REGISTRY[key], {}), state, at)


def test_quorum_needs_two_distinct_replication_scans(target: Target) -> None:
    """Evaluate the quorum rule twice against one scan before providing another."""
    now = timezone.now()
    key = "replication.sync_quorum_unmet"
    seed_settings(target, [setting("synchronous_standby_names", 'FIRST 1 ("dc,east")')])
    record(target, "settings", now)
    evaluate(target, key, now)
    assert not Finding.objects.filter(target=target).exists()
    assert RuleRunState.objects.get(target=target, rule_key=key).last_status == "skipped"
    for delta, expected in [(0, "pending"), (0, "pending"), (1, "open")]:
        at = now + dt.timedelta(seconds=delta)
        record(target, "replication", at)
        evaluate(target, key, at)
        assert Finding.objects.get(target=target, rule_key=key).status == expected


def test_quorum_uses_one_scan_and_respects_empty_reads(target: Target) -> None:
    """Change the replication snapshot and then record a successful empty read."""
    key = "replication.sync_quorum_unmet"
    at = timezone.now() - dt.timedelta(seconds=3)
    seed_settings(target, [setting("synchronous_standby_names", 'ANY 2 ("dc,east", west)')])
    seed_walsender(target, pid=1, name="dc,east", sync_state="quorum", at=at)
    at += dt.timedelta(seconds=1)
    seed_walsender(target, pid=2, name="west", sync_state="quorum", at=at)
    assert run(target, key)[0].facts["syncing"] == 1
    seed_walsender(target, pid=3, name="dc,east", sync_state="quorum", at=at)
    assert run(target, key) == []
    record(target, "replication", at + dt.timedelta(seconds=1))
    assert run(target, key)[0].facts["syncing"] == 0
    assert parse_sync_standby('ANY 1 ("a""b,c")')["names"] == ['a"b,c']


def test_ranked_out_running_query_stays_open(target: Target) -> None:
    """Push an observed query outside the discovery limit while its finding remains open."""
    key = "connections.long_running_query"
    now = timezone.now()
    start = now - dt.timedelta(hours=1)
    for step in range(3):
        at = now - dt.timedelta(seconds=2 - step)
        seed_backend(target, pid=1000, at=at, state="active", query_start=start)
        if step == 2:
            for pid in range(20):
                seed_backend(
                    target,
                    pid=pid + 1,
                    at=at,
                    state="active",
                    query_start=start - dt.timedelta(minutes=pid + 1),
                )
        record(target, "backend_activity", at)
        evaluate(target, key, at)
        finding = Finding.objects.get(target=target, rule_key=key, subject__startswith="pid:1000@")
        assert finding.status == ["pending", "open", "open"][step]


def test_growth_uses_measured_span(target: Target) -> None:
    now = timezone.now()
    DatabaseSizeSnapshot.objects.create(
        target=target,
        database="app",
        sampled_at=now - dt.timedelta(hours=1),
        size_bytes=2 * 1024**3,
    )
    DatabaseSizeSnapshot.objects.create(
        target=target, database="app", sampled_at=now, size_bytes=4 * 1024**3
    )
    assert run(target, "storage.database_growth") == []
    DatabaseSizeSnapshot.objects.create(
        target=target, database="app", sampled_at=now - dt.timedelta(days=2), size_bytes=2 * 1024**3
    )
    (obs,) = run(target, "storage.database_growth")
    assert obs.facts["bytes_per_day"] == 1024**3
    assert "2.0 days" in obs.title


def test_real_envelopes_preserve_sequence_on_partial_or_unreadable_scan(target: Target) -> None:
    """Submit partial and unreadable sequence scans through the ingest path."""
    from apps.ingest.jobs import _persist_envelope
    from apps.ingest.proto.pgeye_pb2 import IngestEnvelope

    now = timezone.now() - dt.timedelta(seconds=5)
    key = "storage.sequence_exhaustion"
    for step, (name, visible, size, expected) in enumerate(
        [
            ("ids", True, 1, "open"),
            ("other", True, 5001, "open"),
            ("ids", False, 1, "open"),
            ("other", True, 1, "resolved"),
        ]
    ):
        at = now + dt.timedelta(seconds=step)
        envelope = IngestEnvelope()
        envelope.sequences.add(
            database="app",
            schema="public",
            sequence=name,
            sampled_at_unix_micros=int(at.timestamp() * 1e6),
            start_value=-1,
            increment_by=-3,
            min_value=-100,
            max_value=-1,
            last_value=-97 if name == "ids" else -1,
            position_known=visible,
            scan_size=size,
        )
        _persist_envelope(target.pk, envelope, at)
        evaluate(target, key, at)
        finding = Finding.objects.get(target=target, rule_key=key, subject="app/public.ids")
        assert finding.status == expected
        assert finding.facts["remaining"] == 1


def test_partial_activity_visibility_freezes_saturation(target: Target) -> None:
    """Withhold complete activity evidence while a saturation finding is open."""
    from apps.advisors.engine import _run_one, resolve_rule

    key = "connections.saturation"
    target.server_info = {"all_session_stats_visible": False}
    now = timezone.now()
    for source in ("activity", "settings"):
        record(target, source, now)
    _run_one(target, resolve_rule(REGISTRY[key], {}), None, now)
    state = RuleRunState.objects.get(target=target, rule_key=key)
    assert state.last_status == "skipped"
    assert "session statistics" in state.last_error


def test_full_history_measured_from_collector(target: Target) -> None:
    from apps.advisors.engine import due_rules

    now = timezone.now()
    target.last_seen_at = now
    target.created_at = now - dt.timedelta(days=180)
    feed = CollectorRead.objects.create(target=target, source="statements", sampled_at=now)
    assert "query.slow" not in [rule.rule.key for rule, _ in due_rules(target, now)]
    feed.first_sampled_at = now - dt.timedelta(days=1)
    feed.save()
    assert "query.slow" in [rule.rule.key for rule, _ in due_rules(target, now)]


def test_catalog_identifiers_do_not_alias() -> None:
    from apps.advisors.rules.base import catalog_subject

    assert catalog_subject("app", "a.b", "c") != catalog_subject("app", "a", "b.c")
    assert catalog_subject("app", "public", "users") == "app/public.users"


def test_index_usage_reset_freezes_an_open_finding_until_use_is_observed(target: Target) -> None:
    """Reset an index usage counter and then supply evidence of renewed use."""
    from apps.ingest.jobs import _persist_envelope
    from apps.ingest.proto.pgeye_pb2 import IngestEnvelope
    from tests.advisors.rules.helpers import index_def, seed_index, seed_schema

    now = timezone.now() - dt.timedelta(seconds=10)
    key = "index.unused"
    seed_index(target, name="users_ix", at=now)
    seed_schema(target, indexes=[index_def("users_ix", ["id"])])
    for source in ("index_sizes", "index_usage", "relation_schemas"):
        CollectorRead.objects.create(
            target=target,
            source=source,
            database="app",
            sampled_at=now,
            first_sampled_at=now - dt.timedelta(days=30),
        )
    evaluate(target, key, now)
    finding = Finding.objects.get(target=target, rule_key=key)
    assert finding.status == "open"

    for offset, (scans, status, clear_streak) in enumerate(
        [(0, "open", 0), (0, "open", 0), (1, "open", 1), (1, "resolved", 2)], start=1
    ):
        at = now + dt.timedelta(seconds=offset)
        micros = int(at.timestamp() * 1e6)
        env = IngestEnvelope()
        env.index_usage.add(
            sampled_at_unix_micros=micros,
            database="app",
            schema="public",
            relation="users",
            index_name="users_ix",
            source_epoch=123,
            idx_scan=scans,
        )
        env.index_sizes.add(
            sampled_at_unix_micros=micros,
            database="app",
            schema="public",
            relation="users",
            index_name="users_ix",
            size_bytes=50 * 1024**2,
            is_valid=True,
        )
        _persist_envelope(target.pk, env, at)
        evaluate(target, key, at)
        finding.refresh_from_db()
        assert (finding.status, finding.clear_streak) == (status, clear_streak)
        if not scans:
            assert finding.last_evidence_at == now


def test_database_growth_requires_new_size_evidence_for_that_database(target: Target) -> None:
    """Refresh one database's size while another database's evidence stays stale."""
    from apps.ingest.jobs import _persist_envelope
    from apps.ingest.proto.pgeye_pb2 import IngestEnvelope

    now = timezone.now() - dt.timedelta(minutes=2)
    key = "storage.database_growth"

    def collect(at: dt.datetime, **sizes: int) -> None:
        """Persist a database size envelope through the ingest pipeline."""
        env = IngestEnvelope()
        for db, gib in sizes.items():
            env.database_sizes.add(
                sampled_at_unix_micros=int(at.timestamp() * 1e6),
                database=db,
                size_bytes=gib * 1024**3,
            )
        _persist_envelope(target.pk, env, at)

    collect(now - dt.timedelta(days=3), quiet=2, busy=2)
    collect(now, quiet=4, busy=4)
    evaluate(target, key, now)
    findings = Finding.objects.filter(target=target, rule_key=key)
    assert findings.filter(status="open").count() == 2
    later = now + dt.timedelta(minutes=1)
    collect(later, busy=2)
    evaluate(target, key, later)
    quiet = findings.get(subject="quiet")
    assert quiet.status == "open" and quiet.last_evidence_at == now
    assert findings.get(subject="busy").status == "resolved"
