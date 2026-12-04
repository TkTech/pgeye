from __future__ import annotations

import datetime as dt

from ninja import Schema


class DatabaseRow(Schema):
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
    cache_hit_ratio: float | None
    size_bytes: int | None


class DatabasesOut(Schema):
    since: dt.datetime
    items: list[DatabaseRow]
