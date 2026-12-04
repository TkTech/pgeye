from __future__ import annotations

import datetime as dt

from ninja import Schema


class ReplicationSlotRow(Schema):
    slot_name: str
    slot_type: str
    database: str
    active: bool
    wal_status: str
    retained_wal_bytes: int
    safe_wal_size_bytes: int | None
    restart_lsn: str
    confirmed_flush_lsn: str
    sampled_at: dt.datetime
    # PG16+: logical slot invalidated by recovery conflict on a standby.
    conflicting: bool = False
    # PG17+: slot is part of synchronized_standby_slots and will survive
    # failover.
    failover: bool = False


class ReplicationSlotsOut(Schema):
    items: list[ReplicationSlotRow]


class ReplicationSlotSeriesPoint(Schema):
    bucket: dt.datetime
    retained_wal_bytes: int | None
    safe_wal_size_bytes: int | None


class ReplicationSlotSeries(Schema):
    slot_name: str
    slot_type: str
    database: str
    points: list[ReplicationSlotSeriesPoint]


class ReplicationSlotsSeriesOut(Schema):
    since: dt.datetime
    bucket_seconds: int
    items: list[ReplicationSlotSeries]


class ReplicationSeriesPoint(Schema):
    bucket: dt.datetime
    write_lag_bytes: int | None
    flush_lag_bytes: int | None
    replay_lag_bytes: int | None
    write_lag_ms: float | None
    flush_lag_ms: float | None
    replay_lag_ms: float | None


class ReplicationSeries(Schema):
    application_name: str
    pid: int
    client_addr: str
    points: list[ReplicationSeriesPoint]


class ReplicationSeriesOut(Schema):
    since: dt.datetime
    bucket_seconds: int
    items: list[ReplicationSeries]


class SyncStateTransition(Schema):
    """A change in pg_stat_replication.sync_state for one walsender PID.
    ``at`` is the first sample where the new value was observed; ``from_state``
    is the value in the prior sample (empty string for the first observation
    in the window)."""

    pid: int
    application_name: str
    client_addr: str
    at: dt.datetime
    from_state: str
    to_state: str


class SyncStateChangesOut(Schema):
    since: dt.datetime
    items: list[SyncStateTransition]


class WalStatusTransition(Schema):
    """A change in pg_replication_slots.wal_status for one slot. Going to
    'lost' means the slot is invalidated and cannot resume; 'extended' or
    'unreserved' means it has consumed past max_slot_wal_keep_size."""

    slot_name: str
    slot_type: str
    database: str
    at: dt.datetime
    from_status: str
    to_status: str


class WalStatusChangesOut(Schema):
    since: dt.datetime
    items: list[WalStatusTransition]


class LogicalDecodingRow(Schema):
    """Per-slot deltas from pg_stat_replication_slots over the window.
    Values are sums of the deltas between successive samples (counters
    reset by stats_reset are handled like other cumulative samples)."""

    slot_name: str
    spill_bytes: int
    spill_txns: int
    spill_count: int
    stream_bytes: int
    stream_txns: int
    stream_count: int
    total_bytes: int
    total_txns: int
    # spill_bytes / total_bytes when total_bytes > 0; null otherwise. A
    # high ratio (>5-10%) is the actionable signal.
    spill_ratio: float | None
    sampled_at: dt.datetime


class LogicalDecodingOut(Schema):
    since: dt.datetime
    items: list[LogicalDecodingRow]


class PublicationTableEntry(Schema):
    schema_name: str
    relation: str


class PublicationRow(Schema):
    """Single row in the publication inventory. Tables empty when
    puballtables is true (server-side resolution would be misleading,
    since pg_publication_tables already expanded ``FOR ALL TABLES`` for
    the agent - we leave it as a flag to make that fact explicit)."""

    database: str
    pubname: str
    pubowner: str
    puballtables: bool
    pubinsert: bool
    pubupdate: bool
    pubdelete: bool
    pubtruncate: bool
    pubviaroot: bool
    tables: list[PublicationTableEntry]
    sampled_at: dt.datetime


class PublicationsOut(Schema):
    items: list[PublicationRow]


class ArchiverSeriesPoint(Schema):
    bucket: dt.datetime
    archived: int | None
    failed: int | None


class ArchiverSeriesOut(Schema):
    since: dt.datetime
    bucket_seconds: int
    points: list[ArchiverSeriesPoint]


class ArchiverOut(Schema):
    sampled_at: dt.datetime | None
    archived_count: int
    failed_count: int
    last_archived_wal: str
    last_archived_time: dt.datetime | None
    last_failed_wal: str
    last_failed_time: dt.datetime | None
    stats_reset: dt.datetime | None
    failing: bool


class ReplicationRow(Schema):
    pid: int
    usename: str
    application_name: str
    client_addr: str
    state: str
    sync_state: str
    write_lag_bytes: int
    flush_lag_bytes: int
    replay_lag_bytes: int
    write_lag_ms: float
    flush_lag_ms: float
    replay_lag_ms: float
    sampled_at: dt.datetime
    in_quorum: bool | None = None


class SyncQuorum(Schema):
    """Parsed view of synchronous_standby_names + how it lines up with the
    currently-connected replicas. `met=false` flags the "I configured
    FIRST 1 (a, b) but a is offline and b is async" silent-durability case."""

    raw: str
    # "off" when GUC is empty; "first" / "any" / "list" otherwise; "unparsed"
    # if the parser couldn't handle the syntax (fall back to raw display).
    mode: str
    required: int
    names: list[str]
    is_wildcard: bool
    syncing: int
    met: bool
    applies: bool


class ReplicationOut(Schema):
    items: list[ReplicationRow]
    sync_quorum: SyncQuorum | None = None
