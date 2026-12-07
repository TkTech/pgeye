from __future__ import annotations

import time
from typing import TYPE_CHECKING

import pytest

from apps.ingest.proto import pgeye_pb2

if TYPE_CHECKING:
    from collections.abc import Awaitable

    from chancy import Worker
    from django.test import AsyncClient
    from django.test.client import _MonkeyPatchedASGIResponse as ClientResponse
    from pytest_django.fixtures import SettingsWrapper

    from apps.targets.models import Target


def _envelope(
    sequence: int = 1,
    *,
    agent_id: str = "00000000-0000-0000-0000-000000000001",
) -> pgeye_pb2.IngestEnvelope:
    """Build a valid single-part envelope for the supplied sequence and agent."""
    e = pgeye_pb2.IngestEnvelope(
        protocol_version=9,
        scan_part_count=1,
        agent_id=agent_id,
        agent_version="0.1.0",
        sequence=sequence,
        sent_at_unix_micros=int(time.time() * 1_000_000),
    )
    e.server_info.server_version = "18.4"
    e.server_info.server_version_num = 180004
    e.server_info.pg_stat_statements_present = True
    e.server_info.track_io_timing = True
    e.server_info.log_min_duration_statement_ms = 500
    return e


def test_ts_required_bounds_a_poison_or_future_timestamp() -> None:
    import datetime as dt

    from apps.ingest.jobs import _ts_required

    received = dt.datetime(2026, 7, 20, 12, 0, tzinfo=dt.UTC)
    # Out-of-range micros would crash datetime.fromtimestamp; falls back to receipt.
    assert _ts_required(10**19, received) == received
    future = int((received + dt.timedelta(days=2)).timestamp() * 1_000_000)
    assert _ts_required(future, received) == received
    ok = received - dt.timedelta(minutes=1)
    assert _ts_required(int(ok.timestamp() * 1_000_000), received) == ok


async def test_ingest_rejects_missing_token(client: AsyncClient, transactional_db: None) -> None:
    r = await client.post(
        "/api/ingest/v1/snapshots",
        data=b"",
        content_type="application/x-protobuf",
    )
    assert r.status_code == 401


async def test_ingest_rejects_unknown_token(client: AsyncClient, transactional_db: None) -> None:
    r = await client.post(
        "/api/ingest/v1/snapshots",
        data=b"",
        content_type="application/x-protobuf",
        headers={"Authorization": "Bearer pgeye_a_nonsense"},
    )
    assert r.status_code == 401


async def test_ingest_rejects_wrong_content_type(
    client: AsyncClient, target: Target, ingest_token: str
) -> None:
    r = await client.post(
        "/api/ingest/v1/snapshots",
        data=b"x",
        content_type="application/json",
        headers={"Authorization": f"Bearer {ingest_token}"},
    )
    assert r.status_code == 415


async def test_ingest_rejects_bad_protobuf(
    client: AsyncClient, target: Target, ingest_token: str
) -> None:
    r = await client.post(
        "/api/ingest/v1/snapshots",
        data=b"not-a-valid-protobuf",
        content_type="application/x-protobuf",
        headers={"Authorization": f"Bearer {ingest_token}"},
    )
    assert r.status_code == 400
    assert "decode" in r.json()["detail"].lower()


async def test_ingest_rejects_wrong_protocol_version(
    client: AsyncClient, target: Target, ingest_token: str
) -> None:
    e = _envelope(sequence=1)
    e.protocol_version = 99
    r = await client.post(
        "/api/ingest/v1/snapshots",
        data=e.SerializeToString(),
        content_type="application/x-protobuf",
        headers={"Authorization": f"Bearer {ingest_token}"},
    )
    assert r.status_code == 400
    assert "protocol_version" in r.json()["detail"]


async def test_ingest_accepts_zstd_compressed_body(
    client: AsyncClient, target: Target, ingest_token: str
) -> None:
    import zstandard as zstd

    raw = _envelope(sequence=42).SerializeToString()
    body = zstd.ZstdCompressor(level=3).compress(raw)
    r = await client.post(
        "/api/ingest/v1/snapshots",
        data=body,
        content_type="application/x-protobuf",
        headers={
            "Authorization": f"Bearer {ingest_token}",
            "Content-Encoding": "zstd",
        },
    )
    assert r.status_code == 200, r.content
    assert r.json()["accepted_sequence"] == 42
    assert len(body) < len(raw)


async def test_ingest_enforces_declared_zstd_size(
    client: AsyncClient, target: Target, ingest_token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import zstandard as zstd

    from apps.ingest import views

    envelope = _envelope()
    envelope.server_info.server_version = "v" * 2048
    raw = envelope.SerializeToString()
    monkeypatch.setattr(views, "MAX_DECOMPRESSED_BYTES", len(raw) - 1)
    response = await client.post(
        "/api/ingest/v1/snapshots",
        data=zstd.ZstdCompressor().compress(raw),
        content_type="application/x-protobuf",
        headers={"Authorization": f"Bearer {ingest_token}", "Content-Encoding": "zstd"},
    )
    assert response.status_code == 413


async def test_ingest_rejects_unknown_content_encoding(
    client: AsyncClient, target: Target, ingest_token: str
) -> None:
    e = _envelope(sequence=1)
    r = await client.post(
        "/api/ingest/v1/snapshots",
        data=e.SerializeToString(),
        content_type="application/x-protobuf",
        headers={
            "Authorization": f"Bearer {ingest_token}",
            "Content-Encoding": "gzip",
        },
    )
    assert r.status_code == 415
    assert "Content-Encoding" in r.json()["detail"]


async def test_ingest_happy_path_updates_target(
    client: AsyncClient, target: Target, ingest_token: str
) -> None:
    """Submit a valid envelope and inspect the target's updated identity and receipt state."""
    e = _envelope(sequence=1)
    r = await client.post(
        "/api/ingest/v1/snapshots",
        data=e.SerializeToString(),
        content_type="application/x-protobuf",
        headers={"Authorization": f"Bearer {ingest_token}"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["accepted_sequence"] == 1
    assert "server_time_unix_micros" in body

    from apps.targets.models import Target

    refreshed = await Target.objects.aget(id=target.id)
    assert refreshed.last_sequence == 1
    assert str(refreshed.agent_id) == "00000000-0000-0000-0000-000000000001"
    assert refreshed.agent_version == "0.1.0"
    assert refreshed.last_seen_at is not None


async def test_ingest_dedupes_on_sequence(
    client: AsyncClient, target: Target, ingest_token: str
) -> None:
    """Submit the same agent sequence twice and count its staged batches."""
    e = _envelope(sequence=42)
    body = e.SerializeToString()
    h = {"Authorization": f"Bearer {ingest_token}"}

    r1 = await client.post(
        "/api/ingest/v1/snapshots", data=body, content_type="application/x-protobuf", headers=h
    )
    r2 = await client.post(
        "/api/ingest/v1/snapshots", data=body, content_type="application/x-protobuf", headers=h
    )
    assert r1.status_code == 200
    assert r2.status_code == 200
    # Both return ack for sequence 42 - idempotent.
    assert r1.json()["accepted_sequence"] == 42
    assert r2.json()["accepted_sequence"] == 42

    from apps.ingest.models import IngestBatch

    count = await IngestBatch.objects.filter(target=target, sequence=42).acount()
    assert count == 1


async def test_ingest_rejects_disabled_target(
    client: AsyncClient, target: Target, ingest_token: str
) -> None:
    from asgiref.sync import sync_to_async

    from apps.targets.models import Target

    target.status = Target.Status.DISABLED
    await sync_to_async(target.save)(update_fields=["status"])

    e = _envelope(sequence=1)
    r = await client.post(
        "/api/ingest/v1/snapshots",
        data=e.SerializeToString(),
        content_type="application/x-protobuf",
        headers={"Authorization": f"Bearer {ingest_token}"},
    )
    assert r.status_code == 403


async def test_ingest_dedup_allows_seq_collision_across_agents(
    client: AsyncClient, target: Target, ingest_token: str
) -> None:
    """Regression: each agent restart resets sequence to 1. Dedup must key on
    (target, agent_id, sequence), not (target, sequence) - otherwise the new
    agent's first N batches get silently dropped as 'duplicates' of the old
    agent's seq=1..N."""
    from apps.ingest.models import IngestBatch

    agent_a = "11111111-1111-1111-1111-111111111111"
    agent_b = "22222222-2222-2222-2222-222222222222"

    def post(agent_id: str, seq: int) -> Awaitable[ClientResponse]:
        """Send the same sequence from the specified agent identity."""
        e = _envelope(sequence=seq, agent_id=agent_id)
        return client.post(
            "/api/ingest/v1/snapshots",
            data=e.SerializeToString(),
            content_type="application/x-protobuf",
            headers={"Authorization": f"Bearer {ingest_token}"},
        )

    r1 = await post(agent_a, 1)
    assert r1.status_code == 200
    r2 = await post(agent_b, 1)
    assert r2.status_code == 200

    count = await IngestBatch.objects.filter(target=target, sequence=1).acount()
    assert count == 2, "both agents' seq=1 must persist independently"


async def test_ingest_persists_all_new_sources(
    client: AsyncClient, target: Target, ingest_token: str, chancy_worker: Worker
) -> None:
    """One round-trip exercising every new repeated source: confirms the
    ingest worker writes a row to each model."""
    from apps.collection.models import (
        BackendActivitySample,
        BgwriterSample,
        IndexIdentity,
        IndexUsageCursor,
        IoCursor,
        IoIdentity,
        LockSnapshot,
        RelationColumnStats,
        RelationSchemaSnapshot,
        ReplicationSample,
        StatementTableRef,
        VacuumProgressSample,
    )

    e = _envelope(sequence=100)

    st = e.statement_dictionary.add()
    st.fingerprint = 1234
    st.normalized_text = "SELECT * FROM orders JOIN customers USING (id)"
    qt1 = st.tables.add()
    qt1.relation = "orders"
    qt2 = st.tables.add()
    qt2.schema = "public"
    qt2.relation = "customers"
    qt2.is_write = False

    iu = e.index_usage.add()
    iu.database = "pgeye"
    iu.schema = "public"
    iu.relation = "users"
    iu.index_name = "users_pkey"
    iu.idx_scan = 42

    vp = e.vacuum_progress.add()
    vp.pid = 4242
    vp.database = "pgeye"
    vp.schema = "public"
    vp.relation = "users"
    vp.phase = "scanning heap"

    bg = e.bgwriter.add()
    bg.checkpoints_timed = 1
    bg.buffers_checkpoint = 10

    rep = e.replication.add()
    rep.pid = 1
    rep.application_name = "walreceiver"
    rep.state = "streaming"
    rep.sent_lsn = "2D/4F1A8B30"
    rep.replay_lsn = "2D/4F1A0000"

    bab = e.backend_activity.add()
    bab.sampled_at_unix_micros = int(time.time() * 1_000_000)
    ba = bab.backends.add()
    ba.pid = 7777
    ba.database = "pgeye"
    ba.backend_type = "client backend"
    ba.state = "active"
    ba.fingerprint = 18446744073709551615  # u64 max → -1 i64
    ba.backend_xmin = 54321

    io = e.io_stats.add()
    io.backend_type = "client_backend"
    io.object = "relation"
    io.context = "normal"
    io.reads = 5

    lk = e.locks.add()
    le = lk.entries.add()
    le.pid = 99
    le.locktype = "relation"
    le.mode = "AccessShareLock"
    le.granted = True
    lk.entries.add(pid=0, locktype="relation", mode="RowShareLock", granted=True)

    rs = e.relation_schemas.add()
    rs.database = "pgeye"
    rs.schema = "public"
    rs.relation = "users"
    rs.is_partitioned = False
    rs.autovacuum_enabled = True

    cs = e.column_stats.add()
    cs.database = "pgeye"
    cs.schema = "public"
    cs.relation = "users"
    cs.via_helper = True
    c1 = cs.columns.add()
    c1.name = "id"
    c1.null_frac = 0.0
    c1.avg_width = 8
    c1.n_distinct = -1.0
    c1.correlation = 0.98
    c1.has_correlation = True
    c2 = cs.columns.add()
    c2.name = "location"
    c2.avg_width = 16
    c2.n_distinct = 42.0
    c2.has_correlation = False
    cs.extended_stats_via_helper = True
    stats = cs.extended_statistics.add(columns=["id", "location"])
    stats.ndistinct.add(columns=["id", "location"], count=135)
    stats.dependencies.add(determinants=["id"], dependent="location", degree=1)

    r = await client.post(
        "/api/ingest/v1/snapshots",
        data=e.SerializeToString(),
        content_type="application/x-protobuf",
        headers={"Authorization": f"Bearer {ingest_token}"},
    )
    assert r.status_code == 200, r.content

    await _wait_for_processed(target, sequence=100)

    assert await IndexIdentity.objects.filter(target=target).acount() == 1
    cursor = await IndexUsageCursor.objects.aget(identity__target=target)
    assert cursor.idx_scan == 42
    assert await VacuumProgressSample.objects.filter(target=target).acount() == 1
    assert await BgwriterSample.objects.filter(target=target).acount() == 1
    assert await ReplicationSample.objects.filter(target=target).acount() == 1
    assert await IoIdentity.objects.filter(target=target).acount() == 1
    io_cursor = await IoCursor.objects.aget(identity__target=target)
    assert io_cursor.reads == 5
    locks = await LockSnapshot.objects.aget(target=target)
    assert [(lock["pid"], lock["mode"]) for lock in locks.entries] == [
        (99, "AccessShareLock"),
        (0, "RowShareLock"),
    ]
    assert await RelationSchemaSnapshot.objects.filter(target=target).acount() == 1
    assert await BackendActivitySample.objects.filter(target=target).acount() == 1
    assert await RelationColumnStats.objects.filter(target=target).acount() == 1

    cs_row = await RelationColumnStats.objects.filter(target=target).afirst()
    assert cs_row is not None
    cols = {c["name"]: c for c in cs_row.columns}
    assert cols["id"]["correlation"] == pytest.approx(0.98, abs=1e-6)
    assert cols["location"]["correlation"] is None
    assert cols["id"]["n_distinct"] == -1.0
    assert cs_row.via_helper is True
    assert cs_row.extended_statistics == [
        {
            "columns": ["id", "location"],
            "inherited": False,
            "ndistinct": [{"columns": ["id", "location"], "count": 135}],
            "dependencies": [{"determinants": ["id"], "dependent": "location", "degree": 1}],
        }
    ]

    rep_row = await ReplicationSample.objects.filter(target=target).afirst()
    assert rep_row is not None
    assert rep_row.sent_lsn == "2D/4F1A8B30"
    ba_row = await BackendActivitySample.objects.filter(target=target).afirst()
    assert ba_row is not None
    assert ba_row.fingerprint == -1
    assert ba_row.backend_xmin == 54321

    refs = {
        r.relation: r
        async for r in StatementTableRef.objects.filter(target=target, fingerprint=1234)
    }
    assert set(refs) == {"orders", "customers"}
    assert refs["orders"].schema_name == ""
    assert refs["customers"].schema_name == "public"


async def test_failed_extended_read_retains_estimates_until_success(target: Target) -> None:
    from asgiref.sync import sync_to_async
    from django.utils import timezone

    from apps.collection.models import RelationColumnStats
    from apps.ingest.jobs import _upsert_column_stats

    snap = pgeye_pb2.ColumnStatsSnapshot(
        database="shop", schema="public", relation="orders", extended_stats_via_helper=True
    )
    snap.columns.add(name="id", avg_width=4)
    snap.extended_statistics.add(columns=["id", "account"]).ndistinct.add(
        columns=["id", "account"], count=100
    )
    await sync_to_async(_upsert_column_stats)(target.id, [snap], timezone.now())
    late = pgeye_pb2.ColumnStatsSnapshot()
    late.CopyFrom(snap)
    late.sampled_at_unix_micros = int(time.time() * 1_000_000)
    late.extended_statistics[0].ndistinct[0].count = 125
    snap.ClearField("extended_stats_via_helper")
    snap.ClearField("extended_statistics")
    snap.columns[0].avg_width = 8
    await sync_to_async(_upsert_column_stats)(target.id, [snap], timezone.now())
    row = await RelationColumnStats.objects.aget(target=target)
    assert row.columns[0]["avg_width"] == 8
    assert row.extended_statistics[0]["ndistinct"][0]["count"] == 100

    # The latest successful scan was delayed behind the failed one.
    await sync_to_async(_upsert_column_stats)(target.id, [late], timezone.now())
    await row.arefresh_from_db()
    assert row.columns[0]["avg_width"] == 8
    assert row.extended_statistics[0]["ndistinct"][0]["count"] == 125

    snap.extended_stats_via_helper = False
    await sync_to_async(_upsert_column_stats)(target.id, [snap], timezone.now())
    await row.arefresh_from_db()
    assert row.extended_statistics == []
    await sync_to_async(_upsert_column_stats)(target.id, [late], timezone.now())
    await row.arefresh_from_db()
    assert row.extended_statistics == []


async def test_upsert_dedupes_duplicate_relation_keys(target: Target) -> None:
    """Two rows for the same relation in one envelope upsert once, rather than
    crashing the batch with a CardinalityViolation."""
    from asgiref.sync import sync_to_async
    from django.utils import timezone

    from apps.collection.models import RelationColumnStats, RelationSchemaSnapshot
    from apps.ingest.jobs import _upsert_column_stats, _upsert_relation_schemas

    now = timezone.now()

    def _schema(is_partitioned: bool) -> pgeye_pb2.RelationSchemaSnapshot:
        """Build a relation snapshot with the partition metadata used by ingest."""
        s = pgeye_pb2.RelationSchemaSnapshot(database="pgeye", schema="public", relation="users")
        s.is_partitioned = is_partitioned
        return s

    n = await sync_to_async(_upsert_relation_schemas)(
        target.id, [_schema(False), _schema(True)], now
    )
    assert n == 1
    assert await RelationSchemaSnapshot.objects.filter(target=target).acount() == 1
    row = await RelationSchemaSnapshot.objects.aget(target=target, relation="users")
    assert row.is_partitioned is True  # last write wins

    def _stats() -> pgeye_pb2.ColumnStatsSnapshot:
        return pgeye_pb2.ColumnStatsSnapshot(database="pgeye", schema="public", relation="orders")

    m = await sync_to_async(_upsert_column_stats)(target.id, [_stats(), _stats()], now)
    assert m == 1
    assert await RelationColumnStats.objects.filter(target=target).acount() == 1


async def test_relation_schema_override_presence_and_index_key_structure(target: Target) -> None:
    """An absent reloption is NULL, an explicit 0 stays 0, and each index keeps
    its key positions and exclusion flag."""
    from asgiref.sync import sync_to_async
    from django.utils import timezone

    from apps.collection.models import RelationSchemaSnapshot
    from apps.ingest.jobs import _upsert_relation_schemas

    unset = pgeye_pb2.RelationSchemaSnapshot(database="pgeye", schema="public", relation="unset")
    zero = pgeye_pb2.RelationSchemaSnapshot(
        database="pgeye",
        schema="public",
        relation="zero",
        autovacuum_vacuum_scale_factor=0.0,
        autovacuum_vacuum_threshold=0,
        autovacuum_vacuum_max_threshold=-1,
        autovacuum_freeze_max_age=150_000_000,
    )
    zero.indexes.add(
        index_name="zero_expr",
        definition="CREATE INDEX zero_expr ON public.zero (a, lower(b)) INCLUDE (c)",
        columns=["a", "c"],
        key_columns=["a", ""],
    )
    zero.indexes.add(index_name="zero_excl", definition="...", key_columns=["r"], is_exclusion=True)
    unset.indexes.add(index_name="unset_old", definition="...", columns=["a"])

    await sync_to_async(_upsert_relation_schemas)(target.id, [unset, zero], timezone.now())

    rows = {r.relation: r async for r in RelationSchemaSnapshot.objects.filter(target=target)}
    assert rows["unset"].autovacuum_vacuum_scale_factor is None
    assert rows["unset"].autovacuum_vacuum_threshold is None
    assert rows["unset"].autovacuum_analyze_threshold is None
    assert rows["unset"].autovacuum_analyze_scale_factor is None
    assert rows["unset"].autovacuum_freeze_max_age is None
    assert rows["zero"].autovacuum_vacuum_scale_factor == 0.0
    assert rows["unset"].autovacuum_vacuum_max_threshold is None
    assert rows["zero"].autovacuum_vacuum_max_threshold == -1
    assert rows["zero"].autovacuum_vacuum_threshold == 0
    assert rows["zero"].autovacuum_analyze_scale_factor is None
    assert rows["zero"].autovacuum_freeze_max_age == 150_000_000
    indexes = {ix["index_name"]: ix for ix in rows["zero"].indexes}
    assert indexes["zero_expr"]["key_columns"] == ["a", ""]
    assert indexes["zero_expr"]["columns"] == ["a", "c"]
    assert indexes["zero_expr"]["is_exclusion"] is False
    assert indexes["zero_excl"]["is_exclusion"] is True
    assert "key_columns" not in rows["unset"].indexes[0]


async def test_settings_snapshot_stores_bounds(target: Target) -> None:
    """Round-trip the bounds reported with PostgreSQL configuration settings."""
    from asgiref.sync import sync_to_async
    from django.utils import timezone

    from apps.collection.models import ServerSettingsSnapshot
    from apps.ingest.settings import store_settings

    sample = pgeye_pb2.SettingsSnapshot(sampled_at_unix_micros=int(time.time() * 1e6))
    sample.settings.add(
        name="work_mem", value="4096", unit="kB", max_val="2147483647", min_val="64"
    )
    sample.settings.add(name="application_name", value="")

    await sync_to_async(store_settings)(target.id, sample, timezone.now())

    row = await ServerSettingsSnapshot.objects.aget(target=target)
    by_name = {s["name"]: s for s in row.settings}
    assert by_name["work_mem"]["max_val"] == "2147483647"
    assert by_name["work_mem"]["min_val"] == "64"
    assert by_name["application_name"]["max_val"] == ""


async def test_prune_keeps_unprocessed_batches(target: Target) -> None:
    """Only processed batches past the window are pruned; a still-PENDING or
    FAILED batch survives regardless of age so an outage can't lose it."""
    import datetime as dt

    from asgiref.sync import sync_to_async
    from django.utils import timezone

    from apps.ingest.jobs import _prune_processed_sync
    from apps.ingest.models import IngestBatch

    old = timezone.now() - dt.timedelta(days=10)
    create = sync_to_async(IngestBatch.objects.create)
    await create(
        target=target,
        sequence=1,
        payload=b"x",
        payload_size=1,
        received_at=old,
        status=IngestBatch.Status.PENDING,
    )
    await create(
        target=target,
        sequence=2,
        payload=b"x",
        payload_size=1,
        received_at=old,
        status=IngestBatch.Status.FAILED,
    )
    await create(
        target=target,
        sequence=3,
        payload=b"x",
        payload_size=1,
        received_at=old,
        status=IngestBatch.Status.PROCESSED,
    )
    await create(
        target=target,
        sequence=4,
        payload=b"x",
        payload_size=1,
        received_at=timezone.now(),
        status=IngestBatch.Status.PROCESSED,
    )

    deleted = await sync_to_async(_prune_processed_sync)()

    assert deleted == 1
    remaining = {
        b
        async for b in IngestBatch.objects.filter(target=target).values_list("sequence", flat=True)
    }
    assert remaining == {1, 2, 4}


async def test_prune_removes_attempt_exhausted_batches(target: Target) -> None:
    """Cap-exhausted PENDING/FAILED rows are pruned once past the inspection
    window; rows still below the retry cap are kept regardless of age."""
    import datetime as dt

    from asgiref.sync import sync_to_async
    from django.utils import timezone

    from apps.ingest.jobs import _MAX_INGEST_ATTEMPTS, _prune_exhausted_sync
    from apps.ingest.models import IngestBatch

    old = timezone.now() - dt.timedelta(days=30)
    now = timezone.now()
    cap = _MAX_INGEST_ATTEMPTS
    create = sync_to_async(IngestBatch.objects.create)
    await create(
        target=target,
        sequence=1,
        payload=b"x",
        payload_size=1,
        received_at=old,
        status=IngestBatch.Status.FAILED,
        attempts=cap,
    )
    await create(
        target=target,
        sequence=2,
        payload=b"x",
        payload_size=1,
        received_at=old,
        status=IngestBatch.Status.PENDING,
        attempts=cap,
    )
    await create(
        target=target,
        sequence=3,
        payload=b"x",
        payload_size=1,
        received_at=now,
        status=IngestBatch.Status.FAILED,
        attempts=cap,
    )
    await create(
        target=target,
        sequence=4,
        payload=b"x",
        payload_size=1,
        received_at=old,
        status=IngestBatch.Status.FAILED,
        attempts=1,
    )

    deleted = await sync_to_async(_prune_exhausted_sync)()

    assert deleted == 2
    remaining = {
        s
        async for s in IngestBatch.objects.filter(target=target).values_list("sequence", flat=True)
    }
    assert remaining == {3, 4}


def test_process_job_is_keyed_so_a_duplicate_enqueue_dedupes() -> None:
    """The live push and the reconciler share a unique key, so a backlog can't
    flood the queue with duplicate jobs for the same batch."""
    from apps.ingest.jobs import _process_job

    assert _process_job("t1", "a1", 5).unique_key == "ingest:t1:a1:5"
    assert _process_job("t1", None, 5).unique_key == "ingest:t1:-:5"


async def _wait_for_processed(target: Target, *, sequence: int, timeout_s: float = 5.0) -> None:
    """Poll the staged batch until the worker commits it or the deadline expires."""
    import asyncio

    from apps.ingest.models import IngestBatch

    deadline = asyncio.get_event_loop().time() + timeout_s
    while asyncio.get_event_loop().time() < deadline:
        batch = await IngestBatch.objects.filter(target=target, sequence=sequence).afirst()
        if batch and batch.status == IngestBatch.Status.PROCESSED:
            return
        await asyncio.sleep(0.1)
    raise AssertionError(f"batch seq={sequence} not processed within {timeout_s}s")


@pytest.mark.parametrize(("agent", "sequence"), [("invalid", 1), ("", 1 << 63)])
async def test_invalid_ingest_identity_is_rejected_before_staging(
    client: AsyncClient, target: Target, ingest_token: str, agent: str, sequence: int
) -> None:
    from apps.ingest.models import IngestBatch

    client.raise_request_exception = False
    response = await client.post(
        "/api/ingest/v1/snapshots",
        data=_envelope(sequence, agent_id=agent).SerializeToString(),
        content_type="application/x-protobuf",
        headers={"Authorization": f"Bearer {ingest_token}"},
    )
    assert response.status_code == 400
    assert not await IngestBatch.objects.filter(target=target).aexists()
    await target.arefresh_from_db()
    assert target.last_seen_at is None
    assert target.last_sequence == 0


async def test_empty_ingest_agent_accepts_largest_sequence(
    client: AsyncClient, target: Target, ingest_token: str
) -> None:
    from apps.ingest.models import IngestBatch

    sequence = (1 << 63) - 1
    response = await client.post(
        "/api/ingest/v1/snapshots",
        data=_envelope(sequence, agent_id="").SerializeToString(),
        content_type="application/x-protobuf",
        headers={"Authorization": f"Bearer {ingest_token}"},
    )
    assert response.status_code == 200
    assert response.json()["accepted_sequence"] == sequence
    assert await IngestBatch.objects.filter(
        target=target, agent_id__isnull=True, sequence=sequence
    ).aexists()


async def _post_ingest(
    client: AsyncClient, token: str, envelope: pgeye_pb2.IngestEnvelope
) -> ClientResponse:
    return await client.post(
        "/api/ingest/v1/snapshots",
        data=envelope.SerializeToString(),
        content_type="application/x-protobuf",
        headers={"Authorization": f"Bearer {token}"},
    )


async def test_ingest_quota_is_per_target_and_survives_token_rotation(
    client: AsyncClient,
    target: Target,
    ingest_token: str,
    settings: SettingsWrapper,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Consume one target's quota, rotate its token and compare another target's allowance."""
    from unittest.mock import Mock

    from django_ratelimit import core

    from apps.ingest.models import IngestBatch
    from apps.targets.models import Target, generate_ingest_token

    settings.PGEYE_INGEST_RATELIMIT_ENABLED = True
    settings.RATELIMIT_ENABLE = True
    settings.RATELIMIT_USE_CACHE = "ingest_limits"
    settings.PGEYE_INGEST_REQUESTS_PER_MINUTE = 1
    settings.CACHES = {
        **settings.CACHES,
        "ingest_limits": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
    }
    clock = Mock()
    clock.time.return_value = 1800000000
    monkeypatch.setattr(core, "time", clock)

    assert (await _post_ingest(client, ingest_token, _envelope())).status_code == 200
    token, target.ingest_token_hash = generate_ingest_token()
    await target.asave(update_fields=["ingest_token_hash"])
    limited = await _post_ingest(client, token, _envelope(sequence=2))
    assert limited.status_code == 429
    delay = int(limited["Retry-After"])
    assert 1 <= delay <= 60
    assert await IngestBatch.objects.filter(target=target).acount() == 1

    other_token, digest = generate_ingest_token()
    await Target.objects.acreate(
        name="other", organization_id=target.organization_id, ingest_token_hash=digest
    )
    assert (await _post_ingest(client, other_token, _envelope())).status_code == 200
    clock.time.return_value += delay
    assert (await _post_ingest(client, token, _envelope(sequence=2))).status_code == 200


async def test_ingest_accepts_upload_and_reports_redis_outage(
    client: AsyncClient,
    target: Target,
    ingest_token: str,
    settings: SettingsWrapper,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Simulate an unavailable quota store and inspect admission and outage reporting."""
    from unittest.mock import Mock

    from redis.exceptions import ConnectionError

    from apps.ingest import views

    settings.PGEYE_INGEST_RATELIMIT_ENABLED = True
    settings.RATELIMIT_ENABLE = True
    monkeypatch.setattr(views, "_next_redis_alert", 0)
    monkeypatch.setattr(views, "get_usage", Mock(side_effect=ConnectionError("cache offline")))
    for seq in (1, 2):
        r = await _post_ingest(client, ingest_token, _envelope(sequence=seq))
        assert r.status_code == 200
    assert caplog.text.count("Redis ingest limiter unavailable") == 1


async def test_ingest_caps_top_level_records_across_families(
    client: AsyncClient, target: Target, ingest_token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Split records between families so only their combined count exceeds the limit."""
    from apps.ingest import views
    from apps.ingest.models import IngestBatch

    monkeypatch.setattr(views, "MAX_ENVELOPE_ROWS", 2)
    envelope = _envelope()
    envelope.databases.add(database="db")
    envelope.sequences.add()
    assert (await _post_ingest(client, ingest_token, envelope)).status_code == 200
    envelope.sequence += 1
    envelope.empty_reads.add()
    assert (await _post_ingest(client, ingest_token, envelope)).status_code == 413
    assert await IngestBatch.objects.filter(target=target).acount() == 1


async def test_concurrent_redeliveries_stage_one_batch(
    client: AsyncClient, target: Target, ingest_token: str
) -> None:
    import asyncio

    from apps.ingest.models import IngestBatch

    envelope = _envelope()
    responses = await asyncio.gather(
        *[_post_ingest(client, ingest_token, envelope) for _ in range(2)]
    )
    assert [response.status_code for response in responses] == [200, 200]
    assert await IngestBatch.objects.filter(target=target).acount() == 1
