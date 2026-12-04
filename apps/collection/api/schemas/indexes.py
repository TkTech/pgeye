from __future__ import annotations

import datetime as dt

from ninja import Schema

from apps.api.pagination import Page


class IndexInsightRowWas(Schema):
    idx_scan: int
    idx_tup_read: int
    idx_tup_fetch: int
    idx_blks_read: int
    idx_blks_hit: int


class IndexInsightRow(Schema):
    database: str
    schema_name: str
    relation: str
    index_name: str
    size_bytes: int
    is_unique: bool
    is_primary: bool
    is_valid: bool
    has_usage_history: bool
    idx_scan: int  # per-index scan count over the window
    idx_tup_read: int
    idx_tup_fetch: int
    idx_blks_read: int
    idx_blks_hit: int
    blks_per_scan: float
    method: str = ""
    size_history: list[int] = []  # bucketed size over the window, for a sparkline
    was: IndexInsightRowWas | None = None


class IndexMethodCount(Schema):
    method: str
    count: int


class IndexSummaryOut(Schema):
    indexes_total: int
    index_bytes: int
    unused_count: int
    unused_bytes: int  # reclaimable if every unused index were dropped
    invalid_count: int
    methods: list[IndexMethodCount] = []
    unused_window_minutes: int


class IndexesPage(Page[IndexInsightRow]):
    since: dt.datetime
    sampled_at: dt.datetime | None


class IndexDetailOut(Schema):
    database: str
    schema_name: str
    relation: str
    index_name: str
    definition: str
    method: str
    columns: list[str]
    is_unique: bool
    is_primary: bool
    is_valid: bool
    has_usage_history: bool
    sampled_at: dt.datetime | None
    size_bytes: int | None
    usage_window_minutes: int
    idx_scan_7d: int
    idx_tup_read_7d: int
    idx_tup_fetch_7d: int
    parent_exists: bool


class IndexUsagePoint(Schema):
    bucket: dt.datetime
    idx_scan: int | None
    idx_tup_read: int | None
    idx_tup_fetch: int | None
    idx_blks_read: int | None
    idx_blks_hit: int | None
    # Gauge, not a rate: the rolled-up size at this bucket. NULL where no size
    # snapshot landed, so the line breaks rather than dropping to zero.
    size_bytes: int | None


class IndexUsageSeriesOut(Schema):
    since: dt.datetime
    bucket_seconds: int
    points: list[IndexUsagePoint]
