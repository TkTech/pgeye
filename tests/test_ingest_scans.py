from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import psycopg
import pytest
from django.test import Client
from django.utils import timezone

from apps.advisors.models import Finding
from apps.collection.models import (
    IndexIdentity,
    PublicationSnapshot,
    RelationColumnStats,
    RelationSchemaSnapshot,
    SequenceSnapshot,
    ServerExtensionsSnapshot,
    ServerSettingsSnapshot,
)
from apps.ingest import jobs
from apps.ingest.models import CollectorRead, IngestBatch
from apps.ingest.proto.pgeye_pb2 import IngestEnvelope
from tests.advisors.test_evidence import evaluate

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from apps.targets.models import Target

type Upload = tuple[
    Callable[..., IngestEnvelope], Callable[..., int], Callable[[int], None], AsyncMock
]


@pytest.fixture
def upload(target: Target, ingest_token: str, monkeypatch: pytest.MonkeyPatch) -> Upload:
    """Stage and process scan parts separately under one agent identity."""
    client = Client()
    queue = AsyncMock()
    monkeypatch.setattr("config.chancy_app.get_chancy", lambda: queue)
    agent = str(uuid4())

    def part(
        first: int, index: int = 0, count: int = 1, at: dt.datetime | None = None
    ) -> IngestEnvelope:
        """Build a scan part with a shared start sequence and a specified observation clock."""
        return IngestEnvelope(
            protocol_version=9,
            agent_id=agent,
            sequence=first + index,
            scan_part_index=index,
            scan_part_count=count,
            sent_at_unix_micros=int((at or timezone.now()).timestamp() * 1e6),
        )

    def post(envelope: IngestEnvelope, **headers: str) -> int:
        return client.post(
            "/api/ingest/v1/snapshots",
            data=envelope.SerializeToString(),
            content_type="application/x-protobuf",
            headers={"Authorization": f"Bearer {ingest_token}", **headers},
        ).status_code

    def process(first: int) -> None:
        jobs.process_ingest_batch(str(target.pk), first, agent)

    return part, post, process, queue


def test_split_scan_advances_findings_only_after_commit(
    target: Target, upload: Upload, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Interrupt a multipart scan before commit and observe when findings can advance."""
    part, post, process, queue = upload
    key = "storage.sequence_exhaustion"
    start = timezone.now() - dt.timedelta(minutes=1)

    def sequence(envelope: IngestEnvelope, db: str, position: int) -> None:
        """Add a readable sequence at the supplied position to this scan part."""
        envelope.sequences.add(
            sampled_at_unix_micros=envelope.sent_at_unix_micros,
            database=db,
            schema="public",
            sequence="ids",
            increment_by=1,
            min_value=1,
            start_value=1,
            max_value=100,
            last_value=position,
            position_known=True,
            scan_size=1,
        )

    baseline = part(1, at=start)
    for db in ("orders", "warehouse"):
        sequence(baseline, db, 99)
    assert post(baseline) == 200
    process(1)
    evaluate(target, key, start)
    findings = Finding.objects.filter(target=target, rule_key=key)
    assert findings.filter(status="open").count() == 2

    now = timezone.now()
    parts = [part(2, i, 3, now) for i in range(3)]
    parts[0].empty_reads.add(
        source="sequences", database="orders", sampled_at_unix_micros=parts[0].sent_at_unix_micros
    )
    sequence(parts[2], "warehouse", 97)
    for i, item in enumerate(parts):
        item.publications.add(
            database="orders", pubname=f"pub{i}", sampled_at_unix_micros=item.sent_at_unix_micros
        )
        item.extensions.add(database="orders", name=f"ext{i}")
    read = CollectorRead.objects.filter(target=target, source="sequences")
    staged = IngestBatch.objects.filter(target=target, scan_start=2)
    for i in (2, 0, 2):
        assert post(parts[i]) == 200
        process(2)
        evaluate(target, key, now)
        assert set(read.values_list("sampled_at", flat=True)) == {start}
        assert findings.filter(status="open").count() == 2
    assert staged.filter(status="waiting", attempts=0).count() == 2
    assert queue.push.await_count == 1

    assert post(parts[1]) == 200
    assert post(parts[0]) == 200
    assert queue.push.await_count == 2
    assert queue.push.await_args.args[0].kwargs["sequence"] == 2
    assert staged.filter(status="pending").count() == 3
    process(3)
    assert not staged.filter(attempts__gt=0).exists()

    persist = jobs._persist_envelope

    def fail_middle(
        target_id: str | UUID,
        env: IngestEnvelope,
        received: dt.datetime,
        *,
        server_info: dict[str, object] | None = None,
        publication_times: dict[str, dt.datetime] | None = None,
    ) -> int:
        """Fail persistence partway through the scan to exercise transactional rollback."""
        if env.scan_part_index == 1:
            raise ValueError("interrupted")
        return persist(
            target_id, env, received, server_info=server_info, publication_times=publication_times
        )

    with monkeypatch.context() as patch:
        patch.setattr(jobs, "_persist_envelope", fail_middle)
        with pytest.raises(ValueError, match="interrupted"):
            process(2)
    assert staged.filter(status="failed", attempts=1).count() == 3
    assert set(read.values_list("sampled_at", flat=True)) == {start}
    assert not PublicationSnapshot.objects.filter(target=target).exists()

    staged.update(next_attempt_at=None)
    process(2)
    process(2)
    assert staged.filter(status="processed", attempts=2).count() == 3
    assert set(read.values_list("sampled_at", flat=True)) == {now}
    assert SequenceSnapshot.objects.get(target=target, database="warehouse").last_value == 97
    evaluate(target, key, now)
    assert dict(findings.values_list("subject", "status")) == {
        "orders/public.ids": "resolved",
        "warehouse/public.ids": "open",
    }
    assert set(
        PublicationSnapshot.objects.filter(target=target).values_list("pubname", flat=True)
    ) == {"pub0", "pub1", "pub2"}
    assert [r["name"] for r in ServerExtensionsSnapshot.objects.get(target=target).extensions] == [
        "ext0",
        "ext1",
        "ext2",
    ]


def test_late_scan_preserves_newer_catalog_values(target: Target, upload: Upload) -> None:
    """Deliver an older scan after newer catalog measurements already exist."""
    part, post, process, _ = upload
    old = timezone.now() - dt.timedelta(minutes=1)
    head = part(1, 0, 2, old)
    tail = part(1, 1, 2, old)
    fresh = part(3)
    for env, label in ((head, "older"), (fresh, "newer")):
        env.server_info.server_version = label
        env.settings.sampled_at_unix_micros = env.sent_at_unix_micros
        env.settings.settings.add(name="example", value=label)
        env.publications.add(
            database="db", pubname=label, sampled_at_unix_micros=env.sent_at_unix_micros
        )
        env.extensions.add(name=label)
        for name in ("shared", label):
            env.relation_schemas.add(
                database="db",
                schema="public",
                relation=name,
                table_comment=label,
                sampled_at_unix_micros=env.sent_at_unix_micros,
            )
            env.column_stats.add(
                database="db",
                schema="public",
                relation=name,
                via_helper=env is fresh,
                sampled_at_unix_micros=env.sent_at_unix_micros,
            )
    fresh.index_sizes.add(
        sampled_at_unix_micros=fresh.sent_at_unix_micros,
        database="db",
        schema="public",
        relation="leaf",
        index_name="ix",
        parent_relation="new_parent",
    )
    tail.index_usage.add(
        sampled_at_unix_micros=tail.sent_at_unix_micros,
        database="db",
        schema="public",
        relation="leaf",
        index_name="ix",
        parent_relation="old_parent",
    )
    assert post(head) == post(fresh) == 200
    process(3)
    assert post(tail) == 200
    process(1)
    target.refresh_from_db()
    assert target.server_version == "newer"
    assert IndexIdentity.objects.get(target=target).parent_relation == "new_parent"
    assert ServerSettingsSnapshot.objects.get(target=target).settings[0]["value"] == "newer"
    assert ServerExtensionsSnapshot.objects.get(target=target).extensions[0]["name"] == "newer"
    assert PublicationSnapshot.objects.get(target=target).pubname == "newer"
    assert dict(
        RelationSchemaSnapshot.objects.filter(target=target).values_list(
            "relation", "table_comment"
        )
    ) == {"older": "older", "shared": "newer", "newer": "newer"}
    assert dict(
        RelationColumnStats.objects.filter(target=target).values_list("relation", "via_helper")
    ) == {"older": False, "shared": True, "newer": True}


def test_invalid_and_abandoned_scan_framing(
    target: Target, upload: Upload, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Exercise missing, inconsistent and abandoned parts within reserved sequence ranges."""
    part, post, process, queue = upload
    for env in (
        part(1, 0, 0),
        part(1, 2, 2),
        part(-1, 1, 2),
        part(2**63 - 1, 0, 2),
        part(1, 0, 2**31),
    ):
        assert post(env) == 400
    env = part(5, 0, 2)
    env.agent_id = ""
    assert post(env) == 400
    env = part(5)
    env.protocol_version = 8
    assert post(env) == 400
    assert post(part(5, 2, 3)) == 200
    for env in (part(5), part(6), part(7), part(4, 0, 2), part(5, 0, 2)):
        assert post(env) == 409
    later = timezone.now() + dt.timedelta(days=15)
    staged = IngestBatch.objects.filter(target=target)
    monkeypatch.setattr(jobs.timezone, "now", lambda: later)
    process(5)
    assert jobs._prune_exhausted_sync() == 1
    assert not staged.exists()
    queue.push.assert_not_awaited()


def test_old_ready_scan_survives_pruning_on_its_final_attempt(
    target: Target, upload: Upload, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Age a complete scan near the retry limit and run pruning before its final attempt."""
    part, post, process, _ = upload
    for i in range(2):
        assert post(part(1, i, 2)) == 200
    later = timezone.now() + dt.timedelta(days=15)
    staged = IngestBatch.objects.filter(target=target)
    staged.update(attempts=jobs._MAX_INGEST_ATTEMPTS - 1)
    monkeypatch.setattr(jobs.timezone, "now", lambda: later)
    persist = jobs._persist_envelope

    def sweep_then_persist(
        target_id: str | UUID,
        env: IngestEnvelope,
        received: dt.datetime,
        *,
        server_info: dict[str, object] | None = None,
        publication_times: dict[str, dt.datetime] | None = None,
    ) -> int:
        """Run the reconciler while the original job still owns its scan."""
        assert jobs._prune_exhausted_sync() == 0
        return persist(
            target_id, env, received, server_info=server_info, publication_times=publication_times
        )

    monkeypatch.setattr(jobs, "_persist_envelope", sweep_then_persist)
    process(1)
    assert staged.filter(status="processed", attempts=jobs._MAX_INGEST_ATTEMPTS).count() == 2
    assert jobs._prune_processed_sync() == 0


def test_upload_is_acknowledged_while_scan_is_persisting(
    target: Target, upload: Upload, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pause persistence on one connection and stage another upload on a second connection."""
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from django.db import OperationalError, connection, connections, transaction

    part, post, process, _ = upload
    first = part(1, count=2)
    first.server_info.server_version = "18.4"
    first.statements.add(database="orders", fingerprint=7, calls=1)
    assert post(first) == post(part(1, index=1, count=2)) == 200
    paused, resume = Event(), Event()
    persist = jobs._persist_envelope

    def pause_after_first(
        target_id: str | UUID,
        env: IngestEnvelope,
        received: dt.datetime,
        *,
        server_info: dict[str, object] | None = None,
        publication_times: dict[str, dt.datetime] | None = None,
    ) -> int:
        """Suspend persistence after the first part until the upload attempt completes."""
        result = persist(
            target_id, env, received, server_info=server_info, publication_times=publication_times
        )
        if env.sequence == 1:
            paused.set()
            assert resume.wait(10)
        return result

    monkeypatch.setattr(jobs, "_persist_envelope", pause_after_first)

    def run(fn: Callable[..., int | None], arg: int | IngestEnvelope) -> int | None:
        """Close thread-local database connections when the worker returns."""
        try:
            return fn(arg)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(2) as pool:
        worker = pool.submit(run, process, 1)
        try:
            assert paused.wait(10)
            assert pool.submit(run, post, part(3)).result(timeout=3) == 200
            target.refresh_from_db()
            assert target.last_sequence == 3
            assert target.server_version == ""
            with pytest.raises(OperationalError) as locked, transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '100ms'")
                target.retire()
            assert isinstance(locked.value.__cause__, psycopg.Error)
            assert locked.value.__cause__.sqlstate == "55P03"

            waiting = Event()

            def observe(
                execute: Callable[..., object],
                sql: str,
                params: Sequence[object] | Mapping[str, object] | None,
                many: bool,
                context: dict[str, object],
            ) -> object:
                """Signal when the second worker reaches the advisory lock."""
                if "pg_advisory_xact_lock" in sql:
                    waiting.set()
                return execute(sql, params, many, context)

            def second_worker(sequence: int) -> None:
                """Run the competing job on a separate database connection."""
                with connection.execute_wrapper(observe):
                    process(sequence)

            second = pool.submit(run, second_worker, 3)
            assert waiting.wait(5)
            with pytest.raises(TimeoutError):
                second.result(timeout=0.2)
        finally:
            resume.set()
        worker.result(timeout=10)
        second.result(timeout=10)
    target.refresh_from_db()
    assert target.server_version == "18.4"
    assert target.last_sequence == 3


def test_busy_target_returns_retryable_status_without_staging(
    target: Target, upload: Upload
) -> None:
    """Hold the admission lock and check both the response and staged row count."""
    from concurrent.futures import ThreadPoolExecutor

    from django.db import connections, transaction

    from apps.targets.models import Target

    part, post, _, _ = upload
    envelope = part(1)

    def attempt() -> int:
        """Stage a competing upload while the target's admission lock is held."""
        try:
            return post(envelope)
        finally:
            connections.close_all()

    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            Target.objects.select_for_update().get(pk=target.pk)
            assert pool.submit(attempt).result(timeout=8) == 503
    assert not IngestBatch.objects.filter(target=target).exists()
    assert post(envelope) == 200


def test_publication_replacement_survives_empty_missing_and_late_scans(
    target: Target, upload: Upload, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Contrast a successful empty publication read with missing and out-of-order observations."""
    part, post, process, _ = upload
    catalog = PublicationSnapshot.objects.filter(target=target)
    reads = CollectorRead.objects.filter(target=target, source="publications")
    start = timezone.now() - dt.timedelta(minutes=5)

    def scan(seq: int, minute: int, index: int = 0, count: int = 1) -> IngestEnvelope:
        return part(seq, index, count, start + dt.timedelta(minutes=minute))

    def publication(env: IngestEnvelope, db: str, name: str) -> None:
        env.publications.add(
            database=db, pubname=name, sampled_at_unix_micros=env.sent_at_unix_micros
        )

    def empty(env: IngestEnvelope) -> None:
        env.empty_reads.add(
            source="publications", database="orders", sampled_at_unix_micros=env.sent_at_unix_micros
        )

    def deliver(env: IngestEnvelope) -> None:
        """Stage the envelope and process its full scan."""
        assert post(env) == 200
        process(env.sequence)

    baseline = scan(1, 1)
    publication(baseline, "orders", "old")
    publication(baseline, "archive", "archive_pub")
    deliver(baseline)
    reads.delete()
    late_empty = scan(2, 0)
    empty(late_empty)
    deliver(late_empty)
    assert catalog.filter(database="orders", pubname="old").exists()

    head, tail = scan(3, 3, count=2), scan(3, 3, index=1, count=2)
    empty(head)
    assert post(head) == 200
    process(3)
    omitted = scan(5, 4)
    omitted.database_inventory.databases.add(name="orders", failed_collectors=["publications"])
    deliver(omitted)
    assert catalog.filter(database="orders", pubname="old").exists()

    assert post(tail) == 200
    persist = jobs._persist_envelope

    def fail_second_part(
        target_id: str | UUID,
        env: IngestEnvelope,
        received: dt.datetime,
        *,
        server_info: dict[str, object] | None = None,
        publication_times: dict[str, dt.datetime] | None = None,
    ) -> int:
        """Fail the second part after the first part has written its provisional state."""
        if env.scan_part_index == 1:
            raise ValueError("interrupted publication scan")
        return persist(
            target_id, env, received, server_info=server_info, publication_times=publication_times
        )

    with monkeypatch.context() as patch:
        patch.setattr(jobs, "_persist_envelope", fail_second_part)
        with pytest.raises(ValueError, match="interrupted publication scan"):
            process(3)
    assert catalog.filter(database="orders", pubname="old").exists()
    assert reads.get(database="orders").sampled_at == start
    IngestBatch.objects.filter(target=target, scan_start=3).update(next_attempt_at=None)
    process(3)
    assert list(catalog.values_list("pubname", flat=True)) == ["archive_pub"]
    assert reads.get(database="orders").sampled_at == start + dt.timedelta(minutes=3)

    late_populated = scan(6, 2)
    publication(late_populated, "orders", "stale")
    deliver(late_populated)
    assert not catalog.filter(database="orders").exists()
    assert reads.get(database="orders").sampled_at == start + dt.timedelta(minutes=3)

    head, tail = scan(7, 4, count=2), scan(7, 4, index=1, count=2)
    publication(head, "", "unscoped")
    publication(head, "orders", "restored")
    publication(tail, "orders", "another")
    assert post(tail) == post(head) == 200
    process(7)
    late_empty = scan(9, 3)
    empty(late_empty)
    deliver(late_empty)
    assert reads.get(database="orders").sampled_at == start + dt.timedelta(minutes=4)
    assert not reads.filter(database="").exists()
    assert set(catalog.values_list("pubname", flat=True)) == {"archive_pub", "restored", "another"}


@pytest.mark.parametrize("skew_hours", [-12, 12])
def test_clock_skew_preserves_delayed_multipart_observations(
    target: Target, upload: Upload, monkeypatch: pytest.MonkeyPatch, skew_hours: int
) -> None:
    """Delay later scan parts and compare corrected observation times against the first receipt."""
    part, post, process, _ = upload
    received = timezone.now()
    agent_now = received + dt.timedelta(hours=skew_hours)
    sealed = agent_now - dt.timedelta(hours=2)
    for index in (1, 0):
        env = part(1, index, 2, sealed)
        env.publications.add(
            database="db", pubname=f"pub{index}", sampled_at_unix_micros=env.sent_at_unix_micros
        )
        receipt = received + dt.timedelta(milliseconds=(1 - index) * 100)
        monkeypatch.setattr(jobs.timezone, "now", lambda at=receipt: at)
        clock = agent_now + dt.timedelta(seconds=1 - index)
        assert post(env, **{"X-Pgeye-Clock-Micros": str(int(clock.timestamp() * 1e6))}) == 200
    process(1)
    rows = PublicationSnapshot.objects.filter(target=target)
    assert rows.count() == 2
    assert set(rows.values_list("sampled_at", flat=True)) == {received - dt.timedelta(hours=2)}
