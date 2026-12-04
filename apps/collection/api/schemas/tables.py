from __future__ import annotations

import datetime as dt

from ninja import Schema

from apps.api.pagination import Page


class TableRowWas(Schema):
    """The row's windowed counters over the comparison window."""

    seq_scan: int
    idx_scan: int
    n_tup_ins: int
    n_tup_upd: int
    n_tup_del: int


class TableRow(Schema):
    database: str
    schema_name: str
    relation: str
    seq_scan: int
    idx_scan: int
    n_tup_ins: int
    n_tup_upd: int
    n_tup_del: int
    n_live_tup: int
    n_dead_tup: int
    dead_ratio: float
    last_vacuum: dt.datetime | None
    last_autovacuum: dt.datetime | None
    last_analyze: dt.datetime | None
    total_bytes: int | None
    heap_bytes: int | None
    toast_bytes: int | None
    indexes_bytes: int | None
    growth_bytes: int
    was: TableRowWas | None = None


TablesPage = Page[TableRow]


class TableSummaryRef(Schema):
    database: str
    schema_name: str
    relation: str
    value: int


class TableSummaryOut(Schema):
    """Totals over the rolled-up list. Sizes and tuple counts are as of the
    window's end; scans and growth are across the window."""

    tables_total: int
    total_bytes: int
    growth_bytes: int
    seq_scan: int
    idx_scan: int
    live_tuples: int
    dead_tuples: int
    top_growth: TableSummaryRef | None
    top_seq_scan: TableSummaryRef | None
    top_dead: TableSummaryRef | None


class TableTotalSizePoint(Schema):
    bucket: dt.datetime
    total_bytes: int | None


class TableTotalSizeSeriesOut(Schema):
    since: dt.datetime
    bucket_seconds: int
    points: list[TableTotalSizePoint]
