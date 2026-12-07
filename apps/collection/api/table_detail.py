from __future__ import annotations

import datetime as dt
from typing import TypedDict, cast
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import connection
from django.http import HttpRequest
from ninja.errors import HttpError

from apps.api.sql import fetch_models, fetch_rows

from ..models import RelationColumnStats, RelationSchemaSnapshot, TableStatsCursor
from ._common import (
    BUCKET_GRID_CTE,
    LIVE_STATE_WHERE,
    UNTIL_WHERE,
    autovacuum_gucs,
    clamp_minutes,
    decode_n_distinct,
    freshness_horizon,
    identity_delta_cte,
    idle_counter_buckets,
    index_size_source,
    latest_ceiling,
    relation_size_source,
    relation_state_source,
    resolve_as_of,
    resolve_bucket_seconds,
    resolve_target,
    resolve_window,
    router,
    state_history,
)
from .schemas import (
    HypertableDetailBlock,
    PartitionParentRef,
    TableColumn,
    TableDetailOut,
    TableIndexDef,
    TableOpsOut,
    TableOpsPoint,
    TablePartitionChild,
    TableSizeSeriesOut,
    TableSizeSeriesPoint,
)

_REL_PREDICATE = (
    "(   (schema = %s AND relation = %s) OR (parent_schema = %s AND parent_relation = %s))"
)

_REL_PREDICATE_NAMED = (
    "(   (schema = %(schema_name)s AND relation = %(relation)s)"
    " OR (parent_schema = %(schema_name)s AND parent_relation = %(relation)s))"
)


class PlannerColumn(TypedDict):
    name: str
    inherited: bool
    null_frac: float
    avg_width: int
    n_distinct: float
    correlation: float | None


def _rel_params(target_id: str, database: str, schema_name: str, relation: str) -> list[str]:
    """Param list matching _REL_PREDICATE, in order: target, db, then the
    (schema, relation) pair repeated twice - once for the self filter,
    once for the parent filter."""
    return [target_id, database, schema_name, relation, schema_name, relation]


_REL_IDENTITY_COLUMNS = [
    "database",
    "schema",
    "relation",
    "parent_schema",
    "parent_relation",
]


class RelationSizes(TypedDict, total=False):
    total_bytes: int
    heap_bytes: int
    toast_bytes: int
    indexes_bytes: int
    sampled_at: dt.datetime | None


class RelationStats(TypedDict, total=False):
    n_live_tup: int
    n_dead_tup: int
    n_mod_since_analyze: int
    last_vacuum: dt.datetime | None
    last_autovacuum: dt.datetime | None
    last_analyze: dt.datetime | None
    last_autoanalyze: dt.datetime | None
    sampled_at: dt.datetime | None


class RelationDetail(TypedDict):
    size: RelationSizes
    bloat: RelationStats
    index_sizes: dict[str, int]
    index_scans: dict[str, int]
    upd_24h: int
    hot_upd_24h: int
    heap_hit_24h: int
    heap_read_24h: int
    idx_hit_24h: int
    idx_read_24h: int
    in_progress: bool


def _fetch_detail(
    target_id: str,
    database: str,
    schema_name: str,
    relation: str,
    plan_floor: dt.datetime,
    as_of: dt.datetime,
) -> RelationDetail:
    """Latest size + bloat + per-index breakdown + 24h aggregates for one
    relation. Rolls up partition family members automatically - the
    predicate matches the relation's own row AND every leaf attributed
    to it via parent_schema / parent_relation.
    """
    params = _rel_params(target_id, database, schema_name, relation)
    with connection.cursor() as cur:
        named = {
            "target_id": target_id,
            "database": database,
            "schema_name": schema_name,
            "relation": relation,
            "as_of": as_of,
        }
        cur.execute(
            f"""
            WITH latest AS (
                SELECT DISTINCT ON (schema, relation)
                    total_bytes, heap_bytes, toast_bytes, indexes_bytes, sampled_at
                FROM {relation_size_source(LIVE_STATE_WHERE)} src
                WHERE database = %(database)s AND {_REL_PREDICATE_NAMED}
                ORDER BY schema, relation, sampled_at DESC
            )
            SELECT
                COALESCE(SUM(total_bytes), 0)::bigint   AS total_bytes,
                COALESCE(SUM(heap_bytes), 0)::bigint    AS heap_bytes,
                COALESCE(SUM(toast_bytes), 0)::bigint   AS toast_bytes,
                COALESCE(SUM(indexes_bytes), 0)::bigint AS indexes_bytes,
                MAX(sampled_at)                          AS sampled_at
            FROM latest
            """,
            named,
        )
        size_row = cur.fetchone()
        size_cols = [c[0] for c in cur.description]

        bloat_src = relation_state_source(LIVE_STATE_WHERE)
        cur.execute(
            f"""
            WITH latest AS (
                SELECT DISTINCT ON (schema, relation)
                    n_live_tup, n_dead_tup, n_mod_since_analyze,
                    last_vacuum, last_autovacuum, last_analyze, last_autoanalyze,
                    sampled_at
                FROM {bloat_src} src
                WHERE database = %(database)s AND {_REL_PREDICATE_NAMED}
                ORDER BY schema, relation, sampled_at DESC
            )
            SELECT
                COALESCE(SUM(n_live_tup), 0)::bigint          AS n_live_tup,
                COALESCE(SUM(n_dead_tup), 0)::bigint          AS n_dead_tup,
                COALESCE(SUM(n_mod_since_analyze), 0)::bigint AS n_mod_since_analyze,
                MAX(last_vacuum)      AS last_vacuum,
                MAX(last_autovacuum)  AS last_autovacuum,
                MAX(last_analyze)     AS last_analyze,
                MAX(last_autoanalyze) AS last_autoanalyze,
                MAX(sampled_at)       AS sampled_at
            FROM latest
            """,
            {
                "target_id": target_id,
                "database": database,
                "schema_name": schema_name,
                "relation": relation,
                "as_of": as_of,
            },
        )
        bloat_row = cur.fetchone()
        bloat_cols = [c[0] for c in cur.description]

        cur.execute(
            f"""
            WITH latest AS (
                SELECT DISTINCT ON (schema, relation, index_name)
                    CASE WHEN parent_index_name <> ''
                         THEN parent_index_name ELSE index_name END AS logical_name,
                    size_bytes
                FROM {index_size_source(LIVE_STATE_WHERE)} src
                WHERE database = %(database)s AND {_REL_PREDICATE_NAMED}
                ORDER BY schema, relation, index_name, sampled_at DESC
            )
            SELECT logical_name, SUM(size_bytes)::bigint
            FROM latest GROUP BY logical_name
            """,
            named,
        )
        index_sizes: dict[str, int] = dict(cur.fetchall())

        idx_usage_cte = identity_delta_cte(
            name="iu_diffs",
            delta_table="collection_indexusagedelta",
            identity_table="collection_indexidentity",
            natural_key=[
                "schema",
                "relation",
                "index_name",
                "parent_schema",
                "parent_relation",
                "parent_index_name",
            ],
            counters=[("idx_scan", "bigint")],
            extra_where=f"AND database = %(database)s AND {_REL_PREDICATE_NAMED} {UNTIL_WHERE}",
            identity_columns=[
                "database",
                "schema",
                "relation",
                "index_name",
                "parent_schema",
                "parent_relation",
                "parent_index_name",
            ],
        )
        cur.execute(
            f"""
            WITH {idx_usage_cte}
            SELECT
                CASE WHEN parent_index_name <> ''
                     THEN parent_index_name ELSE index_name END AS logical_name,
                COALESCE(SUM(idx_scan), 0)::bigint
            FROM iu_diffs
            GROUP BY logical_name
            """,
            {
                "target_id": target_id,
                "since": max(as_of - dt.timedelta(days=7), plan_floor),
                "until": as_of,
                "database": database,
                "schema_name": schema_name,
                "relation": relation,
            },
        )
        index_scans: dict[str, int] = dict(cur.fetchall())

        # HOT update ratio over the last 24h. A low ratio when there's
        # meaningful update volume means an index on a frequently-modified
        # column is preventing in-place updates and inflating bloat / WAL.
        hot_cte = identity_delta_cte(
            name="hot_diffs",
            delta_table="collection_tableactivitydelta",
            identity_table="collection_relationidentity",
            natural_key=["schema", "relation"],
            counters=[("n_tup_upd", "bigint"), ("n_tup_hot_upd", "bigint")],
            extra_where=f"AND database = %(database)s AND {_REL_PREDICATE_NAMED} {UNTIL_WHERE}",
            identity_columns=_REL_IDENTITY_COLUMNS,
        )
        cur.execute(
            f"""
            WITH {hot_cte}
            SELECT
                COALESCE(SUM(n_tup_upd), 0)::bigint     AS upd,
                COALESCE(SUM(n_tup_hot_upd), 0)::bigint AS hot_upd
            FROM hot_diffs
            """,
            {
                "target_id": target_id,
                "since": max(as_of - dt.timedelta(hours=24), plan_floor),
                "until": as_of,
                "database": database,
                "schema_name": schema_name,
                "relation": relation,
            },
        )
        upd_row: tuple[int, int] | None = cur.fetchone()
        upd_24h = upd_row[0] if upd_row else 0
        hot_upd_24h = upd_row[1] if upd_row else 0

        io_cte = identity_delta_cte(
            name="io_diffs",
            delta_table="collection_tableiodelta",
            identity_table="collection_relationidentity",
            natural_key=["schema", "relation"],
            counters=[
                ("heap_blks_hit", "bigint"),
                ("heap_blks_read", "bigint"),
                ("idx_blks_hit", "bigint"),
                ("idx_blks_read", "bigint"),
            ],
            extra_where=f"AND database = %(database)s AND {_REL_PREDICATE_NAMED} {UNTIL_WHERE}",
            identity_columns=[
                "database",
                "schema",
                "relation",
                "parent_schema",
                "parent_relation",
            ],
        )
        cur.execute(
            f"""
            WITH {io_cte}
            SELECT
                COALESCE(SUM(heap_blks_hit), 0)::bigint  AS heap_hit,
                COALESCE(SUM(heap_blks_read), 0)::bigint AS heap_read,
                COALESCE(SUM(idx_blks_hit), 0)::bigint   AS idx_hit,
                COALESCE(SUM(idx_blks_read), 0)::bigint  AS idx_read
            FROM io_diffs
            """,
            {
                "target_id": target_id,
                "since": max(as_of - dt.timedelta(hours=24), plan_floor),
                "until": as_of,
                "database": database,
                "schema_name": schema_name,
                "relation": relation,
            },
        )
        io_row: tuple[int, int, int, int] = cur.fetchone() or (0, 0, 0, 0)
        heap_hit_24h = io_row[0] or 0
        heap_read_24h = io_row[1] or 0
        idx_hit_24h = io_row[2] or 0
        idx_read_24h = io_row[3] or 0

        cur.execute(
            f"""
            SELECT 1 FROM collection_vacuumprogresssample
            WHERE target_id = %s AND database = %s AND {_REL_PREDICATE}
              AND sampled_at >= %s AND sampled_at <= %s
            LIMIT 1
            """,
            [*params, freshness_horizon("activity", as_of), latest_ceiling(as_of)],
        )
        in_progress = cur.fetchone() is not None

    size = cast(RelationSizes, dict(zip(size_cols, size_row, strict=True)) if size_row else {})
    bloat = cast(RelationStats, dict(zip(bloat_cols, bloat_row, strict=True)) if bloat_row else {})
    return {
        "size": size,
        "bloat": bloat,
        "index_sizes": index_sizes,
        "index_scans": index_scans,
        "upd_24h": upd_24h,
        "hot_upd_24h": hot_upd_24h,
        "heap_hit_24h": heap_hit_24h,
        "heap_read_24h": heap_read_24h,
        "idx_hit_24h": idx_hit_24h,
        "idx_read_24h": idx_read_24h,
        "in_progress": in_progress,
    }


@router.get(
    "/{target_id}/tables/{database}/{schema_name}/{relation}",
    response=TableDetailOut,
    operation_id="table_detail",
)
async def table_detail(
    request: HttpRequest,
    target_id: UUID,
    database: str,
    schema_name: str,
    relation: str,
    until: dt.datetime | None = None,
) -> TableDetailOut:
    """Combine schema, planner statistics and storage for the selected relation."""
    target = await resolve_target(request, target_id)
    as_of = resolve_as_of(request, until)

    schema = await RelationSchemaSnapshot.objects.filter(
        target=target, database=database, schema=schema_name, relation=relation
    ).afirst()

    is_hypertable = schema.is_hypertable if schema else False

    plan_floor = dt.datetime.now(dt.UTC) - dt.timedelta(
        minutes=clamp_minutes(request, 35 * 24 * 60)
    )
    extra = await sync_to_async(_fetch_detail)(
        str(target.id),
        database,
        schema_name,
        relation,
        plan_floor,
        as_of,
    )
    hypertable_block: HypertableDetailBlock | None = None
    if is_hypertable:
        hypertable_block = await sync_to_async(_latest_hypertable_block)(
            str(target.id),
            database,
            schema_name,
            relation,
            as_of,
        )
    size: RelationSizes = extra["size"]
    bloat = extra["bloat"]
    index_sizes: dict[str, int] = extra["index_sizes"]
    index_scans: dict[str, int] = extra["index_scans"]
    if schema is None and size.get("sampled_at") is None and bloat.get("sampled_at") is None:
        raise HttpError(404, "Relation not found.")

    if hypertable_block is not None:
        size = {
            "total_bytes": hypertable_block.total_bytes,
            "heap_bytes": hypertable_block.table_bytes,
            "toast_bytes": hypertable_block.toast_bytes,
            "indexes_bytes": hypertable_block.index_bytes,
            "sampled_at": size.get("sampled_at"),
        }

    columns: list[TableColumn] = []
    indexes: list[TableIndexDef] = []
    partitions: list[TablePartitionChild] = []
    partition_parent: PartitionParentRef | None = None

    if schema is not None:
        columns = [TableColumn(**c) for c in (schema.columns or [])]
        indexes = [
            TableIndexDef(
                index_name=ix["index_name"],
                definition=ix["definition"],
                is_unique=ix["is_unique"],
                is_primary=ix["is_primary"],
                is_valid=ix["is_valid"],
                method=ix["method"],
                columns=ix.get("columns", []),
                size_bytes=index_sizes.get(ix["index_name"]),
                idx_scan_recent=index_scans.get(ix["index_name"], 0),
            )
            for ix in (schema.indexes or [])
        ]

        for ix in schema.indexes or []:
            for pos, col_name in enumerate(ix.get("columns") or []):
                for col in columns:
                    if col.name != col_name:
                        continue
                    col.indexes = [*col.indexes, ix["index_name"]]
                    col.is_indexed = True
                    if pos == 0:
                        col.is_index_leading = True

        parent_schema = None
        if schema.partition_of_schema and schema.partition_of_relation:
            parent_schema = await RelationSchemaSnapshot.objects.filter(
                target=target,
                database=database,
                schema=schema.partition_of_schema,
                relation=schema.partition_of_relation,
            ).afirst()
            partition_parent = PartitionParentRef(
                schema_name=schema.partition_of_schema,
                relation=schema.partition_of_relation,
                strategy=(parent_schema.partition_strategy if parent_schema else "") or "",
                key=(parent_schema.partition_key if parent_schema else []) or [],
            )

        family_source = parent_schema if parent_schema is not None else schema
        if family_source.is_partitioned or family_source.is_hypertable:
            partitions = [
                TablePartitionChild(
                    schema_name=p["schema"], relation=p["relation"], bounds=p["bounds"]
                )
                for p in (family_source.partitions or [])
            ]

    n_live = bloat.get("n_live_tup")
    n_dead = bloat.get("n_dead_tup")
    n_mod = bloat.get("n_mod_since_analyze")
    dead_ratio = None
    if n_live is not None and n_dead is not None:
        total_tup = (n_live or 0) + (n_dead or 0)
        dead_ratio = (n_dead / total_tup) if total_tup > 0 else 0.0

    stats_sampled_at = None
    stats_via_helper = False
    if columns:
        col_stats = (
            await RelationColumnStats.objects.filter(
                target=target, database=database, schema=schema_name, relation=relation
            )
            .only("sampled_at", "via_helper", "columns")
            .afirst()
        )
        if col_stats is not None and col_stats.columns:
            stats_sampled_at = col_stats.sampled_at
            stats_via_helper = col_stats.via_helper
            by_name: dict[str, PlannerColumn] = {}
            for c in col_stats.columns or []:
                if c["name"] not in by_name or not c.get("inherited"):
                    by_name[c["name"]] = c
            for col in columns:
                s = by_name.get(col.name)
                if s is None:
                    continue
                est, sel = decode_n_distinct(s["n_distinct"], n_live or 0)
                col.null_frac = s["null_frac"]
                col.avg_width = s["avg_width"]
                col.n_distinct = s["n_distinct"]
                col.distinct_estimate = est
                col.selectivity = sel
                col.correlation = s.get("correlation")

    av_enabled = schema.autovacuum_enabled if schema else True
    av_v_thresh = schema.autovacuum_vacuum_threshold if schema else None
    av_v_scale = schema.autovacuum_vacuum_scale_factor if schema else None
    av_a_thresh = schema.autovacuum_analyze_threshold if schema else None
    av_a_scale = schema.autovacuum_analyze_scale_factor if schema else None
    av_freeze = schema.autovacuum_freeze_max_age if schema else None
    xid_age = (
        await TableStatsCursor.objects.filter(
            identity__target=target,
            identity__database=database,
            identity__schema=schema_name,
            identity__relation=relation,
            last_sampled_at__lte=as_of,
        )
        .values_list("frozen_xid_age", flat=True)
        .afirst()
    )
    if xid_age is None:
        xid_age = schema.frozen_xid_age if schema else 0

    gucs = await sync_to_async(autovacuum_gucs)(str(target.id))

    def effective(override: float | None, name: str) -> float:
        return gucs[name] if override is None else override

    eff_v_thresh = effective(av_v_thresh, "autovacuum_vacuum_threshold") + effective(
        av_v_scale, "autovacuum_vacuum_scale_factor"
    ) * (n_live or 0)
    max_threshold = effective(
        schema.autovacuum_vacuum_max_threshold if schema else None,
        "autovacuum_vacuum_max_threshold",
    )
    if max_threshold >= 0:
        eff_v_thresh = min(eff_v_thresh, max_threshold)
    eff_a_thresh = effective(av_a_thresh, "autovacuum_analyze_threshold") + effective(
        av_a_scale, "autovacuum_analyze_scale_factor"
    ) * (n_live or 0)
    vacuum_due = av_enabled and n_dead is not None and n_dead > eff_v_thresh
    analyze_due = av_enabled and n_mod is not None and n_mod > eff_a_thresh

    if schema is None or not schema.autovacuum_overrides_known:
        eff_v_thresh = eff_a_thresh = None
        vacuum_due = analyze_due = None

    return TableDetailOut(
        database=database,
        schema_name=schema_name,
        relation=relation,
        schema_sampled_at=schema.sampled_at if schema else None,
        table_comment=(schema.table_comment if schema else "") or "",
        is_partitioned=schema.is_partitioned if schema else False,
        is_hypertable=is_hypertable,
        hypertable=hypertable_block,
        partition_strategy=(schema.partition_strategy if schema else "") or "",
        partition_key=(schema.partition_key if schema else []) or [],
        partition_parent=partition_parent,
        partition_bounds=(schema.partition_bounds if schema else "") or "",
        columns=columns,
        stats_sampled_at=stats_sampled_at,
        stats_via_helper=stats_via_helper,
        indexes=indexes,
        partitions=partitions,
        size_sampled_at=_parse_dt(size.get("sampled_at")),
        total_bytes=size.get("total_bytes"),
        heap_bytes=size.get("heap_bytes"),
        toast_bytes=size.get("toast_bytes"),
        indexes_bytes=size.get("indexes_bytes"),
        bloat_sampled_at=_parse_dt(bloat.get("sampled_at")),
        n_live_tup=n_live,
        n_dead_tup=n_dead,
        dead_ratio=dead_ratio,
        last_vacuum=_parse_dt(bloat.get("last_vacuum")),
        last_autovacuum=_parse_dt(bloat.get("last_autovacuum")),
        last_analyze=_parse_dt(bloat.get("last_analyze")),
        n_mod_since_analyze=n_mod,
        last_autoanalyze=_parse_dt(bloat.get("last_autoanalyze")),
        autovacuum_enabled=av_enabled,
        autovacuum_vacuum_threshold=av_v_thresh,
        autovacuum_vacuum_scale_factor=av_v_scale,
        autovacuum_analyze_threshold=av_a_thresh,
        autovacuum_analyze_scale_factor=av_a_scale,
        autovacuum_freeze_max_age=av_freeze,
        frozen_xid_age=xid_age,
        effective_vacuum_threshold=eff_v_thresh,
        effective_analyze_threshold=eff_a_thresh,
        vacuum_due=vacuum_due,
        analyze_due=analyze_due,
        in_progress=extra["in_progress"],
        upd_24h=extra["upd_24h"],
        hot_upd_24h=extra["hot_upd_24h"],
        heap_hit_24h=extra["heap_hit_24h"],
        heap_read_24h=extra["heap_read_24h"],
        idx_hit_24h=extra["idx_hit_24h"],
        idx_read_24h=extra["idx_read_24h"],
        columns_truncated=getattr(schema, "columns_truncated", 0) if schema else 0,
        indexes_truncated=getattr(schema, "indexes_truncated", 0) if schema else 0,
        partitions_truncated=getattr(schema, "partitions_truncated", 0) if schema else 0,
        foreign_keys_truncated=schema.foreign_keys_truncated if schema else None,
    )


def _latest_hypertable_block(
    target_id: str,
    database: str,
    schema_name: str,
    relation: str,
    as_of: dt.datetime,
) -> HypertableDetailBlock | None:
    """Pull the most recent HypertableSnapshot row as of ``as_of`` and shape
    it into the response block."""
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT num_chunks, num_dimensions,
                   table_bytes, index_bytes, toast_bytes, total_bytes,
                   compression_enabled, num_compressed_chunks,
                   before_compression_total_bytes, after_compression_total_bytes
            FROM collection_hypertablesnapshot
            WHERE target_id = %s
              AND database = %s AND schema = %s AND hypertable = %s
              AND sampled_at <= %s
            ORDER BY sampled_at DESC LIMIT 1
            """,
            [target_id, database, schema_name, relation, as_of],
        )
        row = cur.fetchone()
    if row is None:
        return None
    (
        num_chunks,
        num_dimensions,
        table_bytes,
        index_bytes,
        toast_bytes,
        total_bytes,
        compression_enabled,
        num_compressed_chunks,
        before_bytes,
        after_bytes,
    ) = row
    ratio: float | None = None
    if compression_enabled and before_bytes > 0 and after_bytes > 0:
        ratio = float(before_bytes) / float(after_bytes)
    return HypertableDetailBlock(
        num_chunks=num_chunks or 0,
        num_dimensions=num_dimensions or 1,
        table_bytes=table_bytes or 0,
        index_bytes=index_bytes or 0,
        toast_bytes=toast_bytes or 0,
        total_bytes=total_bytes or 0,
        compression_enabled=bool(compression_enabled),
        num_compressed_chunks=num_compressed_chunks or 0,
        before_compression_total_bytes=before_bytes or 0,
        after_compression_total_bytes=after_bytes or 0,
        compression_ratio=ratio,
    )


def _parse_dt(v: str | dt.datetime | None) -> dt.datetime | None:
    """Accept a datetime or ISO timestamp and preserve missing values."""
    if v is None or v == "":
        return None
    if isinstance(v, dt.datetime):
        return v
    return dt.datetime.fromisoformat(v.replace("Z", "+00:00")) if isinstance(v, str) else None


class TableOperationBucket(TypedDict):
    bucket: dt.datetime
    seq_scan: int | None
    idx_scan: int | None
    writes: int | None
    n_live_tup: int | None
    n_dead_tup: int | None


def _fetch_ops(
    target_id: str,
    database: str,
    schema_name: str,
    relation: str,
    since_dt: dt.datetime,
    until_dt: dt.datetime,
    bucket_seconds: int,
) -> list[TableOperationBucket]:
    """Per-bucket ops series. Counters (seq_scan, idx_scan, n_tup_*) go
    through the hybrid delta CTE before bucket aggregation; the
    point-in-time bloat fields (n_live_tup, n_dead_tup) come from the
    write-on-change state source with locf across quiet buckets."""
    diffs_cte = identity_delta_cte(
        name="tbl_diffs",
        delta_table="collection_tableactivitydelta",
        identity_table="collection_relationidentity",
        natural_key=["schema", "relation"],
        counters=[
            ("seq_scan", "bigint"),
            ("idx_scan", "bigint"),
            ("n_tup_ins", "bigint"),
            ("n_tup_upd", "bigint"),
            ("n_tup_del", "bigint"),
        ],
        extra_where=f"AND database = %(database)s AND {_REL_PREDICATE_NAMED} {UNTIL_WHERE}",
        identity_columns=_REL_IDENTITY_COLUMNS,
    )
    history = state_history(
        relation_state_source,
        ("n_live_tup", "n_dead_tup"),
        predicate=f"database = %(database)s AND {_REL_PREDICATE_NAMED}",
    )
    idle = idle_counter_buckets(
        "tables",
        "collection_relationidentity",
        f"database = %(database)s AND {_REL_PREDICATE_NAMED}",
    )
    sql = f"""
        WITH {diffs_cte},
{BUCKET_GRID_CTE},
        diffs_bucketed AS (
            SELECT
                date_bin(make_interval(secs => %(bs)s), sampled_at, 'epoch') AS bucket,
                schema, relation,
                SUM(seq_scan)::bigint AS seq_scan,
                SUM(idx_scan)::bigint AS idx_scan,
                SUM(n_tup_ins + n_tup_upd + n_tup_del)::bigint AS writes
            FROM tbl_diffs
            GROUP BY bucket, schema, relation
        ),
        agg AS (
            SELECT bucket,
                SUM(seq_scan)::bigint   AS seq_scan,
                SUM(idx_scan)::bigint   AS idx_scan,
                SUM(writes)::bigint     AS writes
            FROM diffs_bucketed
            GROUP BY bucket
        ),
        bloat_agg AS (
            {history}
        ),
        idle AS ({idle})
        SELECT g.bucket, COALESCE(a.seq_scan, idle.zero) AS seq_scan,
               COALESCE(a.idx_scan, idle.zero) AS idx_scan, COALESCE(a.writes, idle.zero) AS writes,
               b.n_live_tup, b.n_dead_tup
        FROM grid g
        LEFT JOIN agg a USING (bucket)
        LEFT JOIN idle USING (bucket)
        LEFT JOIN bloat_agg b USING (bucket)
        ORDER BY g.bucket
    """
    params = {
        "bs": bucket_seconds,
        "since": since_dt,
        "until": until_dt,
        "target_id": target_id,
        "database": database,
        "schema_name": schema_name,
        "relation": relation,
    }
    return fetch_rows(sql, params, TableOperationBucket)


@router.get(
    "/{target_id}/tables/{database}/{schema_name}/{relation}/ops",
    response=TableOpsOut,
    operation_id="table_ops",
)
async def table_ops(
    request: HttpRequest,
    target_id: UUID,
    database: str,
    schema_name: str,
    relation: str,
    minutes: int = 60 * 24,
    until: dt.datetime | None = None,
    bucket_seconds: int | None = None,
) -> TableOpsOut:
    """Return bucketed table activity within the effective history window."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    bs = resolve_bucket_seconds(bucket_seconds, minutes=window.minutes, tier="full")

    rows = await sync_to_async(_fetch_ops)(
        str(target.id),
        database,
        schema_name,
        relation,
        window.since,
        window.until,
        bs,
    )

    points: list[TableOpsPoint] = []
    for r in rows:
        live = r["n_live_tup"]
        dead = r["n_dead_tup"]
        total = None if live is None or dead is None else live + dead
        points.append(
            TableOpsPoint(
                bucket=r["bucket"],
                seq_scan=r["seq_scan"],
                idx_scan=r["idx_scan"],
                writes=r["writes"],
                n_live_tup=live,
                n_dead_tup=dead,
                dead_ratio=(dead / total if total else 0.0)
                if dead is not None and total is not None
                else None,
            )
        )
    return TableOpsOut(since=window.since, bucket_seconds=bs, points=points)


def _fetch_size_series(
    target_id: str,
    database: str,
    schema_name: str,
    relation: str,
    since_dt: dt.datetime,
    until_dt: dt.datetime,
    bucket_seconds: int,
) -> list[TableSizeSeriesPoint]:
    """Reconstruct relation sizes from state history at each bucket boundary."""
    history = state_history(
        relation_size_source,
        ("total_bytes", "heap_bytes", "toast_bytes", "indexes_bytes"),
        predicate=f"database = %(database)s AND {_REL_PREDICATE_NAMED}",
    )
    sql = f"""
        WITH {BUCKET_GRID_CTE}, agg AS (
            {history}
        )
        SELECT g.bucket, a.total_bytes, a.heap_bytes, a.toast_bytes, a.indexes_bytes
        FROM grid g LEFT JOIN agg a USING (bucket)
        ORDER BY g.bucket
    """
    params = {
        "bs": bucket_seconds,
        "since": since_dt,
        "until": until_dt,
        "target_id": target_id,
        "database": database,
        "schema_name": schema_name,
        "relation": relation,
    }
    return fetch_models(sql, params, TableSizeSeriesPoint)


@router.get(
    "/{target_id}/tables/{database}/{schema_name}/{relation}/size_series",
    response=TableSizeSeriesOut,
    operation_id="table_size_series",
)
async def table_size_series(
    request: HttpRequest,
    target_id: UUID,
    database: str,
    schema_name: str,
    relation: str,
    minutes: int = 60 * 24,
    until: dt.datetime | None = None,
    bucket_seconds: int | None = None,
) -> TableSizeSeriesOut:
    """Return heap, index and TOAST sizes over the requested window."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    bs = resolve_bucket_seconds(bucket_seconds, minutes=window.minutes, tier="full")

    rows = await sync_to_async(_fetch_size_series)(
        str(target.id),
        database,
        schema_name,
        relation,
        window.since,
        window.until,
        bs,
    )

    return TableSizeSeriesOut(since=window.since, bucket_seconds=bs, points=rows)
