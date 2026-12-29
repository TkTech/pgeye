from __future__ import annotations

import datetime as dt
import logging
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import chain, groupby
from typing import TYPE_CHECKING, NamedTuple

from chancy import Limit, job
from django.db import connection, transaction
from django.db.models import F, Max, Model, Q
from django.utils import timezone
from psycopg.types.multirange import Int8Multirange
from psycopg.types.range import Range

from apps.collection.models import (
    STATE_HEARTBEAT_MINUTES,
    ActivitySample,
    Annotation,
    ArchiverSample,
    BackendActivitySample,
    BgwriterSample,
    ContinuousAggregateSnapshot,
    DatabaseSample,
    DatabaseSizeSnapshot,
    HypertableSnapshot,
    IdleCounterSample,
    IndexIdentity,
    IndexSizeCursor,
    IndexSizeState,
    IndexUsageCursor,
    IndexUsageDelta,
    IoCursor,
    IoDelta,
    IoIdentity,
    LockSnapshot,
    LogicalDecodingSample,
    PublicationSnapshot,
    RelationColumnStats,
    RelationIdentity,
    RelationSchemaSnapshot,
    RelationSizeCursor,
    RelationSizeState,
    ReplicationSample,
    ReplicationSlotSample,
    ServerExtensionsSnapshot,
    StatementCursor,
    StatementDelta,
    StatementIdentity,
    StatementsInfoSample,
    StatementTableRef,
    StatementText,
    TableActivityDelta,
    TableIoCursor,
    TableIoDelta,
    TableStateSample,
    TableStatsCursor,
    TimescaleJobStat,
    VacuumProgressSample,
    XminHorizonSample,
)
from apps.targets.models import Target

from .coverage import record_reads, valid_publication_database
from .models import CollectorRead, IngestBatch, MonitoringSnapshot, display_label
from .proto import pgeye_pb2
from .relations import TableCounters, analyze_changes, index_changes
from .settings import store_settings
from .statements import MarkerChange, marker_change, observe_info_marker
from .vacuums import VacuumObservations

if TYPE_CHECKING:
    from uuid import UUID

    from chancy import Job
    from django.db.models import QuerySet

log = logging.getLogger("pgeye.ingest.jobs")


def _ts(micros: int) -> dt.datetime | None:
    """Convert Unix microseconds to a UTC datetime. Return None for absent or invalid timestamps."""
    if not micros:
        return None
    try:
        return dt.datetime.fromtimestamp(micros / 1_000_000, tz=dt.UTC)
    except (ValueError, OverflowError, OSError):
        # A poison, out-of-range agent timestamp must not crash the batch.
        return None


def _ts_required(micros: int, received_at: dt.datetime) -> dt.datetime:
    """Agent-stamped sample time, bounded to a window around receipt so a poison
    or clock-skewed timestamp can't win 'latest' reads or defeat retention."""
    ts = _ts(micros)
    if ts is None:
        return received_at
    lo = received_at - dt.timedelta(days=7)
    hi = received_at + dt.timedelta(minutes=5)
    return ts if lo <= ts <= hi else received_at


_MAX_NORMALIZED_BYTES = 32 * 1024


def _cap_normalized_text(text: str) -> str:
    """Limit UTF-8 bytes and leave room for the truncation marker."""
    encoded = text[: _MAX_NORMALIZED_BYTES + 1].encode("utf-8")
    if len(encoded) <= _MAX_NORMALIZED_BYTES:
        return text
    prefix = encoded[: _MAX_NORMALIZED_BYTES - len(StatementText.TRUNCATION_MARKER)]
    return prefix.decode("utf-8", errors="ignore") + StatementText.TRUNCATION_MARKER


def _statement_text_rows(
    target_id: str | UUID, dictionary: Iterable[pgeye_pb2.StatementText]
) -> list[StatementText]:
    """Bound normalized SQL text and convert unsigned fingerprints for PostgreSQL storage."""
    return [
        StatementText(
            target_id=target_id,
            fingerprint=_u64_to_i64(d.fingerprint),
            query_text=_cap_normalized_text(d.normalized_text),
        )
        for d in dictionary
    ]


def _statement_table_ref_rows(
    target_id: str | UUID, dictionary: Iterable[pgeye_pb2.StatementText]
) -> list[StatementTableRef]:
    """One row per (fingerprint, table) the agent parsed out of the query.
    Static per fingerprint, so the upsert ignores conflicts."""
    out: list[StatementTableRef] = []
    for d in dictionary:
        fp = _u64_to_i64(d.fingerprint)
        seen: set[tuple[str, str]] = set()
        for t in d.tables:
            relation = (t.relation or "").strip()
            if not relation:
                continue
            key = (t.schema or "", relation)
            if key in seen:
                continue
            seen.add(key)
            out.append(
                StatementTableRef(
                    target_id=target_id,
                    fingerprint=fp,
                    schema_name=t.schema or "",
                    relation=relation,
                    is_write=t.is_write,
                )
            )
    return out


@dataclass(slots=True)
class StatementCounters:
    sampled_at_unix_micros: int
    source_epoch: int
    fingerprint: int
    database: str
    username: str
    stats_reset: dt.datetime | None
    counters_since: dt.datetime | None
    calls: int
    total_exec_time_ms: float
    total_plan_time_ms: float
    rows: float
    shared_blks_hit: int
    shared_blks_read: int
    shared_blks_dirtied: int
    shared_blks_written: int
    blk_read_time_ms: float
    blk_write_time_ms: float
    wal_records: int
    wal_fpi: int
    wal_bytes: int
    temp_blks_read: int
    temp_blks_written: int


def _adapt_statement_sample(s: pgeye_pb2.StatementSample) -> StatementCounters:
    """Bridge the proto to the model-named attributes the cursor-delta engine
    reads generically: signed fingerprint, datetime reset marker."""
    return StatementCounters(
        sampled_at_unix_micros=s.sampled_at_unix_micros,
        source_epoch=s.source_epoch,
        fingerprint=_u64_to_i64(s.fingerprint),
        database=s.database,
        username=s.username,
        stats_reset=_ts(s.stats_reset_unix_micros),
        counters_since=_ts(s.counters_since_unix_micros),
        calls=s.calls,
        total_exec_time_ms=s.total_exec_time_ms,
        total_plan_time_ms=s.total_plan_time_ms,
        rows=s.rows,
        shared_blks_hit=s.shared_blks_hit,
        shared_blks_read=s.shared_blks_read,
        shared_blks_dirtied=s.shared_blks_dirtied,
        shared_blks_written=s.shared_blks_written,
        blk_read_time_ms=s.blk_read_time_ms,
        blk_write_time_ms=s.blk_write_time_ms,
        wal_records=s.wal_records,
        wal_fpi=s.wal_fpi,
        wal_bytes=s.wal_bytes,
        temp_blks_read=s.temp_blks_read,
        temp_blks_written=s.temp_blks_written,
    )


def _statements_info_rows(
    target_id: str | UUID, sample: pgeye_pb2.StatementsInfoSample | None, received_at: dt.datetime
) -> list[StatementsInfoSample]:
    """Skip absent statistics so a missing sample cannot masquerade as a reset."""
    if sample is None or sample.sampled_at_unix_micros == 0:
        return []
    return [
        StatementsInfoSample(
            target_id=target_id,
            source_epoch=sample.source_epoch or None,
            sampled_at=_ts_required(sample.sampled_at_unix_micros, received_at),
            stats_reset=_ts(sample.stats_reset_unix_micros),
            dealloc=sample.dealloc,
        )
    ]


def _upsert_sequences(
    target_id: str | UUID, samples: Iterable[pgeye_pb2.SequenceSample], received_at: dt.datetime
) -> int:
    """Store sequence snapshots and count distinct sequences in the batch."""
    rows = [
        (
            target_id,
            s.database,
            s.schema,
            s.sequence,
            _ts_required(s.sampled_at_unix_micros, received_at),
            s.last_value,
            s.max_value,
            s.owned_column_type,
            *(
                getattr(s, name) if s.HasField(name) else None
                for name in (
                    "start_value",
                    "increment_by",
                    "min_value",
                    "position_known",
                    "scan_size",
                )
            ),
        )
        for s in samples
    ]
    if rows:
        with connection.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO collection_sequencesnapshot AS stored
                   (target_id, database, schema, sequence, sampled_at, last_value, max_value,
                    owned_column_type, start_value, increment_by, min_value, position_known,
                    scan_size)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (target_id, database, schema, sequence) DO UPDATE SET
                     (sampled_at, last_value, max_value, owned_column_type, start_value,
                      increment_by, min_value, position_known, scan_size) =
                     (excluded.sampled_at, excluded.last_value, excluded.max_value,
                      excluded.owned_column_type, excluded.start_value, excluded.increment_by,
                      excluded.min_value, excluded.position_known, excluded.scan_size)
                   WHERE excluded.sampled_at >= stored.sampled_at""",
                rows,
            )
    return len({row[1:4] for row in rows})


def _u64_to_i64(v: int) -> int:
    return v - (1 << 64) if v >= (1 << 63) else v


def _activity_rows(
    target_id: str | UUID, samples: Iterable[pgeye_pb2.ActivitySample], received_at: dt.datetime
) -> list[ActivitySample]:
    """Convert activity samples using receipt time when the sample clock is unavailable."""
    out: list[ActivitySample] = []
    for sample in samples:
        wait_events = [
            {"wait_event_type": w.wait_event_type, "wait_event": w.wait_event, "count": w.count}
            for w in sample.wait_events
        ]
        longest = None
        if sample.HasField("longest_running"):
            lq = sample.longest_running
            longest = {
                "query_start_unix_micros": lq.query_start_unix_micros,
                "xact_start_unix_micros": lq.xact_start_unix_micros,
                "state": lq.state,
                "database": lq.database,
                "username": lq.username,
                "application_name": lq.application_name,
                "fingerprint": _u64_to_i64(lq.fingerprint),
                "wait_event_type": lq.wait_event_type,
                "wait_event": lq.wait_event,
            }
        out.append(
            ActivitySample(
                target_id=target_id,
                sampled_at=_ts_required(sample.sampled_at_unix_micros, received_at),
                backends_active=sample.backends_active,
                backends_idle=sample.backends_idle,
                backends_idle_in_transaction=sample.backends_idle_in_transaction,
                backends_waiting=sample.backends_waiting,
                wait_events=wait_events,
                longest_running=longest,
            )
        )
    return out


def _database_rows(
    target_id: str | UUID, deltas: Iterable[pgeye_pb2.DatabaseSample], received_at: dt.datetime
) -> list[DatabaseSample]:
    """Preserve database counter reset times when converting samples to stored rows."""
    out: list[DatabaseSample] = []
    for d in deltas:
        out.append(
            DatabaseSample(
                target_id=target_id,
                source_epoch=d.source_epoch or None,
                sampled_at=_ts_required(d.sampled_at_unix_micros, received_at),
                stats_reset=_ts(d.stats_reset_unix_micros),
                database=d.database,
                numbackends=d.numbackends,
                xact_commit=d.xact_commit,
                xact_rollback=d.xact_rollback,
                blks_read=d.blks_read,
                blks_hit=d.blks_hit,
                tup_returned=d.tup_returned,
                tup_fetched=d.tup_fetched,
                tup_inserted=d.tup_inserted,
                tup_updated=d.tup_updated,
                tup_deleted=d.tup_deleted,
                conflicts=d.conflicts,
                temp_files=d.temp_files,
                temp_bytes=d.temp_bytes,
                deadlocks=d.deadlocks,
                blk_read_time_ms=d.blk_read_time_ms,
                blk_write_time_ms=d.blk_write_time_ms,
                sessions=d.sessions,
                sessions_abandoned=d.sessions_abandoned,
                sessions_fatal=d.sessions_fatal,
                sessions_killed=d.sessions_killed,
            )
        )
    return out


def _database_size_rows(
    target_id: str | UUID,
    snapshots: Iterable[pgeye_pb2.DatabaseSizeSnapshot],
    received_at: dt.datetime,
) -> list[DatabaseSizeSnapshot]:
    """Convert database size snapshots, using receipt time for missing timestamps."""
    return [
        DatabaseSizeSnapshot(
            target_id=target_id,
            sampled_at=_ts_required(s.sampled_at_unix_micros, received_at),
            database=s.database,
            size_bytes=s.size_bytes,
        )
        for s in snapshots
    ]


MAX_COLUMNS_PER_RELATION = 500
MAX_INDEXES_PER_RELATION = 200
MAX_PARTITIONS_PER_RELATION = 5000
MAX_FOREIGN_KEYS_PER_RELATION = 200
MAX_CHECKS_PER_RELATION = 200
AUTOVACUUM_OVERRIDES = (
    "autovacuum_vacuum_max_threshold",
    "autovacuum_vacuum_threshold",
    "autovacuum_vacuum_scale_factor",
    "autovacuum_analyze_threshold",
    "autovacuum_analyze_scale_factor",
    "autovacuum_freeze_max_age",
)


def _schema_snapshot_payload(s: pgeye_pb2.RelationSchemaSnapshot) -> dict[str, object]:
    """Limit catalog entries per relation and report how many entries were omitted."""
    columns_total = len(s.columns)
    indexes_total = len(s.indexes)
    partitions_total = len(s.partitions)
    columns_truncated = max(0, columns_total - MAX_COLUMNS_PER_RELATION)
    indexes_truncated = max(0, indexes_total - MAX_INDEXES_PER_RELATION)
    partitions_truncated = max(0, partitions_total - MAX_PARTITIONS_PER_RELATION)
    foreign_keys_truncated = max(0, len(s.foreign_keys) - MAX_FOREIGN_KEYS_PER_RELATION)
    if columns_truncated or indexes_truncated or partitions_truncated or foreign_keys_truncated:
        log.warning(
            "schema truncated for %s.%s.%s: columns -%d indexes -%d partitions -%d "
            "foreign keys -%d",
            s.database,
            s.schema,
            s.relation,
            columns_truncated,
            indexes_truncated,
            partitions_truncated,
            foreign_keys_truncated,
        )
    return {
        "table_comment": s.table_comment,
        "planner_metadata": {
            "limitations": list(s.planner_limitations),
            "unmodeled_schemas": list(s.unmodeled_schemas),
            "checks_incomplete": s.checks_incomplete or len(s.checks) > MAX_CHECKS_PER_RELATION,
            "checks": [
                {
                    "name": c.name,
                    "expression": c.expression,
                    "validated": c.validated,
                    "no_inherit": c.no_inherit,
                }
                for c in s.checks[:MAX_CHECKS_PER_RELATION]
            ],
            "collation": s.database_collation,
            "reloptions": list(s.relation_options),
            "access_method": s.access_method,
            "partition_definition": s.partition_definition,
            "rewrite_rules": list(s.rewrite_rules),
            "database_tablespace_options": list(s.database_tablespace_options),
            "tablespace_options": list(s.tablespace_options) if s.has_tablespace else None,
        },
        "is_partitioned": s.is_partitioned,
        "is_hypertable": s.is_hypertable,
        "partition_strategy": display_label(
            RelationSchemaSnapshot, "partition_strategy", s.partition_strategy
        ),
        "partition_key": list(s.partition_key),
        "partition_of_schema": s.partition_of_schema,
        "partition_of_relation": s.partition_of_relation,
        "partition_bounds": s.partition_bounds,
        "frozen_xid_age": s.frozen_xid_age,
        "autovacuum_enabled": s.autovacuum_enabled,
        **{name: getattr(s, name) if s.HasField(name) else None for name in AUTOVACUUM_OVERRIDES},
        "columns_truncated": columns_truncated,
        "indexes_truncated": indexes_truncated,
        "partitions_truncated": partitions_truncated,
        "foreign_keys_truncated": foreign_keys_truncated,
        "columns": [
            {
                "ordinal": c.ordinal,
                "name": c.name,
                "data_type": c.data_type,
                "nullable": c.nullable,
                **({"not_null_unvalidated": True} if c.not_null_unvalidated else {}),
                "default_expr": c.default_expr,
                **({"identity": c.identity} if c.identity else {}),
                **({"generated": c.generated} if c.generated else {}),
                **({"collation": c.collation} if c.collation else {}),
                "comment": c.comment,
            }
            for c in s.columns[:MAX_COLUMNS_PER_RELATION]
        ],
        "indexes": [
            {
                "index_name": i.index_name,
                "definition": i.definition,
                "is_unique": i.is_unique,
                "is_primary": i.is_primary,
                "is_valid": i.is_valid,
                "method": i.method,
                "columns": list(i.columns),
                "is_exclusion": i.is_exclusion,
                **(
                    {"exclusion_definition": i.exclusion_definition}
                    if i.exclusion_definition
                    else {}
                ),
                **({"referenced_by_fk": True} if i.referenced_by_fk else {}),
                **({"constraint": i.constraint_backed} if i.HasField("constraint_backed") else {}),
                **(
                    {"parent_schema": i.parent_schema, "parent_index": i.parent_index}
                    if i.parent_index
                    else {}
                ),
                **({"is_immediate": i.is_immediate} if i.HasField("is_immediate") else {}),
                "attribute_names": list(i.attribute_names),
                "index_oid": i.index_oid,
                "tablespace_options": list(i.tablespace_options) if i.has_tablespace else None,
                **({"key_columns": list(i.key_columns)} if i.key_columns else {}),
            }
            for i in s.indexes[:MAX_INDEXES_PER_RELATION]
        ],
        "partitions": [
            {"schema": p.schema, "relation": p.relation, "bounds": p.bounds}
            for p in s.partitions[:MAX_PARTITIONS_PER_RELATION]
        ],
        "foreign_keys": [
            {
                "name": fk.name,
                "columns": list(fk.columns),
                "ref_schema": fk.ref_schema,
                "ref_relation": fk.ref_relation,
                "inherited": fk.inherited,
                **({"ref_index": fk.ref_index} if fk.ref_index else {}),
                **({"not_enforced": True} if fk.not_enforced else {}),
                **({"ref_columns": list(fk.ref_columns)} if fk.ref_columns else {}),
            }
            for fk in s.foreign_keys[:MAX_FOREIGN_KEYS_PER_RELATION]
        ],
    }


def _current_relation_rows[R: (RelationSchemaSnapshot, RelationColumnStats)](
    model: type[R], target_id: str | UUID, by_key: dict[tuple[str, str, str], R]
) -> list[R]:
    """A late scan can still contain the only copy of a changed relation.
    Compare individual catalog keys under the ingest worker's target lock."""
    if not by_key:
        return []
    newer = model.objects.filter(
        target_id=target_id,
        database__in={db for db, _, _ in by_key},
        relation__in={name for _, _, name in by_key},
        sampled_at__gt=min(row.sampled_at for row in by_key.values()),
    ).values_list("database", "schema", "relation", "sampled_at")
    for db, schema, name, stamp in newer.iterator():
        key = db, schema, name
        if key in by_key and by_key[key].sampled_at < stamp:
            del by_key[key]
    return list(by_key.values())


def _upsert_relation_schemas(
    target_id: str | UUID,
    snapshots: Iterable[pgeye_pb2.RelationSchemaSnapshot],
    received_at: dt.datetime,
    *,
    overrides_known: bool = True,
) -> int:
    """Keep the current schema snapshot for each database, schema and relation."""
    by_key: dict[tuple[str, str, str], RelationSchemaSnapshot] = {}
    for s in snapshots:
        payload = _schema_snapshot_payload(s)
        by_key[(s.database, s.schema, s.relation)] = RelationSchemaSnapshot(
            target_id=target_id,
            sampled_at=_ts_required(s.sampled_at_unix_micros, received_at),
            database=s.database,
            schema=s.schema,
            relation=s.relation,
            autovacuum_overrides_known=overrides_known,
            **payload,
        )
    if not by_key:
        return 0
    databases, schemas, relations = zip(*by_key, strict=True)
    previous = RelationSchemaSnapshot.objects.raw(
        """
        SELECT r.id, r.database, r.schema, r.relation, r.sampled_at, r.indexes, r.indexes_truncated
        FROM collection_relationschemasnapshot r
        JOIN unnest(%s::text[], %s::text[], %s::text[]) k(db, ns, rel)
          ON (r.database, r.schema, r.relation) = (k.db, k.ns, k.rel)
        WHERE r.target_id = %s
        """,
        [list(databases), list(schemas), list(relations), target_id],
    )
    inventory = (
        MonitoringSnapshot.objects.filter(target_id=target_id, source="database_inventory")
        .values_list("data", flat=True)
        .first()
        or {}
    )
    incarnations = {
        db: dt.datetime.fromisoformat(member["since"])
        for db in set(databases)
        if (member := inventory.get(db)) and member.get("new_incarnation")
    }
    by_key = {
        key: row
        for key, row in by_key.items()
        if key[0] not in incarnations or row.sampled_at >= incarnations[key[0]]
    }
    events = []
    for old in previous.iterator():
        key = old.database, old.schema, old.relation
        new = by_key.get(key)
        if new is None:
            continue
        if old.sampled_at >= new.sampled_at:
            del by_key[key]
            continue
        if (
            old.indexes_truncated
            or new.indexes_truncated
            or (old.database in incarnations and old.sampled_at < incarnations[old.database])
        ):
            continue
        events.extend(index_changes(target_id, old, new))
    Annotation.objects.bulk_create(events, ignore_conflicts=True)
    rows = list(by_key.values())
    RelationSchemaSnapshot.objects.bulk_create(
        rows,
        update_conflicts=True,
        unique_fields=["target", "database", "schema", "relation"],
        update_fields=[
            "sampled_at",
            "table_comment",
            "planner_metadata",
            "is_partitioned",
            "is_hypertable",
            "partition_strategy",
            "partition_key",
            "partition_of_schema",
            "partition_of_relation",
            "partition_bounds",
            "columns",
            "indexes",
            "partitions",
            "foreign_keys",
            "columns_truncated",
            "indexes_truncated",
            "partitions_truncated",
            "foreign_keys_truncated",
            "frozen_xid_age",
            "autovacuum_enabled",
            "autovacuum_overrides_known",
            *AUTOVACUUM_OVERRIDES,
        ],
    )
    return len(rows)


def _upsert_column_stats(
    target_id: str | UUID,
    snapshots: Iterable[pgeye_pb2.ColumnStatsSnapshot],
    received_at: dt.datetime,
) -> int:
    """Update planner statistics only for relations with a current snapshot."""
    by_key: dict[tuple[str, str, str], RelationColumnStats] = {}
    successful: dict[tuple[str, str, str], RelationColumnStats] = {}
    for s in snapshots:
        total = len(s.columns)
        truncated = max(0, total - MAX_COLUMNS_PER_RELATION)
        if truncated:
            log.warning(
                "column stats truncated for %s.%s.%s: -%d columns",
                s.database,
                s.schema,
                s.relation,
                truncated,
            )
        key = s.database, s.schema, s.relation
        stamp = _ts_required(s.sampled_at_unix_micros, received_at)
        has_extended = s.HasField("extended_stats_via_helper")
        row = RelationColumnStats(
            target_id=target_id,
            sampled_at=stamp,
            extended_sampled_at=stamp if has_extended else None,
            index_oid=s.index_oid or None,
            database=s.database,
            schema=s.schema,
            relation=s.relation,
            via_helper=s.via_helper,
            columns_truncated=truncated,
            extended_statistics=[
                {
                    "columns": list(stat.columns),
                    "inherited": stat.inherited,
                    "ndistinct": [
                        {"columns": list(item.columns), "count": item.count}
                        for item in stat.ndistinct
                    ],
                    "dependencies": [
                        {
                            "determinants": list(dep.determinants),
                            "dependent": dep.dependent,
                            "degree": dep.degree,
                        }
                        for dep in stat.dependencies
                    ],
                }
                for stat in (s.extended_statistics if has_extended else ())
            ],
            columns=[
                {
                    "name": c.name,
                    "inherited": c.inherited,
                    "null_frac": c.null_frac,
                    "avg_width": c.avg_width,
                    "n_distinct": c.n_distinct,
                    # correlation is NULL for types with no ordering, and
                    # 0 is a valid value, so presence rides on its own
                    # flag rather than a sentinel.
                    "correlation": c.correlation if c.has_correlation else None,
                }
                for c in s.columns[:MAX_COLUMNS_PER_RELATION]
            ],
        )
        if key not in by_key or by_key[key].sampled_at <= stamp:
            by_key[key] = row
        if has_extended and (key not in successful or successful[key].sampled_at <= stamp):
            successful[key] = row

    # Ingest holds the target lock. Compare each component with its own last
    # successful read so a delayed sample can fill a gap after a partial scan.
    stored = {
        (db, schema, name): (scalar_at, extended_at)
        for db, schema, name, scalar_at, extended_at in RelationColumnStats.objects.filter(
            target_id=target_id,
            database__in={db for db, _, _ in by_key},
            relation__in={name for _, _, name in by_key},
        ).values_list("database", "schema", "relation", "sampled_at", "extended_sampled_at")
    }
    groups: dict[tuple[str, ...], list[RelationColumnStats]] = {}
    for key, row in by_key.items():
        scalar_at, extended_at = stored.get(key, (None, None))
        fields: tuple[str, ...] = ()
        if scalar_at is None or scalar_at <= row.sampled_at:
            fields = ("sampled_at", "columns", "columns_truncated", "via_helper", "index_oid")
        extended = successful.get(key)
        if extended and (extended_at is None or extended_at <= extended.sampled_at):
            row.extended_statistics = extended.extended_statistics
            row.extended_sampled_at = extended.sampled_at
            fields += ("extended_statistics", "extended_sampled_at")
        if fields:
            groups.setdefault(fields, []).append(row)
    for fields, group in groups.items():
        RelationColumnStats.objects.bulk_create(
            group,
            update_conflicts=True,
            unique_fields=["target", "database", "schema", "relation"],
            update_fields=fields,
        )
    return sum(map(len, groups.values()))


def _adapt_table_sample(tbl: pgeye_pb2.TableSample) -> TableCounters:
    """Bridge the proto's *_unix_micros timestamp fields to the model-named
    datetime attributes the cursor-delta engine reads generically."""
    return TableCounters(
        sampled_at_unix_micros=tbl.sampled_at_unix_micros,
        source_epoch=tbl.source_epoch,
        database=tbl.database,
        schema=tbl.schema,
        relation=tbl.relation,
        parent_schema=tbl.parent_schema,
        parent_relation=tbl.parent_relation,
        seq_scan=tbl.seq_scan,
        seq_tup_read=tbl.seq_tup_read,
        idx_scan=tbl.idx_scan,
        idx_tup_fetch=tbl.idx_tup_fetch,
        n_tup_ins=tbl.n_tup_ins,
        n_tup_upd=tbl.n_tup_upd,
        n_tup_del=tbl.n_tup_del,
        n_tup_hot_upd=tbl.n_tup_hot_upd,
        vacuum_count=tbl.vacuum_count,
        autovacuum_count=tbl.autovacuum_count,
        analyze_count=tbl.analyze_count,
        autoanalyze_count=tbl.autoanalyze_count,
        n_live_tup=tbl.n_live_tup,
        n_dead_tup=tbl.n_dead_tup,
        n_mod_since_analyze=tbl.n_mod_since_analyze,
        last_vacuum=_ts(tbl.last_vacuum_unix_micros),
        last_autovacuum=_ts(tbl.last_autovacuum_unix_micros),
        last_analyze=_ts(tbl.last_analyze_unix_micros),
        last_autoanalyze=_ts(tbl.last_autoanalyze_unix_micros),
        frozen_xid_age=tbl.frozen_xid_age if tbl.HasField("frozen_xid_age") else None,
    )


type CursorSample = (
    StatementCounters
    | TableCounters
    | pgeye_pb2.IndexUsageSample
    | pgeye_pb2.TableIoSample
    | pgeye_pb2.RelationSizeSnapshot
    | pgeye_pb2.IndexSizeSnapshot
    | pgeye_pb2.IoSample
)
type IdentityKey = tuple[str | int, ...]
type IdentityRow = tuple[int, *tuple[str | int, ...]]
type Cursor = (
    IndexSizeCursor
    | IndexUsageCursor
    | IoCursor
    | RelationSizeCursor
    | StatementCursor
    | TableIoCursor
    | TableStatsCursor
)


class _CursorDeltaSpec(NamedTuple):
    identity_model: type[Model]
    cursor_model: type[Cursor]
    delta_model: type[Model] | None
    key_fields: tuple[str, ...]
    ancestry_fields: tuple[str, ...]
    counter_fields: tuple[str, ...]
    state_model: type[Model] | None = None
    state_fields: tuple[str, ...] = ()
    state_heartbeat: dt.timedelta | None = None
    reset_marker_field: str | None = None


_INDEX_USAGE_SPEC = _CursorDeltaSpec(
    identity_model=IndexIdentity,
    cursor_model=IndexUsageCursor,
    delta_model=IndexUsageDelta,
    key_fields=("database", "schema", "relation", "index_name"),
    ancestry_fields=("parent_schema", "parent_relation", "parent_index_name"),
    counter_fields=("idx_scan", "idx_tup_read", "idx_tup_fetch", "idx_blks_read", "idx_blks_hit"),
)

_TABLE_IO_SPEC = _CursorDeltaSpec(
    identity_model=RelationIdentity,
    cursor_model=TableIoCursor,
    delta_model=TableIoDelta,
    key_fields=("database", "schema", "relation"),
    ancestry_fields=("parent_schema", "parent_relation"),
    counter_fields=(
        "heap_blks_hit",
        "heap_blks_read",
        "idx_blks_hit",
        "idx_blks_read",
        "toast_blks_hit",
        "toast_blks_read",
        "tidx_blks_hit",
        "tidx_blks_read",
    ),
)

_TABLE_STATS_SPEC = _CursorDeltaSpec(
    identity_model=RelationIdentity,
    cursor_model=TableStatsCursor,
    delta_model=TableActivityDelta,
    key_fields=("database", "schema", "relation"),
    ancestry_fields=("parent_schema", "parent_relation"),
    counter_fields=(
        "seq_scan",
        "seq_tup_read",
        "idx_scan",
        "idx_tup_fetch",
        "n_tup_ins",
        "n_tup_upd",
        "n_tup_del",
        "n_tup_hot_upd",
        "vacuum_count",
        "autovacuum_count",
        "analyze_count",
        "autoanalyze_count",
    ),
    state_model=TableStateSample,
    state_fields=(
        "n_live_tup",
        "n_dead_tup",
        "n_mod_since_analyze",
        "last_vacuum",
        "last_autovacuum",
        "last_analyze",
        "last_autoanalyze",
    ),
    state_heartbeat=dt.timedelta(minutes=STATE_HEARTBEAT_MINUTES),
)

_PLANNER_SIZE_FIELDS = ("catalog_tuples", "catalog_pages", "all_visible_pages")

_RELATION_SIZE_SPEC = _CursorDeltaSpec(
    identity_model=RelationIdentity,
    cursor_model=RelationSizeCursor,
    delta_model=None,
    key_fields=("database", "schema", "relation"),
    ancestry_fields=("parent_schema", "parent_relation"),
    counter_fields=(),
    state_model=RelationSizeState,
    state_fields=("total_bytes", "heap_bytes", "toast_bytes", "indexes_bytes"),
    state_heartbeat=dt.timedelta(minutes=STATE_HEARTBEAT_MINUTES),
)

_INDEX_SIZE_SPEC = _CursorDeltaSpec(
    identity_model=IndexIdentity,
    cursor_model=IndexSizeCursor,
    delta_model=None,
    key_fields=("database", "schema", "relation", "index_name"),
    ancestry_fields=("parent_schema", "parent_relation", "parent_index_name"),
    counter_fields=(),
    state_model=IndexSizeState,
    state_fields=("size_bytes", "is_unique", "is_primary", "is_valid", "build_in_progress"),
    state_heartbeat=dt.timedelta(minutes=STATE_HEARTBEAT_MINUTES),
)

_STATEMENT_SPEC = _CursorDeltaSpec(
    identity_model=StatementIdentity,
    cursor_model=StatementCursor,
    delta_model=StatementDelta,
    key_fields=("fingerprint", "database", "username"),
    ancestry_fields=(),
    counter_fields=(
        "calls",
        "total_exec_time_ms",
        "total_plan_time_ms",
        "rows",
        "shared_blks_hit",
        "shared_blks_read",
        "shared_blks_dirtied",
        "shared_blks_written",
        "blk_read_time_ms",
        "blk_write_time_ms",
        "wal_records",
        "wal_fpi",
        "wal_bytes",
        "temp_blks_read",
        "temp_blks_written",
    ),
    reset_marker_field="stats_reset",
)

_IO_SPEC = _CursorDeltaSpec(
    identity_model=IoIdentity,
    cursor_model=IoCursor,
    delta_model=IoDelta,
    key_fields=("backend_type", "object", "context"),
    ancestry_fields=(),
    counter_fields=(
        "reads",
        "writes",
        "writebacks",
        "extends",
        "hits",
        "evictions",
        "reuses",
        "fsyncs",
        "read_time_ms",
        "write_time_ms",
        "writeback_time_ms",
        "extend_time_ms",
        "fsync_time_ms",
    ),
)


def _fetch_batch_identities(
    spec: _CursorDeltaSpec, target_id: str | UUID, keys: Iterable[IdentityKey]
) -> list[IdentityRow]:
    """Join on whole keys so a miss reads only identities present in this batch."""
    meta = spec.identity_model._meta
    concrete = {field.name: field for field in meta.concrete_fields}
    fields = [concrete[name] for name in spec.key_fields]
    columns = ", ".join(connection.ops.quote_name(field.column) for field in fields)
    types = [
        "text" if field.get_internal_type() == "CharField" else field.db_type(connection)
        for field in fields
    ]
    arrays = ", ".join(f"%s::{typ}[]" for typ in types)
    selected = ", ".join(
        "identity." + connection.ops.quote_name(concrete[name].column)
        for name in ("id", *spec.key_fields, *spec.ancestry_fields)
    )
    params = [list(values) for values in zip(*(key[1:] for key in keys), strict=True)]
    with connection.cursor() as cur:
        cur.execute(
            f"SELECT {selected} FROM {connection.ops.quote_name(meta.db_table)} identity "
            f"JOIN unnest({arrays}) AS batch({columns}) USING ({columns}) "
            "WHERE identity.target_id = %s",
            [*params, target_id],
        )
        return cur.fetchall()


def _resolve_identities(
    spec: _CursorDeltaSpec,
    target_id: str | UUID,
    samples: list[CursorSample],
    received_at: dt.datetime,
) -> dict[IdentityKey, int]:
    """Map every sample's name tuple to its identity id, creating dictionary
    rows for never-seen objects. Ancestry is stored latest-observed-wins."""
    tkey = str(target_id)
    wanted: dict[IdentityKey, CursorSample] = {}
    for d in samples:
        key = (tkey, *(getattr(d, f) for f in spec.key_fields))
        previous = wanted.get(key)
        if previous is None or d.sampled_at_unix_micros >= previous.sampled_at_unix_micros:
            wanted[key] = d

    nkey = len(spec.key_fields)
    stored = {
        (tkey, *row[1 : 1 + nkey]): row for row in _fetch_batch_identities(spec, target_id, wanted)
    }
    missing = wanted.keys() - stored.keys()
    if missing:
        spec.identity_model._default_manager.bulk_create(
            [
                spec.identity_model(
                    target_id=target_id,
                    **dict(zip(spec.key_fields, key[1:], strict=True)),
                    **{f: getattr(wanted[key], f) for f in spec.ancestry_fields},
                )
                for key in missing
            ],
            batch_size=1000,
            ignore_conflicts=True,
        )
        stored.update(
            ((tkey, *row[1 : 1 + nkey]), row)
            for row in _fetch_batch_identities(spec, target_id, missing)
        )

    for key, row in stored.items():
        iid = row[0]
        ancestry = tuple(row[1 + nkey :])
        shipped = tuple(getattr(wanted[key], f) for f in spec.ancestry_fields)
        if shipped != ancestry:
            at = _ts_required(wanted[key].sampled_at_unix_micros, received_at)
            newer = Q(size_cursor__last_sampled_at__gt=at)
            if spec.identity_model is IndexIdentity:
                newer |= Q(usage_cursor__last_sampled_at__gt=at)
            else:
                newer |= Q(io_cursor__last_sampled_at__gt=at) | Q(
                    stats_cursor__last_sampled_at__gt=at
                )
            spec.identity_model._default_manager.filter(pk=iid).exclude(newer).update(
                **dict(zip(spec.ancestry_fields, shipped, strict=True))
            )
    return {key: row[0] for key, row in stored.items()}


_MAX_DELTA_INTERVAL = dt.timedelta(minutes=30)


def _identity_ranges(sorted_ids: list[int]) -> Int8Multirange:
    """Collapse consecutive dictionary IDs before sending the ranges to PostgreSQL."""
    ranges = []
    for _, group in groupby(enumerate(sorted_ids), key=lambda item: item[1] - item[0]):
        ids = (item[1] for item in group)
        first = next(ids)
        ranges.append(Range(first, max(ids, default=first) + 1))
    return Int8Multirange(ranges)


def _persist_cursor_deltas(
    spec: _CursorDeltaSpec,
    target_id: str | UUID,
    samples: Iterable[CursorSample],
    received_at: dt.datetime,
) -> None:
    """Persist nonzero increments after the cursor for each series. The scan writer lock
    serializes updates for a target. Lock cursor rows in identity order and skip samples
    already covered.
    """
    samples = list(samples)
    if not samples:
        return

    resolved = _resolve_identities(spec, target_id, samples, received_at)
    tkey = str(target_id)
    by_id: dict[int, CursorSample] = {}
    stamps: dict[int, dt.datetime] = {}
    for d in samples:
        names = tuple(getattr(d, f) for f in spec.key_fields)
        iid = resolved.get((tkey, *names))
        if iid is None:
            continue
        at = _ts_required(d.sampled_at_unix_micros, received_at)
        prev = stamps.get(iid)
        if prev is None or at > prev:
            by_id[iid] = d
            stamps[iid] = at

    if not by_id:
        return
    ids = sorted(by_id)
    cursors = {
        c.pk: c
        for c in spec.cursor_model.objects.select_for_update()
        .filter(identity_id__in=ids)
        .order_by("identity_id")
    }
    events: list[Annotation] = []
    marker_changes: dict[dt.datetime, MarkerChange] = {}
    idle_ids = defaultdict(list)
    new_deltas: list[Model] = []
    new_states: list[Model] = []
    new_cursors: list[Cursor] = []
    changed_cursors: list[Cursor] = []
    for iid in ids:
        d = by_id[iid]
        at = stamps[iid]
        vals = tuple(getattr(d, f) for f in spec.counter_fields)
        svals = tuple(
            None
            if isinstance(d, pgeye_pb2.IndexSizeSnapshot)
            and f == "build_in_progress"
            and not d.HasField(f)
            else getattr(d, f)
            for f in spec.state_fields
        )
        marker = getattr(d, spec.reset_marker_field) if spec.reset_marker_field else None
        cur = cursors.get(iid)
        if cur is None:
            last_at, last_vals = at, vals
            last_marker = marker
            cur = spec.cursor_model(identity_id=iid)
            fresh = True
        else:
            if at <= cur.last_sampled_at:
                continue
            last_at = cur.last_sampled_at
            last_vals = tuple(getattr(cur, f) for f in spec.counter_fields)
            last_marker = getattr(cur, spec.reset_marker_field) if spec.reset_marker_field else None
            fresh = False

        epoch = (
            None
            if isinstance(d, (pgeye_pb2.IndexSizeSnapshot, pgeye_pb2.RelationSizeSnapshot))
            else (d.source_epoch or None)
        )
        if (
            fresh
            and isinstance(d, StatementCounters)
            and isinstance(cur, StatementCursor)
            and d.counters_since is not None
        ):
            if dt.timedelta(0) < at - d.counters_since <= _MAX_DELTA_INTERVAL:
                last_at, last_vals = d.counters_since, (0,) * len(vals)
                cur.source_epoch = epoch
        reset = False
        if (
            spec.delta_model is not None
            and isinstance(
                cur, (TableStatsCursor, TableIoCursor, StatementCursor, IoCursor, IndexUsageCursor)
            )
            and last_at < at
        ):
            change = marker_change(marker, last_marker, last_at, at) if marker is not None else None
            reset = (
                at - last_at > _MAX_DELTA_INTERVAL
                or epoch != cur.source_epoch
                or vals[0] < last_vals[0]
                or change is not None
            )
            if (
                change is not None
                and change.confirmed
                and not fresh
                and isinstance(d, StatementCounters)
            ):
                marker_changes.setdefault(change.reported, change)
            diffs = tuple(
                0 if reset else max(v - lv, 0) for v, lv in zip(vals, last_vals, strict=True)
            )
            if any(diffs):
                new_deltas.append(
                    spec.delta_model(
                        target_id=target_id,
                        identity_id=iid,
                        sampled_at=at,
                        interval_start=last_at,
                        **dict(zip(spec.counter_fields, diffs, strict=True)),
                    )
                )
            elif not reset and vals == last_vals and spec in (_STATEMENT_SPEC, _TABLE_STATS_SPEC):
                idle_ids[at].append(iid)

        if not fresh and isinstance(d, TableCounters) and isinstance(cur, TableStatsCursor):
            events.extend(analyze_changes(target_id, d, cur, at))

        if isinstance(cur, IndexUsageCursor):
            if reset or at - last_at > dt.timedelta(minutes=2 * STATE_HEARTBEAT_MINUTES):
                cur.observed_since = at
            elif cur.observed_since is None:
                cur.observed_since = last_at

        if spec.state_model is not None and isinstance(
            cur, (TableStatsCursor, RelationSizeCursor, IndexSizeCursor)
        ):
            if fresh:
                due = True
            else:
                prev_svals = tuple(getattr(cur, f) for f in spec.state_fields)
                due = (
                    svals != prev_svals
                    or cur.last_state_at is None
                    or (
                        spec.state_heartbeat is not None
                        and at - cur.last_state_at >= spec.state_heartbeat
                    )
                )
            if due:
                new_states.append(
                    spec.state_model(
                        target_id=target_id,
                        identity_id=iid,
                        sampled_at=at,
                        **dict(zip(spec.state_fields, svals, strict=True)),
                    )
                )
                cur.last_state_at = at
            for f, v in zip(spec.state_fields, svals, strict=True):
                setattr(cur, f, v)

        if isinstance(
            cur, (TableIoCursor, TableStatsCursor, IoCursor, StatementCursor, IndexUsageCursor)
        ):
            cur.source_epoch = epoch
        if isinstance(cur, TableStatsCursor) and isinstance(d, TableCounters):
            cur.frozen_xid_age = d.frozen_xid_age
        if isinstance(cur, IndexSizeCursor) and isinstance(d, pgeye_pb2.IndexSizeSnapshot):
            cur.index_oid = d.index_oid or None
        if isinstance(cur, RelationSizeCursor) and isinstance(d, pgeye_pb2.RelationSizeSnapshot):
            for field in _PLANNER_SIZE_FIELDS:
                setattr(cur, field, getattr(d, field) if d.HasField(field) else None)
        cur.last_sampled_at = at
        for f, v in zip(spec.counter_fields, vals, strict=True):
            setattr(cur, f, v)
        if spec.reset_marker_field and marker is not None:
            setattr(cur, spec.reset_marker_field, marker)
        (new_cursors if fresh else changed_cursors).append(cur)

    for change in marker_changes.values():
        change.publish(target_id)
    Annotation.objects.bulk_create(events, batch_size=1000, ignore_conflicts=True)

    if idle_ids:
        source = "statements" if spec is _STATEMENT_SPEC else "tables"
        IdleCounterSample.objects.bulk_create(
            [
                IdleCounterSample(
                    target_id=target_id,
                    source=source,
                    sampled_at=at,
                    identities=_identity_ranges(id_list),
                )
                for at, id_list in idle_ids.items()
            ]
        )

    if spec.delta_model is not None:
        spec.delta_model._default_manager.bulk_create(
            new_deltas, batch_size=2000, ignore_conflicts=True
        )
    if spec.state_model is not None:
        spec.state_model._default_manager.bulk_create(
            new_states, batch_size=2000, ignore_conflicts=True
        )

    cursor_fields = ["last_sampled_at", *spec.counter_fields]
    if spec.counter_fields:
        cursor_fields.append("source_epoch")
    if spec is _INDEX_SIZE_SPEC:
        cursor_fields.append("index_oid")
    if spec is _RELATION_SIZE_SPEC:
        cursor_fields.extend(_PLANNER_SIZE_FIELDS)
    if spec is _TABLE_STATS_SPEC:
        cursor_fields.append("frozen_xid_age")
    if spec is _INDEX_USAGE_SPEC:
        cursor_fields.append("observed_since")
    if spec.state_model is not None:
        cursor_fields += ["last_state_at", *spec.state_fields]
    if spec.reset_marker_field:
        cursor_fields.append(spec.reset_marker_field)
    cursor_model: type[Model] = spec.cursor_model
    cursor_model._default_manager.bulk_create(
        new_cursors + changed_cursors,
        batch_size=2000,
        update_conflicts=True,
        unique_fields=["identity"],
        update_fields=cursor_fields,
    )


def _persist_index_usage(
    target_id: str | UUID, samples: Iterable[pgeye_pb2.IndexUsageSample], received_at: dt.datetime
) -> None:
    _persist_cursor_deltas(_INDEX_USAGE_SPEC, target_id, samples, received_at)


def _persist_table_io(
    target_id: str | UUID, samples: Iterable[pgeye_pb2.TableIoSample], received_at: dt.datetime
) -> None:
    _persist_cursor_deltas(_TABLE_IO_SPEC, target_id, samples, received_at)


def _persist_table_stats(
    target_id: str | UUID, samples: Iterable[pgeye_pb2.TableSample], received_at: dt.datetime
) -> None:
    """Normalize table counters before applying the cursor delta algorithm."""
    adapted = [_adapt_table_sample(t) for t in samples]
    _persist_cursor_deltas(_TABLE_STATS_SPEC, target_id, adapted, received_at)


def _persist_relation_sizes(
    target_id: str | UUID,
    samples: Iterable[pgeye_pb2.RelationSizeSnapshot],
    received_at: dt.datetime,
) -> None:
    _persist_cursor_deltas(_RELATION_SIZE_SPEC, target_id, samples, received_at)


def _persist_index_sizes(
    target_id: str | UUID, samples: Iterable[pgeye_pb2.IndexSizeSnapshot], received_at: dt.datetime
) -> None:
    _persist_cursor_deltas(_INDEX_SIZE_SPEC, target_id, samples, received_at)


def _persist_statements(
    target_id: str | UUID, samples: Iterable[pgeye_pb2.StatementSample], received_at: dt.datetime
) -> None:
    """Normalize statement counters before applying the cursor delta algorithm."""
    adapted = [_adapt_statement_sample(s) for s in samples]
    _persist_cursor_deltas(_STATEMENT_SPEC, target_id, adapted, received_at)


def _persist_io(
    target_id: str | UUID, samples: Iterable[pgeye_pb2.IoSample], received_at: dt.datetime
) -> None:
    _persist_cursor_deltas(_IO_SPEC, target_id, samples, received_at)


def _replace_publications(
    target_id: str | UUID,
    envelope: pgeye_pb2.IngestEnvelope,
    received_at: dt.datetime,
    accepted: dict[str, dt.datetime],
) -> None:
    """Replace each observed database catalog once. The caller shares accepted timestamps
    across parts of one scan so the remaining rows can be appended. An explicit empty
    read deletes the rows and leaves its watermark."""
    observed: dict[str, dt.datetime] = {}
    inconsistent = set()
    invalid = 0
    empty = (r for r in envelope.empty_reads if r.source == "publications")
    for sample in chain(envelope.publications, empty):
        database = sample.database
        if not valid_publication_database(database):
            invalid += 1
            continue
        at = _ts_required(sample.sampled_at_unix_micros, received_at)
        previous = observed.get(database, accepted.get(database))
        if previous is not None and at != previous:
            inconsistent.add(database)
        observed[database] = max(at, observed.get(database, at))
    if invalid:
        log.warning("Skipped %d publication observations with an invalid database", invalid)
    if inconsistent:
        log.warning(
            "Mixed publication timestamps for %d databases; using latest", len(inconsistent)
        )

    replace = {db: at for db, at in observed.items() if accepted.get(db) != at}
    if replace:
        previous_reads = CollectorRead.objects.filter(
            target_id=target_id, source="publications", database__in=list(replace)
        ).values_list("database", "sampled_at")
        for db, at in previous_reads:
            if replace[db] <= at:
                del replace[db]
        catalog = PublicationSnapshot.objects.filter(target_id=target_id)
        previous_rows = (
            catalog.filter(database__in=list(replace))
            .values("database")
            .annotate(latest=Max("sampled_at"))
            .values_list("database", "latest")
        )
        delete = []
        for db, at in previous_rows:
            if replace[db] <= at:
                del replace[db]
            else:
                delete.append(db)
        if delete:
            catalog.filter(database__in=delete).delete()
        accepted.update(replace)

    rows = [
        PublicationSnapshot(
            target_id=target_id,
            sampled_at=accepted[p.database],
            database=p.database,
            pubname=p.pubname,
            pubowner=p.pubowner,
            puballtables=p.puballtables,
            pubinsert=p.pubinsert,
            pubupdate=p.pubupdate,
            pubdelete=p.pubdelete,
            pubtruncate=p.pubtruncate,
            pubviaroot=p.pubviaroot,
            tables=[{"schema_name": t.schema_name, "relation": t.relation} for t in p.tables],
        )
        for p in envelope.publications
        if accepted.get(p.database) == _ts_required(p.sampled_at_unix_micros, received_at)
    ]
    PublicationSnapshot.objects.bulk_create(rows, batch_size=200)


def _logical_decoding_rows(
    target_id: str | UUID,
    samples: Iterable[pgeye_pb2.LogicalDecodingSample],
    received_at: dt.datetime,
) -> list[LogicalDecodingSample]:
    """Convert logical decoding counters and their source timestamps."""
    return [
        LogicalDecodingSample(
            target_id=target_id,
            source_epoch=s.source_epoch or None,
            sampled_at=_ts_required(s.sampled_at_unix_micros, received_at),
            slot_name=s.slot_name,
            spill_txns=s.spill_txns,
            spill_count=s.spill_count,
            spill_bytes=s.spill_bytes,
            stream_txns=s.stream_txns,
            stream_count=s.stream_count,
            stream_bytes=s.stream_bytes,
            total_txns=s.total_txns,
            total_bytes=s.total_bytes,
            stats_reset=_ts(s.stats_reset_unix_micros),
        )
        for s in samples
    ]


def _replication_slot_rows(
    target_id: str | UUID,
    samples: Iterable[pgeye_pb2.ReplicationSlotSample],
    received_at: dt.datetime,
) -> list[ReplicationSlotSample]:
    """Convert slot state and optional WAL measurements for storage."""
    return [
        ReplicationSlotSample(
            target_id=target_id,
            sampled_at=_ts_required(s.sampled_at_unix_micros, received_at),
            slot_name=s.slot_name,
            slot_type=display_label(ReplicationSlotSample, "slot_type", s.slot_type),
            database=s.database,
            active=s.active,
            wal_status=display_label(ReplicationSlotSample, "wal_status", s.wal_status),
            retained_wal_bytes=s.retained_wal_bytes,
            safe_wal_size_bytes=s.safe_wal_size_bytes
            if s.HasField("safe_wal_size_bytes")
            else None,
            invalidation_reason=display_label(
                ReplicationSlotSample, "invalidation_reason", s.invalidation_reason
            ),
            restart_lsn=s.restart_lsn,
            confirmed_flush_lsn=s.confirmed_flush_lsn,
            conflicting=s.conflicting,
            failover=s.failover,
        )
        for s in samples
    ]


def _upsert_extensions(
    target_id: str | UUID,
    rows: list[pgeye_pb2.ExtensionRow],
    sampled_at: dt.datetime,
) -> int:
    """Replace the single ServerExtensionsSnapshot row for this target with
    the latest aggregated list of (database, extension) pairs. Returns the
    count persisted (for the ingest log line). Empty ``rows`` is a no-op so
    we don't clobber a previous cycle's result with nothing on a cycle
    where the agent didn't refresh extensions."""
    if (
        not rows
        or ServerExtensionsSnapshot.objects.filter(
            target_id=target_id, sampled_at__gt=sampled_at
        ).exists()
    ):
        return 0
    payload = [
        {
            "database": r.database,
            "name": r.name,
            "schema": r.schema,
            "version": r.version,
            "description": r.description,
        }
        for r in rows
    ]
    ServerExtensionsSnapshot.objects.update_or_create(
        target_id=target_id,
        defaults={"sampled_at": sampled_at, "extensions": payload},
    )
    return len(payload)


def _xmin_horizon_rows(
    target_id: str | UUID,
    sample: pgeye_pb2.XminHorizonSample | None,
    received_at: dt.datetime,
) -> list[XminHorizonSample]:
    """Skip absent horizon samples and preserve the reported holder identities."""
    if sample is None or sample.sampled_at_unix_micros == 0:
        return []
    return [
        XminHorizonSample(
            target_id=target_id,
            sampled_at=_ts_required(sample.sampled_at_unix_micros, received_at),
            oldest_xmin_age=sample.oldest_xmin_age,
            oldest_xmin_source=display_label(
                XminHorizonSample, "oldest_xmin_source", sample.oldest_xmin_source
            ),
            oldest_xmin_holder=display_label(
                XminHorizonSample, "oldest_xmin_holder", sample.oldest_xmin_holder
            ),
            backend_xmin_age=sample.backend_xmin_age,
            replication_slot_xmin_age=sample.replication_slot_xmin_age,
            prepared_xact_xmin_age=sample.prepared_xact_xmin_age,
        )
    ]


def _archiver_rows(
    target_id: str | UUID, sample: pgeye_pb2.ArchiverSample | None, received_at: dt.datetime
) -> list[ArchiverSample]:
    """Skip an absent archive sample before interpreting its timestamps."""
    if sample is None or sample.sampled_at_unix_micros == 0:
        return []
    return [
        ArchiverSample(
            target_id=target_id,
            sampled_at=_ts_required(sample.sampled_at_unix_micros, received_at),
            source_epoch=sample.source_epoch or None,
            archived_count=sample.archived_count,
            failed_count=sample.failed_count,
            last_archived_wal=sample.last_archived_wal,
            last_archived_time=_ts(sample.last_archived_time_unix_micros),
            last_failed_wal=sample.last_failed_wal,
            last_failed_time=_ts(sample.last_failed_time_unix_micros),
            stats_reset=_ts(sample.stats_reset_unix_micros),
        )
    ]


def _vacuum_progress_rows(
    target_id: str | UUID,
    samples: Iterable[pgeye_pb2.VacuumProgressSample],
    received_at: dt.datetime,
) -> list[VacuumProgressSample]:
    """Preserve backend and query start times so successive vacuum runs have distinct identities."""
    return [
        VacuumProgressSample(
            query_start=_ts(s.query_start_unix_micros),
            target_id=target_id,
            sampled_at=_ts_required(s.sampled_at_unix_micros, received_at),
            pid=s.pid,
            backend_start=_ts(s.backend_start_unix_micros),
            database=s.database,
            schema=s.schema,
            relation=s.relation,
            parent_schema=s.parent_schema,
            parent_relation=s.parent_relation,
            phase=display_label(VacuumProgressSample, "phase", s.phase),
            heap_blks_total=s.heap_blks_total,
            heap_blks_scanned=s.heap_blks_scanned,
            heap_blks_vacuumed=s.heap_blks_vacuumed,
            index_vacuum_count=s.index_vacuum_count,
            max_dead_tuples=s.max_dead_tuples,
            num_dead_tuples=s.num_dead_tuples,
        )
        for s in samples
    ]


def _bgwriter_rows(
    target_id: str | UUID, deltas: Iterable[pgeye_pb2.BgwriterSample], received_at: dt.datetime
) -> list[BgwriterSample]:
    """Convert background writer samples and preserve their counter epoch."""
    return [
        BgwriterSample(
            target_id=target_id,
            source_epoch=d.source_epoch or None,
            sampled_at=_ts_required(d.sampled_at_unix_micros, received_at),
            stats_reset=_ts(d.stats_reset_unix_micros),
            checkpoints_timed=d.checkpoints_timed,
            checkpoints_req=d.checkpoints_req,
            checkpoint_write_time_ms=d.checkpoint_write_time_ms,
            checkpoint_sync_time_ms=d.checkpoint_sync_time_ms,
            buffers_checkpoint=d.buffers_checkpoint,
            buffers_clean=d.buffers_clean,
            maxwritten_clean=d.maxwritten_clean,
            buffers_backend=d.buffers_backend,
            buffers_backend_fsync=d.buffers_backend_fsync,
            buffers_alloc=d.buffers_alloc,
        )
        for d in deltas
    ]


def _replication_rows(
    target_id: str | UUID, samples: Iterable[pgeye_pb2.ReplicationSample], received_at: dt.datetime
) -> list[ReplicationSample]:
    """Convert replica measurements and their optional lag fields."""
    return [
        ReplicationSample(
            target_id=target_id,
            sampled_at=_ts_required(s.sampled_at_unix_micros, received_at),
            pid=s.pid,
            usename=s.usename,
            application_name=display_label(
                ReplicationSample, "application_name", s.application_name
            ),
            client_addr=display_label(ReplicationSample, "client_addr", s.client_addr),
            state=display_label(ReplicationSample, "state", s.state),
            sync_state=display_label(ReplicationSample, "sync_state", s.sync_state),
            write_lag_bytes=s.write_lag_bytes,
            flush_lag_bytes=s.flush_lag_bytes,
            replay_lag_bytes=s.replay_lag_bytes,
            write_lag_ms=s.write_lag_ms,
            flush_lag_ms=s.flush_lag_ms,
            replay_lag_ms=s.replay_lag_ms,
            sent_lsn=s.sent_lsn,
            write_lsn=s.write_lsn,
            flush_lsn=s.flush_lsn,
            replay_lsn=s.replay_lsn,
            slot_name=s.slot_name,
            logical_sender=s.logical_sender if s.HasField("logical_sender") else None,
        )
        for s in samples
    ]


def _backend_activity_rows(
    target_id: str | UUID,
    batches: Iterable[pgeye_pb2.BackendActivityBatch],
    received_at: dt.datetime,
) -> list[BackendActivitySample]:
    """Flatten per-snapshot backend batches while preserving each observation time."""
    out: list[BackendActivitySample] = []
    for batch in batches:
        sampled_at = _ts_required(batch.sampled_at_unix_micros, received_at)
        for b in batch.backends:
            out.append(
                BackendActivitySample(
                    target_id=target_id,
                    sampled_at=sampled_at,
                    pid=b.pid,
                    database=b.database,
                    username=b.username,
                    application_name=display_label(
                        BackendActivitySample, "application_name", b.application_name
                    ),
                    client_addr=display_label(BackendActivitySample, "client_addr", b.client_addr),
                    backend_type=display_label(
                        BackendActivitySample, "backend_type", b.backend_type
                    ),
                    state=display_label(BackendActivitySample, "state", b.state),
                    wait_event_type=display_label(
                        BackendActivitySample, "wait_event_type", b.wait_event_type
                    ),
                    wait_event=display_label(BackendActivitySample, "wait_event", b.wait_event),
                    fingerprint=_u64_to_i64(b.fingerprint),
                    backend_start=_ts(b.backend_start_unix_micros),
                    xact_start=_ts(b.xact_start_unix_micros),
                    query_start=_ts(b.query_start_unix_micros),
                    state_change=_ts(b.state_change_unix_micros),
                    backend_xid=b.backend_xid,
                    backend_xmin=b.backend_xmin,
                    blocking_pids=list(b.blocking_pids),
                )
            )
    return out


MAX_LOCK_ENTRIES_PER_SNAPSHOT = 200


def _lock_rows(
    target_id: str | UUID, snapshots: Iterable[pgeye_pb2.LockSnapshot], received_at: dt.datetime
) -> list[LockSnapshot]:
    """Limit stored lock entries and record how many entries the snapshot omitted."""
    rows: list[LockSnapshot] = []
    for s in snapshots:
        all_entries = list(s.entries)
        truncated = max(0, len(all_entries) - MAX_LOCK_ENTRIES_PER_SNAPSHOT)
        if truncated:
            log.warning(
                "lock snapshot truncated: kept %d of %d entries",
                MAX_LOCK_ENTRIES_PER_SNAPSHOT,
                len(all_entries),
            )
        rows.append(
            LockSnapshot(
                target_id=target_id,
                sampled_at=_ts_required(s.sampled_at_unix_micros, received_at),
                entries_truncated=truncated,
                entries=[
                    {
                        "pid": e.pid,
                        "locktype": e.locktype,
                        "database": e.database,
                        "schema": e.schema,
                        "relation": e.relation,
                        "mode": e.mode,
                        "granted": e.granted,
                        "virtual_transaction": e.virtual_transaction,
                        "wait_event_type": e.wait_event_type,
                        "wait_event": e.wait_event,
                        "blocking_pids": list(e.blocking_pids),
                    }
                    for e in all_entries[:MAX_LOCK_ENTRIES_PER_SNAPSHOT]
                ],
            )
        )
    return rows


def _hypertable_rows(
    target_id: str | UUID, samples: Iterable[pgeye_pb2.HypertableSnapshot], received_at: dt.datetime
) -> list[HypertableSnapshot]:
    """Convert hypertable measurements and chunk counts for storage."""
    return [
        HypertableSnapshot(
            target_id=target_id,
            sampled_at=_ts_required(s.sampled_at_unix_micros, received_at),
            database=s.database,
            schema=s.schema,
            hypertable=s.hypertable,
            num_dimensions=s.num_dimensions,
            num_chunks=s.num_chunks,
            table_bytes=s.table_bytes,
            index_bytes=s.index_bytes,
            toast_bytes=s.toast_bytes,
            total_bytes=s.total_bytes,
            compression_enabled=s.compression_enabled,
            num_compressed_chunks=s.num_compressed_chunks,
            before_compression_total_bytes=s.before_compression_total_bytes,
            after_compression_total_bytes=s.after_compression_total_bytes,
            oldest_chunk_start_unix_micros=s.oldest_chunk_start_unix_micros,
            newest_chunk_end_unix_micros=s.newest_chunk_end_unix_micros,
        )
        for s in samples
    ]


def _timescale_job_rows(
    target_id: str | UUID, samples: Iterable[pgeye_pb2.TimescaleJobStat], received_at: dt.datetime
) -> list[TimescaleJobStat]:
    """Convert scheduler job state and execution timestamps for storage."""
    return [
        TimescaleJobStat(
            target_id=target_id,
            sampled_at=_ts_required(s.sampled_at_unix_micros, received_at),
            database=s.database,
            job_id=s.job_id,
            application_name=display_label(
                TimescaleJobStat, "application_name", s.application_name
            ),
            proc_schema=s.proc_schema,
            proc_name=s.proc_name,
            hypertable_schema=s.hypertable_schema,
            hypertable_name=s.hypertable_name,
            scheduled=s.scheduled,
            schedule_interval=display_label(
                TimescaleJobStat, "schedule_interval", s.schedule_interval
            ),
            last_run_started=_ts(s.last_run_started_unix_micros),
            last_run_finished=_ts(s.last_run_finished_unix_micros),
            last_run_status=display_label(TimescaleJobStat, "last_run_status", s.last_run_status),
            last_run_error_message=s.last_run_error_message,
            total_runs=s.total_runs,
            total_successes=s.total_successes,
            total_failures=s.total_failures,
            next_start=_ts(s.next_start_unix_micros),
        )
        for s in samples
    ]


def _cagg_rows(
    target_id: str | UUID,
    samples: Iterable[pgeye_pb2.ContinuousAggregateSnapshot],
    received_at: dt.datetime,
) -> list[ContinuousAggregateSnapshot]:
    """Convert continuous aggregate metadata and timestamps for storage."""
    return [
        ContinuousAggregateSnapshot(
            target_id=target_id,
            sampled_at=_ts_required(s.sampled_at_unix_micros, received_at),
            database=s.database,
            view_schema=s.view_schema,
            view_name=s.view_name,
            materialization_hypertable_schema=s.materialization_hypertable_schema,
            materialization_hypertable_name=s.materialization_hypertable_name,
            materialized_only=s.materialized_only,
            finalized=s.finalized,
            compression_enabled=s.compression_enabled,
            refresh_lag_micros=s.refresh_lag_micros,
        )
        for s in samples
    ]


@job(queue="ingest", limits=[Limit(type_=Limit.Type.TIME, value=600)])
def process_ingest_batch(target_id: str, sequence: int, agent_id: str | None = None) -> None:
    """Claim a ready scan by its first sequence. Publish the telemetry, collector
    watermarks and processed statuses together under the per-target scan writer lock."""
    _process_ingest_batch_sync(target_id, sequence, agent_id)


def _scan_batches(batch: IngestBatch) -> QuerySet[IngestBatch]:
    """Select the complete sequence range for a scan, or the single legacy batch."""
    if batch.scan_start is None:
        return IngestBatch.objects.filter(pk=batch.pk)
    return IngestBatch.objects.filter(
        target_id=batch.target_id,
        agent_id=batch.agent_id,
        scan_start=batch.scan_start,
        scan_parts=batch.scan_parts,
        sequence__range=(batch.scan_start, batch.scan_start + batch.scan_parts - 1),
    )


def _correct_sample_clock(envelope: pgeye_pb2.IngestEnvelope, offset: int) -> None:
    """Shift agent observation times together. Source event times come from PostgreSQL."""

    def shift(
        message: pgeye_pb2.IngestEnvelope | pgeye_pb2.PublicationSnapshot, field: str
    ) -> None:
        """Apply the clock offset to a populated field and clear timestamps outside the signed
        range.
        """
        value = getattr(message, field)
        if value:
            corrected = value + offset
            setattr(message, field, corrected if 0 < corrected < 2**63 else 0)

    shift(envelope, "sent_at_unix_micros")
    for field, value in envelope.ListFields():
        if field.message_type and "sampled_at_unix_micros" in field.message_type.fields_by_name:
            for row in value if field.is_repeated else (value,):
                shift(row, "sampled_at_unix_micros")
                if field.name == "statements":
                    shift(row, "counters_since_unix_micros")


def _persist_scan(
    target_id: str | UUID, group: QuerySet[IngestBatch], first: int, count: int
) -> None:
    """Read scan parts in sequence and publish them with a common clock correction.

    :raises ValueError: If a part is missing or reports inconsistent scan headers.
    """
    first_clock = (
        group.order_by("received_at", "sequence")
        .values_list("received_at", "clock_offset_micros")
        .first()
        if count > 1
        else None
    )
    server_info = {}
    extensions = []
    extensions_at = None
    publication_times = {}
    vacuums = VacuumObservations()
    seen = 0
    for sequence, payload, received_at, offset in (
        group.order_by("sequence")
        .values_list("sequence", "payload", "received_at", "clock_offset_micros")
        .iterator(chunk_size=1)
    ):
        if sequence != first + seen:
            raise ValueError("Missing sequence in staged scan")
        envelope = pgeye_pb2.IngestEnvelope.FromString(bytes(payload))
        if first_clock:
            received_at, offset = first_clock
        if offset:
            _correct_sample_clock(envelope, offset)
        if count > 1:
            if envelope.scan_part_index != seen or envelope.scan_part_count != count:
                raise ValueError("Inconsistent staged scan headers")
            if envelope.extensions:
                extensions.extend(envelope.extensions)
                extensions_at = _ts_required(envelope.sent_at_unix_micros, received_at)
            envelope.ClearField("extensions")
        _persist_envelope(
            target_id,
            envelope,
            received_at,
            server_info=server_info,
            publication_times=publication_times,
            vacuum_scan=vacuums,
        )
        seen += 1
    if seen != count:
        raise ValueError("Incomplete staged scan")
    vacuums.publish(target_id)
    if extensions_at is not None:
        _upsert_extensions(target_id, extensions, extensions_at)
    if server_info:
        Target.objects.filter(pk=target_id).update(**server_info)


def _process_ingest_batch_sync(target_id: str, sequence: int, agent_id: str | None) -> None:
    """Count attempts before locking the scan so interrupted jobs reach the retry limit."""
    now = timezone.now()
    with transaction.atomic():
        claimed = (
            _retryable_batches(now)
            .select_for_update()
            .filter(target_id=target_id, agent_id=agent_id, sequence=sequence)
            .only(
                "attempts", "next_attempt_at", "scan_start", "scan_parts", "target_id", "agent_id"
            )
            .first()
        )
        if claimed is None:
            return
        claimed.attempts += 1
        claimed.next_attempt_at = (
            now + dt.timedelta(minutes=_RETRY_DELAYS_MINUTES[claimed.attempts - 1])
            if claimed.attempts < _MAX_INGEST_ATTEMPTS
            else None
        )
        group = _scan_batches(claimed)
        group.update(
            attempts=claimed.attempts, next_attempt_at=claimed.next_attempt_at, last_attempt_at=now
        )
    try:
        with transaction.atomic():
            with connection.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout = '120s'")
                cur.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    [f"ingest-scan:{target_id}"],
                )
                cur.execute(
                    "SELECT id FROM targets_target WHERE id = %s AND deleted_at IS NULL "
                    "FOR KEY SHARE",
                    [target_id],
                )
                if cur.fetchone() is None:
                    return
            if (
                not group.select_for_update()
                .filter(
                    pk=claimed.pk,
                    attempts=claimed.attempts,
                    status__in=(IngestBatch.Status.PENDING, IngestBatch.Status.FAILED),
                )
                .exists()
            ):
                return
            _persist_scan(target_id, group, sequence, claimed.scan_parts)
            group.update(
                status=IngestBatch.Status.PROCESSED,
                processed_at=timezone.now(),
                next_attempt_at=None,
                error="",
            )
            log.info(
                "Ingested scan: target=%s seq=%d parts=%d", target_id, sequence, claimed.scan_parts
            )
    except Exception as exc:
        log.exception("Ingest batch failed: target=%s seq=%s", target_id, sequence)
        # attempts was already counted at claim; just record the failure so the
        # reconciler can retry a transient error until the cap.
        group.filter(attempts=claimed.attempts).exclude(status=IngestBatch.Status.PROCESSED).update(
            status=IngestBatch.Status.FAILED,
            error=str(exc)[:2000],
        )
        raise


def _persist_envelope(
    target_id: str | UUID,
    envelope: pgeye_pb2.IngestEnvelope,
    received_at: dt.datetime,
    *,
    server_info: dict[str, object] | None = None,
    publication_times: dict[str, dt.datetime] | None = None,
    vacuum_scan: VacuumObservations | None = None,
) -> int:
    """Persist snapshots and target metadata in one savepoint so the caller can record a failed
    batch after the writes roll back.
    """
    with transaction.atomic():
        _replace_publications(
            target_id,
            envelope,
            received_at,
            publication_times if publication_times is not None else {},
        )
        vacuums = vacuum_scan if vacuum_scan is not None else VacuumObservations()
        vacuum_rows = _vacuum_progress_rows(target_id, envelope.vacuum_progress, received_at)
        vacuums.collect(
            target_id,
            vacuum_rows,
            (
                (r.database, _ts_required(r.sampled_at_unix_micros, received_at))
                for r in envelope.empty_reads
                if r.source == "vacuum_progress"
            ),
        )
        record_reads(target_id, envelope, received_at, _ts_required)
        sealed_at = _ts_required(envelope.sent_at_unix_micros, received_at)
        if (
            envelope.HasField("server_info")
            and not CollectorRead.objects.filter(
                target_id=target_id, source="server_info", database="", sampled_at__gt=sealed_at
            ).exists()
        ):
            si = envelope.server_info
            metadata = dict(
                server_version=display_label(Target, "server_version", si.server_version),
                server_version_num=si.server_version_num or None,
                hostname_hint=display_label(Target, "hostname_hint", si.hostname_hint),
                server_info={
                    "all_session_stats_visible": (
                        si.all_session_stats_visible
                        if si.HasField("all_session_stats_visible")
                        else None
                    ),
                    "refreshes_catalogs": si.refreshes_catalogs,
                    "pg_stat_statements_present": si.pg_stat_statements_present,
                    "track_io_timing": si.track_io_timing,
                    "log_min_duration_statement_ms": si.log_min_duration_statement_ms,
                    "primary_or_replica": si.primary_or_replica,
                    "postgres_uptime_seconds": si.postgres_uptime_seconds,
                },
            )

            if server_info is None:
                Target.objects.filter(pk=target_id).update(**metadata)
            else:
                server_info.update(metadata)

        dictionary = {row.fingerprint: row for row in envelope.statement_dictionary}
        for scrubbed in (False, True):
            rows = (row for row in dictionary.values() if row.scrubbed == scrubbed)
            StatementText.objects.bulk_create(
                _statement_text_rows(target_id, rows),
                batch_size=500,
                update_conflicts=True,
                update_fields=["last_reported_at", "query_text"]
                if scrubbed
                else ["last_reported_at"],
                unique_fields=["target", "fingerprint"],
            )
        StatementTableRef.objects.bulk_create(
            _statement_table_ref_rows(target_id, envelope.statement_dictionary),
            batch_size=1000,
            ignore_conflicts=True,
        )
        _persist_statements(target_id, envelope.statements, received_at)
        ActivitySample.objects.bulk_create(
            _activity_rows(target_id, envelope.activity, received_at),
            batch_size=500,
            ignore_conflicts=True,
        )
        BackendActivitySample.objects.bulk_create(
            _backend_activity_rows(target_id, envelope.backend_activity, received_at),
            batch_size=1000,
            ignore_conflicts=True,
        )
        DatabaseSample.objects.bulk_create(
            _database_rows(target_id, envelope.databases, received_at),
            batch_size=500,
            ignore_conflicts=True,
        )
        _persist_table_stats(target_id, envelope.tables, received_at)
        DatabaseSizeSnapshot.objects.bulk_create(
            _database_size_rows(target_id, envelope.database_sizes, received_at),
            batch_size=500,
        )
        _persist_relation_sizes(target_id, envelope.relation_sizes, received_at)
        _persist_index_sizes(target_id, envelope.index_sizes, received_at)
        _persist_index_usage(target_id, envelope.index_usage, received_at)
        _persist_table_io(target_id, envelope.table_io, received_at)
        ReplicationSlotSample.objects.bulk_create(
            _replication_slot_rows(target_id, envelope.replication_slots, received_at),
            batch_size=200,
        )
        LogicalDecodingSample.objects.bulk_create(
            _logical_decoding_rows(target_id, envelope.logical_decoding, received_at),
            batch_size=200,
            ignore_conflicts=True,
        )
        archiver_rows = _archiver_rows(
            target_id,
            envelope.archiver if envelope.HasField("archiver") else None,
            received_at,
        )
        if archiver_rows:
            ArchiverSample.objects.bulk_create(archiver_rows, batch_size=10)
        info_rows = _statements_info_rows(
            target_id,
            envelope.statements_info if envelope.HasField("statements_info") else None,
            received_at,
        )
        if info_rows:
            observe_info_marker(target_id, info_rows[0])
            StatementsInfoSample.objects.bulk_create(
                info_rows, batch_size=10, ignore_conflicts=True
            )
        xmin_rows = _xmin_horizon_rows(
            target_id,
            envelope.xmin_horizon if envelope.HasField("xmin_horizon") else None,
            received_at,
        )
        if xmin_rows:
            XminHorizonSample.objects.bulk_create(xmin_rows, batch_size=10)
        if envelope.HasField("settings") and envelope.settings.sampled_at_unix_micros:
            store_settings(
                target_id,
                envelope.settings,
                _ts_required(envelope.settings.sampled_at_unix_micros, received_at),
            )
        _upsert_extensions(target_id, list(envelope.extensions), sealed_at)
        VacuumProgressSample.objects.bulk_create(
            vacuum_rows,
            batch_size=500,
            ignore_conflicts=True,
        )
        if vacuum_scan is None:
            vacuums.publish(target_id)
        BgwriterSample.objects.bulk_create(
            _bgwriter_rows(target_id, envelope.bgwriter, received_at),
            batch_size=500,
            ignore_conflicts=True,
        )
        ReplicationSample.objects.bulk_create(
            _replication_rows(target_id, envelope.replication, received_at),
            batch_size=500,
        )
        _persist_io(target_id, envelope.io_stats, received_at)
        LockSnapshot.objects.bulk_create(
            _lock_rows(target_id, envelope.locks, received_at),
            batch_size=500,
        )
        HypertableSnapshot.objects.bulk_create(
            _hypertable_rows(target_id, envelope.hypertables, received_at),
            batch_size=500,
        )
        TimescaleJobStat.objects.bulk_create(
            _timescale_job_rows(target_id, envelope.timescale_jobs, received_at),
            batch_size=500,
        )
        ContinuousAggregateSnapshot.objects.bulk_create(
            _cagg_rows(target_id, envelope.continuous_aggregates, received_at),
            batch_size=500,
        )
        _upsert_sequences(target_id, envelope.sequences, received_at)
        persisted = _upsert_relation_schemas(
            target_id,
            envelope.relation_schemas,
            received_at,
            overrides_known=envelope.protocol_version >= 8,
        )
        persisted += _upsert_column_stats(target_id, envelope.column_stats, received_at)
        return persisted


def _process_job(target_id: str | UUID, agent_id: str | UUID | None, sequence: int) -> Job:
    """Build the process job for one batch, keyed so a duplicate enqueue - the
    live push racing the reconciler, or two reconciler sweeps - collapses onto
    the one already queued instead of flooding the queue under backlog."""
    agent = str(agent_id) if agent_id else None
    return process_ingest_batch.job.with_kwargs(
        target_id=str(target_id), agent_id=agent, sequence=sequence
    ).with_unique_key(f"ingest:{target_id}:{agent or '-'}:{sequence}")


# Stranded-batch reconciler. The ingest endpoint stages the IngestBatch row
# and then fires the Chancy job; if the push fails (queue unreachable,
# transient network hiccup, worker crash mid-push) the row sits in PENDING
# forever and the agent - already acked - never re-sends. Separately, a batch
# that reaches the worker but hits a transient error (deadlock, blip) is
# marked FAILED, and with Chancy max_attempts=1 nothing retries it. The
# reconciler scans for both once a minute and re-enqueues them: PENDING rows
# older than the min age, and FAILED rows below the attempt cap. Cumulative-
# counter samples make re-runs safe (each Sample bulk_create uses
# ignore_conflicts=True), so a stale enqueue at worst duplicates work. A
# genuinely poison payload exhausts the cap and stays FAILED for inspection.
_RECONCILE_MIN_AGE_SECONDS = 60
_RECONCILE_BATCH_LIMIT = 500
_RETRY_DELAYS_MINUTES = (1, 5, 30, 120)
_MAX_INGEST_ATTEMPTS = len(_RETRY_DELAYS_MINUTES) + 1


def _retryable_batches(now: dt.datetime) -> QuerySet[IngestBatch]:
    """Find the first batch of each scan eligible for another processing attempt."""
    return IngestBatch.objects.filter(
        Q(scan_start__isnull=True) | Q(sequence=F("scan_start")),
        Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now),
        status__in=(IngestBatch.Status.PENDING, IngestBatch.Status.FAILED),
        attempts__lt=_MAX_INGEST_ATTEMPTS,
    )


@job(queue="default")
def reconcile_stranded_ingest_batches() -> None:
    """Requeue overdue pending batches and failed batches whose retry delay has elapsed and
    whose attempt count is below the limit.
    """
    from config.chancy_app import get_chancy

    now = timezone.now()
    cutoff = now - dt.timedelta(seconds=_RECONCILE_MIN_AGE_SECONDS)
    stranded = list(
        _retryable_batches(now)
        .filter(Q(status=IngestBatch.Status.FAILED) | Q(received_at__lt=cutoff))
        .filter(target_id__in=Target.objects.values("pk"))
        .order_by("received_at")
        .values("target_id", "agent_id", "sequence")[:_RECONCILE_BATCH_LIMIT]
    )
    if not stranded:
        return

    log.info("Reconciler re-enqueuing %d stranded ingest batches", len(stranded))
    jobs = [_process_job(row["target_id"], row["agent_id"], row["sequence"]) for row in stranded]
    for _ in get_chancy().sync_push_many(jobs):
        pass


_PROCESSED_RETENTION_DAYS = 3

# Attempt-exhausted PENDING/FAILED rows have no retry left (the reconciler skips
# them at the cap), so a poison payload would otherwise sit forever. Kept far
# longer than processed rows so an operator can still inspect one, then pruned.
# Recoverable rows (below the cap) are never touched - a worker outage still
# can't lose a batch the agent was acked for.
_EXHAUSTED_RETENTION_DAYS = 14


def _prune_processed_sync() -> int:
    """Delete processed batches past the payload retention deadline."""
    cutoff = timezone.now() - dt.timedelta(days=_PROCESSED_RETENTION_DAYS)
    deleted, _ = IngestBatch.objects.filter(
        Q(scan_start__isnull=True, received_at__lt=cutoff)
        | Q(scan_start__isnull=False, processed_at__lt=cutoff),
        status=IngestBatch.Status.PROCESSED,
    ).delete()
    if deleted:
        log.info(
            "Pruned %d processed ingest batches older than %d days",
            deleted,
            _PROCESSED_RETENTION_DAYS,
        )
    return deleted


def _prune_exhausted_sync() -> int:
    """Delete expired batches that can no longer complete."""
    cutoff = timezone.now() - dt.timedelta(days=_EXHAUSTED_RETENTION_DAYS)
    deleted, _ = IngestBatch.objects.filter(
        Q(status=IngestBatch.Status.WAITING)
        | (
            Q(
                status__in=(IngestBatch.Status.PENDING, IngestBatch.Status.FAILED),
                attempts__gte=_MAX_INGEST_ATTEMPTS,
            )
            & (Q(last_attempt_at__isnull=True) | Q(last_attempt_at__lt=cutoff))
        ),
        received_at__lt=cutoff,
    ).delete()
    if deleted:
        log.info(
            "Pruned %d incomplete or attempt-exhausted ingest batches older than %d days",
            deleted,
            _EXHAUSTED_RETENTION_DAYS,
        )
    return deleted


@job(queue="default")
def prune_processed_ingest_batches() -> None:
    """Delete terminal ingest batches past their retention window: processed
    rows after a few days, abandoned parts and retry-exhausted scans after
    fourteen days. Complete scans with retries left survive worker outages."""
    _prune_processed_sync()
    _prune_exhausted_sync()


@job(queue="default")
def analyze_hypertable_parents() -> None:
    """Analyze hypertable parents and continuous aggregate materializations. Autovacuum
    analyzes individual chunks, while cross-chunk estimates depend on parent statistics.
    """
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT hypertable_schema, hypertable_name
            FROM timescaledb_information.hypertables
            UNION ALL
            SELECT materialization_hypertable_schema, materialization_hypertable_name
            FROM timescaledb_information.continuous_aggregates
            """
        )
        tables: list[tuple[str, str]] = cur.fetchall()
        for schema, name in tables:
            cur.execute(f'ANALYZE "{schema}"."{name}"')
    log.info("Analyzed %d hypertable parents", len(tables))
