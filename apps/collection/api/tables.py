from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import TypedDict
from uuid import UUID

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Query

from apps.api.pagination import (
    KeysetRow,
    PageParams,
    SortKey,
    decode_cursor,
    encode_cursor,
    execute_keyset,
    keyset_clauses,
    page_until,
    parse_sort,
    search_pattern,
)
from apps.api.sql import SqlParameter, fetch_models, fetch_rows

from ._common import (
    BUCKET_GRID_CTE,
    LIVE_STATE_WHERE,
    RELATION_STATE_STALENESS_MINUTES,
    UNTIL_WHERE,
    Window,
    as_comparison,
    identity_delta_cte,
    relation_size_source,
    relation_state_source,
    resolve_bucket_seconds,
    resolve_compare_window,
    resolve_target,
    resolve_window,
    router,
    state_history,
)
from .schemas import (
    TableRow,
    TableRowWas,
    TablesPage,
    TableSummaryOut,
    TableSummaryRef,
    TableTotalSizePoint,
    TableTotalSizeSeriesOut,
)

_SORT: dict[str, SortKey] = {
    "total_bytes": SortKey("total_bytes", "total_bytes"),
    "growth_bytes": SortKey("growth_bytes", "growth_bytes"),
    "seq_scan": SortKey("seq_scan", "seq_scan"),
    "idx_scan": SortKey("idx_scan", "idx_scan"),
    "dead_ratio": SortKey("dead_ratio", "dead_ratio"),
    "last_vacuum": SortKey("last_vacuum", "last_any_vacuum_epoch"),
    "n_live_tup": SortKey("n_live_tup", "n_live_tup"),
    "n_dead_tup": SortKey("n_dead_tup", "n_dead_tup"),
    "relation": SortKey("relation", "_pk", text=True),
}

_TBL_COUNTERS = [
    ("seq_scan", "bigint"),
    ("idx_scan", "bigint"),
    ("n_tup_ins", "bigint"),
    ("n_tup_upd", "bigint"),
    ("n_tup_del", "bigint"),
]


def _table_diffs_cte(name: str = "tbl_diffs") -> str:
    return identity_delta_cte(
        name=name,
        delta_table="collection_tableactivitydelta",
        identity_table="collection_relationidentity",
        natural_key=["database", "schema", "relation", "parent_schema", "parent_relation"],
        counters=_TBL_COUNTERS,
        extra_where=UNTIL_WHERE,
    )


def _compare_ctes() -> str:
    """Aggregate the comparison window at the same granularity as the current period."""
    sums = ",\n        ".join(f"COALESCE(SUM({c}), 0)::bigint AS {c}" for c, _ in _TBL_COUNTERS)
    was = ",\n        ".join(f"COALESCE(w.{c}, 0)::bigint AS was_{c}" for c, _ in _TBL_COUNTERS)
    return f""",
{as_comparison(_table_diffs_cte("was_diffs"))},
-- Same grain as the row: the whole family when rolled up, else the relation.
was AS (
    SELECT
        database,
        CASE WHEN %(expanded)s THEN schema
             ELSE COALESCE(NULLIF(parent_schema, ''), schema) END AS schema,
        CASE WHEN %(expanded)s THEN relation
             ELSE COALESCE(NULLIF(parent_relation, ''), relation) END AS relation,
        {sums}
    FROM was_diffs
    GROUP BY 1, 2, 3
),
compared AS (
    SELECT
        m.*,
        {was}
    FROM merged m
    LEFT JOIN was w
      ON (w.database, w.schema, w.relation) = (m.database, m.schema_name, m.relation)
)"""


def _tables_cte(compare: bool = False) -> str:
    """The list's CTE chain, ending at ``merged`` (and ``compared``). Shared
    with the summary so its tiles agree with the table under them."""
    diffs = _table_diffs_cte()
    compare_ctes = _compare_ctes() if compare else ""
    ttl = f"make_interval(mins => {RELATION_STATE_STALENESS_MINUTES})"
    opening = relation_size_source(f"AND sampled_at BETWEEN %(since)s - {ttl} AND %(since)s")
    return f"""
WITH
-- Each latest_* CTE pulls parent_schema / parent_relation directly off
-- the leaf row (denormalized at collection time), so the rolled CTE
-- can self-join to find each parent's descendants without ever
-- touching the schema-snapshot table.
latest_size AS (
    SELECT DISTINCT ON (database, schema, relation)
        database, schema, relation,
        parent_schema, parent_relation,
        total_bytes, heap_bytes, toast_bytes, indexes_bytes
    -- Staleness-bounded: a live relation heartbeats well inside this, so
    -- this both scopes the scan and drops relations that no longer exist.
    FROM {relation_size_source(LIVE_STATE_WHERE)} ls
    ORDER BY database, schema, relation, sampled_at DESC
),
opening_size AS (
    SELECT DISTINCT ON (database, schema, relation)
        database, schema, relation, parent_schema, parent_relation, total_bytes
    FROM {opening} opening
    ORDER BY database, schema, relation, sampled_at DESC
),
opening_family AS (
    SELECT database, COALESCE(NULLIF(parent_schema, ''), schema) AS schema,
           COALESCE(NULLIF(parent_relation, ''), relation) AS relation,
           SUM(total_bytes) AS total_bytes
    FROM opening_size GROUP BY 1, 2, 3
),
-- Without a seed, measure a newly observed table from its first known size.
first_in_window AS (
    SELECT DISTINCT ON (database, schema, relation)
        database, schema, relation, total_bytes
    FROM {relation_size_source(f"AND sampled_at >= %(since)s {UNTIL_WHERE}")} sizes
    ORDER BY database, schema, relation, sampled_at
),
growth AS (
    SELECT s.database, s.schema, s.relation,
           s.total_bytes - COALESCE(o.total_bytes, f.total_bytes, s.total_bytes) AS growth_bytes
    FROM latest_size s LEFT JOIN opening_size o USING (database, schema, relation)
    LEFT JOIN first_in_window f USING (database, schema, relation)
),
latest_bloat AS (
    SELECT DISTINCT ON (database, schema, relation)
        database, schema, relation,
        parent_schema, parent_relation,
        n_live_tup, n_dead_tup, last_vacuum, last_autovacuum, last_analyze
    -- Staleness-bounded: a live relation heartbeats well inside this, so
    -- this both scopes the scan and drops relations that no longer exist.
    FROM {relation_state_source(LIVE_STATE_WHERE)} src
    ORDER BY database, schema, relation, sampled_at DESC
),
{diffs},
activity AS (
    SELECT
        database, schema, relation,
        MAX(parent_schema)   AS parent_schema,
        MAX(parent_relation) AS parent_relation,
        COALESCE(SUM(seq_scan), 0)::bigint   AS seq_scan,
        COALESCE(SUM(idx_scan), 0)::bigint   AS idx_scan,
        COALESCE(SUM(n_tup_ins), 0)::bigint  AS n_tup_ins,
        COALESCE(SUM(n_tup_upd), 0)::bigint  AS n_tup_upd,
        COALESCE(SUM(n_tup_del), 0)::bigint  AS n_tup_del
    FROM tbl_diffs
    GROUP BY database, schema, relation
),
-- Per-relation merged row. parent_schema / parent_relation come from
-- whichever CTE saw the leaf first; they're stable per (db, schema,
-- relation) so any source is fine.
base AS (
    SELECT
        COALESCE(s.database, b.database, a.database) AS database,
        COALESCE(s.schema,   b.schema,   a.schema)   AS schema_name,
        COALESCE(s.relation, b.relation, a.relation) AS relation,
        COALESCE(a.seq_scan, 0)::bigint               AS seq_scan,
        COALESCE(a.idx_scan, 0)::bigint               AS idx_scan,
        COALESCE(a.n_tup_ins, 0)::bigint              AS n_tup_ins,
        COALESCE(a.n_tup_upd, 0)::bigint              AS n_tup_upd,
        COALESCE(a.n_tup_del, 0)::bigint              AS n_tup_del,
        COALESCE(b.n_live_tup, 0)::bigint             AS n_live_tup,
        COALESCE(b.n_dead_tup, 0)::bigint             AS n_dead_tup,
        b.last_vacuum,
        b.last_autovacuum,
        b.last_analyze,
        COALESCE(s.total_bytes,   0)::bigint          AS total_bytes,
        COALESCE(s.heap_bytes,    0)::bigint          AS heap_bytes,
        COALESCE(s.toast_bytes,   0)::bigint          AS toast_bytes,
        COALESCE(s.indexes_bytes, 0)::bigint          AS indexes_bytes,
        COALESCE(g.growth_bytes,  0)::bigint          AS growth_bytes,
        COALESCE(s.parent_schema, b.parent_schema, a.parent_schema, '')     AS parent_schema,
        COALESCE(s.parent_relation, b.parent_relation, a.parent_relation, '') AS parent_relation
    FROM latest_size s
    FULL OUTER JOIN latest_bloat b
      ON s.database=b.database AND s.schema=b.schema AND s.relation=b.relation
    FULL OUTER JOIN activity a
      ON COALESCE(s.database, b.database) = a.database
     AND COALESCE(s.schema,   b.schema)   = a.schema
     AND COALESCE(s.relation, b.relation) = a.relation
    LEFT JOIN growth g
      ON g.database = COALESCE(s.database, b.database, a.database)
     AND g.schema   = COALESCE(s.schema,   b.schema,   a.schema)
     AND g.relation = COALESCE(s.relation, b.relation, a.relation)
    -- A live relation has a fresh size or state row; require one so a
    -- relation dropped earlier in the window can't reappear through its
    -- stale activity deltas alone.
    WHERE s.database IS NOT NULL OR b.database IS NOT NULL
),
-- Rolled-up view: top-level relations only, with each one's own counters
-- plus the sum of every descendant (partition / chunk) pointing at it.
-- A non-partitioned table appears unchanged (no children attach).
rolled AS (
    SELECT
        z.database,
        z.schema_name,
        z.relation,
        (z.seq_scan   + COALESCE(SUM(c.seq_scan),   0))::bigint AS seq_scan,
        (z.idx_scan   + COALESCE(SUM(c.idx_scan),   0))::bigint AS idx_scan,
        (z.n_tup_ins  + COALESCE(SUM(c.n_tup_ins),  0))::bigint AS n_tup_ins,
        (z.n_tup_upd  + COALESCE(SUM(c.n_tup_upd),  0))::bigint AS n_tup_upd,
        (z.n_tup_del  + COALESCE(SUM(c.n_tup_del),  0))::bigint AS n_tup_del,
        (z.n_live_tup + COALESCE(SUM(c.n_live_tup), 0))::bigint AS n_live_tup,
        (z.n_dead_tup + COALESCE(SUM(c.n_dead_tup), 0))::bigint AS n_dead_tup,
        CASE
            WHEN (z.n_live_tup + COALESCE(SUM(c.n_live_tup),0)
                + z.n_dead_tup + COALESCE(SUM(c.n_dead_tup),0)) > 0
            THEN (z.n_dead_tup + COALESCE(SUM(c.n_dead_tup),0))::float
                / (z.n_live_tup + COALESCE(SUM(c.n_live_tup),0)
                 + z.n_dead_tup + COALESCE(SUM(c.n_dead_tup),0))
            ELSE 0
        END AS dead_ratio,
        GREATEST(z.last_vacuum,     MAX(c.last_vacuum))     AS last_vacuum,
        GREATEST(z.last_autovacuum, MAX(c.last_autovacuum)) AS last_autovacuum,
        GREATEST(z.last_analyze,    MAX(c.last_analyze))    AS last_analyze,
        COALESCE(EXTRACT(EPOCH FROM GREATEST(
            GREATEST(z.last_vacuum,     MAX(c.last_vacuum)),
            GREATEST(z.last_autovacuum, MAX(c.last_autovacuum))
        )), 0)::bigint AS last_any_vacuum_epoch,
        (z.total_bytes   + COALESCE(SUM(c.total_bytes),   0))::bigint AS total_bytes,
        (z.heap_bytes    + COALESCE(SUM(c.heap_bytes),    0))::bigint AS heap_bytes,
        (z.toast_bytes   + COALESCE(SUM(c.toast_bytes),   0))::bigint AS toast_bytes,
        (z.indexes_bytes + COALESCE(SUM(c.indexes_bytes), 0))::bigint AS indexes_bytes,
        COALESCE(z.total_bytes + COALESCE(SUM(c.total_bytes), 0) - o.total_bytes,
                 z.growth_bytes + COALESCE(SUM(c.growth_bytes), 0))::bigint AS growth_bytes,
        z.database || E'\\x01' || z.schema_name || E'\\x01' || z.relation AS _pk
    FROM base z
    LEFT JOIN opening_family o
      ON (o.database, o.schema, o.relation) = (z.database, z.schema_name, z.relation)
    LEFT JOIN base c
      ON c.database        = z.database
     AND c.parent_schema   = z.schema_name
     AND c.parent_relation = z.relation
    -- Parentless rows in Timescale's internal schema are compression
    -- implementation objects (compress_hyper_* and friends), not tables an
    -- operator recognizes; linked chunks still roll up via the join above.
    WHERE z.parent_relation = '' AND z.schema_name <> '_timescaledb_internal'
    GROUP BY z.database, z.schema_name, z.relation,
             z.seq_scan, z.idx_scan, z.n_tup_ins, z.n_tup_upd, z.n_tup_del,
             z.n_live_tup, z.n_dead_tup,
             z.last_vacuum, z.last_autovacuum, z.last_analyze,
             z.total_bytes, z.heap_bytes, z.toast_bytes, z.indexes_bytes,
             z.growth_bytes, o.total_bytes
),
-- Raw, every-row view. Same shape as rolled.
expanded AS (
    SELECT
        database, schema_name, relation,
        seq_scan, idx_scan, n_tup_ins, n_tup_upd, n_tup_del,
        n_live_tup, n_dead_tup,
        CASE WHEN (n_live_tup + n_dead_tup) > 0
            THEN n_dead_tup::float / (n_live_tup + n_dead_tup)
            ELSE 0 END                                AS dead_ratio,
        last_vacuum, last_autovacuum, last_analyze,
        COALESCE(EXTRACT(EPOCH FROM GREATEST(last_vacuum, last_autovacuum)), 0)::bigint
                                                       AS last_any_vacuum_epoch,
        total_bytes, heap_bytes, toast_bytes, indexes_bytes, growth_bytes,
        database || E'\\x01' || schema_name || E'\\x01' || relation AS _pk
    FROM base
    -- Spelunking mode lists linked chunks individually, but orphan rows in
    -- Timescale's internal schema stay hidden here too.
    WHERE NOT (schema_name = '_timescaledb_internal' AND parent_relation = '')
),
merged AS (
    SELECT * FROM rolled   WHERE %(expanded)s = FALSE
    UNION ALL
    SELECT * FROM expanded WHERE %(expanded)s = TRUE
){compare_ctes}"""


def _build_sql(compare: bool = False) -> str:
    """Select current or compared table metrics before applying the page boundary."""
    return f"""{_tables_cte(compare)}
SELECT *
FROM {"compared" if compare else "merged"}
WHERE TRUE
{{filters}}
{{boundary}}
ORDER BY {{order_by}}, _pk ASC
LIMIT %(limit)s
"""


_SQL = _build_sql()
_SQL_COMPARE = _build_sql(compare=True)

_SEQ_SCAN_MIN_BYTES = 10 * 1024 * 1024


def _top_sql(kind: str, column: str, where: str) -> str:
    return f"""(
        SELECT '{kind}' AS kind, database, schema_name, relation, {column} AS value
        FROM merged
        WHERE {where}
        ORDER BY {column} DESC, _pk ASC
        LIMIT 1
    )"""


_SUMMARY_SQL = f"""{_tables_cte()},
totals AS (
    SELECT
        COUNT(*)::int                          AS tables_total,
        COALESCE(SUM(total_bytes), 0)::bigint  AS total_bytes,
        COALESCE(SUM(growth_bytes), 0)::bigint AS growth_bytes,
        COALESCE(SUM(seq_scan), 0)::bigint     AS seq_scan,
        COALESCE(SUM(idx_scan), 0)::bigint     AS idx_scan,
        COALESCE(SUM(n_live_tup), 0)::bigint   AS live_tuples,
        COALESCE(SUM(n_dead_tup), 0)::bigint   AS dead_tuples
    FROM merged
),
tops AS (
    {_top_sql("top_growth", "growth_bytes", "growth_bytes > 0")}
    UNION ALL
    {_top_sql("top_seq_scan", "seq_scan", f"seq_scan > 0 AND total_bytes >= {_SEQ_SCAN_MIN_BYTES}")}
    UNION ALL
    {_top_sql("top_dead", "n_dead_tup", "n_dead_tup > 0")}
)
SELECT totals.*, tops.kind, tops.database, tops.schema_name, tops.relation, tops.value
FROM totals LEFT JOIN tops ON TRUE
"""

_LISTED = "NOT (schema = '_timescaledb_internal' AND parent_relation = '')"

_TOTAL_SIZE_SQL = f"""
WITH {BUCKET_GRID_CTE}, totals AS (
    {state_history(relation_size_source, ("total_bytes",), predicate=_LISTED)}
)
SELECT g.bucket, totals.total_bytes
FROM grid g LEFT JOIN totals USING (bucket)
ORDER BY g.bucket
"""


def _query(
    *,
    target_id: str,
    since_dt: dt.datetime,
    until_dt: dt.datetime,
    compare: Window | None,
    q: str | None,
    database: str | None,
    schema_name: str | None,
    relation: str | None,
    never_vacuumed: bool,
    dead_above_20: bool,
    unused_idx: bool,
    sort_expr: str,
    descending: bool,
    cursor: tuple[Decimal | str, str] | None,
    limit: int,
    expanded: bool,
) -> list[KeysetRow[TableRow]]:
    """Apply table filters, ordering and cursor limits to the selected window."""
    filters: list[str] = []
    extra: dict[str, SqlParameter] = {
        "target_id": target_id,
        "since": since_dt,
        "until": until_dt,
        "as_of": until_dt,
        "expanded": expanded,
    }
    if compare is not None:
        extra["was_since"] = compare.since
        extra["was_until"] = compare.until
    if database:
        filters.append("AND database = %(database)s")
        extra["database"] = database
    if schema_name:
        filters.append("AND schema_name = %(schema_name)s")
        extra["schema_name"] = schema_name
    if relation:
        filters.append("AND relation = %(relation)s")
        extra["relation"] = relation
    if q:
        filters.append(
            "AND (database ILIKE %(q)s OR schema_name ILIKE %(q)s OR relation ILIKE %(q)s)"
        )
        extra["q"] = search_pattern(q)
    if never_vacuumed:
        filters.append("AND last_vacuum IS NULL AND last_autovacuum IS NULL")
    if dead_above_20:
        filters.append("AND dead_ratio > 0.2")
    if unused_idx:
        filters.append("AND idx_scan = 0")

    boundary, order_by, params = keyset_clauses(
        sort_expr,
        descending,
        cursor,
        limit,
        extra_params=extra,
    )
    return execute_keyset(
        _SQL if compare is None else _SQL_COMPARE,
        filters=filters,
        boundary=boundary,
        order_by=order_by,
        params=params,
        model=TableRow,
        comparison_model=TableRowWas,
        sort_expr=sort_expr,
    )


@router.get("/{target_id}/tables", response=TablesPage, operation_id="list_tables")
async def tables(
    request: HttpRequest,
    target_id: UUID,
    page: Query[PageParams],
    minutes: int = 60 * 24,
    until: dt.datetime | None = None,
    compare_until: dt.datetime | None = None,
    database: str | None = None,
    schema_name: str | None = None,
    relation: str | None = None,
    never_vacuumed: bool = False,
    dead_above_20: bool = False,
    unused_idx: bool = False,
    expanded: bool = False,
) -> TablesPage:
    """When ``expanded`` is false (default) partition children and
    TimescaleDB chunks are summed into their parent - a hypertable
    appears as one row with its real total counters rather than 0s
    plus a sea of `_hyper_*` chunks. ``?expanded=true`` returns every
    relation individually."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, page_until(page.cursor, until))
    compare = resolve_compare_window(request, window, compare_until)
    sort_key, descending = parse_sort(page.sort, _SORT, default="total_bytes")
    cursor = decode_cursor(page.cursor, sort_key)

    rows = await sync_to_async(_query)(
        target_id=str(target.id),
        since_dt=window.since,
        until_dt=window.until,
        compare=compare,
        q=page.q,
        database=database,
        schema_name=schema_name,
        relation=relation,
        never_vacuumed=never_vacuumed,
        dead_above_20=dead_above_20,
        unused_idx=unused_idx,
        sort_expr=sort_key.expr,
        descending=descending,
        cursor=cursor,
        limit=page.limit,
        expanded=expanded,
    )

    has_more = len(rows) > page.limit
    rows = rows[: page.limit]
    items = [row.item for row in rows]
    next_cursor = None
    if has_more and rows:
        last = rows[-1]
        next_cursor = encode_cursor(last.sort_value, last.pk, pin=window.until.isoformat())
    return TablesPage(items=items, next_cursor=next_cursor)


class TableSummary(TypedDict):
    tables_total: int
    total_bytes: int
    growth_bytes: int
    seq_scan: int
    idx_scan: int
    live_tuples: int
    dead_tuples: int
    kind: str | None
    database: str | None
    schema_name: str | None
    relation: str | None
    value: int | None


@router.get("/{target_id}/tables/summary", response=TableSummaryOut, operation_id="table_summary")
async def table_summary(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 60 * 24,
    until: dt.datetime | None = None,
) -> TableSummaryOut:
    """Tiles for the tables page, over the rolled-up list: sizes and tuple
    counts as of the window's end, scans and growth across it."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    rows = await sync_to_async(fetch_rows)(
        _SUMMARY_SQL,
        {
            "target_id": str(target.id),
            "since": window.since,
            "until": window.until,
            "as_of": window.until,
            "expanded": False,
        },
        TableSummary,
    )
    tops = {
        r["kind"]: TableSummaryRef(
            database=r["database"],
            schema_name=r["schema_name"],
            relation=r["relation"],
            value=r["value"],
        )
        for r in rows
        if r["kind"] is not None
        and r["database"] is not None
        and r["schema_name"] is not None
        and r["relation"] is not None
        and r["value"] is not None
    }
    totals = rows[0]
    return TableSummaryOut(
        tables_total=totals["tables_total"],
        total_bytes=totals["total_bytes"],
        growth_bytes=totals["growth_bytes"],
        seq_scan=totals["seq_scan"],
        idx_scan=totals["idx_scan"],
        live_tuples=totals["live_tuples"],
        dead_tuples=totals["dead_tuples"],
        top_growth=tops.get("top_growth"),
        top_seq_scan=tops.get("top_seq_scan"),
        top_dead=tops.get("top_dead"),
    )


@router.get(
    "/{target_id}/tables/size-series",
    response=TableTotalSizeSeriesOut,
    operation_id="table_total_size_series",
)
async def table_total_size_series(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 60 * 24,
    until: dt.datetime | None = None,
    bucket_seconds: int | None = None,
) -> TableTotalSizeSeriesOut:
    """Total relation size across the target over the window."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    bs = resolve_bucket_seconds(bucket_seconds, minutes=window.minutes, tier="full")
    rows = await sync_to_async(fetch_models)(
        _TOTAL_SIZE_SQL,
        {"target_id": str(target.id), "since": window.since, "until": window.until, "bs": bs},
        TableTotalSizePoint,
    )
    return TableTotalSizeSeriesOut(since=window.since, bucket_seconds=bs, points=rows)
