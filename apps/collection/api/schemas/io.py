from __future__ import annotations

import datetime as dt

from ninja import Schema


class IoBreakdownRow(Schema):
    backend_type: str
    object: str
    context: str
    reads: int
    writes: int
    extends: int
    hits: int
    evictions: int
    reuses: int
    writebacks: int
    fsyncs: int
    read_time_ms: float
    write_time_ms: float
    fsync_time_ms: float
    read_lat_ms: float | None
    write_lat_ms: float | None
    cache_hit_ratio: float | None
    reuse_rate: float | None


class IoHeadline(Schema):
    """Window-wide rollup of the same rows the breakdown lists.

    Nested in the breakdown response rather than served from its own
    endpoint: both were the identical aggregate, so a separate endpoint
    meant running that aggregate twice per page load.
    """

    pg_version_num: int | None
    track_io_timing: bool | None
    has_data: bool
    reads_per_sec: float
    writes_per_sec: float
    read_lat_ms: float | None
    write_lat_ms: float | None
    cache_hit_ratio: float | None


class IoBreakdownOut(Schema):
    since: dt.datetime
    headline: IoHeadline
    rows: list[IoBreakdownRow]


class IoObjectRow(Schema):
    kind: str
    database: str
    schema_name: str
    relation: str
    index_name: str  # empty for a table row
    blks_read: int  # blocks served from outside the buffer pool over the window
    blks_hit: int


class IoObjectsOut(Schema):
    since: dt.datetime
    block_size: int
    objects: list[IoObjectRow]


class IoSeriesPoint(Schema):
    bucket: dt.datetime
    backend_type: str
    # NULL means the agent never sampled this bucket (downtime) and the chart
    # should gap; a sampled bucket with no I/O is a genuine zero. Mirrors the
    # CASE in _io_series.
    reads: int | None
    writes: int | None
    read_time_ms: float | None
    write_time_ms: float | None


class IoSeriesOut(Schema):
    since: dt.datetime
    bucket_seconds: int
    points: list[IoSeriesPoint]
