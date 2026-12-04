from __future__ import annotations

import datetime as dt
from typing import TypedDict
from uuid import UUID

from asgiref.sync import sync_to_async
from django.http import HttpRequest

from apps.api.sql import fetch_models, fetch_rows

from ._common import (
    BUCKET_GRID_CTE,
    SAMPLE_INTERVAL_SECONDS,
    UNTIL_WHERE,
    clamp,
    identity_delta_cte,
    resolve_block_size,
    resolve_bucket_seconds,
    resolve_target,
    resolve_window,
    router,
)
from .schemas import (
    IoBreakdownOut,
    IoBreakdownRow,
    IoHeadline,
    IoObjectRow,
    IoObjectsOut,
    IoSeriesOut,
    IoSeriesPoint,
)

_IO_COUNTERS = [
    ("reads", "bigint"),
    ("writes", "bigint"),
    ("extends", "bigint"),
    ("hits", "bigint"),
    ("evictions", "bigint"),
    ("reuses", "bigint"),
    ("writebacks", "bigint"),
    ("fsyncs", "bigint"),
    ("read_time_ms", "float8"),
    ("write_time_ms", "float8"),
    ("fsync_time_ms", "float8"),
]


class IoTotals(TypedDict):
    backend_type: str
    object: str
    context: str
    observed_secs: float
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


class IoFlags(TypedDict):
    pg_version_num: int | None
    track_io_timing: bool | None


def _io_flags(target_id: str) -> IoFlags:
    """Pull server_version_num + track_io_timing from the latest
    ServerSettingsSnapshot. Returned as primitives so the headline endpoint
    can decide whether to flip the banner without re-reading the JSON
    payload on the client."""
    from ..models import ServerSettingsSnapshot

    try:
        row = ServerSettingsSnapshot.objects.get(target_id=target_id)
    except ServerSettingsSnapshot.DoesNotExist:
        return {"pg_version_num": None, "track_io_timing": None}
    pg_ver: int | None = None
    track_io: bool | None = None
    for s in row.settings or []:
        name = s.get("name")
        value = (s.get("value") or "").strip()
        if name == "server_version_num":
            try:
                pg_ver = int(value)
            except ValueError:
                pg_ver = None
        elif name == "track_io_timing":
            track_io = value.lower() in ("on", "true", "1")
    return {"pg_version_num": pg_ver, "track_io_timing": track_io}


def _io_source(extra_where: str = "") -> str:
    return identity_delta_cte(
        "diffs",
        delta_table="collection_iodelta",
        identity_table="collection_ioidentity",
        natural_key=["backend_type", "object", "context"],
        counters=_IO_COUNTERS,
        extra_where=extra_where,
    )


def _io(target_id: str, since_dt: dt.datetime, until_dt: dt.datetime) -> list[IoTotals]:
    """Return I/O totals and the observed time span for each source. The span includes the
    collection interval ending at the first sample.
    """
    sums = ",\n                   ".join(
        f"COALESCE(SUM({c}), 0)::{cast} AS {c}" for c, cast in _IO_COUNTERS
    )
    cadence = SAMPLE_INTERVAL_SECONDS["metrics"]
    sql = f"""
            WITH {_io_source(UNTIL_WHERE)}
            SELECT backend_type, object, context,
                   {sums},
                   EXTRACT(EPOCH FROM (
                       MAX(MAX(sampled_at)) OVER () - MIN(MIN(sampled_at)) OVER ()
                   ))::float8 + {cadence} AS observed_secs
            FROM diffs
            GROUP BY backend_type, object, context
            ORDER BY (COALESCE(SUM(reads), 0) + COALESCE(SUM(writes), 0)) DESC
            """
    return fetch_rows(sql, {"target_id": target_id, "since": since_dt, "until": until_dt}, IoTotals)


def _io_breakdown_rows(rows: list[IoTotals]) -> list[IoBreakdownRow]:
    """Attach the derived columns to each per-source row. Null when the
    inputs aren't there - clients render '-' rather than mis-claiming a
    0.0 % when track_io_timing is off."""
    out: list[IoBreakdownRow] = []
    for r in rows:
        reads = r.get("reads") or 0
        writes = r.get("writes") or 0
        hits = r.get("hits") or 0
        reuses = r.get("reuses") or 0
        evictions = r.get("evictions") or 0
        read_t = r.get("read_time_ms") or 0.0
        write_t = r.get("write_time_ms") or 0.0
        read_lat = (read_t / reads) if (reads > 0 and read_t > 0) else None
        write_lat = (write_t / writes) if (writes > 0 and write_t > 0) else None
        chr_ = (hits / (hits + reads)) if (hits + reads) > 0 else None
        reuse_rate = (reuses / (reuses + evictions)) if (reuses + evictions) > 0 else None
        out.append(
            IoBreakdownRow(
                backend_type=r["backend_type"],
                object=r["object"],
                context=r["context"],
                reads=reads,
                writes=writes,
                extends=r.get("extends") or 0,
                hits=hits,
                evictions=evictions,
                reuses=reuses,
                writebacks=r.get("writebacks") or 0,
                fsyncs=r.get("fsyncs") or 0,
                read_time_ms=read_t,
                write_time_ms=write_t,
                fsync_time_ms=r.get("fsync_time_ms") or 0.0,
                read_lat_ms=read_lat,
                write_lat_ms=write_lat,
                cache_hit_ratio=chr_,
                reuse_rate=reuse_rate,
            )
        )
    return out


def _io_headline(target_id: str, rows: list[IoTotals]) -> IoHeadline:
    """Window-wide rates, ratios and flags, rolled up from the same rows the
    breakdown lists. Takes the rows rather than fetching them: the headline
    and the breakdown were separate endpoints running the identical
    aggregate, which meant paying for it twice on every page load."""
    flags = _io_flags(target_id)
    reads = sum(r.get("reads") or 0 for r in rows)
    writes = sum(r.get("writes") or 0 for r in rows)
    hits = sum(r.get("hits") or 0 for r in rows)
    read_t = sum(r.get("read_time_ms") or 0.0 for r in rows)
    write_t = sum(r.get("write_time_ms") or 0.0 for r in rows)
    # Divide by the span the deltas actually cover, not the requested window:
    # a target with 10 minutes of history queried at minutes=60 would
    # otherwise report a ~6x under-count. max(..., 1.0) guards the empty
    # case, where the sums are 0 anyway.
    secs = max(float(rows[0].get("observed_secs") or 0.0) if rows else 0.0, 1.0)
    chr_ = (hits / (hits + reads)) if (hits + reads) > 0 else None
    read_lat = (read_t / reads) if (reads > 0 and read_t > 0) else None
    write_lat = (write_t / writes) if (writes > 0 and write_t > 0) else None
    return IoHeadline(
        pg_version_num=flags["pg_version_num"],
        track_io_timing=flags["track_io_timing"],
        has_data=bool(rows),
        reads_per_sec=reads / secs,
        writes_per_sec=writes / secs,
        read_lat_ms=read_lat,
        write_lat_ms=write_lat,
        cache_hit_ratio=chr_,
    )


def _io_breakdown(target_id: str, since_dt: dt.datetime, until_dt: dt.datetime) -> IoBreakdownOut:
    """Combine server-wide I/O totals with detailed counters."""
    rows = _io(target_id, since_dt, until_dt)
    return IoBreakdownOut(
        since=since_dt, headline=_io_headline(target_id, rows), rows=_io_breakdown_rows(rows)
    )


@router.get(
    "/{target_id}/io/breakdown",
    response=IoBreakdownOut,
    operation_id="io_breakdown",
)
async def io_breakdown(
    request: HttpRequest, target_id: UUID, minutes: int = 60, until: dt.datetime | None = None
) -> IoBreakdownOut:
    """Per-source rows plus the window headline. One aggregate serves both."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    return await sync_to_async(_io_breakdown)(str(target.id), window.since, window.until)


def _io_series(
    target_id: str, since_dt: dt.datetime, until_dt: dt.datetime, bs: int
) -> list[IoSeriesPoint]:
    """Sum increments by backend type and bucket across all objects and contexts. Backend types
    with no activity in the window have no series.
    """
    sql = f"""
        WITH {_io_source(UNTIL_WHERE)},
{BUCKET_GRID_CTE},
        agg AS (
            SELECT
                date_bin(make_interval(secs => %(bs)s), sampled_at, 'epoch') AS bucket,
                backend_type,
                SUM(reads)::bigint           AS reads,
                SUM(writes)::bigint          AS writes,
                SUM(read_time_ms)::float8    AS read_time_ms,
                SUM(write_time_ms)::float8   AS write_time_ms
            FROM diffs
            GROUP BY bucket, backend_type
        ),
        backend_types AS (
            SELECT DISTINCT backend_type FROM agg
        )
        SELECT g.bucket, bt.backend_type,
               -- A bucket with no delta row from any backend type stays NULL so
               -- the chart gaps rather than drawing a real zero; within a bucket
               -- that did report, a backend type with no row is a genuine zero.
               -- Cluster-wide silence means the agent was down: the checkpointer
               -- and autovacuum keep pg_stat_io moving on any live server.
               CASE WHEN d.bucket IS NULL THEN NULL
                    ELSE COALESCE(a.reads, 0) END::bigint          AS reads,
               CASE WHEN d.bucket IS NULL THEN NULL
                    ELSE COALESCE(a.writes, 0) END::bigint         AS writes,
               CASE WHEN d.bucket IS NULL THEN NULL
                    ELSE COALESCE(a.read_time_ms, 0) END::float8   AS read_time_ms,
               CASE WHEN d.bucket IS NULL THEN NULL
                    ELSE COALESCE(a.write_time_ms, 0) END::float8  AS write_time_ms
        FROM grid g
        CROSS JOIN backend_types bt
        LEFT JOIN agg a ON a.bucket = g.bucket AND a.backend_type = bt.backend_type
        LEFT JOIN (SELECT DISTINCT bucket FROM agg) d ON d.bucket = g.bucket
        ORDER BY g.bucket, bt.backend_type
    """
    return fetch_models(
        sql,
        {"bs": bs, "target_id": target_id, "since": since_dt, "until": until_dt},
        IoSeriesPoint,
    )


@router.get(
    "/{target_id}/io/series",
    response=IoSeriesOut,
    operation_id="io_series",
)
async def io_series(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 60,
    until: dt.datetime | None = None,
    bucket_seconds: int | None = None,
) -> IoSeriesOut:
    """Return I/O increments at the requested time resolution."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    bs = resolve_bucket_seconds(bucket_seconds, minutes=window.minutes, tier="metrics")
    rows = await sync_to_async(_io_series)(str(target.id), window.since, window.until, bs)
    return IoSeriesOut(since=window.since, bucket_seconds=bs, points=rows)


_IO_OBJECTS_MAX = 50

_IO_OBJECTS_SQL = """
    WITH table_objs AS (
        SELECT
            'table'::text AS kind,
            ii.database,
            COALESCE(NULLIF(ii.parent_schema, ''), ii.schema)     AS schema_name,
            COALESCE(NULLIF(ii.parent_relation, ''), ii.relation) AS relation,
            ''::text AS index_name,
            SUM(d.heap_blks_read + d.toast_blks_read + d.tidx_blks_read)::bigint AS blks_read,
            SUM(d.heap_blks_hit  + d.toast_blks_hit  + d.tidx_blks_hit)::bigint  AS blks_hit
        FROM collection_tableiodelta d
        JOIN collection_relationidentity ii ON ii.id = d.identity_id
        WHERE d.target_id = %(target_id)s
          AND d.sampled_at >= %(since)s AND d.sampled_at < %(until)s
        GROUP BY 1, 2, 3, 4, 5
    ),
    index_objs AS (
        SELECT
            'index'::text AS kind,
            ii.database,
            COALESCE(NULLIF(ii.parent_schema, ''), ii.schema)         AS schema_name,
            COALESCE(NULLIF(ii.parent_relation, ''), ii.relation)     AS relation,
            COALESCE(NULLIF(ii.parent_index_name, ''), ii.index_name) AS index_name,
            SUM(d.idx_blks_read)::bigint AS blks_read,
            SUM(d.idx_blks_hit)::bigint  AS blks_hit
        FROM collection_indexusagedelta d
        JOIN collection_indexidentity ii ON ii.id = d.identity_id
        WHERE d.target_id = %(target_id)s
          AND d.sampled_at >= %(since)s AND d.sampled_at < %(until)s
        GROUP BY 1, 2, 3, 4, 5
    )
    SELECT kind, database, schema_name, relation, index_name, blks_read, blks_hit
    FROM (SELECT * FROM table_objs UNION ALL SELECT * FROM index_objs) merged
    -- Ranked by read pressure: an object served entirely from cache is not an
    -- I/O concern and would only push the real offenders off the list.
    WHERE blks_read > 0
    ORDER BY blks_read DESC, blks_hit DESC, database, schema_name, relation, index_name
    LIMIT %(limit)s
"""


def _io_objects(
    target_id: str, since_dt: dt.datetime, until_dt: dt.datetime, limit: int
) -> list[IoObjectRow]:
    """Summarize PostgreSQL I/O by object."""
    return fetch_models(
        _IO_OBJECTS_SQL,
        {"target_id": target_id, "since": since_dt, "until": until_dt, "limit": limit},
        IoObjectRow,
    )


@router.get(
    "/{target_id}/io/objects",
    response=IoObjectsOut,
    operation_id="io_objects",
)
async def io_objects(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 60,
    until: dt.datetime | None = None,
    limit: int = 20,
) -> IoObjectsOut:
    """Named-object read attribution: which tables and indexes served the most
    blocks from outside the buffer pool over the window. This is the click-
    through the pg_stat_io page cannot offer - a block counted as read missed
    shared_buffers but may still have come from the OS page cache, so treat it
    as an upper bound on physical I/O."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    limit = clamp(limit, lo=1, hi=_IO_OBJECTS_MAX)
    rows = await sync_to_async(_io_objects)(str(target.id), window.since, window.until, limit)
    block_size = await sync_to_async(resolve_block_size)(str(target.id))
    return IoObjectsOut(
        since=window.since,
        block_size=block_size,
        objects=rows,
    )
