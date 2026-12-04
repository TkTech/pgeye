from __future__ import annotations

import datetime as dt

from ninja import Schema

from apps.api.pagination import Page


class StatementWas(Schema):
    """A row's values over the comparison window. Zeros when it was idle."""

    calls: int
    total_exec_time_ms: float
    mean_exec_time_ms: float
    rows: float
    shared_blks_read: int
    wal_bytes: int


class StatementRow(Schema):
    fingerprint: str
    database: str
    username: str
    query_text: str
    calls: int
    total_exec_time_ms: float
    mean_exec_time_ms: float
    total_plan_time_ms: float
    rows: float
    shared_blks_hit: int
    shared_blks_read: int
    cache_hit_ratio: float | None
    blk_read_time_ms: float
    blk_write_time_ms: float
    wal_bytes: int
    # Whether the statement writes to any table it references, from the agent's
    # per-fingerprint table parse. NULL when no table ref was resolved (query
    # text the parser could not attribute), which is distinct from "read only".
    # Scoped to the filtered table when the list is filtered to one.
    is_write: bool | None = None
    schema_exact: bool | None = None
    was: StatementWas | None = None


class StatementsPage(Page[StatementRow]):
    name_unambiguous: bool | None = None


class StatementDatabaseStat(Schema):
    database: str
    calls: int


class StatementTableOut(Schema):
    """A table the statement references, resolved for linking. ``schema_name``
    is empty (and ``schema_exact`` false) when a bare reference is ambiguous
    in the statement's primary database - render the chip, skip the link."""

    database: str
    schema_name: str
    relation: str
    is_write: bool
    schema_exact: bool


class StatementDetailOut(Schema):
    fingerprint: str
    query_text: str
    last_seen: dt.datetime | None
    databases: list[StatementDatabaseStat]
    tables: list[StatementTableOut] = []
    block_size: int = 8192
    calls: int
    total_exec_time_ms: float
    mean_exec_time_ms: float
    total_plan_time_ms: float
    mean_plan_time_ms: float
    rows: float
    shared_blks_hit: int
    shared_blks_read: int
    cache_hit_ratio: float | None
    blk_read_time_ms: float
    blk_write_time_ms: float
    wal_bytes: int
    wal_records: int = 0
    wal_fpi: int = 0
    shared_blks_dirtied: int = 0
    shared_blks_written: int = 0
    temp_blks_read: int = 0
    temp_blks_written: int = 0


class StatementSeriesPoint(Schema):
    bucket: dt.datetime
    # All metric fields are nullable: missing buckets carry NULLs (zero-fill
    # via generate_series in the SQL). The chart treats NULL as "agent had no
    # receipts here," distinct from a real zero. cache_hit_ratio was already
    # nullable because it's undefined when there's no buffer activity.
    calls: int | None
    total_exec_time_ms: float | None
    mean_exec_time_ms: float | None
    mean_plan_time_ms: float | None
    rows: float | None
    cache_hit_ratio: float | None
    wal_bytes: int | None
    blk_read_time_ms: float | None
    blk_write_time_ms: float | None
    shared_blks_dirtied: int | None = None
    shared_blks_written: int | None = None
    temp_blks_written: int | None = None


class StatementSeriesOut(Schema):
    since: dt.datetime
    bucket_seconds: int
    points: list[StatementSeriesPoint]


class StatementClusterSeriesPoint(Schema):
    bucket: dt.datetime
    exec_in_memory_ms: float | None
    blk_read_time_ms: float | None
    blk_write_time_ms: float | None
    plan_time_ms: float | None
    calls: float | None
    total_exec_time_ms: float | None


class StatementClusterSeriesOut(Schema):
    since: dt.datetime
    bucket_seconds: int
    points: list[StatementClusterSeriesPoint]
