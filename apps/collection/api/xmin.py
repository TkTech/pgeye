from __future__ import annotations

import datetime as dt
import re
from typing import NotRequired, TypedDict, cast
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import connection
from django.db.backends.utils import CursorWrapper
from django.http import HttpRequest

from ._common import (
    BUCKET_GRID_CTE,
    STATEMENT_TEXT_LIST_MAX,
    latest_ceiling,
    resolve_as_of,
    resolve_bucket_seconds,
    resolve_target,
    resolve_window,
    router,
)
from .schemas import (
    XminHorizonHolder,
    XminHorizonOut,
    XminHorizonSeriesOut,
    XminHorizonSeriesPoint,
)


def _xmin_horizon(target_id: str, as_of: dt.datetime) -> XminHorizonOut | None:
    """Read the most recent transaction horizons at the selected time."""
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT sampled_at,
                   oldest_xmin_age, oldest_xmin_source, oldest_xmin_holder,
                   backend_xmin_age, replication_slot_xmin_age,
                   prepared_xact_xmin_age
            FROM collection_xminhorizonsample
            WHERE target_id = %s AND sampled_at <= %s
            ORDER BY sampled_at DESC LIMIT 1
            """,
            [target_id, latest_ceiling(as_of)],
        )
        row = cur.fetchone()
        if not row:
            return None
        cols = [c[0] for c in cur.description]
        return XminHorizonOut.model_construct(**dict(zip(cols, row, strict=True)))


@router.get(
    "/{target_id}/xmin-horizon",
    response=XminHorizonOut,
    operation_id="xmin_horizon",
)
async def xmin_horizon(
    request: HttpRequest, target_id: UUID, until: dt.datetime | None = None
) -> XminHorizonOut:
    """Return the target's oldest transaction horizons."""
    target = await resolve_target(request, target_id)
    as_of = resolve_as_of(request, until)
    row = await sync_to_async(_xmin_horizon)(str(target.id), as_of)
    if row is None:
        return XminHorizonOut(
            sampled_at=None,
            oldest_xmin_age=0,
            oldest_xmin_source="",
            oldest_xmin_holder="",
            backend_xmin_age=0,
            replication_slot_xmin_age=0,
            prepared_xact_xmin_age=0,
        )
    return row


class HorizonHolder(TypedDict):
    oldest_xmin_source: str
    oldest_xmin_holder: str
    last_seen: dt.datetime
    peak_age: int
    database: NotRequired[str | None]
    application_name: NotRequired[str | None]
    client_addr: NotRequired[str | None]
    query_text: NotRequired[str | None]
    query_fingerprint: NotRequired[str | None]
    xact_age_seconds: NotRequired[float]


class HolderSample(TypedDict):
    ord: int
    sampled_at: dt.datetime
    database: str
    application_name: str
    client_addr: str
    fingerprint: int
    xact_start: dt.datetime | None


def _xmin_horizon_series(
    target_id: str, since_dt: dt.datetime, until_dt: dt.datetime, bs: int
) -> tuple[list[XminHorizonSeriesPoint], list[HorizonHolder]]:
    """Aggregate horizon ages by bucket and rank distinct holders over the window."""
    with connection.cursor() as cur:
        cur.execute(
            f"""
            WITH {BUCKET_GRID_CTE},
            bucketed AS (
                SELECT
                    date_bin(make_interval(secs => %(bs)s), sampled_at, 'epoch') AS bucket,
                    sampled_at, oldest_xmin_age, oldest_xmin_source,
                    oldest_xmin_holder, backend_xmin_age,
                    replication_slot_xmin_age, prepared_xact_xmin_age
                FROM collection_xminhorizonsample
                WHERE target_id = %(target)s
                  AND sampled_at >= %(since)s AND sampled_at < %(until)s
            ),
            ages AS (
                SELECT
                    bucket,
                    MAX(oldest_xmin_age)::bigint            AS oldest_xmin_age,
                    MAX(backend_xmin_age)::bigint           AS backend_xmin_age,
                    MAX(replication_slot_xmin_age)::bigint  AS replication_slot_xmin_age,
                    MAX(prepared_xact_xmin_age)::bigint     AS prepared_xact_xmin_age
                FROM bucketed
                GROUP BY bucket
            ),
            holders AS (
                SELECT DISTINCT ON (bucket)
                    bucket, oldest_xmin_source, oldest_xmin_holder
                FROM bucketed
                ORDER BY bucket, sampled_at DESC
            )
            SELECT g.bucket,
                   a.oldest_xmin_age, a.backend_xmin_age,
                   a.replication_slot_xmin_age, a.prepared_xact_xmin_age,
                   COALESCE(h.oldest_xmin_source, '') AS oldest_xmin_source,
                   COALESCE(h.oldest_xmin_holder, '') AS oldest_xmin_holder
            FROM grid g
            LEFT JOIN ages a ON a.bucket = g.bucket
            LEFT JOIN holders h ON h.bucket = g.bucket
            ORDER BY g.bucket
            """,
            {"bs": bs, "target": target_id, "since": since_dt, "until": until_dt},
        )
        cols = [c[0] for c in cur.description]
        points = [
            XminHorizonSeriesPoint.model_construct(**dict(zip(cols, row, strict=True)))
            for row in cur.fetchall()
        ]

        cur.execute(
            """
            SELECT oldest_xmin_source, oldest_xmin_holder,
                   MAX(sampled_at)         AS last_seen,
                   MAX(oldest_xmin_age)::bigint AS peak_age
            FROM collection_xminhorizonsample
            WHERE target_id = %s AND sampled_at >= %s AND sampled_at < %s
              AND oldest_xmin_holder <> '' AND oldest_xmin_source <> ''
            GROUP BY oldest_xmin_source, oldest_xmin_holder
            ORDER BY peak_age DESC, last_seen DESC
            """,
            [target_id, since_dt, until_dt],
        )
        cols = [c[0] for c in cur.description]
        holders = [cast(HorizonHolder, dict(zip(cols, row, strict=True))) for row in cur.fetchall()]

        _enrich_backend_holders(cur, target_id, since_dt, holders)

    return points, holders


_PID_RE = re.compile(r"^pid=(\d+)$")


def _enrich_backend_holders(
    cur: CursorWrapper,
    target_id: str,
    since_dt: dt.datetime,
    holders: list[HorizonHolder],
) -> None:
    """Attach BackendActivitySample fields to holders that look like pid=N.

    For each backend pid we look up the BackendActivitySample row closest
    to (but not after) the holder's last_seen - that snapshot is what the
    backend was doing at the moment it pinned the horizon. Mutates the
    holder dicts in place.
    """
    pids = []
    backends = []
    for holder in holders:
        if holder["oldest_xmin_source"] != "backend":
            continue
        match = _PID_RE.fullmatch(holder["oldest_xmin_holder"])
        if match and (pid := int(match.group(1))) <= 2**31 - 1:
            pids.append(pid)
            backends.append(holder)
    if not backends:
        return

    cur.execute(
        """
        SELECT h.ord, a.*
        FROM unnest(%s::int[], %s::timestamptz[]) WITH ORDINALITY AS h(pid, last_seen, ord)
        CROSS JOIN LATERAL (
            SELECT sampled_at, database, application_name, client_addr, fingerprint, xact_start
            FROM collection_backendactivitysample
            WHERE target_id = %s AND pid = h.pid AND sampled_at BETWEEN %s AND h.last_seen
            ORDER BY sampled_at DESC
            LIMIT 1
        ) a
        """,
        [pids, [h["last_seen"] for h in backends], target_id, since_dt],
    )
    cols = [c[0] for c in cur.description]
    samples = [cast(HolderSample, dict(zip(cols, row, strict=True))) for row in cur.fetchall()]
    fps = {s["fingerprint"] for s in samples if s["fingerprint"]}
    text_map: dict[int, str] = {}
    if fps:
        cur.execute(
            """
            SELECT fingerprint, LEFT(query_text, %s)
            FROM collection_statementtext
            WHERE target_id = %s AND fingerprint = ANY(%s)
            """,
            [STATEMENT_TEXT_LIST_MAX, target_id, list(fps)],
        )
        text_map = dict(cur.fetchall())

    for s in samples:
        h = backends[s["ord"] - 1]
        h["database"] = s["database"] or None
        h["application_name"] = s["application_name"] or None
        h["client_addr"] = s["client_addr"] or None
        fp = s["fingerprint"]
        h["query_fingerprint"] = str(fp) if fp else None
        h["query_text"] = text_map.get(fp) if fp else None
        if s["xact_start"]:
            h["xact_age_seconds"] = (s["sampled_at"] - s["xact_start"]).total_seconds()


@router.get(
    "/{target_id}/xmin-horizon/series",
    response=XminHorizonSeriesOut,
    operation_id="xmin_horizon_series",
)
async def xmin_horizon_series(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 60 * 24,
    until: dt.datetime | None = None,
    bucket_seconds: int | None = None,
) -> XminHorizonSeriesOut:
    """Return horizon ages and identify the holders that constrained vacuum."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    bs = resolve_bucket_seconds(bucket_seconds, minutes=window.minutes, tier="metrics")
    points_rows, holder_rows = await sync_to_async(_xmin_horizon_series)(
        str(target.id), window.since, window.until, bs
    )
    points = points_rows
    holders = [
        XminHorizonHolder(
            source=h["oldest_xmin_source"],
            holder=h["oldest_xmin_holder"],
            last_seen=h["last_seen"],
            peak_age=h["peak_age"] or 0,
            database=h.get("database"),
            application_name=h.get("application_name"),
            client_addr=h.get("client_addr"),
            query_text=h.get("query_text"),
            query_fingerprint=h.get("query_fingerprint"),
            xact_age_seconds=h.get("xact_age_seconds"),
        )
        for h in holder_rows
    ]
    return XminHorizonSeriesOut(
        since=window.since, bucket_seconds=bs, points=points, holders=holders
    )
