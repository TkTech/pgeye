from __future__ import annotations

import datetime as dt
from uuid import UUID

from asgiref.sync import sync_to_async
from django.http import HttpRequest

from apps.api.sql import fetch_models

from ._common import (
    BUCKET_GRID_CTE,
    METRICS_SERIES_SEED,
    UNTIL_WHERE,
    cumulative_delta_cte,
    resolve_bucket_seconds,
    resolve_target,
    resolve_window,
    router,
)
from .schemas import BgwriterOut, BgwriterPoint

_BGWRITER_COUNTERS = [
    ("checkpoints_timed", "bigint"),
    ("checkpoints_req", "bigint"),
    ("checkpoint_write_time_ms", "float8"),
    ("checkpoint_sync_time_ms", "float8"),
    ("buffers_checkpoint", "bigint"),
    ("buffers_clean", "bigint"),
    ("buffers_backend", "bigint"),
    ("buffers_alloc", "bigint"),
]


def _bgwriter(
    target_id: str, since_dt: dt.datetime, until_dt: dt.datetime, bs: int
) -> list[BgwriterPoint]:
    # Zero-fill: cross every bucket in the window with the aggregate so missing
    # buckets carry NULLs instead of being dropped. The chart treats NULL as
    # "no agent receipts here," visible as a gap + shaded region.
    """Sum background-writer counter increments on the requested bucket grid."""
    cte = cumulative_delta_cte(
        name="diffs",
        table="collection_bgwritersample",
        natural_key=["target_id"],
        counters=_BGWRITER_COUNTERS,
        reset_counter="checkpoints_timed",
        stats_reset_col="stats_reset",
        extra_where=UNTIL_WHERE,
        seed_lookback_seconds=METRICS_SERIES_SEED,
    )
    sums = ",\n                    ".join(
        f"SUM({c})::{cast} AS {c}" for c, cast in _BGWRITER_COUNTERS
    )
    cols_select = ",\n                   ".join(f"a.{c}" for c, _ in _BGWRITER_COUNTERS)
    sql = f"""
            WITH {cte},
{BUCKET_GRID_CTE},
            agg AS (
                SELECT
                    date_bin(make_interval(secs => %(bs)s), sampled_at, 'epoch') AS bucket,
                    {sums}
                FROM diffs
                GROUP BY bucket
            )
            SELECT g.bucket,
                   {cols_select}
            FROM grid g LEFT JOIN agg a USING (bucket)
            ORDER BY g.bucket
            """
    return fetch_models(
        sql,
        {"bs": bs, "target_id": target_id, "since": since_dt, "until": until_dt},
        BgwriterPoint,
    )


@router.get("/{target_id}/bgwriter", response=BgwriterOut, operation_id="bgwriter")
async def bgwriter(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 60 * 24,
    until: dt.datetime | None = None,
    bucket_seconds: int | None = None,
) -> BgwriterOut:
    """Return background-writer and checkpoint activity within the effective history window."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    bs = resolve_bucket_seconds(bucket_seconds, minutes=window.minutes, tier="metrics")
    rows = await sync_to_async(_bgwriter)(str(target.id), window.since, window.until, bs)
    return BgwriterOut(since=window.since, bucket_seconds=bs, points=rows)
