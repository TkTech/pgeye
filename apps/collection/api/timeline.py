from __future__ import annotations

import datetime as dt
from typing import Literal
from uuid import UUID

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from django.utils import timezone
from ninja import Schema

from apps.api.sql import SqlParameter, fetch_models

from ._common import history_limit_minutes, resolve_target, resolve_window, router


class AnnotationOut(Schema):
    id: str
    kind: str
    at: dt.datetime
    end: dt.datetime | None
    last_observed_at: dt.datetime | None
    coverage: list[tuple[dt.datetime, dt.datetime]] | None
    observed_before_end: bool
    priority: Literal["low", "normal", "high"]
    scopes: list[str]
    payload: dict[str, object]
    count: int


_COMPACT = """
, point_groups AS (
    SELECT kind, priority, time_bucket(make_interval(secs => %(bucket)s), at) AS bucket,
           count(*) AS total
    FROM matches WHERE at = "end" AND at >= %(since)s GROUP BY 1, 2, 3
), point_examples AS (
    SELECT sample.*, CASE WHEN rank = 4 THEN total - 3 ELSE 1 END AS weight
    FROM point_groups g CROSS JOIN LATERAL (
        SELECT p.*, row_number() OVER (ORDER BY p.at DESC, p.id DESC) AS rank
        FROM (
            SELECT m.* FROM matches m
            WHERE m.kind = g.kind AND m.priority = g.priority AND m.at = m."end"
              AND m.at >= greatest(g.bucket, %(since)s)
              AND m.at < g.bucket + make_interval(secs => %(bucket)s)
            ORDER BY m.at DESC, m.id DESC LIMIT 4
        ) p
    ) sample
), ranges AS (
    SELECT m.*, greatest(at, %(since)s) AS lo, least("end", %(until)s) AS hi,
           time_bucket(make_interval(secs => %(bucket)s), greatest(at, %(since)s)) AS bucket,
           ("end" IS NULL OR "end" > %(until)s) AS open
    FROM matches m WHERE "end" IS NULL OR "end" > at
), ranked AS (
    SELECT *, row_number() OVER (PARTITION BY kind, priority, bucket, open
        ORDER BY hi - lo DESC, at DESC, id DESC) AS rank
    FROM ranges
), overflow AS (
    SELECT *, make_interval(secs => %(resolution)s) AS step,
        max(hi) OVER (PARTITION BY kind, priority, bucket, open
        ORDER BY lo, id ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING) AS preceding_end
    FROM ranked WHERE rank > 3
), islands AS (
    SELECT *, sum(CASE WHEN preceding_end + step >= lo THEN 0 ELSE 1 END)
        OVER (PARTITION BY kind, priority, bucket, open ORDER BY lo, id) AS island
    FROM overflow
), merged AS (
    SELECT *, row_number() OVER (g ORDER BY lo, id) AS example, count(*) OVER g AS weight,
        max(hi) OVER g AS island_end,
        range_agg(CASE WHEN isempty(covered) THEN covered ELSE tstzrange(
            date_bin(step, lower(covered), %(since)s),
            date_bin(step, upper(covered) - interval '1 microsecond', %(since)s) + step)
        END) OVER g AS spans
    FROM islands WINDOW g AS (PARTITION BY kind, priority, bucket, open, island)
), selected AS (
    SELECT id, kind, priority, at, "end", last_observed_at, payload, scopes, weight,
           NULL::tstzmultirange AS spans FROM point_examples
    UNION ALL
    SELECT id, kind, priority, at, "end", last_observed_at, payload, scopes, 1,
           tstzmultirange(covered) FROM ranked WHERE rank <= 3
    UNION ALL
    SELECT id, kind, priority, at,
        CASE WHEN weight = 1 THEN "end" WHEN NOT open THEN island_end END,
        last_observed_at, payload, scopes, weight,
        CASE WHEN weight = 1 THEN tstzmultirange(covered) ELSE spans END
    FROM merged WHERE example = 1
)
"""


@router.get(
    "/{target_id}/annotations", response=list[AnnotationOut], operation_id="list_annotations"
)
async def list_annotations(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 60,
    until: dt.datetime | None = None,
    kinds: str = "",
    scopes: str = "",
    priority: Literal["low", "normal", "high"] | None = None,
    compact: bool = False,
) -> list[AnnotationOut]:
    """Read overlapping points and ranges. Kind and scope lists use comma-separated opaque keys.

    Compact reads keep up to three individual examples plus the remaining count per bucket
    for dense point buckets. Overflow ranges preserve gaps at 1/2048 of the window.
    Coverage spans describe observed activity within a range, clipped to the requested window.
    """
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    params: dict[str, SqlParameter] = {
        "target": target.id,
        "since": window.since,
        "until": window.until,
        "earliest": timezone.now() - dt.timedelta(minutes=history_limit_minutes(request)),
        "resolution": max(0.000001, (window.until - window.since).total_seconds() / 2048),
        "bucket": max(60, (window.minutes + 47) // 48 * 60),
    }
    filters = []
    if scopes:
        filters.append("scopes && %(scopes)s::text[]")
        params["scopes"] = scopes.split(",")
    if kinds:
        filters.append("kind = ANY(%(kinds)s)")
        params["kinds"] = kinds.split(",")
    if priority:
        filters.append("priority = %(priority)s")
        params["priority"] = priority
    where = " AND ".join(
        [
            "target_id = %(target)s",
            "at < %(until)s",
            '(at >= %(since)s OR "end" IS NULL OR "end" > %(since)s)',
            '("end" IS NOT NULL OR last_observed_at IS NULL OR last_observed_at >= %(earliest)s)',
            *filters,
        ]
    )
    matches = f"""
        SELECT id, kind, priority, at, "end", last_observed_at, payload, scopes,
            CASE WHEN "end" IS DISTINCT FROM at THEN tstzrange(
                greatest(at, %(since)s),
                greatest(at, %(since)s, CASE
                    WHEN last_observed_at IS NULL THEN least("end", %(until)s)
                    WHEN last_observed_at <= %(until)s THEN last_observed_at ELSE at END))
              END AS covered
        FROM collection_annotation WHERE {where}
    """
    selected = (
        f"WITH matches AS NOT MATERIALIZED ({matches}){_COMPACT}"
        if compact
        else f"""WITH selected AS (
            SELECT m.*, 1 AS weight, CASE WHEN covered IS NOT NULL THEN tstzmultirange(covered) END
                AS spans FROM ({matches}) m
        )"""
    )
    sql = f"""
        {selected}
        SELECT id::text, kind, priority,
            greatest(at, CASE WHEN weight > 1 THEN %(since)s ELSE %(earliest)s END) AS at,
            CASE WHEN "end" <= %(until)s THEN "end" END AS end,
            CASE WHEN last_observed_at IS NOT NULL OR (weight > 1 AND spans IS NOT NULL)
                 THEN ARRAY(SELECT ARRAY[greatest(lower(r), at, %(since)s),
                                         least(upper(r), "end", %(until)s)] FROM unnest(spans) r)
            END AS coverage,
            CASE WHEN weight = 1 AND last_observed_at BETWEEN %(earliest)s AND %(until)s
                 THEN last_observed_at END AS last_observed_at,
            weight = 1 AND COALESCE(last_observed_at < "end" AND "end" <= %(until)s, false)
                AS observed_before_end,
            CASE WHEN weight = 1 THEN scopes ELSE ARRAY[]::text[] END AS scopes,
            CASE WHEN weight = 1 THEN payload ELSE '{{}}'::jsonb END AS payload,
            weight AS count
        FROM selected ORDER BY at, selected.id
    """
    return await sync_to_async(fetch_models)(sql, params, AnnotationOut)
