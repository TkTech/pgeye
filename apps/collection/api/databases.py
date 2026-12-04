from __future__ import annotations

import datetime as dt
from typing import TypedDict
from uuid import UUID

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from django.utils import timezone

from apps.api.sql import fetch_rows

from ..models import DatabaseSizeSnapshot
from ._common import (
    UNTIL_WHERE,
    cumulative_delta_cte,
    freshness_horizon,
    history_limit_minutes,
    resolve_target,
    resolve_window,
    router,
)
from .schemas import DatabaseRow, DatabasesOut

_DB_COUNTERS = [
    ("xact_commit", "bigint"),
    ("xact_rollback", "bigint"),
    ("blks_read", "bigint"),
    ("blks_hit", "bigint"),
    ("tup_returned", "bigint"),
    ("tup_fetched", "bigint"),
    ("tup_inserted", "bigint"),
    ("tup_updated", "bigint"),
    ("tup_deleted", "bigint"),
    ("deadlocks", "bigint"),
    ("conflicts", "bigint"),
    ("temp_bytes", "bigint"),
]


class DatabaseActivity(TypedDict):
    database: str
    xact_commit: int
    xact_rollback: int
    blks_read: int
    blks_hit: int
    tup_returned: int
    tup_fetched: int
    tup_inserted: int
    tup_updated: int
    tup_deleted: int
    deadlocks: int
    conflicts: int
    temp_bytes: int


def _fetch_db_activity(
    target_id: str, since_dt: dt.datetime, until_dt: dt.datetime
) -> list[DatabaseActivity]:
    """Sum database counter increments over the requested window."""
    cte = cumulative_delta_cte(
        name="diffs",
        table="collection_databasesample",
        natural_key=["database"],
        counters=_DB_COUNTERS,
        reset_counter="xact_commit",
        stats_reset_col="stats_reset",
        extra_where=UNTIL_WHERE,
    )
    sums = ", ".join(f"COALESCE(SUM({c}), 0)::bigint AS {c}" for c, _ in _DB_COUNTERS)
    sql = f"""
        WITH {cte}
        SELECT database, {sums}
        FROM diffs
        GROUP BY database
        ORDER BY database
    """
    return fetch_rows(
        sql, {"target_id": target_id, "since": since_dt, "until": until_dt}, DatabaseActivity
    )


@router.get("/{target_id}/databases", response=DatabasesOut, operation_id="list_databases")
async def databases(
    request: HttpRequest, target_id: UUID, minutes: int = 60, until: dt.datetime | None = None
) -> DatabasesOut:
    """Combine database activity with available size snapshots."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    rows = await sync_to_async(_fetch_db_activity)(str(target.id), window.since, window.until)

    size_by_db: dict[str, int] = {}
    async for snap in (
        DatabaseSizeSnapshot.objects.filter(
            target=target,
            sampled_at__lte=window.until,
            sampled_at__gte=max(
                freshness_horizon("full", window.until),
                timezone.now() - dt.timedelta(minutes=history_limit_minutes(request)),
            ),
        )
        .order_by("database", "-sampled_at")
        .distinct("database")
    ):
        size_by_db[snap.database] = snap.size_bytes

    items: list[DatabaseRow] = []
    for row in rows:
        hit = row["blks_hit"] or 0
        read = row["blks_read"] or 0
        items.append(
            DatabaseRow(
                database=row["database"],
                xact_commit=row["xact_commit"] or 0,
                xact_rollback=row["xact_rollback"] or 0,
                blks_read=read,
                blks_hit=hit,
                tup_returned=row["tup_returned"] or 0,
                tup_fetched=row["tup_fetched"] or 0,
                tup_inserted=row["tup_inserted"] or 0,
                tup_updated=row["tup_updated"] or 0,
                tup_deleted=row["tup_deleted"] or 0,
                deadlocks=row["deadlocks"] or 0,
                conflicts=row["conflicts"] or 0,
                temp_bytes=row["temp_bytes"] or 0,
                cache_hit_ratio=(hit / (hit + read)) if (hit + read) > 0 else None,
                size_bytes=size_by_db.get(row["database"]),
            )
        )
    return DatabasesOut(since=window.since, items=items)
