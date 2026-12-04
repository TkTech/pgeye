from __future__ import annotations

import time
from typing import TYPE_CHECKING

import pytest
import pytest_asyncio
from asgiref.sync import sync_to_async
from google.protobuf.message import DecodeError
from psycopg import sql

from apps.ingest.jobs import process_ingest_batch
from apps.ingest.models import IngestBatch
from apps.ingest.proto import pgeye_pb2

if TYPE_CHECKING:
    from collections.abc import Iterator

    from chancy import Chancy, Job, Worker

    from apps.targets.models import Target


def _full_envelope(sequence: int) -> pgeye_pb2.IngestEnvelope:
    """Build a batch with samples from multiple counter families."""
    now_us = int(time.time() * 1_000_000)
    e = pgeye_pb2.IngestEnvelope(
        protocol_version=9,
        scan_part_count=1,
        agent_id="00000000-0000-0000-0000-000000000001",
        agent_version="0.1.0",
        sequence=sequence,
        sent_at_unix_micros=now_us,
    )
    e.server_info.server_version = "18.4"
    e.server_info.pg_stat_statements_present = True
    e.statement_dictionary.add(
        fingerprint=42,
        normalized_text="SELECT 1",
    )
    e.statements.add(
        sampled_at_unix_micros=now_us,
        fingerprint=42,
        database="pgeye",
        username="pgeye",
        calls=10,
        total_exec_time_ms=12.5,
        rows=10,
    )
    e.activity.add(
        sampled_at_unix_micros=now_us,
        backends_active=2,
        backends_idle=5,
    )
    e.databases.add(
        sampled_at_unix_micros=now_us,
        database="pgeye",
        xact_commit=100,
        blks_hit=900,
        blks_read=100,
    )
    e.tables.add(
        sampled_at_unix_micros=now_us,
        database="pgeye",
        schema="public",
        relation="t",
        n_tup_ins=42,
        n_live_tup=42,
    )
    return e


@pytest_asyncio.fixture
async def staged_batch(target: Target) -> IngestBatch:
    """Stage a serialized batch so the worker exercises the normal persistence path."""
    envelope = _full_envelope(sequence=1)
    batch = await sync_to_async(IngestBatch.objects.create)(
        target=target,
        sequence=1,
        payload=envelope.SerializeToString(),
        payload_size=envelope.ByteSize(),
    )
    return batch


async def test_process_ingest_batch_persists_all_delta_types(
    target: Target, staged_batch: IngestBatch
) -> None:
    """Process a staged envelope and inspect the stored counter families."""
    from apps.collection.models import (
        ActivitySample,
        DatabaseSample,
        RelationIdentity,
        StatementCursor,
        StatementDelta,
        StatementIdentity,
        TableStateSample,
        TableStatsCursor,
    )

    await sync_to_async(process_ingest_batch)(target_id=str(target.id), sequence=1)

    assert await ActivitySample.objects.filter(target=target).acount() == 1
    assert await DatabaseSample.objects.filter(target=target).acount() == 1
    assert await RelationIdentity.objects.filter(target=target).acount() == 1
    assert await TableStatsCursor.objects.filter(identity__target=target).acount() == 1
    assert await TableStateSample.objects.filter(target=target).acount() == 1
    ident = await StatementIdentity.objects.aget(target=target)
    assert ident.fingerprint == 42
    cursor = await StatementCursor.objects.aget(identity=ident)
    assert cursor.calls == 10
    assert await StatementDelta.objects.filter(target=target).acount() == 0

    from apps.collection.models import StatementText

    text = await StatementText.objects.aget(target=target, fingerprint=42)
    assert text.query_text == "SELECT 1"


async def test_process_ingest_batch_updates_target_server_info(
    target: Target, staged_batch: IngestBatch
) -> None:
    from apps.targets.models import Target

    await sync_to_async(process_ingest_batch)(target_id=str(target.id), sequence=1)
    refreshed = await Target.objects.aget(id=target.id)
    assert refreshed.server_version == "18.4"
    assert refreshed.server_info["pg_stat_statements_present"] is True


async def test_process_ingest_batch_marks_processed_and_retains_payload(
    target: Target, staged_batch: IngestBatch
) -> None:
    original_size = staged_batch.payload_size
    await sync_to_async(process_ingest_batch)(target_id=str(target.id), sequence=1)
    refreshed = await IngestBatch.objects.aget(id=staged_batch.id)
    assert refreshed.status == IngestBatch.Status.PROCESSED
    assert refreshed.processed_at is not None
    # Payload is retained for the full partition retention window so failed or
    # otherwise interesting batches can be replayed; aging is handled by
    # dropping whole partitions, not by per-row updates.
    assert refreshed.payload_size == original_size
    assert bytes(refreshed.payload) == bytes(staged_batch.payload)


async def test_process_ingest_batch_idempotent_on_replay(
    target: Target, staged_batch: IngestBatch
) -> None:
    await sync_to_async(process_ingest_batch)(target_id=str(target.id), sequence=1)
    await sync_to_async(process_ingest_batch)(target_id=str(target.id), sequence=1)

    from apps.collection.models import ActivitySample, StatementIdentity

    assert await StatementIdentity.objects.filter(target=target).acount() == 1
    assert await ActivitySample.objects.filter(target=target).acount() == 1


async def test_activity_sample_redelivery_does_not_double_count_wait_events(
    target: Target, staged_batch: IngestBatch
) -> None:
    """End-to-end check that the same envelope persisted twice yields one
    ActivitySample row - and therefore one set of wait_events counts when
    the read path SUMs them - even when the second persist runs on a
    freshly-PENDING batch (simulating a stranded-then-reclaimed row).
    """
    from apps.collection.models import ActivitySample

    await sync_to_async(process_ingest_batch)(target_id=str(target.id), sequence=1)
    assert await ActivitySample.objects.filter(target=target).acount() == 1

    new_envelope = pgeye_pb2.IngestEnvelope()
    new_envelope.ParseFromString(bytes(staged_batch.payload))
    new_envelope.sequence = 999
    fresh_batch = await sync_to_async(IngestBatch.objects.create)(
        target=target,
        sequence=999,
        payload=new_envelope.SerializeToString(),
        payload_size=new_envelope.ByteSize(),
    )
    assert fresh_batch.status == IngestBatch.Status.PENDING

    await sync_to_async(process_ingest_batch)(target_id=str(target.id), sequence=999)

    assert await ActivitySample.objects.filter(target=target).acount() == 1


async def test_backend_activity_redelivery_is_idempotent(target: Target) -> None:
    """A redelivered / concurrently-reprocessed envelope must not create
    duplicate BackendActivitySample rows. The (target, sampled_at, pid) unique
    key + ignore_conflicts collapses the second persist, so the latest-backends
    read can't double-count connections."""
    from apps.collection.models import BackendActivitySample

    now_us = int(time.time() * 1_000_000)
    e = pgeye_pb2.IngestEnvelope(
        protocol_version=9,
        scan_part_count=1,
        agent_id="00000000-0000-0000-0000-000000000001",
        agent_version="0.1.0",
        sequence=1,
        sent_at_unix_micros=now_us,
    )
    e.server_info.server_version = "18.4"
    b = e.backend_activity.add(sampled_at_unix_micros=now_us)
    b.backends.add(pid=101, database="pgeye", state="active")
    b.backends.add(pid=102, database="pgeye", state="idle")

    for sequence in (1, 2):
        e.sequence = sequence
        await sync_to_async(IngestBatch.objects.create)(
            target=target,
            sequence=sequence,
            payload=e.SerializeToString(),
            payload_size=e.ByteSize(),
        )
        await sync_to_async(process_ingest_batch)(target_id=str(target.id), sequence=sequence)

    assert await BackendActivitySample.objects.filter(target=target).acount() == 2


async def test_process_ingest_batch_marks_failed_on_corrupt_payload(target: Target) -> None:

    batch = await sync_to_async(IngestBatch.objects.create)(
        target=target,
        sequence=99,
        payload=b"not-a-protobuf",
        payload_size=14,
    )
    with pytest.raises(DecodeError):
        await sync_to_async(process_ingest_batch)(target_id=str(target.id), sequence=99)

    refreshed = await IngestBatch.objects.aget(id=batch.id)
    assert refreshed.status == IngestBatch.Status.FAILED
    assert refreshed.error


async def test_failed_batch_increments_attempts(target: Target) -> None:
    # Each failed processing pass bumps the attempt counter so the reconciler
    # can eventually stop retrying a genuinely poison payload.
    """Fail batch persistence and check the attempt count that survives rollback."""
    batch = await sync_to_async(IngestBatch.objects.create)(
        target=target,
        sequence=99,
        payload=b"not-a-protobuf",
        payload_size=14,
    )
    for expected in (1, 2):
        with pytest.raises(DecodeError):
            await sync_to_async(process_ingest_batch)(target_id=str(target.id), sequence=99)
        refreshed = await IngestBatch.objects.aget(id=batch.id)
        assert refreshed.status == IngestBatch.Status.FAILED
        assert refreshed.attempts == expected
        await IngestBatch.objects.filter(pk=batch.pk).aupdate(next_attempt_at=None)


async def test_failed_batch_with_valid_payload_recovers_on_reprocess(target: Target) -> None:
    # A transient failure (deadlock, blip) leaves a FAILED batch whose payload
    # is actually fine. Reprocessing - what the reconciler triggers - must
    # persist it, not skip it as already-done. This is the recovery guarantee:
    # a transient error no longer permanently drops the batch.
    envelope = _full_envelope(sequence=5)
    batch = await sync_to_async(IngestBatch.objects.create)(
        target=target,
        sequence=5,
        payload=envelope.SerializeToString(),
        payload_size=envelope.ByteSize(),
        status=IngestBatch.Status.FAILED,
        attempts=1,
    )
    await sync_to_async(process_ingest_batch)(target_id=str(target.id), sequence=5)

    refreshed = await IngestBatch.objects.aget(id=batch.id)
    assert refreshed.status == IngestBatch.Status.PROCESSED

    from apps.collection.models import StatementCursor

    assert await StatementCursor.objects.filter(identity__target=target).acount() == 1


class _RecordingChancy:
    def __init__(self) -> None:
        self.pushed = []

    async def push(self, pushed_job: Job) -> None:
        self.pushed.append(pushed_job)

    def sync_push_many(self, jobs: list[Job], *, batch_size: int = 1000) -> Iterator[list[object]]:
        """Record enqueued jobs without starting a worker."""
        self.pushed.extend(jobs)
        yield []


@pytest.mark.parametrize("has_agent_id", [False, True])
async def test_reconciler_reenqueues_retriable_failed_batch(
    target: Target, chancy_app: Chancy, has_agent_id: bool
) -> None:
    """Read the retry from the real queue to check the serialized batch identity."""
    from apps.ingest.jobs import reconcile_stranded_ingest_batches

    envelope = _full_envelope(sequence=1)
    agent_id = envelope.agent_id if has_agent_id else None
    await IngestBatch.objects.acreate(
        target=target,
        agent_id=agent_id,
        sequence=1,
        payload=envelope.SerializeToString(),
        payload_size=envelope.ByteSize(),
        status=IngestBatch.Status.FAILED,
    )

    await sync_to_async(reconcile_stranded_ingest_batches)()
    async with chancy_app.pool.connection() as conn:
        cursor = await conn.execute(
            sql.SQL("SELECT kwargs FROM {} WHERE unique_key = %s").format(
                sql.Identifier(f"{chancy_app.prefix}jobs")
            ),
            [f"ingest:{target.id}:{agent_id or '-'}:1"],
        )
        assert await cursor.fetchall() == [
            ({"target_id": str(target.id), "agent_id": agent_id, "sequence": 1},)
        ]


async def test_reconciler_skips_failed_batch_at_max_attempts(
    target: Target, monkeypatch: pytest.MonkeyPatch
) -> None:
    import config.chancy_app as chancy_app
    from apps.ingest.jobs import _MAX_INGEST_ATTEMPTS, reconcile_stranded_ingest_batches

    fake = _RecordingChancy()
    monkeypatch.setattr(chancy_app, "get_chancy", lambda: fake)

    envelope = _full_envelope(sequence=1)
    await sync_to_async(IngestBatch.objects.create)(
        target=target,
        sequence=1,
        payload=envelope.SerializeToString(),
        payload_size=envelope.ByteSize(),
        status=IngestBatch.Status.FAILED,
        attempts=_MAX_INGEST_ATTEMPTS,
    )

    await sync_to_async(reconcile_stranded_ingest_batches)()
    assert fake.pushed == []


async def test_worker_picks_up_real_job(
    chancy_app: Chancy, chancy_worker: Worker, target: Target
) -> None:
    """Push a job onto the live queue, let the session-scoped worker run it,
    verify the side-effects.

    This is the full integration: ingest endpoint normally produces these
    job rows; here we push directly to keep the test self-contained.
    """
    envelope = _full_envelope(sequence=7)
    await sync_to_async(IngestBatch.objects.create)(
        target=target,
        sequence=7,
        payload=envelope.SerializeToString(),
        payload_size=envelope.ByteSize(),
    )
    ref = await chancy_app.push(
        process_ingest_batch.job.with_kwargs(target_id=str(target.id), sequence=7)
    )
    finished = await chancy_app.wait_for_job(ref, timeout=15)
    assert finished is not None
    assert finished.state == finished.State.SUCCEEDED

    from apps.collection.models import StatementCursor

    assert await StatementCursor.objects.filter(identity__target=target).acount() == 1


async def test_vacuum_progress_redelivery_is_idempotent_and_maps_backend_start(
    target: Target,
) -> None:
    """The (target, sampled_at, pid) natural key + ignore_conflicts makes a
    replayed envelope a no-op on VacuumProgressSample, and the wire-level
    backend_start_unix_micros lands as an aware datetime (0 → NULL)."""
    import datetime as dt

    from apps.collection.models import VacuumProgressSample

    now_us = int(time.time() * 1_000_000)
    session_us = now_us - 90_000_000
    e = pgeye_pb2.IngestEnvelope(
        protocol_version=9,
        scan_part_count=1,
        agent_id="00000000-0000-0000-0000-000000000001",
        agent_version="0.1.0",
        sequence=50,
        sent_at_unix_micros=now_us,
    )
    e.server_info.server_version = "18.4"
    vp = e.vacuum_progress.add(
        sampled_at_unix_micros=now_us,
        pid=4242,
        database="pgeye",
        schema="public",
        relation="users",
        phase="scanning heap",
        backend_start_unix_micros=session_us,
    )
    e.vacuum_progress.add(
        sampled_at_unix_micros=now_us,
        pid=4243,
        database="pgeye",
        schema="public",
        relation="orders",
        phase="vacuuming heap",
    )
    assert vp.backend_start_unix_micros == session_us

    for sequence in (50, 51):
        await sync_to_async(IngestBatch.objects.create)(
            target=target,
            sequence=sequence,
            payload=e.SerializeToString(),
            payload_size=e.ByteSize(),
        )
        await sync_to_async(process_ingest_batch)(target_id=str(target.id), sequence=sequence)

    rows = [r async for r in VacuumProgressSample.objects.filter(target=target).order_by("pid")]
    assert len(rows) == 2, "replayed envelope must not duplicate progress rows"
    assert rows[0].pid == 4242
    assert rows[0].backend_start == dt.datetime.fromtimestamp(session_us / 1_000_000, tz=dt.UTC)
    assert rows[1].backend_start is None


def test_ingest_worker_and_sweep_respect_retry_schedule(
    target: Target, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Compare worker and sweep behavior around the next eligible retry time."""
    import datetime as dt

    from django.utils import timezone

    from apps.ingest import jobs
    from config import chancy_app

    now = timezone.now()
    monkeypatch.setattr(jobs.timezone, "now", lambda: now)
    queue = _RecordingChancy()
    monkeypatch.setattr(chancy_app, "get_chancy", lambda: queue)
    batch = IngestBatch.objects.create(target=target, sequence=1, payload=b"bad", payload_size=3)
    for delay_minutes in (1, 5, 30, 120):
        with pytest.raises(DecodeError):
            jobs.process_ingest_batch(str(target.pk), 1)
        batch.refresh_from_db()
        attempts = batch.attempts
        now += dt.timedelta(minutes=delay_minutes, microseconds=-1)
        jobs.reconcile_stranded_ingest_batches()
        assert not queue.pushed
        jobs.process_ingest_batch(str(target.pk), 1)
        batch.refresh_from_db()
        assert batch.attempts == attempts
        now += dt.timedelta(microseconds=1)
        jobs.reconcile_stranded_ingest_batches()
        assert len(queue.pushed) == 1
        queue.pushed.clear()

    envelope = _full_envelope(sequence=1)
    IngestBatch.objects.filter(pk=batch.pk).update(payload=envelope.SerializeToString())
    jobs.process_ingest_batch(str(target.pk), 1)
    batch.refresh_from_db()
    assert batch.status == IngestBatch.Status.PROCESSED
