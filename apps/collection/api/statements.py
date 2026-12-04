from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import NotRequired, TypedDict, cast
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import connection
from django.db.models.functions import Left
from django.http import HttpRequest
from ninja import Query
from ninja.errors import HttpError

from apps.api.pagination import (
    PageParams,
    SortKey,
    decode_cursor,
    encode_cursor,
    keyset_clauses,
    page_until,
    parse_sort,
    search_pattern,
)
from apps.api.sql import SqlParameter, fetch_rows

from ..models import StatementText
from ._common import (
    BUCKET_GRID_CTE,
    STATEMENT_HOURLY_CUTOVER_MINUTES,
    STATEMENT_TEXT_LIST_MAX,
    UNTIL_WHERE,
    Window,
    as_comparison,
    floor_to_bucket,
    idle_counter_buckets,
    resolve_block_size,
    resolve_bucket_seconds,
    resolve_compare_window,
    resolve_target,
    resolve_window,
    router,
    statement_source,
    use_hourly_statements,
)
from .schemas import (
    StatementClusterSeriesOut,
    StatementClusterSeriesPoint,
    StatementDatabaseStat,
    StatementDetailOut,
    StatementRow,
    StatementSeriesOut,
    StatementSeriesPoint,
    StatementsPage,
    StatementTableOut,
    StatementWas,
)

_SORT: dict[str, SortKey] = {
    "total_time": SortKey("total_time", "sum_exec_time"),
    "mean_time": SortKey("mean_time", "mean_exec_time"),
    "calls": SortKey("calls", "sum_calls"),
    "rows": SortKey("rows", "sum_rows"),
    "wal": SortKey("wal", "sum_wal_bytes"),
    "calls_change": SortKey("calls_change", "calls_change"),
    "total_time_change": SortKey("total_time_change", "total_time_change"),
    "mean_time_change": SortKey("mean_time_change", "mean_time_change"),
}

_STMT_COUNTERS = [
    ("calls", "bigint"),
    ("total_exec_time_ms", "float8"),
    ("total_plan_time_ms", "float8"),
    ("rows", "float8"),
    ("shared_blks_hit", "bigint"),
    ("shared_blks_read", "bigint"),
    ("shared_blks_dirtied", "bigint"),
    ("shared_blks_written", "bigint"),
    ("blk_read_time_ms", "float8"),
    ("blk_write_time_ms", "float8"),
    ("wal_records", "bigint"),
    ("wal_fpi", "bigint"),
    ("wal_bytes", "bigint"),
    ("temp_blks_read", "bigint"),
    ("temp_blks_written", "bigint"),
]


def _stmt_source(extra_where: str = "", *, hourly: bool, name: str = "diffs") -> str:
    return statement_source(name, counters=_STMT_COUNTERS, extra_where=extra_where, hourly=hourly)


def _name_unambiguous(target_id: str, database: str, relation: str) -> bool:
    """True when this relation name exists in exactly one schema in the
    database - then every unqualified reference to it certainly means this
    table, and a bare table ref can be treated as an exact match."""
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT COUNT(DISTINCT schema)
            FROM collection_relationschemasnapshot
            WHERE target_id = %s AND database = %s AND relation = %s
            """,
            [target_id, database, relation],
        )
        row = cur.fetchone()
    return (row[0] or 0) <= 1


class StatementTotals(TypedDict):
    cursor_value: int | float | str
    fingerprint: int
    database: str
    username: str
    sum_calls: int
    sum_exec_time: float
    sum_plan_time: float
    sum_rows: float
    sum_blks_hit: int
    sum_blks_read: int
    sum_read_time: float
    sum_write_time: float
    sum_wal_bytes: int
    mean_exec_time: float
    _pk: str
    was_calls: NotRequired[int]
    was_exec_time: NotRequired[float]
    was_rows: NotRequired[float]
    was_blks_read: NotRequired[int]
    was_wal_bytes: NotRequired[int]
    calls_change: NotRequired[int]
    total_time_change: NotRequired[float]
    mean_time_change: NotRequired[float]
    is_write: bool | None
    schema_exact: bool | None


def _fetch_statement_list(
    *,
    target_id: str,
    since_dt: dt.datetime,
    until_dt: dt.datetime,
    text_q: str | None,
    sort_expr: str,
    descending: bool,
    cursor: tuple[Decimal | str, str] | None,
    limit: int,
    hourly: bool,
    table: tuple[str, str, str] | None = None,
    name_unambiguous: bool = False,
    kind: str | None = None,
    compare: Window | None = None,
) -> list[StatementTotals]:
    """Page through statement metrics with the requested filters and comparison."""
    cte = _stmt_source(UNTIL_WHERE, hourly=hourly)
    extra: dict[str, SqlParameter] = {"target_id": target_id, "since": since_dt, "until": until_dt}
    where_extra = ""

    if kind in ("read", "write"):
        # NULL is "the agent resolved no table ref", not "read". An unattributed
        # statement is excluded from both sides rather than counted as a read.
        extra["kind_write"] = kind == "write"
        where_extra += " AND refs.is_write = %(kind_write)s"

    if table is None:
        # is_write is a property of the statement: does it write to anything it
        # references. No schema to be exact about, so schema_exact stays NULL.
        refs_cte = """
        refs AS (
            SELECT fingerprint,
                   bool_or(is_write)  AS is_write,
                   NULL::boolean      AS schema_exact
            FROM collection_statementtableref
            WHERE target_id = %(target_id)s
            GROUP BY fingerprint
        )"""
        table_join = ""
        table_where = ""
    else:
        # Scoped to one table: is_write means "writes to THIS table", and a ref
        # that qualified this schema is exact; a bare ref only when the name is
        # unambiguous in this database.
        database, schema_name, relation = table
        extra |= {
            "database": database,
            "schema": schema_name,
            "relation": relation,
            "unambiguous": name_unambiguous,
        }
        refs_cte = """
        refs AS (
            SELECT DISTINCT ON (r.fingerprint)
                   r.fingerprint,
                   r.is_write,
                   (r.schema_name = %(schema)s OR %(unambiguous)s) AS schema_exact
            FROM collection_statementtableref r
            WHERE r.target_id = %(target_id)s
              AND r.relation = %(relation)s
              AND (r.schema_name = %(schema)s OR r.schema_name = '')
            ORDER BY r.fingerprint, (r.schema_name = %(schema)s) DESC
        )"""
        table_join = "JOIN refs USING (fingerprint)"
        table_where = "AND database = %(database)s"
    if text_q:
        extra["q"] = search_pattern(text_q)
        where_extra += """ AND (
            fingerprint IN (
                SELECT st.fingerprint
                FROM collection_statementtext st
                WHERE st.target_id = %(target_id)s
                  AND UPPER(st.query_text) LIKE UPPER(%(q)s)
            )
            OR database ILIKE %(q)s
            OR username ILIKE %(q)s
        )"""

    agg = "per_fp"
    compare_ctes = ""
    if compare is not None:
        agg = "cur_fp"
        was_source = as_comparison(_stmt_source(UNTIL_WHERE, hourly=hourly, name="was_diffs"))
        cte = f"{cte},\n        {was_source}"
        extra |= {"was_since": compare.since, "was_until": compare.until}
        compare_ctes = f""",
        was_fp AS (
            SELECT fingerprint, database, username,
                   COALESCE(SUM(calls), 0)::bigint              AS sum_calls,
                   COALESCE(SUM(total_exec_time_ms), 0)::float8 AS sum_exec_time,
                   COALESCE(SUM(rows), 0)::float8               AS sum_rows,
                   COALESCE(SUM(shared_blks_read), 0)::bigint   AS sum_blks_read,
                   COALESCE(SUM(wal_bytes), 0)::bigint          AS sum_wal_bytes
            FROM was_diffs
            {table_join}
            WHERE TRUE {table_where}
            GROUP BY fingerprint, database, username
        ),
        per_fp AS (
            SELECT cur_fp.*,
                   COALESCE(w.sum_calls, 0)::bigint     AS was_calls,
                   COALESCE(w.sum_exec_time, 0)::float8 AS was_exec_time,
                   COALESCE(w.sum_rows, 0)::float8      AS was_rows,
                   COALESCE(w.sum_blks_read, 0)::bigint AS was_blks_read,
                   COALESCE(w.sum_wal_bytes, 0)::bigint AS was_wal_bytes,
                   cur_fp.sum_calls - COALESCE(w.sum_calls, 0)         AS calls_change,
                   cur_fp.sum_exec_time - COALESCE(w.sum_exec_time, 0) AS total_time_change,
                   cur_fp.mean_exec_time
                       - COALESCE(w.sum_exec_time / NULLIF(w.sum_calls, 0), 0)
                       AS mean_time_change
            FROM cur_fp
            LEFT JOIN was_fp w USING (fingerprint, database, username)
        )"""

    boundary, order_by, params = keyset_clauses(
        sort_expr, descending, cursor, limit, extra_params=extra
    )
    sql = f"""
        WITH {cte},
        {refs_cte},
        {agg} AS (
            SELECT fingerprint, database, username,
                   COALESCE(SUM(calls), 0)::bigint              AS sum_calls,
                   COALESCE(SUM(total_exec_time_ms), 0)::float8 AS sum_exec_time,
                   COALESCE(SUM(total_plan_time_ms), 0)::float8 AS sum_plan_time,
                   COALESCE(SUM(rows), 0)::float8               AS sum_rows,
                   COALESCE(SUM(shared_blks_hit), 0)::bigint    AS sum_blks_hit,
                   COALESCE(SUM(shared_blks_read), 0)::bigint   AS sum_blks_read,
                   COALESCE(SUM(blk_read_time_ms), 0)::float8   AS sum_read_time,
                   COALESCE(SUM(blk_write_time_ms), 0)::float8  AS sum_write_time,
                   COALESCE(SUM(wal_bytes), 0)::bigint          AS sum_wal_bytes,
                   CASE WHEN COALESCE(SUM(calls), 0) > 0
                        THEN COALESCE(SUM(total_exec_time_ms), 0)::float8
                           / NULLIF(SUM(calls), 0)
                        ELSE 0 END AS mean_exec_time,
                   fingerprint::text || E'\\x01' || database
                       || E'\\x01' || username AS _pk
            FROM diffs
            {table_join}
            WHERE TRUE {table_where}
            GROUP BY fingerprint, database, username
        ){compare_ctes}
        SELECT per_fp.*, {sort_expr} AS cursor_value, refs.is_write, refs.schema_exact
        FROM per_fp
        LEFT JOIN refs USING (fingerprint)
        WHERE TRUE
        {where_extra}
        {boundary}
        ORDER BY {order_by}, _pk ASC
        LIMIT %(limit)s
    """
    return fetch_rows(sql, params, StatementTotals)


@router.get("/{target_id}/statements", response=StatementsPage, operation_id="list_statements")
async def statements(
    request: HttpRequest,
    target_id: UUID,
    page: Query[PageParams],
    minutes: int = 60,
    until: dt.datetime | None = None,
    compare_until: dt.datetime | None = None,
    database: str | None = None,
    schema_name: str | None = None,
    relation: str | None = None,
    kind: str | None = None,
) -> StatementsPage:
    """Return statements ordered by the selected metric."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, page_until(page.cursor, until))
    if kind is not None and kind not in ("read", "write"):
        raise HttpError(400, "kind must be 'read' or 'write'.")
    table = None
    unambiguous = False
    if database is not None and schema_name is not None and relation is not None:
        table = database, schema_name, relation
        unambiguous = await sync_to_async(_name_unambiguous)(str(target.id), database, relation)
    elif database is not None or schema_name is not None or relation is not None:
        raise HttpError(400, "database, schema_name and relation must be given together.")
    sort_key, descending = parse_sort(page.sort, _SORT, default="total_time")
    cursor = decode_cursor(page.cursor, sort_key)
    as_of, window_start = window.until, window.since
    compare = resolve_compare_window(request, window, compare_until)
    if compare is None and sort_key.name.endswith("_change"):
        raise HttpError(400, "Sorting by change needs a comparison range (compare_until).")

    rows_fetched = await sync_to_async(_fetch_statement_list)(
        target_id=str(target.id),
        since_dt=window_start,
        until_dt=as_of,
        text_q=page.q,
        sort_expr=sort_key.expr,
        descending=descending,
        cursor=cursor,
        limit=page.limit + 1,
        hourly=use_hourly_statements(window.minutes),
        table=table,
        name_unambiguous=unambiguous,
        kind=kind,
        compare=compare,
    )

    has_more = len(rows_fetched) > page.limit
    page_rows = rows_fetched[: page.limit]
    fps = [r["fingerprint"] for r in page_rows]
    texts: dict[int, str] = {
        t["fingerprint"]: t["text_head"]
        async for t in StatementText.objects.filter(target=target, fingerprint__in=fps)
        .annotate(text_head=Left("query_text", STATEMENT_TEXT_LIST_MAX))
        .values("fingerprint", "text_head")
    }

    items: list[StatementRow] = []
    for row in page_rows:
        calls = row["sum_calls"] or 0
        total_time = row["sum_exec_time"] or 0
        hit = row["sum_blks_hit"] or 0
        read = row["sum_blks_read"] or 0
        was = None
        if compare is not None:
            was_calls = row["was_calls"]
            was = StatementWas(
                calls=was_calls,
                total_exec_time_ms=row["was_exec_time"],
                mean_exec_time_ms=(row["was_exec_time"] / was_calls) if was_calls else 0,
                rows=row["was_rows"],
                shared_blks_read=row["was_blks_read"],
                wal_bytes=row["was_wal_bytes"],
            )
        items.append(
            StatementRow(
                fingerprint=str(row["fingerprint"]),
                database=row["database"],
                username=row["username"],
                query_text=texts.get(row["fingerprint"], ""),
                calls=calls,
                total_exec_time_ms=total_time,
                mean_exec_time_ms=(total_time / calls) if calls else 0,
                total_plan_time_ms=row["sum_plan_time"] or 0,
                rows=row["sum_rows"] or 0,
                shared_blks_hit=hit,
                shared_blks_read=read,
                cache_hit_ratio=(hit / (hit + read)) if (hit + read) > 0 else None,
                blk_read_time_ms=row["sum_read_time"] or 0,
                blk_write_time_ms=row["sum_write_time"] or 0,
                wal_bytes=row["sum_wal_bytes"] or 0,
                is_write=row["is_write"],
                schema_exact=row["schema_exact"],
                was=was,
            )
        )

    next_cursor = None
    if has_more and rows_fetched:
        last = rows_fetched[page.limit - 1]
        next_cursor = encode_cursor(last["cursor_value"], last["_pk"], pin=as_of.isoformat())
    return StatementsPage(
        items=items,
        next_cursor=next_cursor,
        name_unambiguous=unambiguous if table else None,
    )


class ClusterQueryBucket(TypedDict):
    bucket: dt.datetime
    calls: float | None
    total_exec: float | None
    total_plan: float | None
    read_time: float | None
    write_time: float | None


def _fetch_statement_cluster_series(
    target_id: str,
    since_dt: dt.datetime,
    until_dt: dt.datetime,
    bucket_seconds: int,
    *,
    hourly: bool,
) -> list[ClusterQueryBucket]:
    """Aggregate statement activity across the target on the requested time grid."""
    cte = _stmt_source(UNTIL_WHERE, hourly=hourly)
    sql = f"""
        WITH {cte},
{BUCKET_GRID_CTE},
        agg AS (
            SELECT
                date_bin(make_interval(secs => %(bs)s), sampled_at, 'epoch') AS bucket,
                SUM(calls)::float8              AS calls,
                SUM(total_exec_time_ms)::float8 AS total_exec,
                SUM(total_plan_time_ms)::float8 AS total_plan,
                SUM(blk_read_time_ms)::float8   AS read_time,
                SUM(blk_write_time_ms)::float8  AS write_time
            FROM diffs
            GROUP BY bucket
        )
        SELECT g.bucket, a.calls, a.total_exec, a.total_plan, a.read_time, a.write_time
        FROM grid g LEFT JOIN agg a USING (bucket)
        ORDER BY g.bucket
    """
    return fetch_rows(
        sql,
        {"bs": bucket_seconds, "target_id": target_id, "since": since_dt, "until": until_dt},
        ClusterQueryBucket,
    )


@router.get(
    "/{target_id}/statements/series",
    response=StatementClusterSeriesOut,
    operation_id="statement_cluster_series",
)
async def statement_cluster_series(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 60 * 24,
    until: dt.datetime | None = None,
    bucket_seconds: int | None = None,
) -> StatementClusterSeriesOut:
    """Return bucketed statement activity across the target."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    bs = _series_bucket_seconds(window.minutes, bucket_seconds)
    window_start = floor_to_bucket(window.since, bs)
    rows = await sync_to_async(_fetch_statement_cluster_series)(
        str(target.id),
        window_start,
        window.until,
        bs,
        hourly=use_hourly_statements(window.minutes, bs),
    )
    points: list[StatementClusterSeriesPoint] = []
    for r in rows:
        if r["total_exec"] is None:
            points.append(
                StatementClusterSeriesPoint(
                    bucket=r["bucket"],
                    exec_in_memory_ms=None,
                    blk_read_time_ms=None,
                    blk_write_time_ms=None,
                    plan_time_ms=None,
                    calls=None,
                    total_exec_time_ms=None,
                )
            )
            continue
        total_exec = r["total_exec"] or 0.0
        read_time = r["read_time"] or 0.0
        write_time = r["write_time"] or 0.0
        in_memory = max(0.0, total_exec - read_time - write_time)
        points.append(
            StatementClusterSeriesPoint(
                bucket=r["bucket"],
                exec_in_memory_ms=in_memory,
                blk_read_time_ms=read_time,
                blk_write_time_ms=write_time,
                plan_time_ms=r["total_plan"] or 0.0,
                calls=r["calls"] or 0.0,
                total_exec_time_ms=total_exec,
            )
        )
    return StatementClusterSeriesOut(since=window_start, bucket_seconds=bs, points=points)


class StatementMetrics(TypedDict):
    sum_calls: int
    total_exec: float
    total_plan: float
    rows_sum: float
    blks_hit: int
    blks_read: int
    read_time: float
    write_time: float
    sum_wal_bytes: int
    sum_wal_records: int
    sum_wal_fpi: int
    blks_dirtied: int
    blks_written: int
    temp_read: int
    temp_written: int
    last_seen: dt.datetime | None


class DatabaseCalls(TypedDict):
    database: str
    sum_calls: int


class StatementDetail(TypedDict):
    totals: StatementMetrics
    per_db: list[DatabaseCalls]


def _fetch_statement_detail(
    target_id: str,
    fingerprint: int,
    since_dt: dt.datetime,
    until_dt: dt.datetime,
    *,
    hourly: bool,
    database: str | None = None,
) -> StatementDetail:
    """Resolve fingerprint metrics in the requested database and window."""
    where_fp = f"AND fingerprint = %(fp)s {UNTIL_WHERE}"
    if database is not None:
        where_fp += " AND database = %(db)s"
    cte = _stmt_source(where_fp, hourly=hourly)
    sql = f"""
        WITH {cte}
        SELECT COALESCE(SUM(calls), 0)::bigint              AS sum_calls,
               COALESCE(SUM(total_exec_time_ms), 0)::float8 AS total_exec,
               COALESCE(SUM(total_plan_time_ms), 0)::float8 AS total_plan,
               COALESCE(SUM(rows), 0)::float8               AS rows_sum,
               COALESCE(SUM(shared_blks_hit), 0)::bigint    AS blks_hit,
               COALESCE(SUM(shared_blks_read), 0)::bigint   AS blks_read,
               COALESCE(SUM(blk_read_time_ms), 0)::float8   AS read_time,
               COALESCE(SUM(blk_write_time_ms), 0)::float8  AS write_time,
               COALESCE(SUM(wal_bytes), 0)::bigint          AS sum_wal_bytes,
               COALESCE(SUM(wal_records), 0)::bigint        AS sum_wal_records,
               COALESCE(SUM(wal_fpi), 0)::bigint            AS sum_wal_fpi,
               COALESCE(SUM(shared_blks_dirtied), 0)::bigint AS blks_dirtied,
               COALESCE(SUM(shared_blks_written), 0)::bigint AS blks_written,
               COALESCE(SUM(temp_blks_read), 0)::bigint      AS temp_read,
               COALESCE(SUM(temp_blks_written), 0)::bigint   AS temp_written,
               MAX(sampled_at)                              AS last_seen
        FROM diffs
    """
    params = {
        "target_id": target_id,
        "since": since_dt,
        "until": until_dt,
        "fp": fingerprint,
        "db": database,
    }
    with connection.cursor() as cur:
        cur.execute(sql, params)
        cols = [c[0] for c in cur.description]
        row = cur.fetchone()
        totals = cast(StatementMetrics, dict(zip(cols, row, strict=True)))

        cur.execute(
            f"""
            WITH {cte}
            SELECT database, COALESCE(SUM(calls), 0)::bigint AS sum_calls
            FROM diffs
            GROUP BY database
            ORDER BY sum_calls DESC
            """,
            params,
        )
        cols = [c[0] for c in cur.description]
        per_db = [cast(DatabaseCalls, dict(zip(cols, r, strict=True))) for r in cur.fetchall()]
    return {"totals": totals, "per_db": per_db}


class StatementReference(TypedDict):
    relation: str
    schema_name: str
    is_write: bool


def _fetch_statement_tables(
    target_id: str, fingerprint: int, primary_db: str | None
) -> list[StatementTableOut]:
    """Resolve qualified references in their schema. Keep all candidate relations for ambiguous
    names.
    """
    from ..models import RelationSchemaSnapshot, StatementIdentity, StatementTableRef

    refs: list[StatementReference] = [
        {"schema_name": schema_name, "relation": relation, "is_write": is_write}
        for schema_name, relation, is_write in StatementTableRef.objects.filter(
            target_id=target_id, fingerprint=fingerprint
        ).values_list("schema_name", "relation", "is_write")
    ]
    if not refs:
        return []

    if not primary_db:
        known = [
            db
            for db in StatementIdentity.objects.filter(target_id=target_id, fingerprint=fingerprint)
            .values_list("database", flat=True)
            .distinct()
            if db
        ]
        if len(known) == 1:
            primary_db = known[0]

    bare = {r["relation"] for r in refs if not r["schema_name"]}
    schemas_by_rel: dict[str, set[str]] = {}
    if bare and primary_db:
        # Equality-only prefix scan, relations filtered here: a relation__in
        # qual behind the lookup index's skipped `schema` column trips a
        # PG18 skip-scan executor bug ("ScanKey for skip qual not found").
        for row in RelationSchemaSnapshot.objects.filter(
            target_id=target_id, database=primary_db
        ).values("relation", "schema"):
            if row["relation"] in bare:
                schemas_by_rel.setdefault(row["relation"], set()).add(row["schema"])

    by_key: dict[tuple[str, str], StatementTableOut] = {}

    def emit(r: StatementReference, schema: str, exact: bool) -> None:
        """Merge read and write references that resolve to the same relation."""
        key = (schema, r["relation"])
        row = by_key.get(key)
        if row is None:
            by_key[key] = StatementTableOut(
                database=primary_db or "",
                schema_name=schema,
                relation=r["relation"],
                is_write=r["is_write"],
                schema_exact=exact,
            )
        else:
            row.is_write = row.is_write or r["is_write"]
            row.schema_exact = row.schema_exact or exact

    for r in refs:
        if r["schema_name"]:
            emit(r, r["schema_name"], True)
            continue
        candidates = schemas_by_rel.get(r["relation"], set())
        if len(candidates) == 1:
            emit(r, next(iter(candidates)), True)
        else:
            for schema in sorted(candidates):
                emit(r, schema, False)

    return sorted(by_key.values(), key=lambda x: (not x.is_write, x.relation, x.schema_name))


def _parse_fingerprint(raw: str) -> int:
    """Reject fingerprints outside PostgreSQL's signed 64-bit range."""
    try:
        fp = int(raw)
    except ValueError:
        raise HttpError(400, "Fingerprint must be a signed 64-bit integer.") from None
    if not -(2**63) <= fp < 2**63:
        raise HttpError(400, "Fingerprint must be a signed 64-bit integer.")
    return fp


@router.get(
    "/{target_id}/statements/{fingerprint}",
    response=StatementDetailOut,
    operation_id="statement_detail",
)
async def statement_detail(
    request: HttpRequest,
    target_id: UUID,
    fingerprint: str,
    minutes: int = 60,
    until: dt.datetime | None = None,
    database: str | None = None,
) -> StatementDetailOut:
    """Return metrics and referenced relations for one fingerprint."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    fp = _parse_fingerprint(fingerprint)

    detail = await sync_to_async(_fetch_statement_detail)(
        str(target.id),
        fp,
        window.since,
        window.until,
        hourly=use_hourly_statements(window.minutes),
        database=database,
    )
    totals = detail["totals"]
    per_db = detail["per_db"]
    calls = totals["sum_calls"] or 0

    text_row = (
        await StatementText.objects.filter(target=target, fingerprint=fp)
        .values("query_text")
        .afirst()
    )
    if calls == 0 and text_row is None:
        raise HttpError(404, "Query not found.")

    primary_db = database or (per_db[0]["database"] if per_db else None)
    tables = await sync_to_async(_fetch_statement_tables)(str(target.id), fp, primary_db)
    block_size = await sync_to_async(resolve_block_size)(str(target.id))

    hit = totals["blks_hit"] or 0
    read = totals["blks_read"] or 0
    total_exec = totals["total_exec"] or 0.0
    total_plan = totals["total_plan"] or 0.0

    return StatementDetailOut(
        fingerprint=fingerprint,
        query_text=(text_row or {}).get("query_text") or "",
        last_seen=totals["last_seen"],
        databases=[
            StatementDatabaseStat(database=r["database"], calls=r["sum_calls"] or 0) for r in per_db
        ],
        tables=tables,
        block_size=block_size,
        calls=calls,
        total_exec_time_ms=total_exec,
        mean_exec_time_ms=(total_exec / calls) if calls else 0.0,
        total_plan_time_ms=total_plan,
        mean_plan_time_ms=(total_plan / calls) if calls else 0.0,
        rows=totals["rows_sum"] or 0.0,
        shared_blks_hit=hit,
        shared_blks_read=read,
        cache_hit_ratio=(hit / (hit + read)) if (hit + read) > 0 else None,
        blk_read_time_ms=totals["read_time"] or 0.0,
        blk_write_time_ms=totals["write_time"] or 0.0,
        wal_bytes=totals["sum_wal_bytes"] or 0,
        wal_records=totals["sum_wal_records"] or 0,
        wal_fpi=totals["sum_wal_fpi"] or 0,
        shared_blks_dirtied=totals["blks_dirtied"] or 0,
        shared_blks_written=totals["blks_written"] or 0,
        temp_blks_read=totals["temp_read"] or 0,
        temp_blks_written=totals["temp_written"] or 0,
    )


def _series_bucket_seconds(minutes: int, requested: int | None) -> int:
    """Align buckets to whole hours when the source uses hourly aggregates."""
    width = resolve_bucket_seconds(requested, minutes=minutes, tier="metrics")
    whole_hours = minutes > 7 * 24 * 60 or (
        requested is None and minutes > STATEMENT_HOURLY_CUTOVER_MINUTES
    )
    if whole_hours:
        return ((width + 3599) // 3600) * 3600
    return width


class QueryBucket(TypedDict):
    bucket: dt.datetime
    calls: int | None
    total_exec: float | None
    total_plan: float | None
    rows_sum: float | None
    blks_hit: int | None
    blks_read: int | None
    read_time: float | None
    write_time: float | None
    wal_bytes: int | None
    blks_dirtied: int | None
    blks_written: int | None
    temp_written: int | None


def _fetch_statement_series(
    target_id: str,
    fingerprint: int,
    since_dt: dt.datetime,
    until_dt: dt.datetime,
    bucket_seconds: int,
    *,
    hourly: bool,
    database: str | None = None,
) -> list[QueryBucket]:
    """Read fingerprint deltas and distinguish idle intervals from missing samples."""
    where_fp = f"AND fingerprint = %(fp)s {UNTIL_WHERE}"
    if database is not None:
        where_fp += " AND database = %(db)s"
    cte = _stmt_source(where_fp, hourly=hourly)
    idle_predicate = "fingerprint = %(fp)s" + (
        " AND database = %(db)s" if database is not None else ""
    )
    idle = idle_counter_buckets("statements", "collection_statementidentity", idle_predicate)
    sql = f"""
        WITH {cte},
{BUCKET_GRID_CTE},
        agg AS (
            SELECT
                date_bin(make_interval(secs => %(bs)s), sampled_at, 'epoch') AS bucket,
                SUM(calls)::bigint              AS calls,
                SUM(total_exec_time_ms)::float8 AS total_exec,
                SUM(total_plan_time_ms)::float8 AS total_plan,
                SUM(rows)::float8               AS rows_sum,
                SUM(shared_blks_hit)::bigint    AS blks_hit,
                SUM(shared_blks_read)::bigint   AS blks_read,
                SUM(blk_read_time_ms)::float8   AS read_time,
                SUM(blk_write_time_ms)::float8  AS write_time,
                SUM(wal_bytes)::bigint          AS wal_bytes,
                SUM(shared_blks_dirtied)::bigint AS blks_dirtied,
                SUM(shared_blks_written)::bigint AS blks_written,
                SUM(temp_blks_written)::bigint   AS temp_written
            FROM diffs
            GROUP BY bucket
        ),
        idle AS ({idle})
        SELECT g.bucket, COALESCE(a.calls, idle.zero) AS calls,
               a.total_exec, a.total_plan, a.rows_sum,
               a.blks_hit, a.blks_read, a.read_time, a.write_time,
               a.wal_bytes, a.blks_dirtied, a.blks_written, a.temp_written
        FROM grid g LEFT JOIN agg a USING (bucket) LEFT JOIN idle USING (bucket)
        ORDER BY g.bucket
    """
    return fetch_rows(
        sql,
        {
            "bs": bucket_seconds,
            "target_id": target_id,
            "fp": fingerprint,
            "since": since_dt,
            "until": until_dt,
            "db": database,
        },
        QueryBucket,
    )


@router.get(
    "/{target_id}/statements/{fingerprint}/series",
    response=StatementSeriesOut,
    operation_id="statement_series",
)
async def statement_series(
    request: HttpRequest,
    target_id: UUID,
    fingerprint: str,
    minutes: int = 60 * 24,
    until: dt.datetime | None = None,
    bucket_seconds: int | None = None,
    database: str | None = None,
) -> StatementSeriesOut:
    """Return the statement's bucketed counters within the allowed history window."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    bs = _series_bucket_seconds(window.minutes, bucket_seconds)
    window_start = floor_to_bucket(window.since, bs)

    rows = await sync_to_async(_fetch_statement_series)(
        str(target.id),
        _parse_fingerprint(fingerprint),
        window_start,
        window.until,
        bs,
        hourly=use_hourly_statements(window.minutes, bs),
        database=database,
    )

    points: list[StatementSeriesPoint] = []
    for r in rows:
        # NULL bucket: no receipts in this window. Emit all-null point so
        # the chart shows a visible gap + shading.
        if r["calls"] is None:
            points.append(
                StatementSeriesPoint(
                    bucket=r["bucket"],
                    calls=None,
                    total_exec_time_ms=None,
                    mean_exec_time_ms=None,
                    mean_plan_time_ms=None,
                    rows=None,
                    cache_hit_ratio=None,
                    wal_bytes=None,
                    blk_read_time_ms=None,
                    blk_write_time_ms=None,
                    shared_blks_dirtied=None,
                    shared_blks_written=None,
                    temp_blks_written=None,
                )
            )
            continue
        calls = r["calls"]
        hit = r["blks_hit"] or 0
        read = r["blks_read"] or 0
        total_exec = r["total_exec"] or 0.0
        total_plan = r["total_plan"] or 0.0
        points.append(
            StatementSeriesPoint(
                bucket=r["bucket"],
                calls=calls,
                total_exec_time_ms=total_exec,
                mean_exec_time_ms=(total_exec / calls) if calls else 0.0,
                mean_plan_time_ms=(total_plan / calls) if calls else 0.0,
                rows=r["rows_sum"] or 0.0,
                cache_hit_ratio=(hit / (hit + read)) if (hit + read) > 0 else None,
                wal_bytes=r["wal_bytes"] or 0,
                blk_read_time_ms=r["read_time"] or 0.0,
                blk_write_time_ms=r["write_time"] or 0.0,
                shared_blks_dirtied=r["blks_dirtied"] or 0,
                shared_blks_written=r["blks_written"] or 0,
                temp_blks_written=r["temp_written"] or 0,
            )
        )
    return StatementSeriesOut(since=window_start, bucket_seconds=bs, points=points)
