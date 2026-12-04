from __future__ import annotations

from typing import TYPE_CHECKING, TypedDict, cast

if TYPE_CHECKING:
    from apps.advisors.rules.indexes import CatalogIndex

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
from apps.api.sql import SqlParameter, fetch_models

from ..models import RelationSchemaSnapshot
from ._common import (
    BUCKET_GRID_CTE,
    INDEX_USAGE_COVERAGE,
    LIVE_STATE_WHERE,
    UNTIL_WHERE,
    UNUSED_INDEX_PREDICATE,
    UNUSED_MIN_WINDOW_MINUTES,
    Window,
    as_comparison,
    clamp_minutes,
    identity_delta_cte,
    index_size_source,
    resolve_as_of,
    resolve_bucket_seconds,
    resolve_compare_window,
    resolve_target,
    resolve_window,
    router,
    state_history,
)
from .schemas import (
    IndexDetailOut,
    IndexesPage,
    IndexInsightRow,
    IndexInsightRowWas,
    IndexMethodCount,
    IndexSummaryOut,
    IndexUsagePoint,
    IndexUsageSeriesOut,
)

_IDX_USAGE_COUNTERS = [
    ("idx_scan", "bigint"),
    ("idx_tup_read", "bigint"),
    ("idx_tup_fetch", "bigint"),
    ("idx_blks_read", "bigint"),
    ("idx_blks_hit", "bigint"),
]


def _idx_usage_cte(name: str, extra_where: str = "", *, parents: bool = False) -> str:
    """Join index deltas to relation and parent index identities."""
    key = ["database", "schema", "relation", "index_name"]
    ancestry = ["parent_schema", "parent_relation", "parent_index_name"]
    return identity_delta_cte(
        name=name,
        delta_table="collection_indexusagedelta",
        identity_table="collection_indexidentity",
        natural_key=key + ancestry if parents else key,
        counters=_IDX_USAGE_COUNTERS,
        extra_where=extra_where,
        identity_columns=key + ancestry,
    )


_SPARK_POINTS = 48
_SPARK_MIN_BUCKET_SECONDS = 300


def _spark_bucket_seconds(minutes: int) -> int:
    return max(_SPARK_MIN_BUCKET_SECONDS, (minutes * 60) // _SPARK_POINTS)


_SORT: dict[str, SortKey] = {
    "size_bytes": SortKey("size_bytes", "size_bytes"),
    "idx_scan": SortKey("idx_scan", "idx_scan"),
    "idx_tup_read": SortKey("idx_tup_read", "idx_tup_read"),
    "idx_blks_read": SortKey("idx_blks_read", "idx_blks_read"),
    "blks_per_scan": SortKey("blks_per_scan", "blks_per_scan_exact"),
    "index_name": SortKey("index_name", "_pk", text=True),
}


def _index_cte(compare: bool = False) -> str:
    """CTE chain ending in ``merged``: one row per index, rolled or expanded per
    the %(expanded)s param. Shared by the list and the summary so a tile can
    never disagree with the table under it. ``compare`` adds the comparison
    window's counters as `was_*`, rolled up the same way."""
    usage_cte = _idx_usage_cte("usage_diffs", UNTIL_WHERE)
    was_ctes = was_join = was_own = was_group = was_cols = ""
    if compare:
        cols = [c for c, _ in _IDX_USAGE_COUNTERS]
        sums = ", ".join(f"COALESCE(SUM({c}), 0)::bigint AS {c}" for c in cols)
        grain = ", ".join(
            f"CASE WHEN %(expanded)s OR parent_index_name = '' THEN {own} ELSE parent_{own} END"
            f" AS {own}"
            for own in ("schema", "relation", "index_name")
        )
        was_ctes = f"""
        {as_comparison(_idx_usage_cte("was_diffs", UNTIL_WHERE, parents=True))},
        was_usage AS (
            SELECT database, {grain}, {sums}
            FROM was_diffs
            GROUP BY 1, 2, 3, 4
        ),"""
        was_join = """
            LEFT JOIN was_usage w USING (database, schema, relation, index_name)"""
        was_own = "".join(f"\n                COALESCE(w.{c}, 0) AS was_{c}," for c in cols)
        was_group = "".join(f", z.was_{c}" for c in cols)
        was_cols = "".join(f"\n                z.was_{c}," for c in cols)
    return f"""
        latest_idx AS (
            SELECT DISTINCT ON (database, schema, relation, index_name)
                database, schema, relation, index_name,
                identity_id, parent_schema, parent_relation, parent_index_name,
                size_bytes, is_unique, is_primary, is_valid, sampled_at
            FROM {index_size_source(LIVE_STATE_WHERE)} src
            ORDER BY database, schema, relation, index_name, sampled_at DESC
        ),
        {usage_cte},{was_ctes}
        -- Access method lives in the catalog snapshot, not the size/usage
        -- samples. One row per index, so this is a join of the same cardinality
        -- as latest_idx rather than a per-row lookup. A stale entry for a
        -- dropped relation cannot leak in: the join keys on the full identity
        -- and latest_idx is already window-bounded.
        idx_method AS (
            SELECT rs.database, rs.schema, rs.relation,
                   ix ->> 'index_name' AS index_name,
                   COALESCE(ix ->> 'method', '') AS method
            FROM collection_relationschemasnapshot rs,
                 LATERAL jsonb_array_elements(rs.indexes::jsonb) ix
            WHERE rs.target_id = %(target_id)s
        ),
        usage AS (
            SELECT database, schema, relation, index_name,
                   COALESCE(SUM(idx_scan), 0)::bigint     AS idx_scan,
                   COALESCE(SUM(idx_tup_read), 0)::bigint AS idx_tup_read,
                   COALESCE(SUM(idx_tup_fetch), 0)::bigint AS idx_tup_fetch,
                   COALESCE(SUM(idx_blks_read), 0)::bigint AS idx_blks_read,
                   COALESCE(SUM(idx_blks_hit), 0)::bigint  AS idx_blks_hit
            FROM usage_diffs
            GROUP BY database, schema, relation, index_name
        ),
        -- Latest size joined to windowed usage, one row per physical index.
        size_usage AS (
            SELECT
                l.database, l.schema, l.relation, l.index_name,
                l.parent_schema, l.parent_relation, l.parent_index_name,
                l.size_bytes, l.is_unique, l.is_primary, l.is_valid, l.sampled_at,
                {INDEX_USAGE_COVERAGE} AS has_usage_history,
                COALESCE(u.idx_scan, 0)      AS idx_scan,
                COALESCE(u.idx_tup_read, 0)  AS idx_tup_read,
                COALESCE(u.idx_tup_fetch, 0) AS idx_tup_fetch,
                COALESCE(u.idx_blks_read, 0)  AS idx_blks_read,
                COALESCE(u.idx_blks_hit, 0)   AS idx_blks_hit,{was_own}
                -- Empty when no catalog snapshot covers this index yet. Left
                -- empty rather than defaulted to btree: guessing the method
                -- would be worse than admitting we do not know it.
                COALESCE(m.method, '') AS method
            FROM latest_idx l
            LEFT JOIN collection_indexusagecursor uc ON uc.identity_id = l.identity_id
            LEFT JOIN usage u USING (database, schema, relation, index_name)
            LEFT JOIN idx_method m USING (database, schema, relation, index_name){was_join}
        ),
        -- Rolled-up view (default): top-level indexes only, each one's own
        -- stats plus the sum of every leaf attributed to it via the
        -- denormalized parent_* columns. A partitioned or hypertable parent
        -- index carries ~0 scans and ~0 bytes on its own row (Postgres charges
        -- child scans to the leaf indexes); without this roll-up the parent
        -- looks unused and could be wrongly recommended for DROP - which would
        -- drop it from every partition. The parent index is authoritative for
        -- is_unique/is_primary/is_valid, so its own flags win.
        rolled AS (
            SELECT
                z.database, z.schema AS schema_name, z.relation, z.index_name,
                (z.size_bytes + COALESCE(SUM(c.size_bytes), 0))::bigint AS size_bytes,
                z.is_unique, z.is_primary, z.is_valid, z.method,
                (z.has_usage_history AND COALESCE(BOOL_AND(c.has_usage_history), TRUE))
                    AS has_usage_history,
                GREATEST(z.sampled_at, MAX(c.sampled_at)) AS sampled_at,
                (z.idx_scan      + COALESCE(SUM(c.idx_scan), 0))::bigint      AS idx_scan,
                (z.idx_tup_read  + COALESCE(SUM(c.idx_tup_read), 0))::bigint  AS idx_tup_read,
                (z.idx_tup_fetch + COALESCE(SUM(c.idx_tup_fetch), 0))::bigint AS idx_tup_fetch,
                (z.idx_blks_read + COALESCE(SUM(c.idx_blks_read), 0))::bigint AS idx_blks_read,
                (z.idx_blks_hit  + COALESCE(SUM(c.idx_blks_hit), 0))::bigint  AS idx_blks_hit,
                -- Ratio of the rolled-up sums, not the average of the leaves'
                -- ratios: a family's cost per scan is its total blocks over its
                -- total scans. Zero when never scanned, so the keyset sort has
                -- no NULLs to order around; the UI renders that case as "-"
                -- because cost-per-scan is undefined, not zero.
                CASE
                    WHEN (z.idx_scan + COALESCE(SUM(c.idx_scan), 0)) > 0
                    THEN (z.idx_blks_read + COALESCE(SUM(c.idx_blks_read), 0))::numeric
                         / (z.idx_scan + COALESCE(SUM(c.idx_scan), 0))
                    ELSE 0
                END AS blks_per_scan_exact,{was_cols}
                z.database || E'\\x01' || z.schema || E'\\x01' || z.relation
                    || E'\\x01' || z.index_name AS _pk
            FROM size_usage z
            LEFT JOIN size_usage c
              ON c.database = z.database
             AND c.parent_schema = z.schema
             AND c.parent_relation = z.relation
             AND c.parent_index_name = z.index_name
            WHERE z.parent_index_name = ''
            GROUP BY z.database, z.schema, z.relation, z.index_name,
                     z.size_bytes, z.is_unique, z.is_primary, z.is_valid, z.method,
                     z.has_usage_history, z.sampled_at, z.idx_scan, z.idx_tup_read, z.idx_tup_fetch,
                     z.idx_blks_read, z.idx_blks_hit{was_group}
        ),
        -- Expanded view: every physical index individually (spelunking mode).
        -- A partitioned or hypertable parent index is skipped: it carries ~0
        -- scans of its own (Postgres charges child scans to the leaves), so it
        -- would show as spuriously unused and invite a DROP that hits every
        -- partition. Its leaves are listed individually instead.
        expanded AS (
            SELECT
                z.database, z.schema AS schema_name, z.relation, z.index_name,
                z.size_bytes, z.is_unique, z.is_primary, z.is_valid, z.method,
                z.has_usage_history, z.sampled_at,
                z.idx_scan, z.idx_tup_read, z.idx_tup_fetch,
                z.idx_blks_read, z.idx_blks_hit,
                CASE
                    WHEN z.idx_scan > 0
                    THEN z.idx_blks_read::numeric / z.idx_scan
                    ELSE 0
                END AS blks_per_scan_exact,{was_cols}
                z.database || E'\\x01' || z.schema || E'\\x01' || z.relation
                    || E'\\x01' || z.index_name AS _pk
            FROM size_usage z
            WHERE NOT EXISTS (
                SELECT 1 FROM size_usage c
                WHERE c.database = z.database
                  AND c.parent_schema = z.schema
                  AND c.parent_relation = z.relation
                  AND c.parent_index_name = z.index_name
            )
        ),
        merged AS (
            SELECT * FROM rolled   WHERE %(expanded)s = FALSE
            UNION ALL
            SELECT * FROM expanded WHERE %(expanded)s = TRUE
        )"""


class IndexListRow(IndexInsightRow):
    sampled_at: dt.datetime


def _list_sql(compare: bool = False) -> str:
    """Limit the index page before collecting size history for its families."""
    family = """src.database = page.database AND (
        (src.schema, src.relation, src.index_name) =
            (page.schema_name, page.relation, page.index_name) OR
        (src.parent_schema, src.parent_relation, src.parent_index_name) =
            (page.schema_name, page.relation, page.index_name))"""
    history = state_history(
        index_size_source, ("size_bytes",), predicate=family, seconds="%(spark_bucket)s"
    )
    return f"""
        WITH {_index_cte(compare)},
        page AS (
            SELECT * FROM merged
            WHERE TRUE
            {{filters}}
            {{boundary}}
            ORDER BY {{order_by}}, _pk ASC
            LIMIT %(limit)s
        )
        SELECT page.*, page.blks_per_scan_exact::double precision AS blks_per_scan, COALESCE((
                SELECT array_agg(size_bytes ORDER BY bucket)
                FROM (
                    {history}
                ) hist
            ), ARRAY[]::bigint[]) AS size_history
        FROM page
        ORDER BY {{order_by}}, _pk ASC
    """


def _summary_sql() -> str:
    """Always the rolled view: counting the expanded view would tally every
    partition leaf separately and report a size the operator cannot act on."""
    return f"""
        WITH {_index_cte()}
        SELECT
            COUNT(*)::int                                     AS indexes_total,
            COALESCE(SUM(size_bytes), 0)::bigint              AS index_bytes,
            COUNT(*) FILTER (WHERE {UNUSED_INDEX_PREDICATE})::int  AS unused_count,
            COALESCE(SUM(size_bytes) FILTER (
                WHERE {UNUSED_INDEX_PREDICATE}
            ), 0)::bigint                                     AS unused_bytes,
            COUNT(*) FILTER (WHERE NOT is_valid)::int         AS invalid_count
        FROM merged
    """


def _methods_sql() -> str:
    """Access methods actually present, so the UI offers exactly the filters
    that can match. A hardcoded list would silently hide anything an extension
    installs - pgvector's hnsw and ivfflat, bloom, rum."""
    return f"""
        WITH {_index_cte()}
        SELECT method, COUNT(*)::int AS count
        FROM merged
        WHERE method <> ''
        GROUP BY method
        ORDER BY count DESC, method ASC
    """


class IndexCounts(TypedDict, total=False):
    indexes_total: int
    index_bytes: int
    unused_count: int
    unused_bytes: int
    invalid_count: int
    methods: list[IndexMethodCount]


def _fetch_summary(target_id: str, since_dt: dt.datetime, until: dt.datetime) -> IndexCounts:
    """Read index totals for the requested period."""
    params = {
        "target_id": target_id,
        "since": since_dt,
        "until": until,
        "as_of": until,
        "expanded": False,
    }
    with connection.cursor() as cur:
        cur.execute(_summary_sql(), params)
        cols = [c[0] for c in cur.description]
        row = cur.fetchone()
        summary = cast(IndexCounts, dict(zip(cols, row, strict=True)) if row else {})

        cur.execute(_methods_sql(), params)
        methods: list[tuple[str, int]] = cur.fetchall()
        summary["methods"] = [IndexMethodCount(method=m, count=n) for m, n in methods]
    return summary


@router.get(
    "/{target_id}/indexes/summary",
    response=IndexSummaryOut,
    operation_id="index_summary",
)
async def index_summary(
    request: HttpRequest, target_id: UUID, until: dt.datetime | None = None
) -> IndexSummaryOut:
    """Summarize index usage. The unused-index count and byte total use the same minimum
    observation window as the unused filter on the index list.
    """
    target = await resolve_target(request, target_id)
    window = UNUSED_MIN_WINDOW_MINUTES
    as_of = resolve_as_of(request, until)
    row = await sync_to_async(_fetch_summary)(
        str(target.id), as_of - dt.timedelta(minutes=window), as_of
    )
    return IndexSummaryOut(
        indexes_total=row.get("indexes_total", 0),
        index_bytes=row.get("index_bytes", 0),
        unused_count=row.get("unused_count", 0),
        unused_bytes=row.get("unused_bytes", 0),
        invalid_count=row.get("invalid_count", 0),
        methods=row.get("methods", []),
        unused_window_minutes=window,
    )


def _query(
    *,
    target_id: str,
    since_dt: dt.datetime,
    until: dt.datetime,
    was: Window | None,
    q: str | None,
    unused: bool,
    invalid: bool,
    method: str | None,
    expanded: bool,
    spark_bucket: int,
    sort_expr: str,
    descending: bool,
    cursor: tuple[Decimal | str, str] | None,
    limit: int,
) -> list[KeysetRow[IndexListRow]]:
    """Apply index filters and the keyset boundary before fetching a page."""
    filters: list[str] = []
    extra: dict[str, SqlParameter] = {
        "target_id": target_id,
        "since": since_dt,
        "until": until,
        "as_of": until,
        "expanded": expanded,
        "spark_bucket": spark_bucket,
    }
    if was is not None:
        extra["was_since"] = was.since
        extra["was_until"] = was.until
    if q:
        filters.append(
            "AND (index_name ILIKE %(q)s OR relation ILIKE %(q)s OR schema_name ILIKE %(q)s)"
        )
        extra["q"] = search_pattern(q)
    if unused:
        filters.append(f"AND {UNUSED_INDEX_PREDICATE}")
    if invalid:
        filters.append("AND NOT is_valid")
    if method:
        filters.append("AND method = %(method)s")
        extra["method"] = method
    boundary, order_by, params = keyset_clauses(
        sort_expr,
        descending,
        cursor,
        limit,
        extra_params=extra,
    )
    return execute_keyset(
        _list_sql(compare=was is not None),
        filters=filters,
        boundary=boundary,
        order_by=order_by,
        params=params,
        model=IndexListRow,
        comparison_model=IndexInsightRowWas,
        sort_expr=sort_expr,
    )


@router.get("/{target_id}/indexes", response=IndexesPage, operation_id="list_indexes")
async def indexes(
    request: HttpRequest,
    target_id: UUID,
    page: Query[PageParams],
    minutes: int = 60 * 24 * 7,
    until: dt.datetime | None = None,
    compare_until: dt.datetime | None = None,
    unused: bool = False,
    invalid: bool = False,
    method: str | None = None,
    expanded: bool = False,
) -> IndexesPage:
    """Index inventory + usage. By default partitioned-table and TimescaleDB
    parent indexes roll up their leaf/chunk indexes' scans and bytes, so a
    heavily-used partitioned index is never mislabelled "unused" (which would
    invite a DROP that removes it from every partition). ``?expanded=true``
    returns every physical index individually for spelunking."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, page_until(page.cursor, until))
    minutes, window_start = window.minutes, window.since
    was = None
    if unused and minutes < UNUSED_MIN_WINDOW_MINUTES:
        widened = resolve_window(request, UNUSED_MIN_WINDOW_MINUTES, window.until)
        minutes, window_start = widened.minutes, widened.since
    else:
        was = resolve_compare_window(request, window, compare_until)
    sort_key, descending = parse_sort(page.sort, _SORT, default="size_bytes")
    cursor = decode_cursor(page.cursor, sort_key)

    rows = await sync_to_async(_query)(
        target_id=str(target.id),
        since_dt=window_start,
        until=window.until,
        was=was,
        q=page.q,
        unused=unused,
        invalid=invalid,
        method=method,
        expanded=expanded,
        spark_bucket=_spark_bucket_seconds(minutes),
        sort_expr=sort_key.expr,
        descending=descending,
        cursor=cursor,
        limit=page.limit,
    )

    has_more = len(rows) > page.limit
    rows = rows[: page.limit]
    sampled_at = max((r.item.sampled_at for r in rows), default=None)
    items = [row.item for row in rows]
    next_cursor = None
    if has_more and rows:
        last = rows[-1]
        next_cursor = encode_cursor(last.sort_value, last.pk, pin=window.until.isoformat())
    return IndexesPage(
        items=items, next_cursor=next_cursor, since=window_start, sampled_at=sampled_at
    )


class IndexState(TypedDict):
    size_bytes: int | None
    is_primary: bool
    is_unique: bool
    is_valid: bool
    sampled_at: dt.datetime | None
    has_usage_history: bool
    idx_scan_7d: int
    idx_tup_read_7d: int
    idx_tup_fetch_7d: int


def _fetch_index_detail(
    target_id: str,
    database: str,
    schema_name: str,
    relation: str,
    index_name: str,
    usage_minutes: int,
    as_of: dt.datetime,
) -> IndexState:
    """Latest size + plan-limited usage for one logical index, as of ``as_of``.
    The flat OR predicate matches the index's own row AND every child index
    whose parent_* points back to it - partition parents roll up
    automatically, leaves stay leaf."""
    with connection.cursor() as cur:
        cur.execute(
            f"""
            WITH latest AS (
                SELECT DISTINCT ON (schema, relation, index_name)
                    identity_id, size_bytes, is_unique, is_primary, is_valid, sampled_at
                FROM {index_size_source(LIVE_STATE_WHERE)} src
                WHERE database = %(database)s AND {_INDEX_PREDICATE_NAMED}
                ORDER BY schema, relation, index_name, sampled_at DESC
            )
            SELECT
                COALESCE(SUM(size_bytes), 0)::bigint AS size_bytes,
                BOOL_OR(is_unique)                   AS is_unique,
                BOOL_OR(is_primary)                  AS is_primary,
                BOOL_AND(is_valid)                   AS is_valid,
                MAX(sampled_at)                      AS sampled_at,
                BOOL_AND({INDEX_USAGE_COVERAGE})      AS has_usage_history
            FROM latest
            LEFT JOIN collection_indexusagecursor uc USING (identity_id)
            """,
            {
                "target_id": target_id,
                "since": as_of - dt.timedelta(minutes=UNUSED_MIN_WINDOW_MINUTES),
                "as_of": as_of,
                "database": database,
                "schema_name": schema_name,
                "relation": relation,
                "index_name": index_name,
            },
        )
        latest: (
            tuple[int, bool | None, bool | None, bool | None, dt.datetime | None, bool | None]
            | None
        ) = cur.fetchone()

        usage_cte = _idx_usage_cte(
            "udiffs",
            extra_where=f"AND database = %(database)s AND {_INDEX_PREDICATE_NAMED} {UNTIL_WHERE}",
        )
        cur.execute(
            f"""
            WITH {usage_cte}
            SELECT COALESCE(SUM(idx_scan), 0)::bigint       AS idx_scan,
                   COALESCE(SUM(idx_tup_read), 0)::bigint   AS idx_tup_read,
                   COALESCE(SUM(idx_tup_fetch), 0)::bigint  AS idx_tup_fetch
            FROM udiffs
            """,
            {
                "target_id": target_id,
                "since": as_of - dt.timedelta(minutes=usage_minutes),
                "until": as_of,
                "database": database,
                "schema_name": schema_name,
                "relation": relation,
                "index_name": index_name,
            },
        )
        usage: tuple[int, int, int] = cur.fetchone() or (0, 0, 0)
    return {
        "size_bytes": latest[0] if latest else None,
        "is_unique": latest is not None and latest[1] is True,
        "is_primary": latest is not None and latest[2] is True,
        "is_valid": latest is None or latest[3] is not False,
        "sampled_at": latest[4] if latest else None,
        "has_usage_history": bool(latest and latest[5]),
        "idx_scan_7d": usage[0] or 0,
        "idx_tup_read_7d": usage[1] or 0,
        "idx_tup_fetch_7d": usage[2] or 0,
    }


_INDEX_PREDICATE_NAMED = (
    "(   (schema = %(schema_name)s AND relation = %(relation)s "
    "        AND index_name = %(index_name)s)"
    " OR (parent_schema = %(schema_name)s AND parent_relation = %(relation)s "
    "        AND parent_index_name = %(index_name)s))"
)


@router.get(
    "/{target_id}/indexes/{database}/{schema_name}/{relation}/{index_name}",
    response=IndexDetailOut,
    operation_id="index_detail",
)
async def index_detail(
    request: HttpRequest,
    target_id: UUID,
    database: str,
    schema_name: str,
    relation: str,
    index_name: str,
    until: dt.datetime | None = None,
) -> IndexDetailOut:
    """Resolve an index definition and size at the requested time."""
    target = await resolve_target(request, target_id)
    as_of = resolve_as_of(request, until)

    schema = await RelationSchemaSnapshot.objects.filter(
        target=target, database=database, schema=schema_name, relation=relation
    ).afirst()

    definition = ""
    method = ""
    columns: list[str] = []
    parent_idx: CatalogIndex | None = None
    if schema is not None:
        for ix in schema.indexes or []:
            if ix.get("index_name") == index_name:
                parent_idx = ix
                definition = ix.get("definition") or ""
                method = ix.get("method") or ""
                columns = ix.get("columns") or []
                break

    usage_minutes = clamp_minutes(request, UNUSED_MIN_WINDOW_MINUTES)
    extra = await sync_to_async(_fetch_index_detail)(
        str(target.id),
        database,
        schema_name,
        relation,
        index_name,
        usage_minutes,
        as_of,
    )

    if parent_idx is not None:
        extra["is_unique"] = parent_idx.get("is_unique", extra["is_unique"])
        extra["is_primary"] = parent_idx.get("is_primary", extra["is_primary"])
        extra["is_valid"] = parent_idx.get("is_valid", extra["is_valid"])

    return IndexDetailOut(
        database=database,
        schema_name=schema_name,
        relation=relation,
        index_name=index_name,
        definition=definition,
        method=method,
        columns=columns,
        is_unique=extra["is_unique"],
        is_primary=extra["is_primary"],
        is_valid=extra["is_valid"],
        sampled_at=extra["sampled_at"],
        size_bytes=extra["size_bytes"],
        has_usage_history=extra["has_usage_history"],
        usage_window_minutes=usage_minutes,
        idx_scan_7d=extra["idx_scan_7d"],
        idx_tup_read_7d=extra["idx_tup_read_7d"],
        idx_tup_fetch_7d=extra["idx_tup_fetch_7d"],
        parent_exists=schema is not None,
    )


def _fetch_index_usage_series(
    target_id: str,
    database: str,
    schema_name: str,
    relation: str,
    index_name: str,
    since_dt: dt.datetime,
    until: dt.datetime,
    bucket_seconds: int,
) -> list[IndexUsagePoint]:
    """Per-bucket usage series. The diffs CTE yields per-sample
    increments within each reset partition; we then bucket-sum them
    across every matching leaf (own row or parent rollup, picked by the
    OR predicate)."""
    usage_cte = _idx_usage_cte(
        "udiffs",
        extra_where=f"AND database = %(database)s AND {_INDEX_PREDICATE_NAMED} {UNTIL_WHERE}",
    )
    history = state_history(
        index_size_source,
        ("size_bytes",),
        predicate=f"database = %(database)s AND {_INDEX_PREDICATE_NAMED}",
    )
    sql = f"""
        WITH {usage_cte},
{BUCKET_GRID_CTE},
        agg AS (
            SELECT
                date_bin(make_interval(secs => %(bs)s), sampled_at, 'epoch') AS bucket,
                SUM(idx_scan)::bigint      AS idx_scan,
                SUM(idx_tup_read)::bigint  AS idx_tup_read,
                SUM(idx_tup_fetch)::bigint AS idx_tup_fetch,
                SUM(idx_blks_read)::bigint AS idx_blks_read,
                SUM(idx_blks_hit)::bigint  AS idx_blks_hit
            FROM udiffs
            GROUP BY bucket
        ),
        -- Size is a gauge, so it cannot come from the delta CTE. Rolled up the
        -- same way the list is: latest per physical index within a bucket,
        -- then summed across the index and every leaf attributed to it.
        sizes AS (
            {history}
        ),
        -- Deltas are zero-suppressed at ingest, so an idle index has no rows
        -- at all. A bucket where the target demonstrably reported (any
        -- database sample) renders as a real 0; a bucket with no telemetry
        -- at all stays NULL and charts as a gap.
        alive AS (
            SELECT DISTINCT
                date_bin(make_interval(secs => %(bs)s), sampled_at, 'epoch') AS bucket,
                0::bigint AS zero
            FROM collection_databasesample
            WHERE target_id = %(target_id)s
              AND sampled_at >= %(since)s
              AND sampled_at < %(until)s
        )
        SELECT g.bucket,
               COALESCE(a.idx_scan, al.zero)      AS idx_scan,
               COALESCE(a.idx_tup_read, al.zero)  AS idx_tup_read,
               COALESCE(a.idx_tup_fetch, al.zero) AS idx_tup_fetch,
               COALESCE(a.idx_blks_read, al.zero) AS idx_blks_read,
               COALESCE(a.idx_blks_hit, al.zero)  AS idx_blks_hit,
               s.size_bytes
        FROM grid g
        LEFT JOIN agg a USING (bucket)
        LEFT JOIN sizes s USING (bucket)
        LEFT JOIN alive al USING (bucket)
        ORDER BY g.bucket
    """
    params = {
        "bs": bucket_seconds,
        "target_id": target_id,
        "since": since_dt,
        "until": until,
        "database": database,
        "schema_name": schema_name,
        "relation": relation,
        "index_name": index_name,
    }
    return fetch_models(sql, params, IndexUsagePoint)


@router.get(
    "/{target_id}/indexes/{database}/{schema_name}/{relation}/{index_name}/usage",
    response=IndexUsageSeriesOut,
    operation_id="index_usage_series",
)
async def index_usage_series(
    request: HttpRequest,
    target_id: UUID,
    database: str,
    schema_name: str,
    relation: str,
    index_name: str,
    minutes: int = 60 * 24 * 7,
    until: dt.datetime | None = None,
    bucket_seconds: int | None = None,
) -> IndexUsageSeriesOut:
    """Return scans and I/O counters for an index across time buckets."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    bs = resolve_bucket_seconds(bucket_seconds, minutes=window.minutes, tier="full")

    rows = await sync_to_async(_fetch_index_usage_series)(
        str(target.id),
        database,
        schema_name,
        relation,
        index_name,
        window.since,
        window.until,
        bs,
    )
    return IndexUsageSeriesOut(since=window.since, bucket_seconds=bs, points=rows)
