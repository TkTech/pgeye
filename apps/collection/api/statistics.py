from __future__ import annotations

import datetime as dt
from decimal import Decimal
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import connection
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
from apps.api.sql import SqlParameter
from apps.ingest.coverage import extended_stats_sources

from ._common import (
    LIVE_STATE_WHERE,
    UNTIL_WHERE,
    Window,
    as_comparison,
    autovacuum_gucs,
    identity_delta_cte,
    relation_state_source,
    resolve_as_of,
    resolve_compare_window,
    resolve_target,
    resolve_window,
    router,
)
from .schemas import (
    StatsCoverageOut,
    StatsRelationRow,
    StatsRelationRowWas,
    StatsRelationsPage,
)

_SORT: dict[str, SortKey] = {
    "seq_scan": SortKey("seq_scan", "seq_scan"),
    "idx_scan": SortKey("idx_scan", "idx_scan"),
    "n_live_tup": SortKey("n_live_tup", "n_live_tup"),
    "analyzed_columns": SortKey("analyzed_columns", "analyzed_columns"),
    "n_mod_since_analyze": SortKey("n_mod_since_analyze", "n_mod_since_analyze"),
    "last_analyze": SortKey("last_analyze", "last_analyze_epoch"),
    "relation": SortKey("relation", "_pk", text=True),
}

_TBL_COUNTERS = [
    ("seq_scan", "bigint"),
    ("idx_scan", "bigint"),
]


def _diffs_cte(name: str) -> str:
    return identity_delta_cte(
        name=name,
        delta_table="collection_tableactivitydelta",
        identity_table="collection_relationidentity",
        natural_key=["database", "schema", "relation"],
        counters=_TBL_COUNTERS,
        extra_where=UNTIL_WHERE,
    )


def _build_sql(compare: bool = False) -> str:
    """Combine table activity with planner statistics and optional comparison metrics."""
    diffs = _diffs_cte("tbl_diffs")
    was_ctes = was_columns = was_join = ""
    if compare:
        was_ctes = f"""
{as_comparison(_diffs_cte("was_diffs"))},
was AS (
    SELECT
        database, schema, relation,
        COALESCE(SUM(seq_scan), 0)::bigint AS seq_scan,
        COALESCE(SUM(idx_scan), 0)::bigint AS idx_scan
    FROM was_diffs
    GROUP BY database, schema, relation
),"""
        was_columns = """
        COALESCE(w.seq_scan, 0)::bigint AS was_seq_scan,
        COALESCE(w.idx_scan, 0)::bigint AS was_idx_scan,"""
        was_join = """
    LEFT JOIN was w
      ON w.database = sn.database AND w.schema = sn.schema AND w.relation = sn.relation"""
    return f"""
WITH
{diffs},{was_ctes}
activity AS (
    SELECT
        database, schema, relation,
        COALESCE(SUM(seq_scan), 0)::bigint AS seq_scan,
        COALESCE(SUM(idx_scan), 0)::bigint AS idx_scan
    FROM tbl_diffs
    GROUP BY database, schema, relation
),
latest_bloat AS (
    SELECT DISTINCT ON (database, schema, relation)
        database, schema, relation,
        n_live_tup, last_analyze, last_autoanalyze, n_mod_since_analyze
    -- Staleness-bounded: a live relation heartbeats well inside this, so
    -- this both scopes the scan and drops relations that no longer exist.
    FROM {relation_state_source(LIVE_STATE_WHERE)} src
    ORDER BY database, schema, relation, sampled_at DESC
),
base AS (
    SELECT
        sn.database,
        sn.schema   AS schema_name,
        sn.relation,
        jsonb_array_length(sn.columns)::int AS total_columns,
        -- DISTINCT because a partitioned parent carries both an inherited
        -- and a non-inherited row per column.
        COALESCE((
            SELECT count(DISTINCT e->>'name')
            -- pg_stats lists only analyzed columns, so count them all: an
            -- all-NULL (or point/xml) column reads n_distinct=0 but is analyzed.
            FROM jsonb_array_elements(cs.columns) e
        ), 0)::int AS analyzed_columns,
        cs.sampled_at AS stats_sampled_at,
        COALESCE(cs.via_helper, FALSE) AS via_helper,
        COALESCE(b.n_live_tup, 0)::bigint AS n_live_tup,
        GREATEST(b.last_analyze, b.last_autoanalyze) AS last_analyze,
        COALESCE(EXTRACT(EPOCH FROM GREATEST(b.last_analyze, b.last_autoanalyze)), 0)::bigint
            AS last_analyze_epoch,
        COALESCE(b.n_mod_since_analyze, 0)::bigint AS n_mod_since_analyze,
        COALESCE(a.seq_scan, 0)::bigint AS seq_scan,
        COALESCE(a.idx_scan, 0)::bigint AS idx_scan,{was_columns}
        sn.database || E'\\x01' || sn.schema || E'\\x01' || sn.relation AS _pk
    FROM collection_relationschemasnapshot sn
    -- INNER: the schema snapshot is never pruned, so intersect against a
    -- fresh state row to drop dropped/renamed relations.
    JOIN latest_bloat b
      ON b.database = sn.database AND b.schema = sn.schema AND b.relation = sn.relation
    LEFT JOIN collection_relationcolumnstats cs
      ON cs.target_id = sn.target_id
     AND cs.database = sn.database AND cs.schema = sn.schema AND cs.relation = sn.relation
     AND cs.columns <> '[]'
    LEFT JOIN activity a
      ON a.database = sn.database AND a.schema = sn.schema AND a.relation = sn.relation{was_join}
    WHERE sn.target_id = %(target_id)s
      -- Zero-column relations exist (TimescaleDB's invalidation tables) and
      -- can never carry statistics, so they are noise here.
      AND jsonb_array_length(sn.columns) > 0
)
SELECT *
FROM base
WHERE TRUE
{{filters}}
{{boundary}}
ORDER BY {{order_by}}, _pk ASC
LIMIT %(limit)s
"""


_SQL = _build_sql()
_SQL_COMPARE = _build_sql(compare=True)


def _query(
    *,
    target_id: str,
    since_dt: dt.datetime,
    until_dt: dt.datetime,
    compare: Window | None,
    q: str | None,
    database: str | None,
    schema_name: str | None,
    missing_stats: bool,
    sort_expr: str,
    descending: bool,
    cursor: tuple[Decimal | str, str] | None,
    limit: int,
) -> list[KeysetRow[StatsRelationRow]]:
    """Apply database and relation filters before paginating planner statistics."""
    filters: list[str] = []
    extra: dict[str, SqlParameter] = {
        "target_id": target_id,
        "since": since_dt,
        "until": until_dt,
        "as_of": until_dt,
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
    if q:
        filters.append(
            "AND (database ILIKE %(q)s OR schema_name ILIKE %(q)s OR relation ILIKE %(q)s)"
        )
        extra["q"] = search_pattern(q)
    if missing_stats:
        filters.append("AND analyzed_columns < total_columns")

    boundary, order_by, params = keyset_clauses(
        sort_expr, descending, cursor, limit, extra_params=extra
    )
    return execute_keyset(
        _SQL if compare is None else _SQL_COMPARE,
        filters=filters,
        boundary=boundary,
        order_by=order_by,
        params=params,
        model=StatsRelationRow,
        comparison_model=StatsRelationRowWas,
        sort_expr=sort_expr,
    )


@router.get(
    "/{target_id}/statistics/relations",
    response=StatsRelationsPage,
    operation_id="list_stats_relations",
)
async def stats_relations(
    request: HttpRequest,
    target_id: UUID,
    page: Query[PageParams],
    minutes: int = 60 * 24,
    until: dt.datetime | None = None,
    compare_until: dt.datetime | None = None,
    database: str | None = None,
    schema_name: str | None = None,
    missing_stats: bool = False,
) -> StatsRelationsPage:
    """One row per relation the catalog knows about, with how much of it has
    statistics. ``missing_stats=true`` narrows to relations where some column
    has never been analyzed."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, page_until(page.cursor, until))
    compare = resolve_compare_window(request, window, compare_until)
    sort_key, descending = parse_sort(page.sort, _SORT, default="seq_scan")
    cursor = decode_cursor(page.cursor, sort_key)

    rows = await sync_to_async(_query)(
        target_id=str(target.id),
        since_dt=window.since,
        until_dt=window.until,
        compare=compare,
        q=page.q,
        database=database,
        schema_name=schema_name,
        missing_stats=missing_stats,
        sort_expr=sort_key.expr,
        descending=descending,
        cursor=cursor,
        limit=page.limit,
    )

    has_more = len(rows) > page.limit
    rows = rows[: page.limit]
    items = [row.item for row in rows]
    next_cursor = None
    if has_more and rows:
        last = rows[-1]
        next_cursor = encode_cursor(last.sort_value, last.pk, pin=window.until.isoformat())
    return StatsRelationsPage(items=items, next_cursor=next_cursor)


@router.get(
    "/{target_id}/statistics/coverage",
    response=StatsCoverageOut,
    operation_id="get_stats_coverage",
)
async def stats_coverage(
    request: HttpRequest, target_id: UUID, until: dt.datetime | None = None
) -> StatsCoverageOut:
    """Drives the "statistics are incomplete" banner. via_helper is true only
    when every relation carrying stats was read through the helper."""
    target = await resolve_target(request, target_id)
    return await _coverage(str(target.id), resolve_as_of(request, until))


_COVERAGE_SQL = f"""
WITH latest_bloat AS (
    SELECT DISTINCT ON (database, schema, relation)
        database, schema, relation, n_live_tup, n_mod_since_analyze
    -- Staleness-bounded: a live relation heartbeats well inside this, so
    -- this both scopes the scan and drops relations that no longer exist.
    FROM {relation_state_source(LIVE_STATE_WHERE)} src
    ORDER BY database, schema, relation, sampled_at DESC
),
rels AS (
    SELECT
        jsonb_array_length(sn.columns)::int AS total_columns,
        COALESCE((
            SELECT count(DISTINCT e->>'name')
            -- pg_stats lists only analyzed columns, so count them all: an
            -- all-NULL (or point/xml) column reads n_distinct=0 but is analyzed.
            FROM jsonb_array_elements(cs.columns) e
        ), 0)::int AS analyzed_columns,
        (cs.columns <> '[]' OR cs.extended_statistics <> '[]') AS has_stats,
        -- Postgres' own autoanalyze trigger condition. Per-table reloptions
        -- override the defaults; NULL there means "no override, use the GUC".
        COALESCE(b.n_mod_since_analyze, 0) > (
            COALESCE(sn.autovacuum_analyze_threshold, %(av_ana_thresh)s)
            + COALESCE(sn.autovacuum_analyze_scale_factor, %(av_ana_scale)s)
              * COALESCE(b.n_live_tup, 0)
        ) AS is_stale
    FROM collection_relationschemasnapshot sn
    -- INNER: intersect the never-pruned schema snapshot against a fresh
    -- state row so dropped/renamed relations leave the coverage counts.
    JOIN latest_bloat b
      ON b.database = sn.database AND b.schema = sn.schema AND b.relation = sn.relation
    LEFT JOIN collection_relationcolumnstats cs
      ON cs.target_id = sn.target_id
     AND cs.database = sn.database AND cs.schema = sn.schema AND cs.relation = sn.relation
    WHERE sn.target_id = %(target_id)s
      -- A relation with no columns can never carry statistics.
      AND jsonb_array_length(sn.columns) > 0
)
SELECT
    count(*)::int,
    count(*) FILTER (WHERE has_stats)::int,
    count(*) FILTER (WHERE analyzed_columns = 0)::int,
    count(*) FILTER (WHERE is_stale)::int,
    COALESCE(sum(total_columns), 0)::int,
    COALESCE(sum(analyzed_columns), 0)::int
FROM rels
"""


@sync_to_async
def _coverage(target_id: str, as_of: dt.datetime) -> StatsCoverageOut:
    """Count relations with planner statistics using the target's autovacuum settings."""
    gucs = autovacuum_gucs(target_id)
    with connection.cursor() as cur:
        cur.execute(
            _COVERAGE_SQL,
            {
                "target_id": target_id,
                "as_of": as_of,
                "av_ana_thresh": gucs["autovacuum_analyze_threshold"],
                "av_ana_scale": gucs["autovacuum_analyze_scale_factor"],
            },
        )
        coverage: tuple[int, int, int, int, int, int] = cur.fetchone()
        total, with_stats, never, stale, cols_total, cols_analyzed = coverage
        cur.execute(
            """
            SELECT bool_and(via_helper), max(sampled_at)
            FROM collection_relationcolumnstats
            WHERE target_id = %s AND (columns <> '[]' OR extended_statistics <> '[]')
            """,
            [target_id],
        )
        latest: tuple[bool | None, dt.datetime | None] = cur.fetchone()
        via_helper, sampled_at = latest
    return StatsCoverageOut(
        relations_total=total or 0,
        relations_with_stats=with_stats or 0,
        relations_never_analyzed=never or 0,
        relations_stale=stale or 0,
        columns_total=cols_total or 0,
        columns_analyzed=cols_analyzed or 0,
        via_helper=bool(via_helper),
        extended_stats_sources=extended_stats_sources(target_id),
        stats_sampled_at=sampled_at,
    )
