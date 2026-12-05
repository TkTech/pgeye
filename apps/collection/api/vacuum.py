from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import TypedDict, cast
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import connection
from django.http import HttpRequest
from django.utils import timezone
from ninja import Query
from ninja.errors import HttpError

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
from apps.api.sql import SqlParameter, fetch_rows

from ._common import (
    BUCKET_GRID_CTE,
    LIVE_STATE_WHERE,
    SAMPLE_INTERVAL_SECONDS,
    autovacuum_gucs,
    clamp_minutes,
    freshness_horizon,
    latest_ceiling,
    relation_state_source,
    resolve_as_of,
    resolve_block_size,
    resolve_bucket_seconds,
    resolve_target,
    resolve_window,
    router,
    state_history,
)
from .schemas import (
    DeadTuplePoint,
    DeadTupleSeriesOut,
    VacuumAnalyzerPage,
    VacuumAnalyzerRow,
    VacuumProgressOut,
    VacuumProgressRow,
    VacuumRunDetailOut,
    VacuumRunsWidePage,
    VacuumRunWideRow,
    VacuumSummaryOut,
)
from .schemas.vacuum import VacuumRunSamplePoint

_SORT: dict[str, SortKey] = {
    "dead_ratio": SortKey("dead_ratio", "dead_ratio"),
    "n_dead_tup": SortKey("n_dead_tup", "n_dead_tup"),
    "n_mod_since_analyze": SortKey("n_mod_since_analyze", "n_mod_since_analyze"),
    "frozen_xid_age": SortKey("frozen_xid_age", "frozen_xid_age"),
    "last_vacuum": SortKey("last_vacuum", "last_any_vacuum_epoch"),
    "relation": SortKey("relation", "_pk", text=True),
}

_ANALYZER_CTE = f"""latest_bloat AS (
    SELECT DISTINCT ON (database, schema, relation)
        identity_id, database, schema, relation,
        n_live_tup, n_dead_tup, n_mod_since_analyze,
        last_vacuum, last_autovacuum, last_analyze, last_autoanalyze
    FROM {relation_state_source(LIVE_STATE_WHERE)} src
    ORDER BY database, schema, relation, sampled_at DESC
),
in_progress AS (
    SELECT DISTINCT ON (database, schema, relation) database, schema, relation
    FROM collection_vacuumprogresssample
    WHERE target_id = %(target_id)s
      AND sampled_at >= %(fresh_cutoff)s
      AND sampled_at <= %(fresh_until)s
    ORDER BY database, schema, relation, sampled_at DESC
),
merged AS (
    SELECT
        s.database, s.schema AS schema_name, s.relation,
        COALESCE(b.n_live_tup, 0)             AS n_live_tup,
        COALESCE(b.n_dead_tup, 0)             AS n_dead_tup,
        CASE WHEN (COALESCE(b.n_live_tup,0) + COALESCE(b.n_dead_tup,0)) > 0
            THEN COALESCE(b.n_dead_tup,0)::float
                 / (COALESCE(b.n_live_tup,0) + COALESCE(b.n_dead_tup,0))
            ELSE 0 END                         AS dead_ratio,
        COALESCE(b.n_mod_since_analyze, 0)    AS n_mod_since_analyze,
        b.last_vacuum, b.last_autovacuum, b.last_analyze, b.last_autoanalyze,
        s.autovacuum_enabled,
        s.autovacuum_vacuum_threshold,
        s.autovacuum_vacuum_scale_factor,
        s.autovacuum_analyze_threshold,
        s.autovacuum_analyze_scale_factor,
        s.autovacuum_freeze_max_age,
        COALESCE(c.frozen_xid_age, s.frozen_xid_age) AS frozen_xid_age,
        (CASE WHEN s.autovacuum_overrides_known THEN s.autovacuum_enabled
            AND b.n_dead_tup IS NOT NULL
            AND b.n_dead_tup > LEAST(
                NULLIF(COALESCE(s.autovacuum_vacuum_max_threshold, %(av_vac_max)s), -1),
                COALESCE(s.autovacuum_vacuum_threshold, %(av_vac_thresh)s)
                + COALESCE(s.autovacuum_vacuum_scale_factor, %(av_vac_scale)s)
                  * COALESCE(b.n_live_tup, 0))
        END)                                    AS vacuum_due,
        (CASE WHEN s.autovacuum_overrides_known THEN s.autovacuum_enabled
            AND b.n_mod_since_analyze IS NOT NULL
            AND b.n_mod_since_analyze >
                COALESCE(s.autovacuum_analyze_threshold, %(av_ana_thresh)s)
                + COALESCE(s.autovacuum_analyze_scale_factor, %(av_ana_scale)s)
                  * COALESCE(b.n_live_tup, 0)
        END)                                    AS analyze_due,
        (ip.database IS NOT NULL)              AS in_progress,
        COALESCE(
            EXTRACT(EPOCH FROM GREATEST(b.last_vacuum, b.last_autovacuum)),
            0
        )::bigint                              AS last_any_vacuum_epoch,
        s.database || E'\\x01' || s.schema || E'\\x01' || s.relation AS _pk
    FROM collection_relationschemasnapshot s
    -- INNER: a live relation writes a state row every heartbeat, so requiring
    -- a fresh bloat row drops dropped/renamed relations whose schema snapshot
    -- (never pruned) lingers forever.
    JOIN latest_bloat b
      ON b.database=s.database AND b.schema=s.schema AND b.relation=s.relation
    LEFT JOIN collection_tablestatscursor c ON c.identity_id=b.identity_id
       AND c.last_sampled_at <= %(fresh_until)s
    LEFT JOIN in_progress ip
      ON ip.database=s.database AND ip.schema=s.schema AND ip.relation=s.relation
    WHERE s.target_id = %(target_id)s
)"""

_SQL = (
    "WITH "
    + _ANALYZER_CTE
    + """,
page AS (
    SELECT *
    FROM merged
    WHERE TRUE
    {filters}
    {boundary}
    ORDER BY {order_by}, _pk ASC
    LIMIT %(limit)s
)
SELECT
    page.*,
    COALESCE((
        SELECT array_agg(n_dead_tup ORDER BY bucket)
        FROM ("""
    + state_history(
        relation_state_source,
        ("n_dead_tup",),
        predicate=(
            "(src.database, src.schema, src.relation) = "
            "(page.database, page.schema_name, page.relation)"
        ),
        start="%(as_of)s::timestamptz - interval '24 hours'",
        end="%(as_of)s",
        seconds="3600",
    )
    + """
        ) s
    ), ARRAY[]::bigint[]) AS dead_tuple_history
FROM page
ORDER BY {order_by}, _pk ASC
"""
)

_SUMMARY_SQL = (
    "WITH "
    + _ANALYZER_CTE
    + """
SELECT
    COUNT(*)::int                                    AS tables_total,
    COUNT(*) FILTER (WHERE vacuum_due)::int          AS tables_vacuum_due,
    COUNT(*) FILTER (WHERE analyze_due)::int         AS tables_analyze_due,
    COUNT(*) FILTER (
        WHERE last_vacuum IS NULL AND last_autovacuum IS NULL
    )::int                                           AS tables_never_vacuumed,
    COALESCE(MAX(frozen_xid_age), 0)::bigint         AS max_frozen_xid_age,
    %(freeze_max)s::bigint AS autovacuum_freeze_max_age
FROM merged
"""
)

_DEAD_TUPLE_SQL = f"""
WITH {BUCKET_GRID_CTE}, totals AS (
    {state_history(relation_state_source, ("n_dead_tup",))}
)
SELECT g.bucket, totals.n_dead_tup AS dead_tuples
FROM grid g LEFT JOIN totals USING (bucket)
ORDER BY g.bucket
"""


def _query(
    *,
    target_id: str,
    as_of: dt.datetime,
    q: str | None,
    never_vacuumed: bool,
    vacuum_due: bool,
    analyze_due: bool,
    in_progress_only: bool,
    sort_expr: str,
    descending: bool,
    cursor: tuple[Decimal | str, str] | None,
    limit: int,
) -> list[KeysetRow[VacuumAnalyzerRow]]:
    """Combine vacuum activity with effective autovacuum settings before filtering."""
    filters: list[str] = []
    gucs = autovacuum_gucs(target_id)
    extra: dict[str, SqlParameter] = {
        "target_id": target_id,
        "as_of": as_of,
        "fresh_cutoff": freshness_horizon("activity", as_of),
        "fresh_until": latest_ceiling(as_of),
        "av_vac_max": gucs["autovacuum_vacuum_max_threshold"],
        "av_vac_thresh": gucs["autovacuum_vacuum_threshold"],
        "av_vac_scale": gucs["autovacuum_vacuum_scale_factor"],
        "av_ana_thresh": gucs["autovacuum_analyze_threshold"],
        "av_ana_scale": gucs["autovacuum_analyze_scale_factor"],
    }
    if q:
        filters.append(
            "AND (database ILIKE %(q)s OR schema_name ILIKE %(q)s OR relation ILIKE %(q)s)"
        )
        extra["q"] = search_pattern(q)
    if never_vacuumed:
        filters.append("AND last_vacuum IS NULL AND last_autovacuum IS NULL")
    if vacuum_due:
        filters.append("AND vacuum_due")
    if analyze_due:
        filters.append("AND analyze_due")
    if in_progress_only:
        filters.append("AND in_progress")
    boundary, order_by, params = keyset_clauses(
        sort_expr,
        descending,
        cursor,
        limit,
        extra_params=extra,
    )
    return execute_keyset(
        _SQL,
        filters=filters,
        boundary=boundary,
        order_by=order_by,
        params=params,
        model=VacuumAnalyzerRow,
        sort_expr=sort_expr,
    )


class VacuumCounts(TypedDict, total=False):
    tables_total: int
    tables_vacuum_due: int
    tables_analyze_due: int
    tables_never_vacuumed: int
    max_frozen_xid_age: int | None
    autovacuum_freeze_max_age: int


def fetch_vacuum_summary(target_id: str, as_of: dt.datetime) -> VacuumCounts:
    """Answer-first counts, aggregated over the same merged CTE the analyzer
    lists row by row."""
    gucs = autovacuum_gucs(target_id)
    params = {
        "freeze_max": gucs["autovacuum_freeze_max_age"],
        "target_id": target_id,
        "as_of": as_of,
        "fresh_cutoff": freshness_horizon("activity", as_of),
        "fresh_until": latest_ceiling(as_of),
        "av_vac_max": gucs["autovacuum_vacuum_max_threshold"],
        "av_vac_thresh": gucs["autovacuum_vacuum_threshold"],
        "av_vac_scale": gucs["autovacuum_vacuum_scale_factor"],
        "av_ana_thresh": gucs["autovacuum_analyze_threshold"],
        "av_ana_scale": gucs["autovacuum_analyze_scale_factor"],
    }
    with connection.cursor() as cur:
        cur.execute(_SUMMARY_SQL, params)
        cols = [c[0] for c in cur.description]
        row = cur.fetchone()
    return cast(VacuumCounts, dict(zip(cols, row, strict=True)) if row else {})


class DeadTupleBucket(TypedDict):
    bucket: dt.datetime
    dead_tuples: int | None


def fetch_dead_tuple_series(
    target_id: str, *, since_dt: dt.datetime, until: dt.datetime, bucket_seconds: int
) -> list[DeadTupleBucket]:
    """Read dead tuple estimates across the requested buckets."""
    return fetch_rows(
        _DEAD_TUPLE_SQL,
        {"target_id": target_id, "since": since_dt, "until": until, "bs": bucket_seconds},
        DeadTupleBucket,
    )


# Tolerate up to five missed activity samples (agent hiccup, envelope retry)
# before declaring the run over. Derived from the cadence contract.
RUN_GAP_SECONDS = 6 * SAMPLE_INTERVAL_SECONDS["activity"]

# NULL backend_start (pre-field agents) folds to epoch so it still partitions.
_IDENTITY = "pid, COALESCE(backend_start, 'epoch'::timestamptz), database, schema, relation"

_STITCH_CTE = f"""samples AS (
    SELECT
        pid, backend_start, database, schema, relation, phase, sampled_at,
        heap_blks_total, heap_blks_scanned, heap_blks_vacuumed,
        index_vacuum_count, num_dead_tuples,
        query_start IS DISTINCT FROM LAG(query_start) OVER w AS changed_query,
        sampled_at - LAG(sampled_at) OVER w        AS gap,
        heap_blks_scanned - LAG(heap_blks_scanned) OVER w AS scanned_step,
        index_vacuum_count - LAG(index_vacuum_count) OVER w AS passes_step
    FROM collection_vacuumprogresssample
    WHERE target_id = %(target_id)s
      AND sampled_at >= %(since)s
      AND sampled_at < %(until)s
      {{scope_filter}}
    WINDOW w AS (PARTITION BY {_IDENTITY} ORDER BY sampled_at)
),
boundaries AS (
    SELECT *,
        SUM(
            CASE
                WHEN gap IS NULL THEN 1
                WHEN gap > make_interval(secs => %(run_gap)s) THEN 1
                WHEN changed_query THEN 1
                WHEN scanned_step < 0 THEN 1
                WHEN passes_step < 0 THEN 1
                ELSE 0
            END
        ) OVER (PARTITION BY {_IDENTITY} ORDER BY sampled_at) AS run_idx
    FROM samples
)"""


RUNS_SORT: dict[str, SortKey] = {
    "started": SortKey("started", "started_epoch"),
    "duration": SortKey("duration", "duration_seconds"),
    "heap_scanned": SortKey("heap_scanned", "heap_blks_scanned_max"),
    "index_vacuum_passes": SortKey("index_vacuum_passes", "index_vacuum_passes"),
    "peak_dead_tuples": SortKey("peak_dead_tuples", "peak_dead_tuples"),
    "relation": SortKey("relation", "_pk", text=True),
}

_RUNS_PAGE_TAIL = (
    """,
runs AS (
    SELECT
        pid,
        database, schema AS schema_name, relation,
        MIN(sampled_at)                            AS started_at,
        MAX(sampled_at)                            AS ended_at,
        EXTRACT(EPOCH FROM (MAX(sampled_at) - MIN(sampled_at)))::float
                                                   AS duration_seconds,
        COUNT(*)::int                              AS samples,
        COALESCE(ARRAY_AGG(DISTINCT phase ORDER BY phase)
            FILTER (WHERE phase <> ''), ARRAY[]::text[])             AS phases,
        MAX(heap_blks_total)::bigint               AS heap_blks_total,
        MAX(heap_blks_scanned)::bigint             AS heap_blks_scanned_max,
        MAX(heap_blks_vacuumed)::bigint            AS heap_blks_vacuumed_max,
        MAX(num_dead_tuples)::bigint               AS peak_dead_tuples,
        MAX(index_vacuum_count)::bigint            AS index_vacuum_passes,
        EXTRACT(EPOCH FROM MIN(sampled_at))::bigint AS started_epoch,
        database || E'\\x01' || schema || E'\\x01' || relation || E'\\x01'
            || pid::text || E'\\x01'
            || EXTRACT(EPOCH FROM COALESCE(backend_start, 'epoch'::timestamptz))::bigint::text
            || E'\\x01' || run_idx::text           AS _pk
    FROM boundaries
    GROUP BY """
    + _IDENTITY
    + """, run_idx
)
SELECT *
FROM runs
WHERE TRUE
{filters}
{boundary}
ORDER BY {order_by}, _pk ASC
LIMIT %(limit)s
"""
)


def _runs_page_sql(scope_filter: str) -> str:
    """Assemble the keyset page SQL: scoped to a relation (scope_filter =
    _TABLE_SCOPE) or target-wide (scope_filter = "")."""
    return "WITH " + _STITCH_CTE.format(scope_filter=scope_filter) + _RUNS_PAGE_TAIL


_TABLE_SCOPE = """AND database = %(database)s
      AND (   (schema = %(schema_name)s AND relation = %(relation)s)
           OR (parent_schema = %(schema_name)s AND parent_relation = %(relation)s))"""


def fetch_vacuum_runs_page(
    target_id: str,
    *,
    since: dt.datetime,
    until: dt.datetime,
    q: str | None,
    sort_expr: str,
    descending: bool,
    cursor: tuple[Decimal | str, str] | None,
    limit: int,
    database: str | None = None,
    schema_name: str | None = None,
    relation: str | None = None,
) -> list[KeysetRow[VacuumRunWideRow]]:
    """One keyset page of stitched vacuum runs, newest first by default.
    Target-wide by default, or scoped to one relation (including its partition
    leaves) when identity is given. Rows carry ``_pk`` (the keyset tiebreaker) and
    ``started_epoch`` (the numeric sort helper); the caller reads both to mint the
    next cursor."""
    scoped = database is not None
    sql = _runs_page_sql(_TABLE_SCOPE if scoped else "")
    filters: list[str] = []
    extra: dict[str, SqlParameter] = {
        "target_id": target_id,
        "since": since,
        "until": until,
        "run_gap": RUN_GAP_SECONDS,
    }
    if scoped:
        extra |= {"database": database, "schema_name": schema_name, "relation": relation}
    if q:
        filters.append(
            "AND (schema_name ILIKE %(q)s OR relation ILIKE %(q)s OR database ILIKE %(q)s)"
        )
        extra["q"] = search_pattern(q)
    boundary, order_by, params = keyset_clauses(
        sort_expr, descending, cursor, limit, extra_params=extra
    )
    rows = execute_keyset(
        sql,
        filters=filters,
        boundary=boundary,
        order_by=order_by,
        params=params,
        model=VacuumRunWideRow,
        sort_expr=sort_expr,
    )
    cutoff = until - dt.timedelta(seconds=RUN_GAP_SECONDS)
    for r in rows:
        r.item.running = r.item.ended_at >= cutoff
    return rows


_DETAIL_SQL = """
SELECT
    sampled_at, backend_start, phase,
    heap_blks_total, heap_blks_scanned, heap_blks_vacuumed,
    index_vacuum_count, num_dead_tuples,
    query_start IS DISTINCT FROM LAG(query_start) OVER w AS changed_query,
    sampled_at - LAG(sampled_at) OVER w                 AS gap,
    heap_blks_scanned - LAG(heap_blks_scanned) OVER w   AS scanned_step,
    index_vacuum_count - LAG(index_vacuum_count) OVER w AS passes_step
FROM collection_vacuumprogresssample
WHERE target_id = %(target_id)s
  AND pid = %(pid)s
  AND database = %(database)s
  AND schema = %(schema_name)s
  AND relation = %(relation)s
  AND sampled_at >= %(lo)s
WINDOW w AS (ORDER BY sampled_at)
ORDER BY sampled_at
LIMIT 20000
"""


class VacuumSample(TypedDict):
    sampled_at: dt.datetime
    backend_start: dt.datetime | None
    phase: str
    heap_blks_total: int
    heap_blks_scanned: int
    heap_blks_vacuumed: int
    index_vacuum_count: int
    num_dead_tuples: int
    gap: dt.timedelta | None
    changed_query: bool | None
    scanned_step: int | None
    passes_step: int | None


def fetch_vacuum_run_detail(
    target_id: str,
    *,
    database: str,
    schema_name: str,
    relation: str,
    pid: int,
    started_at: dt.datetime,
    earliest: dt.datetime,
) -> VacuumRunDetailOut | None:
    """The full pg_stat_progress_vacuum sample series for one run, keyed by
    (relation, pid, start). Isolates the contiguous run beginning at started_at
    (same gap/regression rules as the stitcher) and returns its per-sample
    points plus the aggregate. None when the run is outside the plan window or
    was never sampled."""
    block_size = resolve_block_size(target_id)
    lo = max(started_at, earliest)
    params = {
        "target_id": target_id,
        "pid": pid,
        "database": database,
        "schema_name": schema_name,
        "relation": relation,
        "lo": lo,
    }
    with connection.cursor() as cur:
        cur.execute(_DETAIL_SQL, params)
        cols = [c[0] for c in cur.description]
        rows = [cast(VacuumSample, dict(zip(cols, row, strict=True))) for row in cur.fetchall()]

    if not rows or rows[0]["sampled_at"].replace(microsecond=0) != started_at:
        return None

    run: list[VacuumSample] = []
    for r in rows:
        if run and (
            r["backend_start"] != run[0]["backend_start"]
            or r["changed_query"]
            or (r["gap"] is not None and r["gap"].total_seconds() > RUN_GAP_SECONDS)
            or (r["scanned_step"] is not None and r["scanned_step"] < 0)
            or (r["passes_step"] is not None and r["passes_step"] < 0)
        ):
            break
        run.append(r)

    started = run[0]["sampled_at"]
    ended = run[-1]["sampled_at"]
    return VacuumRunDetailOut(
        database=database,
        schema_name=schema_name,
        relation=relation,
        pid=pid,
        started_at=started,
        ended_at=ended,
        duration_seconds=(ended - started).total_seconds(),
        samples=len(run),
        phases=sorted({r["phase"] for r in run if r["phase"]}),
        heap_blks_total=max(r["heap_blks_total"] for r in run),
        heap_blks_scanned_max=max(r["heap_blks_scanned"] for r in run),
        heap_blks_vacuumed_max=max(r["heap_blks_vacuumed"] for r in run),
        peak_dead_tuples=max(r["num_dead_tuples"] for r in run),
        index_vacuum_passes=max(r["index_vacuum_count"] for r in run),
        running=ended >= timezone.now() - dt.timedelta(seconds=RUN_GAP_SECONDS),
        block_size=block_size,
        points=[
            VacuumRunSamplePoint(
                sampled_at=r["sampled_at"],
                heap_blks_scanned=r["heap_blks_scanned"],
                heap_blks_vacuumed=r["heap_blks_vacuumed"],
                num_dead_tuples=r["num_dead_tuples"],
                phase=r["phase"],
            )
            for r in run
        ],
    )


@router.get("/{target_id}/vacuum", response=VacuumAnalyzerPage, operation_id="vacuum_analyzer")
async def vacuum_analyzer(
    request: HttpRequest,
    target_id: UUID,
    page: Query[PageParams],
    never_vacuumed: bool = False,
    vacuum_due: bool = False,
    analyze_due: bool = False,
    in_progress: bool = False,
    until: dt.datetime | None = None,
) -> VacuumAnalyzerPage:
    """Page through relation vacuum statistics at a cursor-stable snapshot."""
    target = await resolve_target(request, target_id)
    as_of = resolve_as_of(request, page_until(page.cursor, until))
    sort_key, descending = parse_sort(page.sort, _SORT, default="dead_ratio")
    cursor = decode_cursor(page.cursor, sort_key)

    rows = await sync_to_async(_query)(
        target_id=str(target.id),
        as_of=as_of,
        q=page.q,
        never_vacuumed=never_vacuumed,
        vacuum_due=vacuum_due,
        analyze_due=analyze_due,
        in_progress_only=in_progress,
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
        next_cursor = encode_cursor(last.sort_value, last.pk, pin=as_of.isoformat())
    return VacuumAnalyzerPage(items=items, next_cursor=next_cursor, since=as_of)


@router.get("/{target_id}/vacuum/summary", response=VacuumSummaryOut, operation_id="vacuum_summary")
async def vacuum_summary(
    request: HttpRequest, target_id: UUID, until: dt.datetime | None = None
) -> VacuumSummaryOut:
    """The verdict tiles at the top of the vacuum page: how many tables are due
    for vacuum or analyze, how many were never vacuumed, and the worst frozen-xid
    age (wraparound headroom)."""
    target = await resolve_target(request, target_id)
    as_of = resolve_as_of(request, until)
    row = await sync_to_async(fetch_vacuum_summary)(str(target.id), as_of)
    return VacuumSummaryOut(
        tables_total=row.get("tables_total", 0),
        tables_vacuum_due=row.get("tables_vacuum_due", 0),
        tables_analyze_due=row.get("tables_analyze_due", 0),
        tables_never_vacuumed=row.get("tables_never_vacuumed", 0),
        max_frozen_xid_age=row.get("max_frozen_xid_age") or 0,
        autovacuum_freeze_max_age=row.get("autovacuum_freeze_max_age", 0),
        since=as_of,
    )


@router.get(
    "/{target_id}/vacuum/dead-tuples",
    response=DeadTupleSeriesOut,
    operation_id="vacuum_dead_tuples",
)
async def vacuum_dead_tuples(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 1440,
    until: dt.datetime | None = None,
    bucket_seconds: int | None = None,
) -> DeadTupleSeriesOut:
    """Cluster-wide dead tuples over the window - the 'is autovacuum keeping up'
    trend. A healthy fleet sawtooths as vacuums clear the churn; a losing one
    climbs."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    bs = resolve_bucket_seconds(bucket_seconds, minutes=window.minutes, tier="full")
    rows = await sync_to_async(fetch_dead_tuple_series)(
        str(target.id), since_dt=window.since, until=window.until, bucket_seconds=bs
    )
    points = [DeadTuplePoint(bucket=r["bucket"], dead_tuples=r["dead_tuples"]) for r in rows]
    return DeadTupleSeriesOut(since=window.since, bucket_seconds=bs, points=points)


@router.get(
    "/{target_id}/vacuum/in-progress",
    response=VacuumProgressOut,
    operation_id="vacuum_in_progress",
)
async def vacuum_in_progress(
    request: HttpRequest, target_id: UUID, until: dt.datetime | None = None
) -> VacuumProgressOut:
    """Return visible vacuum runs and their reported progress."""
    target = await resolve_target(request, target_id)
    as_of = resolve_as_of(request, until)

    def _q() -> list[VacuumProgressRow]:
        """Read recent vacuum progress within the freshness window."""
        with connection.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT ON (database, schema, relation, pid)
                    database, schema AS schema_name, relation, pid, phase,
                    heap_blks_total, heap_blks_scanned, heap_blks_vacuumed,
                    index_vacuum_count, num_dead_tuples, sampled_at
                FROM collection_vacuumprogresssample
                WHERE target_id = %s AND sampled_at >= %s AND sampled_at <= %s
                ORDER BY database, schema, relation, pid, sampled_at DESC
                """,
                [str(target.id), freshness_horizon("activity", as_of), latest_ceiling(as_of)],
            )
            cols = [c[0] for c in cur.description]
            return [
                VacuumProgressRow.model_construct(**dict(zip(cols, row, strict=True)))
                for row in cur.fetchall()
            ]

    return VacuumProgressOut(items=await sync_to_async(_q)())


@router.get(
    "/{target_id}/vacuum/runs",
    response=VacuumRunsWidePage,
    operation_id="vacuum_runs",
)
async def vacuum_runs(
    request: HttpRequest,
    target_id: UUID,
    page: Query[PageParams],
    minutes: int = 1440,
    until: dt.datetime | None = None,
    database: str | None = None,
    schema_name: str | None = None,
    relation: str | None = None,
) -> VacuumRunsWidePage:
    """List vacuum runs newest first, with phases and progress reconstructed from samples. A
    relation filter includes its partition leaves.
    """
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, page_until(page.cursor, until))
    sort_key, descending = parse_sort(page.sort, RUNS_SORT, default="started")
    cursor = decode_cursor(page.cursor, sort_key)
    rows = await sync_to_async(fetch_vacuum_runs_page)(
        str(target.id),
        since=window.since,
        until=window.until,
        q=page.q,
        sort_expr=sort_key.expr,
        descending=descending,
        cursor=cursor,
        limit=page.limit,
        database=database,
        schema_name=schema_name,
        relation=relation,
    )
    has_more = len(rows) > page.limit
    rows = rows[: page.limit]
    items = [row.item for row in rows]
    next_cursor = None
    if has_more and rows:
        last = rows[-1]
        next_cursor = encode_cursor(last.sort_value, last.pk, pin=window.until.isoformat())
    return VacuumRunsWidePage(items=items, next_cursor=next_cursor)


@router.get(
    "/{target_id}/vacuum/runs/{database}/{schema_name}/{relation}/{pid}/{started}",
    response=VacuumRunDetailOut,
    operation_id="vacuum_run_detail",
)
async def vacuum_run_detail(
    request: HttpRequest,
    target_id: UUID,
    database: str,
    schema_name: str,
    relation: str,
    pid: int,
    started: int,
) -> VacuumRunDetailOut:
    """One vacuum run's full pg_stat_progress_vacuum sample series: the heap
    scan/vacuum/dead-tuple progression plus phase timeline, reconstructed from
    the raw samples. ``started`` is the run's start epoch (seconds), the
    discriminator between runs of the same relation and pid."""
    target = await resolve_target(request, target_id)
    try:
        started_at = dt.datetime.fromtimestamp(started, tz=dt.UTC)
    except (OverflowError, OSError, ValueError):
        raise HttpError(400, "Vacuum run start is outside the supported timestamp range.") from None
    earliest = timezone.now() - dt.timedelta(minutes=clamp_minutes(request, 60 * 24 * 35))
    row = await sync_to_async(fetch_vacuum_run_detail)(
        str(target.id),
        database=database,
        schema_name=schema_name,
        relation=relation,
        pid=pid,
        started_at=started_at,
        earliest=earliest,
    )
    if row is None:
        raise HttpError(404, "Vacuum run not found.")
    return row
