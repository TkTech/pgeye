from __future__ import annotations

import datetime as dt
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import connection
from django.http import HttpRequest

from apps.targets.models import Target

from ..models import ActivitySample, BackendActivitySample, StatementText
from ._common import (
    BUCKET_GRID_CTE,
    Window,
    bucket_grid,
    densify,
    latest_ceiling,
    resolve_as_of,
    resolve_bucket_seconds,
    resolve_target,
    resolve_window,
    router,
    server_setting,
    statement_previews,
)
from .schemas import (
    ActivityLatestOut,
    ActivitySampleOut,
    ActivitySeriesOut,
    ActivitySeriesPoint,
    ActivityWaitEvent,
    BackendRow,
    BackendsByAppOut,
    BackendsByAppPoint,
    BackendsLatestOut,
    LongRunningQuery,
    WaitEventBucketPoint,
)


def _max_connections(target_id: str) -> int | None:
    """Look up the target's reported connection limit."""
    try:
        return int(server_setting(target_id, "max_connections") or "")
    except ValueError:
        return None


@router.get(
    "/{target_id}/activity/latest",
    response=ActivityLatestOut,
    operation_id="get_activity_latest",
)
async def activity_latest(
    request: HttpRequest, target_id: UUID, until: dt.datetime | None = None
) -> ActivityLatestOut:
    """Return the latest activity sample at the requested time with the connection limit."""
    target = await resolve_target(request, target_id)
    as_of = resolve_as_of(request, until)
    max_connections = await sync_to_async(_max_connections)(str(target.id))
    sample = await (
        ActivitySample.objects.filter(target=target, sampled_at__lte=latest_ceiling(as_of))
        .order_by("-sampled_at")
        .afirst()
    )
    if sample is None:
        return ActivityLatestOut(sample=None, max_connections=max_connections)
    longest = None
    if sample.longest_running:
        raw = dict(sample.longest_running)
        fp = raw.get("fingerprint") or 0
        query_text = ""
        if fp:
            txt = (
                await StatementText.objects.filter(target=target, fingerprint=fp)
                .values("query_text")
                .afirst()
            )
            query_text = (txt or {}).get("query_text") or ""
        longest = LongRunningQuery(
            query_start_unix_micros=raw.get("query_start_unix_micros") or 0,
            xact_start_unix_micros=raw.get("xact_start_unix_micros") or 0,
            state=raw.get("state") or "",
            database=raw.get("database") or "",
            username=raw.get("username") or "",
            application_name=raw.get("application_name") or "",
            fingerprint=str(fp),
            query_text=query_text,
            wait_event_type=raw.get("wait_event_type") or "",
            wait_event=raw.get("wait_event") or "",
        )
    return ActivityLatestOut(
        sample=ActivitySampleOut(
            sampled_at=sample.sampled_at,
            backends_active=sample.backends_active,
            backends_idle=sample.backends_idle,
            backends_idle_in_transaction=sample.backends_idle_in_transaction,
            backends_waiting=sample.backends_waiting,
            wait_events=[ActivityWaitEvent(**w) for w in (sample.wait_events or [])],
            longest_running=longest,
        ),
        max_connections=max_connections,
    )


@router.get(
    "/{target_id}/activity/backends",
    response=BackendsLatestOut,
    operation_id="activity_backends",
)
async def activity_backends(
    request: HttpRequest, target_id: UUID, until: dt.datetime | None = None
) -> BackendsLatestOut:
    """The latest per-backend activity sample, enriched with normalized query
    text. The UI derives the long-transaction leaderboard, idle-in-transaction
    watchlist, and per-app/per-type breakdowns from this single fetch - a
    typical cluster has tens to low-hundreds of backends, so one payload is
    cheaper than several aggregate endpoints."""
    target = await resolve_target(request, target_id)
    as_of = resolve_as_of(request, until)

    latest = await (
        BackendActivitySample.objects.filter(target=target, sampled_at__lte=latest_ceiling(as_of))
        .order_by("-sampled_at")
        .values("sampled_at")
        .afirst()
    )
    if latest is None:
        return BackendsLatestOut(sampled_at=None, backends=[])
    sampled_at = latest["sampled_at"]

    return BackendsLatestOut(
        sampled_at=sampled_at, backends=await backend_rows_at(target, sampled_at)
    )


async def backend_rows_at(
    target: Target, sampled_at: dt.datetime, pids: set[int] | None = None
) -> list[BackendRow]:
    """Session metadata and SQL from exactly one activity sample."""
    sessions = BackendActivitySample.objects.filter(target=target, sampled_at=sampled_at)
    if pids is not None:
        sessions = sessions.filter(pid__in=pids)
    rows = [b async for b in sessions.order_by("pid").distinct("pid")]
    fps = {b.fingerprint for b in rows if b.fingerprint}
    text_by_fp = await statement_previews(target, fps)

    return [
        BackendRow(
            pid=b.pid,
            database=b.database,
            username=b.username,
            application_name=b.application_name,
            client_addr=b.client_addr,
            backend_type=b.backend_type,
            state=b.state,
            wait_event_type=b.wait_event_type,
            wait_event=b.wait_event,
            fingerprint=str(b.fingerprint),
            query_text=text_by_fp.get(b.fingerprint) if b.fingerprint else None,
            backend_start=b.backend_start,
            xact_start=b.xact_start,
            query_start=b.query_start,
            state_change=b.state_change,
            backend_xmin=b.backend_xmin,
        )
        for b in rows
    ]


def _fetch_activity_series(
    target_id: str,
    window: Window,
    bucket_seconds: int,
) -> ActivitySeriesOut:
    """Bucket connection counts and wait events over the requested window."""
    bounds = {"since": window.since, "until": window.until}
    with connection.cursor() as cur:
        cur.execute(
            f"""
            WITH {BUCKET_GRID_CTE},
            agg AS (
                SELECT DISTINCT ON (bucket)
                    date_bin(make_interval(secs => %(bs)s), sampled_at, 'epoch') AS bucket,
                    backends_active AS active, backends_idle AS idle,
                    backends_idle_in_transaction AS idle_in_tx, backends_waiting AS waiting
                FROM collection_activitysample
                WHERE target_id = %(target)s
                  AND sampled_at >= %(since)s AND sampled_at < %(until)s
                ORDER BY bucket,
                         (backends_active + backends_idle + backends_idle_in_transaction) DESC,
                         sampled_at DESC
            )
            SELECT g.bucket, a.active, a.idle, a.idle_in_tx, a.waiting
            FROM grid g LEFT JOIN agg a USING (bucket)
            ORDER BY g.bucket
            """,
            {"bs": bucket_seconds, "target": target_id, **bounds},
        )
        activity_rows: list[tuple[dt.datetime, int | None, int | None, int | None, int | None]] = (
            cur.fetchall()
        )
        points = [
            ActivitySeriesPoint(
                bucket=bucket,
                backends_active=active,
                backends_idle=idle,
                backends_idle_in_transaction=idle_in_tx,
                backends_waiting=waiting,
            )
            for bucket, active, idle, idle_in_tx, waiting in activity_rows
        ]

        cur.execute(
            """
            WITH peaks AS (
                SELECT DISTINCT ON (bucket)
                    date_bin(make_interval(secs => %(bs)s), sampled_at, 'epoch') AS bucket,
                    wait_events
                FROM collection_activitysample
                WHERE target_id = %(target)s
                  AND sampled_at >= %(since)s AND sampled_at < %(until)s
                ORDER BY bucket, backends_waiting DESC, sampled_at DESC
            )
            SELECT bucket, we->>'wait_event_type' AS wait_event_type,
                   we->>'wait_event' AS wait_event, (we->>'count')::int AS count
            FROM peaks, jsonb_array_elements(wait_events) we
            ORDER BY bucket, wait_event_type, wait_event
            """,
            {"bs": bucket_seconds, "target": target_id, **bounds},
        )
        wait_rows: list[tuple[dt.datetime, str | None, str | None, int]] = cur.fetchall()
        waits: dict[tuple[dt.datetime, tuple[str, str]], int] = {
            (bucket, (kind or "", name or "")): count for bucket, kind, name, count in wait_rows
        }

        # Wait events are only recorded for backends that are actively blocked,
        # so the rows above are sparse. Spread them over the same grid `points`
        # already sits on: a bucket the agent reported with nothing blocked is a
        # real 0, a bucket with no receipts at all stays NULL and charts as a
        # gap. Reusing the points grid keeps both Overview charts bucket-aligned.
        grid = [r.bucket for r in points]
        sampled = {r.bucket for r in points if r.backends_active is not None}
        wait_events_series = [
            WaitEventBucketPoint(bucket=bucket, wait_event_type=kind, wait_event=name, count=count)
            for bucket, (kind, name), count in densify(grid, sampled, waits)
        ]

        cur.execute(
            """
            SELECT we->>'wait_event_type'           AS wait_event_type,
                   we->>'wait_event'                AS wait_event,
                   MAX((we->>'count')::int)::int    AS count
            FROM collection_activitysample,
                 jsonb_array_elements(wait_events) we
            WHERE target_id = %s
              AND sampled_at >= %s AND sampled_at < %s
            GROUP BY wait_event_type, wait_event
            ORDER BY count DESC
            LIMIT 10
            """,
            [target_id, window.since, window.until],
        )
        event_rows: list[tuple[str | None, str | None, int | None]] = cur.fetchall()
        wait_events = [
            ActivityWaitEvent(wait_event_type=kind or "", wait_event=name or "", count=count or 0)
            for kind, name, count in event_rows
        ]

    return ActivitySeriesOut(
        since=window.since,
        bucket_seconds=bucket_seconds,
        points=points,
        top_wait_events=wait_events,
        wait_events_series=wait_events_series,
    )


@router.get(
    "/{target_id}/activity/series",
    response=ActivitySeriesOut,
    operation_id="activity_series",
)
async def activity_series(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 60,
    until: dt.datetime | None = None,
    bucket_seconds: int | None = None,
) -> ActivitySeriesOut:
    """Return connection and wait-event history at the requested resolution."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    bs = resolve_bucket_seconds(bucket_seconds, minutes=window.minutes, tier="activity")

    return await sync_to_async(_fetch_activity_series)(str(target.id), window, bs)


def _backends_by_app_series(target_id: str, window: Window, bs: int) -> list[BackendsByAppPoint]:
    """Use the busiest sample in each bucket to count backends by application. A missing
    application counts as zero in a sampled bucket. Unsampled buckets stay null.
    """
    with connection.cursor() as cur:
        cur.execute(
            """
            WITH per_app AS (
                SELECT
                    date_bin(make_interval(secs => %(bs)s), sampled_at, 'epoch') AS bucket,
                    COALESCE(NULLIF(application_name, ''), '(unknown)') AS application_name,
                    sampled_at,
                    COUNT(DISTINCT pid) AS cnt
                FROM collection_backendactivitysample
                WHERE target_id = %(target)s
                  AND sampled_at >= %(since)s AND sampled_at < %(until)s
                GROUP BY bucket, application_name, sampled_at
            ), peaks AS (
                SELECT DISTINCT ON (bucket) bucket, sampled_at
                FROM per_app GROUP BY bucket, sampled_at
                ORDER BY bucket, SUM(cnt) DESC, sampled_at DESC
            )
            SELECT bucket, application_name, cnt::int AS count
            FROM per_app JOIN peaks USING (bucket, sampled_at)
            ORDER BY bucket, application_name
            """,
            {"bs": bs, "target": target_id, "since": window.since, "until": window.until},
        )
        app_rows: list[tuple[dt.datetime, str, int]] = cur.fetchall()
        counts: dict[tuple[dt.datetime, tuple[str]], int] = {
            (bucket, (app,)): count for bucket, app, count in app_rows
        }

    sampled = {bucket for bucket, _ in counts}
    return [
        BackendsByAppPoint(bucket=bucket, application_name=app, count=count)
        for bucket, (app,), count in densify(bucket_grid(window, bs), sampled, counts)
    ]


@router.get(
    "/{target_id}/activity/by-app/series",
    response=BackendsByAppOut,
    operation_id="backends_by_app_series",
)
async def backends_by_app_series(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 60,
    until: dt.datetime | None = None,
    bucket_seconds: int | None = None,
) -> BackendsByAppOut:
    """Group backend counts by application across time buckets."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    bs = resolve_bucket_seconds(bucket_seconds, minutes=window.minutes, tier="activity")
    rows = await sync_to_async(_backends_by_app_series)(str(target.id), window, bs)
    return BackendsByAppOut(since=window.since, bucket_seconds=bs, points=rows)
