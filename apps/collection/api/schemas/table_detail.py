from __future__ import annotations

import datetime as dt

from ninja import Schema


class TableColumn(Schema):
    ordinal: int
    name: str
    data_type: str
    nullable: bool
    default_expr: str
    comment: str

    null_frac: float | None = None
    avg_width: int | None = None
    n_distinct: float | None = None
    distinct_estimate: float | None = None
    selectivity: float | None = None
    correlation: float | None = None

    indexes: list[str] = []
    is_indexed: bool = False
    is_index_leading: bool = False


class TableIndexDef(Schema):
    index_name: str
    definition: str
    is_unique: bool
    is_primary: bool
    is_valid: bool
    method: str
    columns: list[str]
    size_bytes: int | None
    idx_scan_recent: int = 0


class TablePartitionChild(Schema):
    schema_name: str
    relation: str
    bounds: str


class PartitionParentRef(Schema):
    schema_name: str
    relation: str
    strategy: str
    key: list[str]


class HypertableDetailBlock(Schema):
    """Timescale-specific data attached to TableDetailOut when the relation
    is a hypertable. Lets the frontend render the dedicated layout without a
    second round-trip."""

    num_chunks: int
    num_dimensions: int
    table_bytes: int
    index_bytes: int
    toast_bytes: int
    total_bytes: int
    compression_enabled: bool
    num_compressed_chunks: int
    before_compression_total_bytes: int
    after_compression_total_bytes: int
    compression_ratio: float | None


class TableDetailOut(Schema):
    database: str
    schema_name: str
    relation: str

    schema_sampled_at: dt.datetime | None
    table_comment: str
    is_partitioned: bool
    is_hypertable: bool = False
    partition_strategy: str
    partition_key: list[str]
    partition_parent: PartitionParentRef | None
    partition_bounds: str
    columns: list[TableColumn]
    stats_sampled_at: dt.datetime | None = None
    stats_via_helper: bool = False
    indexes: list[TableIndexDef]
    partitions: list[TablePartitionChild]
    hypertable: HypertableDetailBlock | None = None

    size_sampled_at: dt.datetime | None
    total_bytes: int | None
    heap_bytes: int | None
    toast_bytes: int | None
    indexes_bytes: int | None

    bloat_sampled_at: dt.datetime | None
    n_live_tup: int | None
    n_dead_tup: int | None
    dead_ratio: float | None
    last_vacuum: dt.datetime | None
    last_autovacuum: dt.datetime | None
    last_analyze: dt.datetime | None

    n_mod_since_analyze: int | None
    last_autoanalyze: dt.datetime | None
    autovacuum_enabled: bool
    autovacuum_vacuum_threshold: int | None
    autovacuum_vacuum_scale_factor: float | None
    autovacuum_analyze_threshold: int | None
    autovacuum_analyze_scale_factor: float | None
    autovacuum_freeze_max_age: int | None
    frozen_xid_age: int
    effective_vacuum_threshold: float | None
    effective_analyze_threshold: float | None
    vacuum_due: bool | None
    analyze_due: bool | None
    in_progress: bool
    # 24h update/HOT update counts. hot_ratio = hot_upd_24h / upd_24h. A low
    # ratio when there's meaningful update volume usually means an index on a
    # frequently-modified column is preventing in-place HOT updates.
    upd_24h: int = 0
    hot_upd_24h: int = 0
    heap_hit_24h: int = 0
    heap_read_24h: int = 0
    idx_hit_24h: int = 0
    idx_read_24h: int = 0
    columns_truncated: int = 0
    indexes_truncated: int = 0
    partitions_truncated: int = 0
    foreign_keys_truncated: int | None = None


class TableOpsPoint(Schema):
    bucket: dt.datetime
    seq_scan: int | None
    idx_scan: int | None
    writes: int | None
    n_live_tup: int | None
    n_dead_tup: int | None
    dead_ratio: float | None


class TableOpsOut(Schema):
    since: dt.datetime
    bucket_seconds: int
    points: list[TableOpsPoint]


class TableSizeSeriesPoint(Schema):
    bucket: dt.datetime
    total_bytes: int | None
    heap_bytes: int | None
    toast_bytes: int | None
    indexes_bytes: int | None


class TableSizeSeriesOut(Schema):
    since: dt.datetime
    bucket_seconds: int
    points: list[TableSizeSeriesPoint]
