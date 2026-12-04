from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import TypedDict
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import connection
from django.http import HttpRequest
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
from apps.api.sql import SqlParameter

from ..models import DatabaseSizeSnapshot, RelationSizeState
from ._common import (
    LIVE_STATE_WHERE,
    RELATION_STATE_STALENESS_MINUTES,
    index_size_source,
    relation_size_source,
    resolve_as_of,
    resolve_target,
    router,
)
from .schemas import (
    StorageDatabaseNode,
    StorageDatabasesOut,
    StorageIndexNode,
    StorageRelationDetailOut,
    StorageRelationNode,
    StorageRelationsPage,
)


@router.get(
    "/{target_id}/storage/databases",
    response=StorageDatabasesOut,
    operation_id="storage_databases",
)
async def storage_databases(
    request: HttpRequest, target_id: UUID, until: dt.datetime | None = None
) -> StorageDatabasesOut:
    """Return database sizes and recent size history at the selected time."""
    target = await resolve_target(request, target_id)
    as_of = resolve_as_of(request, until)

    recent = as_of - dt.timedelta(days=7)

    rows: list[StorageDatabaseNode] = []
    sampled_at: dt.datetime | None = None
    total = 0
    async for snap in (
        DatabaseSizeSnapshot.objects.filter(
            target=target, sampled_at__gte=recent, sampled_at__lte=as_of
        )
        .order_by("database", "-sampled_at")
        .distinct("database")
    ):
        sampled_at = snap.sampled_at if sampled_at is None else max(sampled_at, snap.sampled_at)
        total += snap.size_bytes
        rows.append(
            StorageDatabaseNode(
                database=snap.database,
                size_bytes=snap.size_bytes,
                relation_count=0,
            )
        )

    counts: dict[str, int] = {}
    live = as_of - dt.timedelta(minutes=RELATION_STATE_STALENESS_MINUTES)
    async for r in (
        RelationSizeState.objects.filter(target=target, sampled_at__gte=live, sampled_at__lte=as_of)
        .select_related("identity")
        .order_by("identity_id", "-sampled_at")
        .distinct("identity_id")
    ):
        counts[r.identity.database] = counts.get(r.identity.database, 0) + 1
    for row in rows:
        row.relation_count = counts.get(row.database, 0)

    rows.sort(key=lambda r: r.size_bytes, reverse=True)
    return StorageDatabasesOut(sampled_at=sampled_at, total_bytes=total, items=rows)


_RELATIONS_SORT: dict[str, SortKey] = {
    "total_bytes": SortKey("total_bytes", "total_bytes"),
    "heap_bytes": SortKey("heap_bytes", "heap_bytes"),
    "toast_bytes": SortKey("toast_bytes", "toast_bytes"),
    "indexes_bytes": SortKey("indexes_bytes", "indexes_bytes"),
    "relation": SortKey("relation", "_pk", text=True),
}

_RELATIONS_SQL = f"""
WITH latest AS (
    SELECT DISTINCT ON (database, schema, relation)
        database, schema, relation,
        parent_schema, parent_relation,
        total_bytes, heap_bytes, toast_bytes, indexes_bytes, sampled_at
    FROM {relation_size_source(LIVE_STATE_WHERE)} src
    WHERE database = %(database)s
    ORDER BY database, schema, relation, sampled_at DESC
),
-- Rolled-up view: top-level relations only, each one's own size + sum of
-- every leaf attributed to it via the denormalized parent_* columns.
rolled AS (
    SELECT
        z.schema AS schema_name, z.relation,
        (z.total_bytes   + COALESCE(SUM(c.total_bytes), 0))::bigint   AS total_bytes,
        (z.heap_bytes    + COALESCE(SUM(c.heap_bytes), 0))::bigint    AS heap_bytes,
        (z.toast_bytes   + COALESCE(SUM(c.toast_bytes), 0))::bigint   AS toast_bytes,
        (z.indexes_bytes + COALESCE(SUM(c.indexes_bytes), 0))::bigint AS indexes_bytes,
        GREATEST(z.sampled_at, MAX(c.sampled_at)) AS sampled_at,
        z.schema || E'\\x01' || z.relation AS _pk
    FROM latest z
    LEFT JOIN latest c
      ON c.parent_schema = z.schema AND c.parent_relation = z.relation
    -- Parentless rows in Timescale's internal schema are compression
    -- implementation objects, not relations an operator recognizes;
    -- linked chunks still roll up via the join above.
    WHERE z.parent_relation = '' AND z.schema <> '_timescaledb_internal'
    GROUP BY z.schema, z.relation, z.total_bytes, z.heap_bytes,
             z.toast_bytes, z.indexes_bytes, z.sampled_at
),
expanded AS (
    SELECT
        schema AS schema_name, relation,
        total_bytes, heap_bytes, toast_bytes, indexes_bytes, sampled_at,
        schema || E'\\x01' || relation AS _pk
    FROM latest
    -- Spelunking mode lists linked chunks individually, but orphan rows in
    -- Timescale's internal schema stay hidden here too.
    WHERE NOT (schema = '_timescaledb_internal' AND parent_relation = '')
),
merged AS (
    SELECT * FROM rolled   WHERE %(expanded)s = FALSE
    UNION ALL
    SELECT * FROM expanded WHERE %(expanded)s = TRUE
)
SELECT * FROM merged
WHERE TRUE
{{filters}}
{{boundary}}
ORDER BY {{order_by}}, _pk ASC
LIMIT %(limit)s
"""


def _relations_query(
    *,
    target_id: str,
    database: str,
    as_of: dt.datetime,
    q: str | None,
    sort_expr: str,
    descending: bool,
    cursor: tuple[Decimal | str, str] | None,
    limit: int,
    expanded: bool,
) -> list[KeysetRow[StorageRelationNode]]:
    """Page through relation sizes in the selected database and sort order."""
    filters: list[str] = []
    extra: dict[str, SqlParameter] = {
        "target_id": target_id,
        "database": database,
        "as_of": as_of,
        "expanded": expanded,
    }
    if q:
        filters.append("AND (schema_name ILIKE %(q)s OR relation ILIKE %(q)s)")
        extra["q"] = search_pattern(q)
    boundary, order_by, params = keyset_clauses(
        sort_expr,
        descending,
        cursor,
        limit,
        extra_params=extra,
    )
    return execute_keyset(
        _RELATIONS_SQL,
        filters=filters,
        boundary=boundary,
        order_by=order_by,
        params=params,
        model=StorageRelationNode,
        sort_expr=sort_expr,
    )


def _relations_totals(
    target_id: str, database: str, as_of: dt.datetime
) -> tuple[int, dt.datetime | None]:
    """Sum storage across relations in the selected database."""
    with connection.cursor() as cur:
        cur.execute(
            f"""
            SELECT
                COALESCE(SUM(total_bytes), 0)::bigint AS total_bytes,
                MAX(sampled_at) AS sampled_at
            FROM (
                SELECT DISTINCT ON (database, schema, relation)
                    total_bytes, sampled_at
                FROM {relation_size_source(LIVE_STATE_WHERE)} src
                WHERE database = %(database)s
                ORDER BY database, schema, relation, sampled_at DESC
            ) AS latest
            """,
            {"target_id": target_id, "database": database, "as_of": as_of},
        )
        row: tuple[int, dt.datetime | None] | None = cur.fetchone()
        return (row[0] if row else 0, row[1] if row else None)


@router.get(
    "/{target_id}/storage/databases/{database}/relations",
    response=StorageRelationsPage,
    operation_id="storage_relations",
)
async def storage_relations(
    request: HttpRequest,
    target_id: UUID,
    database: str,
    page: Query[PageParams],
    expanded: bool = False,
    until: dt.datetime | None = None,
) -> StorageRelationsPage:
    """Treemap drill-down. By default the response rolls up partitioned-table
    children and TimescaleDB chunks into their parent, so a hypertable
    appears as one row with its real total size rather than 0 bytes plus
    a sea of `_hyper_*` chunks. ``?expanded=true`` returns every relation
    individually - same view as the Tables browser, useful for spelunking."""
    target = await resolve_target(request, target_id)
    as_of = resolve_as_of(request, page_until(page.cursor, until))
    sort_key, descending = parse_sort(page.sort, _RELATIONS_SORT, default="total_bytes")
    cursor = decode_cursor(page.cursor, sort_key)

    rows = await sync_to_async(_relations_query)(
        target_id=str(target.id),
        database=database,
        as_of=as_of,
        q=page.q,
        sort_expr=sort_key.expr,
        descending=descending,
        cursor=cursor,
        limit=page.limit,
        expanded=expanded,
    )
    total_bytes, sampled_at = await sync_to_async(_relations_totals)(
        str(target.id), database, as_of
    )

    has_more = len(rows) > page.limit
    rows = rows[: page.limit]
    items = [row.item for row in rows]
    next_cursor = None
    if has_more and rows:
        last = rows[-1]
        next_cursor = encode_cursor(last.sort_value, last.pk, pin=as_of.isoformat())
    return StorageRelationsPage(
        items=items,
        next_cursor=next_cursor,
        sampled_at=sampled_at,
        database=database,
        total_bytes=total_bytes,
    )


@router.get(
    "/{target_id}/storage/databases/{database}/{schema_name}/{relation}",
    response=StorageRelationDetailOut,
    operation_id="storage_relation_detail",
)
async def storage_relation_detail(
    request: HttpRequest,
    target_id: UUID,
    database: str,
    schema_name: str,
    relation: str,
    until: dt.datetime | None = None,
) -> StorageRelationDetailOut:
    """Return the storage breakdown when the relation has a size sample."""
    target = await resolve_target(request, target_id)
    rows = await sync_to_async(_relation_detail_rows)(
        str(target.id),
        database,
        schema_name,
        relation,
        resolve_as_of(request, until),
    )
    size = rows["size"]
    if size is None:
        raise HttpError(404, "Relation has no size snapshot yet.")
    return StorageRelationDetailOut(
        sampled_at=size["sampled_at"],
        database=database,
        schema_name=schema_name,
        relation=relation,
        heap_bytes=size["heap_bytes"],
        toast_bytes=size["toast_bytes"],
        indexes_bytes=size["indexes_bytes"],
        indexes=rows["indexes"],
    )


class StorageSizes(TypedDict):
    heap_bytes: int
    toast_bytes: int
    indexes_bytes: int
    sampled_at: dt.datetime


class StorageBreakdown(TypedDict):
    size: StorageSizes | None
    indexes: list[StorageIndexNode]


def _relation_detail_rows(
    target_id: str,
    database: str,
    schema_name: str,
    relation: str,
    as_of: dt.datetime,
) -> StorageBreakdown:
    """Latest size + per-logical-index breakdown for a relation, summed
    across the partition family. The flat OR predicate matches the
    relation's own row AND every leaf attributed to it. Index rows
    collapse onto their parent_index_name (when set) so the treemap
    renders one tile per logical parent index."""
    rel_params = {
        "target_id": target_id,
        "database": database,
        "schema_name": schema_name,
        "relation": relation,
        "as_of": as_of,
    }
    with connection.cursor() as cur:
        cur.execute(
            f"""
            WITH latest AS (
                SELECT DISTINCT ON (schema, relation)
                    heap_bytes, toast_bytes, indexes_bytes, sampled_at
                FROM {relation_size_source(LIVE_STATE_WHERE)} src
                WHERE database = %(database)s
                  AND (   (schema = %(schema_name)s AND relation = %(relation)s)
                       OR (parent_schema = %(schema_name)s AND parent_relation = %(relation)s))
                ORDER BY schema, relation, sampled_at DESC
            )
            SELECT
                COALESCE(SUM(heap_bytes), 0)::bigint    AS heap_bytes,
                COALESCE(SUM(toast_bytes), 0)::bigint   AS toast_bytes,
                COALESCE(SUM(indexes_bytes), 0)::bigint AS indexes_bytes,
                MAX(sampled_at)                          AS sampled_at
            FROM latest
            """,
            rel_params,
        )
        size_row: tuple[int, int, int, dt.datetime | None] | None = cur.fetchone()
        if size_row is None or size_row[3] is None:
            return {"size": None, "indexes": []}
        size: StorageSizes = {
            "heap_bytes": size_row[0] or 0,
            "toast_bytes": size_row[1] or 0,
            "indexes_bytes": size_row[2] or 0,
            "sampled_at": size_row[3],
        }

        cur.execute(
            f"""
            WITH latest AS (
                SELECT DISTINCT ON (schema, relation, index_name)
                    CASE WHEN parent_index_name <> ''
                         THEN parent_index_name ELSE index_name END AS logical_name,
                    size_bytes, is_unique, is_primary, is_valid
                FROM {index_size_source(LIVE_STATE_WHERE)} src
                WHERE database = %(database)s
                  AND (   (schema = %(schema_name)s AND relation = %(relation)s)
                       OR (parent_schema = %(schema_name)s AND parent_relation = %(relation)s))
                ORDER BY schema, relation, index_name, sampled_at DESC
            )
            SELECT logical_name,
                SUM(size_bytes)::bigint AS size_bytes,
                BOOL_OR(is_unique)      AS is_unique,
                BOOL_OR(is_primary)     AS is_primary,
                BOOL_AND(is_valid)      AS is_valid
            FROM latest GROUP BY logical_name ORDER BY size_bytes DESC
            """,
            rel_params,
        )
        index_rows: list[tuple[str, int, bool | None, bool | None, bool | None]] = cur.fetchall()
        indexes = [
            StorageIndexNode(
                index_name=name,
                size_bytes=size_bytes or 0,
                is_unique=is_unique is True,
                is_primary=is_primary is True,
                is_valid=is_valid is not False,
            )
            for name, size_bytes, is_unique, is_primary, is_valid in index_rows
        ]
    return {"size": size, "indexes": indexes}
