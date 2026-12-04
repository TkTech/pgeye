from __future__ import annotations

import datetime as dt

from ninja import Schema

from apps.api.pagination import Page


class VacuumAnalyzerRow(Schema):
    database: str
    schema_name: str
    relation: str
    n_live_tup: int
    n_dead_tup: int
    dead_ratio: float
    n_mod_since_analyze: int
    last_vacuum: dt.datetime | None
    last_autovacuum: dt.datetime | None
    last_analyze: dt.datetime | None
    last_autoanalyze: dt.datetime | None
    autovacuum_enabled: bool
    autovacuum_vacuum_threshold: int | None
    autovacuum_vacuum_scale_factor: float | None
    autovacuum_analyze_threshold: int | None
    autovacuum_analyze_scale_factor: float | None
    autovacuum_freeze_max_age: int | None
    frozen_xid_age: int
    # Computed urgency hints. Effective threshold uses per-table override when
    # set, otherwise leaves it at 0 so the UI can render "default".
    vacuum_due: bool | None  # n_dead_tup > effective vacuum threshold
    analyze_due: bool | None  # n_mod_since_analyze > effective analyze threshold
    in_progress: bool  # currently being vacuumed
    dead_tuple_history: list[int]


class VacuumAnalyzerPage(Page[VacuumAnalyzerRow]):
    since: dt.datetime


class VacuumProgressRow(Schema):
    database: str
    schema_name: str
    relation: str
    pid: int
    phase: str
    heap_blks_total: int
    heap_blks_scanned: int
    heap_blks_vacuumed: int
    index_vacuum_count: int
    num_dead_tuples: int
    sampled_at: dt.datetime


class VacuumProgressOut(Schema):
    items: list[VacuumProgressRow]


class VacuumRunRow(Schema):
    """One stitched-together vacuum run for a single relation. Built by
    grouping consecutive ``pg_stat_progress_vacuum`` samples sharing a stable
    session identity (pid + backend_start), split on sample gaps or progress
    regressions - see the vacuum-runs engine in api/vacuum.py."""

    pid: int
    started_at: dt.datetime
    ended_at: dt.datetime
    duration_seconds: float
    samples: int
    phases: list[str]
    heap_blks_total: int
    heap_blks_scanned_max: int
    heap_blks_vacuumed_max: int
    peak_dead_tuples: int
    index_vacuum_passes: int
    running: bool = False


class VacuumRunWideRow(VacuumRunRow):
    """A vacuum run with its relation identity - the target-wide runs list."""

    database: str
    schema_name: str
    relation: str


class VacuumRunsWidePage(Schema):
    """Keyset page of target-wide vacuum runs (the searchable runs table)."""

    items: list[VacuumRunWideRow]
    next_cursor: str | None


class VacuumRunSamplePoint(Schema):
    """One pg_stat_progress_vacuum sample inside a run - the detail timeline."""

    sampled_at: dt.datetime
    heap_blks_scanned: int
    heap_blks_vacuumed: int
    num_dead_tuples: int
    phase: str


class VacuumRunDetailOut(VacuumRunWideRow):
    """A single vacuum run plus its full per-sample progress series. block_size
    turns the block counters into bytes for the heap-progress chart."""

    block_size: int
    points: list[VacuumRunSamplePoint]


class VacuumSummaryOut(Schema):
    """Answer-first counts for the vacuum page header: how many tables are due,
    the worst wraparound age, and the freeze ceiling for context."""

    tables_total: int
    tables_vacuum_due: int
    tables_analyze_due: int
    tables_never_vacuumed: int
    max_frozen_xid_age: int
    autovacuum_freeze_max_age: int
    since: dt.datetime


class DeadTuplePoint(Schema):
    bucket: dt.datetime
    dead_tuples: int | None


class DeadTupleSeriesOut(Schema):
    """Cluster-wide dead tuples over time - the "is autovacuum keeping up"
    signal. It sawtooths when healthy and climbs when vacuum is losing."""

    since: dt.datetime
    bucket_seconds: int
    points: list[DeadTuplePoint]
