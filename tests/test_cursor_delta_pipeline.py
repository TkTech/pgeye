from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from django.db.backends.utils import CursorWrapper

import datetime as dt
from typing import TYPE_CHECKING

from django.db import connection, transaction
from django.utils import timezone

from apps.collection.api.indexes import _idx_usage_cte
from apps.collection.models import (
    IndexIdentity,
    IndexUsageCursor,
    IndexUsageDelta,
    IoDelta,
    IoIdentity,
    RelationIdentity,
    TableActivityDelta,
    TableIoDelta,
    TableStateSample,
    TableStatsCursor,
)
from apps.ingest.jobs import (
    _persist_index_usage,
    _persist_io,
    _persist_table_io,
    _persist_table_stats,
)
from apps.ingest.proto import pgeye_pb2

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from apps.collection.models import StatementDelta
    from apps.targets.models import Target


def _sample(
    at: dt.datetime,
    *,
    scans: int,
    tup_read: int = 0,
    database: str = "app",
    schema: str = "public",
    relation: str = "users",
    index_name: str = "users_pkey",
    parents: tuple[str, str, str] = ("", "", ""),
) -> pgeye_pb2.IndexUsageSample:
    """Build an index counter sample with a controlled observation time."""
    d = pgeye_pb2.IndexUsageSample()
    d.sampled_at_unix_micros = int(at.timestamp() * 1_000_000)
    d.database = database
    d.schema = schema
    d.relation = relation
    d.index_name = index_name
    d.parent_schema, d.parent_relation, d.parent_index_name = parents
    d.idx_scan = scans
    d.idx_tup_read = tup_read
    return d


def _persist(target: Target, *samples: pgeye_pb2.IndexUsageSample) -> None:
    """Persist index usage through the transactional delta writer."""
    with transaction.atomic():
        _persist_index_usage(target.id, list(samples), timezone.now())


def _deltas(target: Target) -> list[IndexUsageDelta]:
    return list(IndexUsageDelta.objects.filter(target=target).order_by("sampled_at"))


def test_first_sighting_baselines_without_a_delta(target: Target) -> None:
    now = timezone.now()
    _persist(target, _sample(now, scans=42))

    assert IndexIdentity.objects.filter(target=target).count() == 1
    cursor = IndexUsageCursor.objects.get(identity__target=target)
    assert cursor.observed_since == now
    assert cursor.idx_scan == 42
    assert cursor.last_sampled_at == now
    assert _deltas(target) == []


def test_growth_produces_the_increment(target: Target) -> None:
    now = timezone.now()
    _persist(target, _sample(now - dt.timedelta(minutes=1), scans=42, tup_read=7))
    _persist(target, _sample(now, scans=52, tup_read=9))

    rows = _deltas(target)
    assert [(r.idx_scan, r.idx_tup_read) for r in rows] == [(10, 2)]
    assert rows[0].sampled_at == now
    cursor = IndexUsageCursor.objects.get(identity__target=target)
    assert (cursor.idx_scan, cursor.idx_tup_read) == (52, 9)


def test_idle_interval_writes_nothing(target: Target) -> None:
    now = timezone.now()
    _persist(target, _sample(now - dt.timedelta(minutes=1), scans=42))
    _persist(target, _sample(now, scans=42))

    assert _deltas(target) == []
    cursor = IndexUsageCursor.objects.get(identity__target=target)
    assert cursor.last_sampled_at == now


def test_reset_interval_contributes_nothing(target: Target) -> None:
    now = timezone.now()
    _persist(target, _sample(now - dt.timedelta(minutes=2), scans=42))
    _persist(target, _sample(now - dt.timedelta(minutes=1), scans=5))
    _persist(target, _sample(now, scans=15))

    assert [r.idx_scan for r in _deltas(target)] == [10]
    assert IndexUsageCursor.objects.get(identity__target=target).observed_since == (
        now - dt.timedelta(minutes=1)
    )


def test_late_sample_is_skipped(target: Target) -> None:
    now = timezone.now()
    _persist(target, _sample(now - dt.timedelta(minutes=2), scans=42))
    _persist(target, _sample(now, scans=62))
    _persist(target, _sample(now - dt.timedelta(minutes=1), scans=50))

    assert [r.idx_scan for r in _deltas(target)] == [20]
    cursor = IndexUsageCursor.objects.get(identity__target=target)
    assert cursor.last_sampled_at == now
    assert cursor.idx_scan == 62


def test_replay_is_idempotent(target: Target) -> None:
    now = timezone.now()
    first = _sample(now - dt.timedelta(minutes=1), scans=42)
    second = _sample(now, scans=52)
    _persist(target, first)
    _persist(target, second)
    _persist(target, second)

    assert [r.idx_scan for r in _deltas(target)] == [10]


def _cursor_write_sql(target: Target, *, n: int, tag: str) -> set[str]:
    """The write statements issued against the cursor table when advancing ``n``
    cursors. The row-loading SELECT is excluded: its IN list is expected to
    track the batch, and it is three orders of magnitude smaller."""
    from django.test.utils import CaptureQueriesContext

    now = timezone.now()
    names = [f"{tag}_{i}" for i in range(n)]
    _persist(target, *[_sample(now, scans=1, index_name=nm) for nm in names])
    later = now + dt.timedelta(minutes=1)
    with CaptureQueriesContext(connection) as ctx:
        _persist(target, *[_sample(later, scans=2, index_name=nm) for nm in names])
    return {
        q["sql"]
        for q in ctx.captured_queries
        if "indexusagecursor" in q["sql"].lower()
        and not q["sql"].lstrip().upper().startswith("SELECT")
    }


def test_cursor_write_is_one_array_parameterised_statement(target: Target) -> None:
    """Check that the cursor update uses array parameters. A row count change must not create a
    new statement shape in pg_stat_statements.
    """
    for n, tag in ((2, "small"), (7, "large")):
        written = _cursor_write_sql(target, n=n, tag=tag)
        assert len(written) == 1, f"expected one cursor write for {n} rows, got {len(written)}"
        sql = next(iter(written)).upper()
        assert "UNNEST" in sql, "cursor rows should ride in as array parameters"
        assert "CASE" not in sql, "a CASE-per-row write has come back"


def test_cursor_upsert_handles_new_and_advanced_rows_together(target: Target) -> None:
    now = timezone.now()
    _persist(target, _sample(now - dt.timedelta(minutes=1), scans=10, index_name="existing"))
    _persist(
        target,
        _sample(now, scans=25, index_name="existing"),
        _sample(now, scans=5, index_name="brand_new"),
    )

    rows = IndexUsageCursor.objects.select_related("identity")
    cursors = {c.identity.index_name: c for c in rows}
    assert cursors["existing"].idx_scan == 25
    assert cursors["brand_new"].idx_scan == 5
    assert [(r.identity.index_name, r.idx_scan) for r in _deltas(target)] == [("existing", 15)]


def test_ancestry_drift_updates_the_identity_in_place(target: Target) -> None:
    now = timezone.now()
    _persist(target, _sample(now - dt.timedelta(minutes=1), scans=1))
    _persist(
        target,
        _sample(now, scans=2, parents=("public", "users_all", "users_all_pkey")),
    )

    ident = IndexIdentity.objects.get(target=target)
    assert ident.parent_relation == "users_all"
    assert ident.parent_index_name == "users_all_pkey"


def test_delta_cte_sums_the_window(target: Target) -> None:
    now = timezone.now()
    _persist(target, _sample(now - dt.timedelta(minutes=2), scans=100))
    _persist(target, _sample(now - dt.timedelta(minutes=1), scans=110))
    _persist(target, _sample(now, scans=135))

    sql = f"""
        WITH {_idx_usage_cte("usage_diffs")}
        SELECT COALESCE(SUM(idx_scan), 0)::bigint FROM usage_diffs
    """
    with connection.cursor() as cur:
        cur.execute(
            sql,
            {"target_id": str(target.id), "since": now - dt.timedelta(hours=1)},
        )
        total = cur.fetchone()[0]
    assert total == 35


def _io_sample(
    at: dt.datetime,
    *,
    heap_hit: int,
    heap_read: int = 0,
    database: str = "app",
    schema: str = "public",
    relation: str = "users",
    parents: tuple[str, str] = ("", ""),
) -> pgeye_pb2.TableIoSample:
    """Build a raw table I/O sample for the requested relation and time."""
    d = pgeye_pb2.TableIoSample()
    d.sampled_at_unix_micros = int(at.timestamp() * 1_000_000)
    d.database = database
    d.schema = schema
    d.relation = relation
    d.parent_schema, d.parent_relation = parents
    d.heap_blks_hit = heap_hit
    d.heap_blks_read = heap_read
    return d


def test_table_io_rides_the_same_engine(target: Target) -> None:
    now = timezone.now()
    with transaction.atomic():
        _persist_table_io(target.id, [_io_sample(now - dt.timedelta(minutes=1), heap_hit=100)], now)
    with transaction.atomic():
        _persist_table_io(target.id, [_io_sample(now, heap_hit=180, heap_read=5)], now)

    assert RelationIdentity.objects.filter(target=target).count() == 1
    rows = list(TableIoDelta.objects.filter(target=target))
    assert [(r.heap_blks_hit, r.heap_blks_read) for r in rows] == [(80, 5)]


def _tbl_sample(
    at: dt.datetime,
    *,
    upd: int = 0,
    dead: int = 0,
    live: int = 100,
    database: str = "app",
    schema: str = "public",
    relation: str = "users",
) -> pgeye_pb2.TableSample:
    """Build a table counter sample for one collection instant."""
    d = pgeye_pb2.TableSample()
    d.sampled_at_unix_micros = int(at.timestamp() * 1_000_000)
    d.database = database
    d.schema = schema
    d.relation = relation
    d.n_tup_upd = upd
    d.n_dead_tup = dead
    d.n_live_tup = live
    return d


def _persist_tbl(target: Target, *samples: pgeye_pb2.TableSample) -> None:
    """Run table samples through the transactional cursor update."""
    with transaction.atomic():
        _persist_table_stats(target.id, list(samples), timezone.now())


def test_xid_age_updates_the_cursor_without_writing_history(target: Target) -> None:
    """Transaction age changes between freezes without changing the table definition or counters."""
    now = timezone.now()
    for index, age in enumerate((100, 120, 0)):
        sample = _tbl_sample(now + dt.timedelta(minutes=index))
        sample.frozen_xid_age = age
        _persist_tbl(target, sample)
        assert TableStatsCursor.objects.get(identity__target=target).frozen_xid_age == age
    assert TableStateSample.objects.filter(target=target).count() == 1
    _persist_tbl(target, _tbl_sample(now + dt.timedelta(minutes=3)))
    assert TableStatsCursor.objects.get(identity__target=target).frozen_xid_age is None


def test_table_stats_split_counters_from_state(target: Target) -> None:
    now = timezone.now()
    _persist_tbl(target, _tbl_sample(now - dt.timedelta(minutes=1), upd=10, dead=50))
    _persist_tbl(target, _tbl_sample(now, upd=25, dead=80))

    deltas = list(TableActivityDelta.objects.filter(target=target))
    assert [r.n_tup_upd for r in deltas] == [15]
    states = list(TableStateSample.objects.filter(target=target).order_by("sampled_at"))
    assert [s.n_dead_tup for s in states] == [50, 80]


def test_table_state_suppressed_while_unchanged(target: Target) -> None:
    now = timezone.now()
    _persist_tbl(target, _tbl_sample(now - dt.timedelta(minutes=2), upd=10, dead=50))
    _persist_tbl(target, _tbl_sample(now - dt.timedelta(minutes=1), upd=30, dead=50))
    _persist_tbl(target, _tbl_sample(now, upd=45, dead=50))

    assert TableActivityDelta.objects.filter(target=target).count() == 2
    assert TableStateSample.objects.filter(target=target).count() == 1


def test_table_state_heartbeat_rewrites_unchanged_gauges(target: Target) -> None:
    base = timezone.now() - dt.timedelta(hours=4)
    _persist_tbl(target, _tbl_sample(base, dead=50))
    _persist_tbl(target, _tbl_sample(base + dt.timedelta(hours=4), dead=50))

    assert TableStateSample.objects.filter(target=target).count() == 2


def _idx_size_sample(
    at: dt.datetime,
    *,
    size: int,
    valid: bool = True,
    index_name: str = "users_pkey",
) -> pgeye_pb2.IndexSizeSnapshot:
    """Build an index size snapshot for a controlled instant."""
    d = pgeye_pb2.IndexSizeSnapshot()
    d.sampled_at_unix_micros = int(at.timestamp() * 1_000_000)
    d.database = "app"
    d.schema = "public"
    d.relation = "users"
    d.index_name = index_name
    d.size_bytes = size
    d.is_valid = valid
    return d


def test_index_size_state_written_only_on_change(target: Target) -> None:
    """Replay an unchanged index size before recording a different gauge value."""
    from apps.collection.models import IndexSizeState
    from apps.ingest.jobs import _persist_index_sizes

    now = timezone.now()
    for offset_min, size in [(3, 1000), (2, 1000), (1, 1000), (0, 2000)]:
        with transaction.atomic():
            _persist_index_sizes(
                target.id,
                [_idx_size_sample(now - dt.timedelta(minutes=offset_min), size=size)],
                now,
            )

    states = list(IndexSizeState.objects.filter(target=target).order_by("sampled_at"))
    assert [s.size_bytes for s in states] == [1000, 2000]


def test_relation_size_state_written_only_on_change(target: Target) -> None:
    """Record repeated relation sizes and inspect the stored state transitions."""
    from apps.collection.models import RelationSizeState
    from apps.ingest.jobs import _persist_relation_sizes

    def _rel_size(at: dt.datetime, total: int) -> pgeye_pb2.RelationSizeSnapshot:
        """Build a relation size snapshot for a controlled instant."""
        d = pgeye_pb2.RelationSizeSnapshot()
        d.sampled_at_unix_micros = int(at.timestamp() * 1_000_000)
        d.database = "app"
        d.schema = "public"
        d.relation = "users"
        d.total_bytes = total
        d.heap_bytes = total
        return d

    now = timezone.now()
    for offset_min, total in [(2, 5000), (1, 5000), (0, 6000)]:
        with transaction.atomic():
            _persist_relation_sizes(
                target.id, [_rel_size(now - dt.timedelta(minutes=offset_min), total)], now
            )

    states = list(RelationSizeState.objects.filter(target=target).order_by("sampled_at"))
    assert [s.total_bytes for s in states] == [5000, 6000]


def _stmt_sample(
    at: dt.datetime,
    *,
    calls: int,
    exec_ms: float = 0.0,
    fingerprint: int = 42,
    database: str = "app",
    username: str = "alice",
    stats_reset: dt.datetime | None = None,
) -> pgeye_pb2.StatementSample:
    """Build a statement sample with the supplied cumulative counters."""
    d = pgeye_pb2.StatementSample()
    d.sampled_at_unix_micros = int(at.timestamp() * 1_000_000)
    d.fingerprint = fingerprint
    d.database = database
    d.username = username
    d.calls = calls
    d.total_exec_time_ms = exec_ms
    if stats_reset is not None:
        d.stats_reset_unix_micros = int(stats_reset.timestamp() * 1_000_000)
    return d


def _persist_stmt(target: Target, *samples: pgeye_pb2.StatementSample) -> None:
    """Persist statement deltas in the same transaction as their cursors."""
    from apps.ingest.jobs import _persist_statements

    with transaction.atomic():
        _persist_statements(target.id, list(samples), timezone.now())


def _stmt_deltas(target: Target) -> list[StatementDelta]:
    from apps.collection.models import StatementDelta

    return list(StatementDelta.objects.filter(target=target).order_by("sampled_at"))


def test_one_shot_statement_counts_only_a_proven_recent_lifetime(target: Target) -> None:
    """Vary the evidence for when a newly observed statement began counting."""
    now = timezone.now()
    for fingerprint, age in enumerate((30, 0, 3600, -10), start=1):
        sample = _stmt_sample(now, calls=1, exec_ms=12.5, fingerprint=fingerprint)
        sample.stats_reset_unix_micros = int((now.timestamp() - 3600) * 1e6)
        sample.source_epoch = 17
        if age:
            sample.counters_since_unix_micros = int((now.timestamp() - age) * 1e6)
        _persist_stmt(target, sample)
        _persist_stmt(target, sample)
    (delta,) = _stmt_deltas(target)
    assert (delta.identity.fingerprint, delta.calls, delta.total_exec_time_ms) == (1, 1, 12.5)


def test_statements_ride_the_engine(target: Target) -> None:
    """Drive statement counters through the same cursor lifecycle as other metrics."""
    from apps.collection.models import StatementCursor, StatementIdentity

    now = timezone.now()
    _persist_stmt(target, _stmt_sample(now - dt.timedelta(minutes=1), calls=100, exec_ms=50.0))
    _persist_stmt(target, _stmt_sample(now, calls=130, exec_ms=80.0))

    ident = StatementIdentity.objects.get(target=target)
    assert (ident.fingerprint, ident.database, ident.username) == (42, "app", "alice")
    rows = _stmt_deltas(target)
    assert [(r.calls, r.total_exec_time_ms) for r in rows] == [(30, 30.0)]
    cursor = StatementCursor.objects.get(identity=ident)
    assert (cursor.calls, cursor.total_exec_time_ms) == (130, 80.0)


def test_statement_u64_fingerprint_stored_signed(target: Target) -> None:
    now = timezone.now()
    _persist_stmt(target, _stmt_sample(now, calls=1, fingerprint=2**64 - 1))

    from apps.collection.models import StatementIdentity

    ident = StatementIdentity.objects.get(target=target)
    assert ident.fingerprint == -1


def test_statement_reset_marker_splits_even_when_canary_rises(target: Target) -> None:
    now = timezone.now()
    r0 = now - dt.timedelta(hours=2)
    r1 = now - dt.timedelta(minutes=25)
    _persist_stmt(target, _stmt_sample(now - dt.timedelta(minutes=40), calls=0, stats_reset=r0))
    _persist_stmt(target, _stmt_sample(now - dt.timedelta(minutes=30), calls=100, stats_reset=r0))
    _persist_stmt(target, _stmt_sample(now - dt.timedelta(minutes=20), calls=120, stats_reset=r1))
    _persist_stmt(target, _stmt_sample(now, calls=145, stats_reset=r1))

    assert [r.calls for r in _stmt_deltas(target)] == [100, 25]


def test_missing_statement_reset_sample_preserves_counter_intervals(target: Target) -> None:
    """Omit one reset measurement between successive statement counter samples."""
    now = timezone.now()
    old = now - dt.timedelta(hours=3)
    reset = now - dt.timedelta(minutes=15)
    samples = [
        (50, 5, old),
        (40, 15, None),
        (30, 35, old),
        (20, 45, None),
        (10, 60, reset),
        (0, 70, reset),
    ]
    for minutes, calls, marker in samples:
        _persist_stmt(
            target,
            _stmt_sample(now - dt.timedelta(minutes=minutes), calls=calls, stats_reset=marker),
        )
    assert [row.calls for row in _stmt_deltas(target)] == [10, 20, 10, 10]


def test_statement_eviction_dip_still_resets_without_marker_change(target: Target) -> None:
    now = timezone.now()
    r0 = now - dt.timedelta(hours=2)
    _persist_stmt(target, _stmt_sample(now - dt.timedelta(minutes=30), calls=0, stats_reset=r0))
    _persist_stmt(target, _stmt_sample(now - dt.timedelta(minutes=20), calls=100, stats_reset=r0))
    _persist_stmt(target, _stmt_sample(now - dt.timedelta(minutes=10), calls=5, stats_reset=r0))
    _persist_stmt(target, _stmt_sample(now, calls=30, stats_reset=r0))

    assert [r.calls for r in _stmt_deltas(target)] == [100, 25]


def _pg_io_sample(
    at: dt.datetime,
    *,
    reads: int = 0,
    hits: int = 0,
    backend_type: str = "client backend",
    obj: str = "relation",
    context: str = "normal",
) -> pgeye_pb2.IoSample:
    """Build an I/O sample with a controlled source identity and timestamp."""
    d = pgeye_pb2.IoSample()
    d.sampled_at_unix_micros = int(at.timestamp() * 1_000_000)
    d.backend_type = backend_type
    d.object = obj
    d.context = context
    d.reads = reads
    d.hits = hits
    return d


def _io_deltas(target: Target) -> list[IoDelta]:
    return list(IoDelta.objects.filter(target=target).order_by("sampled_at"))


def test_pg_stat_io_rides_the_same_engine(target: Target) -> None:
    now = timezone.now()
    earlier = _pg_io_sample(now - dt.timedelta(minutes=1), reads=10, hits=90)
    with transaction.atomic():
        _persist_io(target.id, [earlier], now)
    with transaction.atomic():
        _persist_io(target.id, [_pg_io_sample(now, reads=35, hits=190)], now)

    assert IoIdentity.objects.filter(target=target).count() == 1
    assert [(r.reads, r.hits) for r in _io_deltas(target)] == [(25, 100)]


def test_pg_stat_io_keeps_sources_apart(target: Target) -> None:
    now = timezone.now()
    earlier = now - dt.timedelta(minutes=1)
    with transaction.atomic():
        _persist_io(
            target.id,
            [
                _pg_io_sample(earlier, reads=10),
                _pg_io_sample(earlier, reads=1, context="vacuum"),
            ],
            now,
        )
    with transaction.atomic():
        _persist_io(
            target.id,
            [
                _pg_io_sample(now, reads=30),
                _pg_io_sample(now, reads=4, context="vacuum"),
            ],
            now,
        )

    assert IoIdentity.objects.filter(target=target).count() == 2
    by_context = {r.identity.context: r.reads for r in _io_deltas(target)}
    assert by_context == {"normal": 20, "vacuum": 3}


def test_pg_stat_io_idle_source_writes_nothing(target: Target) -> None:
    now = timezone.now()
    with transaction.atomic():
        _persist_io(target.id, [_pg_io_sample(now - dt.timedelta(minutes=1), reads=10)], now)
    with transaction.atomic():
        _persist_io(target.id, [_pg_io_sample(now, reads=10)], now)

    assert IoIdentity.objects.filter(target=target).count() == 1
    assert _io_deltas(target) == []


def test_pg_stat_io_reset_contributes_nothing(target: Target) -> None:
    now = timezone.now()
    with transaction.atomic():
        _persist_io(target.id, [_pg_io_sample(now - dt.timedelta(minutes=2), reads=500)], now)
    with transaction.atomic():
        _persist_io(target.id, [_pg_io_sample(now - dt.timedelta(minutes=1), reads=3)], now)
    with transaction.atomic():
        _persist_io(target.id, [_pg_io_sample(now, reads=20)], now)

    assert [r.reads for r in _io_deltas(target)] == [17]


def test_rolled_back_identity_is_resolved_again_on_retry(target: Target) -> None:
    sample = _sample(timezone.now(), scans=42)
    with transaction.atomic():
        _persist(target, sample)
        transaction.set_rollback(True)
    _persist(target, sample)
    assert IndexUsageCursor.objects.filter(identity__target=target, idx_scan=42).exists()


def test_cold_identity_lookup_returns_only_requested_keys(target: Target) -> None:
    """Measure the rows read while resolving a small batch against a larger identity catalog."""
    now = timezone.now()
    _persist(
        target,
        *[
            _sample(now, scans=1, relation=rel, index_name=name)
            for rel in ("first", "second")
            for name in ("a", "b")
        ],
    )
    fetched = []

    def count_selected(
        execute: Callable[..., object],
        sql: str,
        params: Sequence[object] | Mapping[str, object] | None,
        many: bool,
        context: dict[str, CursorWrapper],
    ) -> object:
        """Count identity rows selected by the real database query."""
        result = execute(sql, params, many, context)
        if sql.lstrip().upper().startswith("SELECT") and "collection_indexidentity" in sql:
            fetched.append(context["cursor"].rowcount)
        return result

    with connection.execute_wrapper(count_selected):
        _persist(
            target,
            _sample(now + dt.timedelta(minutes=1), scans=4, relation="first", index_name="a"),
            _sample(now + dt.timedelta(minutes=1), scans=5, relation="second", index_name="b"),
        )
    assert sum(fetched) == 2
    assert sorted(d.idx_scan for d in _deltas(target)) == [3, 4]


def test_long_gap_rebaselines_then_records_the_next_interval(target: Target) -> None:
    now = timezone.now()
    _persist(target, _sample(now - dt.timedelta(hours=6), scans=10))
    _persist(target, _sample(now, scans=900))
    _persist(target, _sample(now + dt.timedelta(minutes=1), scans=903))
    assert [(r.idx_scan, r.interval_start) for r in _deltas(target)] == [(3, now)]


def test_monotonic_counters_rebaseline_when_postgres_source_changes(target: Target) -> None:
    """Change the PostgreSQL source epoch while its counters continue to increase."""
    now = timezone.now()
    for minutes, scans, epoch in [(0, 30, 1), (1, 50, 2), (2, 55, 2)]:
        sample = _sample(now + dt.timedelta(minutes=minutes), scans=scans)
        sample.source_epoch = epoch
        _persist(target, sample)
    assert [row.idx_scan for row in _deltas(target)] == [5]


def test_upgrade_from_unmarked_samples_starts_one_new_baseline(target: Target) -> None:
    """Follow legacy samples with epoch-aware samples and locate the new baseline."""
    now = timezone.now() - dt.timedelta(minutes=32)
    for minutes, scans, epoch in [(0, 2, 0), (30, 5, 0), (31, 100, 42), (32, 104, 42)]:
        sample = _sample(now + dt.timedelta(minutes=minutes), scans=scans)
        sample.source_epoch = epoch
        _persist(target, sample)
    assert [row.idx_scan for row in _deltas(target)] == [3, 4]


def test_catalog_prune_preserves_live_or_referenced_identities_and_recreates_expired(
    target: Target,
) -> None:
    """Prune expired identities, retain referenced ones and observe a retired identity again."""
    from apps.collection.jobs import _prune_target
    from apps.collection.models import IndexIdentity, StatementText

    now = timezone.now()
    cutoff = now - dt.timedelta(days=60)
    for name in ("expired", "active", "history"):
        _persist(target, _sample(now, scans=1, index_name=name))
    _persist(target, _sample(now + dt.timedelta(seconds=1), scans=2, index_name="history"))
    IndexUsageCursor.objects.filter(identity__target=target).exclude(
        identity__index_name="active"
    ).update(last_sampled_at=cutoff - dt.timedelta(days=1))
    text = StatementText.objects.create(target=target, fingerprint=1001, query_text="SELECT 1")
    StatementText.objects.filter(pk=text.pk).update(last_reported_at=cutoff - dt.timedelta(days=1))
    _prune_target(target.pk, cutoff)
    assert set(
        IndexIdentity.objects.filter(target=target).values_list("index_name", flat=True)
    ) == {"active", "history"}
    assert StatementText.objects.filter(pk=text.pk).exists()
    target.server_info = {"refreshes_catalogs": True}
    target.save(update_fields=["server_info"])
    _prune_target(target.pk, cutoff)
    assert not StatementText.objects.filter(pk=text.pk).exists()
    _persist(target, _sample(now + dt.timedelta(minutes=1), scans=3, index_name="expired"))
    assert (
        IndexUsageCursor.objects.get(
            identity__target=target, identity__index_name="expired"
        ).idx_scan
        == 3
    )


def test_catalog_refresh_extends_text_and_schema_retention(target: Target) -> None:
    """Repeat matching dictionary and schema observations near the retention cutoff."""
    from apps.collection.jobs import _prune_target
    from apps.collection.models import RelationSchemaSnapshot, StatementTableRef, StatementText
    from apps.ingest.jobs import _persist_envelope

    now = timezone.now()
    cutoff = now - dt.timedelta(days=60)
    env = pgeye_pb2.IngestEnvelope(sent_at_unix_micros=int(now.timestamp() * 1e6))
    env.server_info.refreshes_catalogs = True
    for fingerprint, name in [(1, "keep"), (2, "drop")]:
        text = env.statement_dictionary.add(fingerprint=fingerprint, normalized_text="SELECT $1")
        text.tables.add(relation=name)
        env.relation_schemas.add(
            database="db",
            schema="public",
            relation=name,
            sampled_at_unix_micros=env.sent_at_unix_micros,
        )
    _persist_envelope(target.pk, env, now)
    old = cutoff - dt.timedelta(days=1)
    StatementText.objects.filter(target=target).update(last_reported_at=old)
    RelationSchemaSnapshot.objects.filter(target=target).update(sampled_at=old)
    del env.statement_dictionary[1]
    del env.relation_schemas[1]
    _persist_envelope(target.pk, env, now)
    _prune_target(target.pk, cutoff)
    assert list(
        RelationSchemaSnapshot.objects.filter(target=target).values_list("relation", flat=True)
    ) == ["keep"]
    assert list(
        StatementText.objects.filter(target=target).values_list("fingerprint", flat=True)
    ) == [1]
    assert list(
        StatementTableRef.objects.filter(target=target).values_list("relation", flat=True)
    ) == ["keep"]


def test_refreshed_scrubbed_dictionary_replaces_legacy_text(target: Target) -> None:
    """Resend scrubbed text for a fingerprint with a legacy dictionary entry."""
    from apps.collection.models import StatementText
    from apps.ingest.jobs import _persist_envelope

    now = timezone.now()
    env = pgeye_pb2.IngestEnvelope()
    row = env.statement_dictionary.add(fingerprint=2, normalized_text="SELECT $1 /* secret */")
    _persist_envelope(target.pk, env, now)
    row.scrubbed = True
    row.normalized_text = "SELECT $1"
    _persist_envelope(target.pk, env, now)
    row.scrubbed = False
    row.normalized_text = "SELECT $1 /* old */"
    _persist_envelope(target.pk, env, now)
    assert StatementText.objects.get(target=target, fingerprint=2).query_text == "SELECT $1"


def test_series_distinguish_measured_idle_from_missing_reads(target: Target) -> None:
    """Compare a confirmed idle interval with an interval that lacks a collector receipt."""
    from apps.collection.api.statements import _fetch_statement_series
    from apps.collection.api.table_detail import _fetch_ops

    start = timezone.now().replace(second=0, microsecond=0) - dt.timedelta(minutes=6)
    idle = start + dt.timedelta(minutes=1)
    end = start + dt.timedelta(minutes=4)
    for at in (start, idle):
        _persist_stmt(target, _stmt_sample(at, calls=7))
        _persist_tbl(target, _tbl_sample(at, upd=5, live=10, dead=0))
    statements = _fetch_statement_series(str(target.id), 42, start, end, 60, hourly=False)
    other = _fetch_statement_series(str(target.id), 88, start, end, 60, hourly=False)
    tables = _fetch_ops(str(target.id), "app", "public", "users", start, end, 60)
    assert [row["calls"] for row in statements] == [None, 0, None, None]
    assert all(row["calls"] is None for row in other)
    assert [row["seq_scan"] for row in tables] == [None, 0, None, None]
