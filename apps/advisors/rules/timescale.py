"""TimescaleDB rules. All no-op on a server without the extension."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from typing import TypedDict

from pydantic import BaseModel, Field, TypeAdapter

from ..levels import Level
from ..remediation import prose, quote_ident, quote_literal, sql
from ._helpers import human_bytes, latest_rows
from .base import NoParams, Observation, RuleContext, catalog_subject, page_ref, relation_ref, rule


class JobFailingSample(TypedDict):
    database: str
    job_id: int
    application_name: str
    proc_name: str
    hypertable_schema: str
    hypertable_name: str
    scheduled: bool
    last_run_status: str
    last_run_error_message: str
    total_failures: int
    next_start: dt.datetime | None
    sampled_at: dt.datetime


class CompressionDisabledSample(TypedDict):
    database: str
    schema: str
    hypertable: str
    total_bytes: int
    num_chunks: int
    compression_enabled: bool
    num_compressed_chunks: int
    sampled_at: dt.datetime


class CaggStaleSample(TypedDict):
    database: str
    view_schema: str
    view_name: str
    refresh_lag_micros: int
    materialized_only: bool
    sampled_at: dt.datetime


class ChunkSizingSample(TypedDict):
    database: str
    schema: str
    hypertable: str
    num_chunks: int
    total_bytes: int
    oldest_chunk_start_unix_micros: int
    newest_chunk_end_unix_micros: int
    sampled_at: dt.datetime


@rule(
    params=NoParams,
    key="timescale.job_failing",
    inputs=("timescale_jobs",),
    title="TimescaleDB background job failing",
    description="A Timescale policy job (compression, retention, continuous "
    "aggregate refresh) is failing on its last run.",
    level=Level.ALARM,
    category="timescale",
    cadence_seconds=1800,
    open_after=2,
)
def job_failing(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Identify failed background jobs within their database."""
    rows = latest_rows(
        ctx,
        "collection_timescalejobstat",
        source="timescale_jobs",
        key_cols=["database", "job_id"],
        value_cols=[
            "application_name",
            "proc_name",
            "hypertable_schema",
            "hypertable_name",
            "scheduled",
            "last_run_status",
            "last_run_error_message",
            "total_failures",
            "next_start",
        ],
        tier="full",
        row=JobFailingSample,
    )
    out = []
    for row in rows:
        if not row["scheduled"] or (row["last_run_status"] or "").lower() not in {
            "failed",
            "error",
        }:
            continue
        label = row["application_name"] or row["proc_name"] or f"job {row['job_id']}"
        target_rel = (
            f"{row['hypertable_schema']}.{row['hypertable_name']}"
            if row["hypertable_name"]
            else "unknown"
        )
        out.append(
            Observation(
                subject=f"{row['database']}:{row['job_id']}",
                title=f"Timescale job {label} is failing",
                summary=f"Last run failed on {target_rel}. "
                f"{row['last_run_error_message'] or ''}".strip(),
                facts={
                    "job_id": row["job_id"],
                    "database": row["database"],
                    "job": label,
                    "hypertable": target_rel,
                    "last_run_status": row["last_run_status"],
                    "error": row["last_run_error_message"],
                    "total_failures": row["total_failures"],
                    "next_start": row["next_start"].isoformat() if row["next_start"] else None,
                },
                subject_ref=page_ref("timescale"),
                remediation=[
                    prose("Inspect the job and its recent history to see why it is failing."),
                    sql(
                        "SELECT * FROM timescaledb_information.jobs "
                        f"WHERE job_id = {row['job_id']};\n"
                        "SELECT * FROM timescaledb_information.job_history\n"
                        f"WHERE job_id = {row['job_id']} ORDER BY start_time DESC LIMIT 5;",
                    ),
                    sql(
                        f"CALL run_job({row['job_id']});",
                        caption="Retry once the cause is fixed",
                        caution="Runs the policy immediately and synchronously.",
                    ),
                ],
            )
        )
    return out


class CompressionParams(BaseModel):
    min_bytes: int = Field(default=10 * 1024**3, ge=1024**3, title="Minimum hypertable size")
    min_chunks: int = Field(default=10, ge=2, title="Minimum chunk count")


@rule(
    key="timescale.compression_disabled",
    inputs=("hypertables",),
    title="Large hypertable without compression",
    description="Compression is disabled on a hypertable above the size and chunk thresholds.",
    level=Level.SUGGESTION,
    category="timescale",
    cadence_seconds=12 * 3600,
    params=CompressionParams,
)
def compression_disabled(ctx: RuleContext[CompressionParams]) -> Iterable[Observation]:
    """Check compression state for the hypertables that meet the rule's criteria."""
    rows = latest_rows(
        ctx,
        "collection_hypertablesnapshot",
        source="hypertables",
        key_cols=["database", "schema", "hypertable"],
        value_cols=["total_bytes", "num_chunks", "compression_enabled", "num_compressed_chunks"],
        tier="full",
        row=CompressionDisabledSample,
    )
    out = []
    for row in rows:
        if row["compression_enabled"]:
            continue
        total = row["total_bytes"] or 0
        if total < ctx.params.min_bytes or (row["num_chunks"] or 0) < ctx.params.min_chunks:
            continue
        out.append(
            Observation(
                subject=catalog_subject(row["database"], row["schema"], row["hypertable"]),
                title=f"{row['hypertable']} has compression disabled",
                summary=f"{human_bytes(total)} across {row['num_chunks']} chunks, all "
                "uncompressed.",
                facts={
                    "database": row["database"],
                    "schema": row["schema"],
                    "hypertable": row["hypertable"],
                    "total_bytes": total,
                    "num_chunks": row["num_chunks"],
                },
                subject_ref=page_ref("timescale"),
                remediation=[
                    prose(
                        "Review the time dimension, query patterns and backfills before choosing "
                        "columnstore or compression settings for this TimescaleDB version."
                    ),
                ],
            )
        )
    return out


class CaggLagParams(BaseModel):
    max_lag_hours: float = Field(default=24.0, ge=1.0, title="Refresh lag (hours)")


@rule(
    key="timescale.cagg_stale",
    inputs=("continuous_aggregates",),
    title="Continuous aggregate is stale",
    description="A continuous aggregate has not been refreshed recently, so "
    "queries against it are returning out-of-date results.",
    level=Level.SUGGESTION,
    category="timescale",
    cadence_seconds=3600,
    params=CaggLagParams,
    open_after=2,
    enabled_by_default=False,
    unavailable_reason="The agent does not collect continuous aggregate refresh lag.",
)
def cagg_stale(ctx: RuleContext[CaggLagParams]) -> Iterable[Observation]:
    """Compare continuous aggregate freshness with the configured lag threshold."""
    rows = latest_rows(
        ctx,
        "collection_continuousaggregatesnapshot",
        source="continuous_aggregates",
        key_cols=["database", "view_schema", "view_name"],
        value_cols=["refresh_lag_micros", "materialized_only"],
        tier="full",
        row=CaggStaleSample,
    )
    out = []
    for row in rows:
        lag_hours = (row["refresh_lag_micros"] or 0) / 1_000_000 / 3600
        if lag_hours < ctx.params.max_lag_hours:
            continue
        out.append(
            Observation(
                subject=catalog_subject(row["database"], row["view_schema"], row["view_name"]),
                title=f"{row['view_name']} is {lag_hours:.0f}h behind",
                summary="The continuous aggregate has not been refreshed within its expected "
                "window.",
                facts={
                    "database": row["database"],
                    "view_schema": row["view_schema"],
                    "view_name": row["view_name"],
                    "refresh_lag_hours": round(lag_hours, 1),
                    "materialized_only": row["materialized_only"],
                },
                subject_ref=page_ref("timescale"),
                remediation=[
                    prose("Check that the refresh policy exists and is succeeding."),
                    sql(
                        "SELECT * FROM timescaledb_information.jobs\n"
                        f"WHERE hypertable_schema = {quote_literal(row['view_schema'])} "
                        f"AND hypertable_name = {quote_literal(row['view_name'])} "
                        "AND proc_name = 'policy_refresh_continuous_aggregate';"
                    ),
                    sql(
                        "CALL refresh_continuous_aggregate("
                        f"{quote_literal(quote_ident(row['view_schema'], row['view_name']))}, "
                        "NULL, NULL);",
                        caption="Refresh the whole range by hand",
                        caution="Rematerializes every bucket. On a large aggregate this is "
                        "expensive - narrow the range if you can.",
                    ),
                ],
            )
        )
    return out


class HypertableDimensions(TypedDict):
    database: str
    schema: str
    relation: str
    dimensions: list[dict[str, str | None]]


HYPERTABLE_DIMENSIONS = TypeAdapter(HypertableDimensions)


class ChunkSizingParams(BaseModel):
    max_chunks: int = Field(
        default=1000,
        ge=100,
        title="Chunk count ceiling",
        description="Above this, per-chunk planning and catalog overhead start to bite.",
    )
    giant_span_days: int = Field(
        default=90,
        ge=7,
        title="Giant chunk span (days)",
        description="A hypertable covering this much time in one or two chunks has an "
        "interval far larger than intended.",
    )


@rule(
    key="timescale.chunk_sizing",
    inputs=("hypertables",),
    title="Hypertable chunk interval mis-sized",
    description="A hypertable has far too many tiny chunks (planning and catalog "
    "overhead) or a giant chunk covering months (retention and compression can "
    "only operate on whole chunks).",
    level=Level.SUGGESTION,
    category="timescale",
    cadence_seconds=12 * 3600,
    params=ChunkSizingParams,
)
def chunk_sizing(ctx: RuleContext[ChunkSizingParams]) -> Iterable[Observation]:
    """Evaluate chunk size using the available hypertable measurements."""
    from .monitoring import records

    dimensions = {
        (r["database"], r["schema"], r["relation"]): r["dimensions"]
        for r in records(ctx, "timescale_dimensions", HYPERTABLE_DIMENSIONS)
    }
    rows = latest_rows(
        ctx,
        "collection_hypertablesnapshot",
        source="hypertables",
        key_cols=["database", "schema", "hypertable"],
        value_cols=[
            "num_chunks",
            "total_bytes",
            "oldest_chunk_start_unix_micros",
            "newest_chunk_end_unix_micros",
        ],
        tier="full",
        row=ChunkSizingSample,
    )
    out = []
    for row in rows:
        chunks = row["num_chunks"] or 0
        oldest = row["oldest_chunk_start_unix_micros"] or 0
        newest = row["newest_chunk_end_unix_micros"] or 0
        span_days = (newest - oldest) / 86_400_000_000 if newest > oldest else 0.0
        ident = f"{row['database']}/{row['schema']}.{row['hypertable']}"
        dimension_query = sql(
            "SELECT * FROM timescaledb_information.dimensions "
            f"WHERE hypertable_schema = {quote_literal(row['schema'])} "
            f"AND hypertable_name = {quote_literal(row['hypertable'])};",
            caption="Check the dimension type and configured chunk interval",
        )

        if chunks >= ctx.params.max_chunks:
            out.append(
                Observation(
                    subject=catalog_subject(row["database"], row["schema"], row["hypertable"]),
                    title=f"{ident} has {chunks} chunks",
                    summary=f"The catalog contains {chunks} physical chunks. "
                    "Review planning time and the configured dimensions.",
                    facts={
                        "database": row["database"],
                        "schema": row["schema"],
                        "hypertable": row["hypertable"],
                        "num_chunks": chunks,
                        "dimensions": dimensions.get(
                            (row["database"], row["schema"], row["hypertable"])
                        ),
                        **({"span_days": round(span_days, 1)} if span_days else {}),
                        "total_bytes": row["total_bytes"],
                    },
                    subject_ref=relation_ref(row["database"], row["schema"], row["hypertable"]),
                    remediation=[
                        prose(
                            "Compare planning cost, index working set and the configured dimension "
                            "intervals before changing how future chunks are created."
                        ),
                        dimension_query,
                    ],
                )
            )
        elif (
            chunks == 1
            and newest > oldest
            and span_days > 0
            and span_days >= ctx.params.giant_span_days
            and (row["total_bytes"] or 0) >= 1024**3
        ):
            out.append(
                Observation(
                    subject=catalog_subject(row["database"], row["schema"], row["hypertable"]),
                    title=f"{ident} spans {span_days:.0f} days in {chunks} chunk"
                    f"{'s' if chunks != 1 else ''}",
                    summary="Retention and compression operate on whole chunks, so with an "
                    "interval this large neither can do anything granular.",
                    facts={
                        "database": row["database"],
                        "schema": row["schema"],
                        "hypertable": row["hypertable"],
                        "num_chunks": chunks,
                        "dimensions": dimensions.get(
                            (row["database"], row["schema"], row["hypertable"])
                        ),
                        "span_days": round(span_days, 1),
                        "total_bytes": row["total_bytes"],
                    },
                    subject_ref=relation_ref(row["database"], row["schema"], row["hypertable"]),
                    remediation=[
                        prose(
                            "Compare the observed boundary span with the retention and compression "
                            "schedule. Interval changes apply to future chunks."
                        ),
                        dimension_query,
                    ],
                )
            )
    return out
