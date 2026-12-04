from __future__ import annotations

import datetime as dt
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db.models.functions import Now
from django.http import HttpRequest
from ninja import Schema

from apps.collection.models import HypertableSnapshot, TimescaleJobStat

from ._common import resolve_target, router


class HypertableRow(Schema):
    database: str
    schema_name: str
    hypertable: str
    num_chunks: int
    num_compressed_chunks: int
    total_bytes: int
    before_compression_total_bytes: int
    after_compression_total_bytes: int
    compression_ratio: float | None
    compression_enabled: bool


class HypertablesOut(Schema):
    items: list[HypertableRow]


class TimescaleOverviewOut(Schema):
    hypertable_count: int
    chunk_count: int
    compressed_chunk_count: int
    total_bytes: int
    before_compression_total_bytes: int
    after_compression_total_bytes: int
    compression_ratio: float | None
    failing_job_count: int


class JobRow(Schema):
    database: str
    job_id: int
    application_name: str
    proc_name: str
    hypertable_schema: str
    hypertable_name: str
    scheduled: bool
    schedule_interval: str
    last_run_status: str
    last_run_started: str | None
    last_run_finished: str | None
    last_run_error_message: str
    total_runs: int
    total_failures: int
    next_start: str | None


class JobsOut(Schema):
    items: list[JobRow]


def _fetch_hypertables(target_id: UUID) -> list[HypertableSnapshot]:
    """Select the newest sample for each hypertable observed in the past day."""
    return list(
        HypertableSnapshot.objects.filter(
            target_id=target_id, sampled_at__gte=Now() - dt.timedelta(days=1)
        )
        .order_by("database", "schema", "hypertable", "-sampled_at")
        .distinct("database", "schema", "hypertable")
        .only(
            "database",
            "schema",
            "hypertable",
            "num_chunks",
            "num_compressed_chunks",
            "total_bytes",
            "before_compression_total_bytes",
            "after_compression_total_bytes",
            "compression_enabled",
        )
    )


def _fetch_jobs(target_id: UUID) -> list[TimescaleJobStat]:
    """Select the newest sample for each background job observed in the past day."""
    return list(
        TimescaleJobStat.objects.filter(
            target_id=target_id, sampled_at__gte=Now() - dt.timedelta(days=1)
        )
        .order_by("database", "job_id", "-sampled_at")
        .distinct("database", "job_id")
        .only(
            "database",
            "job_id",
            "application_name",
            "proc_name",
            "hypertable_schema",
            "hypertable_name",
            "scheduled",
            "schedule_interval",
            "last_run_status",
            "last_run_started",
            "last_run_finished",
            "last_run_error_message",
            "total_runs",
            "total_failures",
            "next_start",
        )
    )


@router.get(
    "/{target_id}/timescale/overview",
    response=TimescaleOverviewOut,
    operation_id="timescale_overview",
)
async def timescale_overview(request: HttpRequest, target_id: UUID) -> TimescaleOverviewOut:
    """Cluster-wide totals: how many hypertables, total bytes, overall
    compression ratio, count of failing jobs. Powers the TimescaleDB
    sidebar landing page."""
    target = await resolve_target(request, target_id)
    rows = await sync_to_async(_fetch_hypertables)(target.id)
    jobs = await sync_to_async(_fetch_jobs)(target.id)

    hypertable_count = len(rows)
    chunk_count = sum(r.num_chunks or 0 for r in rows)
    compressed_chunk_count = sum(r.num_compressed_chunks or 0 for r in rows)
    total_bytes = sum(r.total_bytes or 0 for r in rows)
    before_bytes = sum(r.before_compression_total_bytes or 0 for r in rows)
    after_bytes = sum(r.after_compression_total_bytes or 0 for r in rows)
    ratio: float | None = None
    if before_bytes > 0 and after_bytes > 0:
        ratio = float(before_bytes) / float(after_bytes)
    failing = sum(1 for j in jobs if (j.last_run_status or "").lower() in {"failed", "error"})
    return TimescaleOverviewOut(
        hypertable_count=hypertable_count,
        chunk_count=chunk_count,
        compressed_chunk_count=compressed_chunk_count,
        total_bytes=total_bytes,
        before_compression_total_bytes=before_bytes,
        after_compression_total_bytes=after_bytes,
        compression_ratio=ratio,
        failing_job_count=failing,
    )


@router.get(
    "/{target_id}/timescale/hypertables",
    response=HypertablesOut,
    operation_id="timescale_hypertables",
)
async def timescale_hypertables(request: HttpRequest, target_id: UUID) -> HypertablesOut:
    """Cross-database list of hypertables, sorted by total size descending.
    Used by the TimescaleDB sidebar's hypertables page."""
    target = await resolve_target(request, target_id)
    rows = await sync_to_async(_fetch_hypertables)(target.id)
    items: list[HypertableRow] = []
    for r in rows:
        before = r.before_compression_total_bytes or 0
        after = r.after_compression_total_bytes or 0
        ratio: float | None = None
        if before > 0 and after > 0:
            ratio = float(before) / float(after)
        items.append(
            HypertableRow(
                database=r.database,
                schema_name=r.schema,
                hypertable=r.hypertable,
                num_chunks=r.num_chunks or 0,
                num_compressed_chunks=r.num_compressed_chunks or 0,
                total_bytes=r.total_bytes or 0,
                before_compression_total_bytes=before,
                after_compression_total_bytes=after,
                compression_ratio=ratio,
                compression_enabled=r.compression_enabled,
            )
        )
    items.sort(key=lambda x: x.total_bytes, reverse=True)
    return HypertablesOut(items=items)


@router.get(
    "/{target_id}/timescale/jobs",
    response=JobsOut,
    operation_id="timescale_jobs",
)
async def timescale_jobs(request: HttpRequest, target_id: UUID) -> JobsOut:
    """List of Timescale background jobs (compression, retention, cagg
    refresh, user-defined) with their last-run status. Failing jobs
    highlight."""
    target = await resolve_target(request, target_id)
    rows = await sync_to_async(_fetch_jobs)(target.id)
    items = [
        JobRow(
            database=r.database,
            job_id=r.job_id,
            application_name=r.application_name or "",
            proc_name=r.proc_name or "",
            hypertable_schema=r.hypertable_schema or "",
            hypertable_name=r.hypertable_name or "",
            scheduled=r.scheduled,
            schedule_interval=r.schedule_interval or "",
            last_run_status=r.last_run_status or "",
            last_run_started=r.last_run_started.isoformat() if r.last_run_started else None,
            last_run_finished=(r.last_run_finished.isoformat() if r.last_run_finished else None),
            last_run_error_message=r.last_run_error_message or "",
            total_runs=r.total_runs or 0,
            total_failures=r.total_failures or 0,
            next_start=r.next_start.isoformat() if r.next_start else None,
        )
        for r in rows
    ]
    items.sort(
        key=lambda x: (
            x.last_run_status.lower() != "failed",
            not x.scheduled,
            x.database,
            x.application_name,
        )
    )
    return JobsOut(items=items)
