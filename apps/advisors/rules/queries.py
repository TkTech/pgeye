"""Statement-level rules, built on pg_stat_statements samples."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TypedDict

from pydantic import BaseModel, Field

from apps.api.sql import SqlParameter

from ..levels import Level
from ..remediation import prose, sql
from ._helpers import (
    counter_totals,
    human_bytes,
    human_count,
    raised_setting_steps,
    resolve_block_size,
    settings_map,
)
from .base import Observation, RuleContext, page_ref, rule, statement_ref


class SlowQueryTotals(TypedDict):
    fingerprint: int
    database: str
    calls: int
    total_exec_time_ms: float


class IoHeavyTotals(TypedDict):
    fingerprint: int
    database: str
    shared_blks_read: int
    calls: int


class TempSpillTotals(TypedDict):
    fingerprint: int
    database: str
    temp_blks_written: int
    calls: int


class StatsChurnTotals(TypedDict):
    dealloc: int


class FingerprintRow(TypedDict):
    fingerprint: int


class StatementLabel(TypedDict):
    fingerprint: int
    text: str


def _statement_labels(
    ctx: RuleContext[BaseModel], rows: Iterable[FingerprintRow]
) -> dict[int, str]:
    """Look up normalized statements for the fingerprints referenced by the findings."""
    fingerprints = {row["fingerprint"] for row in rows}
    if not fingerprints:
        return {}
    labels = {}
    for row in ctx.fetch(
        "SELECT fingerprint, left(query_text, 1024) AS text FROM collection_statementtext "
        "WHERE target_id = %(target_id)s AND fingerprint = ANY(%(fingerprints)s::bigint[])",
        {"target_id": ctx.target.pk, "fingerprints": list(fingerprints)},
        row=StatementLabel,
    ):
        text = " ".join((row["text"] or "").split())
        labels[row["fingerprint"]] = text[:120] + ("..." if len(text) > 120 else "")
    return labels


def _comment_safe(text: str) -> str:
    """Strip control characters so a value can't break out of a SQL line
    comment. A newline in a database name would otherwise end the comment and
    the rest of a copy-paste remediation snippet would run as SQL."""
    return "".join(c for c in text if c.isprintable())


class SlowQueryParams(BaseModel):
    min_mean_ms: float = Field(default=1000.0, ge=10.0, title="Mean execution time (ms)")
    min_calls: int = Field(default=100, ge=1, title="Minimum calls in window")
    window_minutes: int = Field(default=180, ge=30, le=1440, title="Window")


@rule(
    key="query.slow",
    inputs=("statements",),
    title="Consistently slow query",
    description="A statement is averaging well above the expected execution time "
    "across many calls.",
    level=Level.SUGGESTION,
    category="queries",
    cadence_seconds=3600,
    min_history_minutes=180,
    params=SlowQueryParams,
    open_after=2,
    close_after=2,
)
def slow_query(ctx: RuleContext[SlowQueryParams]) -> Iterable[Observation]:
    """Compare mean execution time against the threshold for statements with enough calls."""
    rows = counter_totals(
        ctx,
        group_by=["fingerprint", "database"],
        natural_key=["fingerprint", "database", "username"],
        counters=[("calls", "bigint"), ("total_exec_time_ms", "float8")],
        window_minutes=ctx.params.window_minutes,
        delta_table="collection_statementdelta",
        identity_table="collection_statementidentity",
        row=SlowQueryTotals,
    )
    labels = _statement_labels(ctx, rows)
    out = []
    for row in rows:
        calls, exec_ms = row["calls"] or 0, row["total_exec_time_ms"] or 0
        if calls < ctx.params.min_calls:
            continue
        mean = exec_ms / calls
        if mean < ctx.params.min_mean_ms:
            continue
        fingerprint = row["fingerprint"]
        out.append(
            Observation(
                subject=f"{row['database']}:{fingerprint}",
                title=f"Query averaging {mean:.0f}ms",
                summary=f"{human_count(calls)} calls over {ctx.params.window_minutes // 60}h in "
                f"{row['database']}: {labels.get(fingerprint, f'query {fingerprint}')}",
                facts={
                    "database": row["database"],
                    "fingerprint": str(fingerprint),
                    "calls": calls,
                    "mean_ms": round(mean, 1),
                    "total_exec_ms": round(exec_ms, 1),
                },
                subject_ref=statement_ref(row["database"], fingerprint),
                remediation=[
                    prose(
                        "Open the query for the full statement, its I/O breakdown and history, "
                        "then EXPLAIN it against a representative parameter set to see where the "
                        "time goes."
                    ),
                ],
            )
        )
    return out


class QueryComparison(TypedDict):
    fingerprint: int
    database: str
    recent_calls: int
    recent_ms: float
    base_calls: int
    base_ms: float


class RegressionParams(BaseModel):
    factor: float = Field(
        default=2.0, ge=1.2, title="Slowdown factor", description="Recent mean versus baseline."
    )
    min_calls: int = Field(default=100, ge=10, title="Minimum calls in each window")
    min_mean_ms: float = Field(
        default=50.0, ge=1.0, title="Minimum mean (ms)", description="Ignore already-fast queries."
    )
    window_minutes: int = Field(default=60, ge=15, le=720, title="Recent window")


@rule(
    key="query.regression",
    inputs=("statements",),
    title="Recent increase in query latency",
    description="A statement's mean execution time has risen sharply compared "
    "with the preceding period. This change alert clears when the two windows converge.",
    level=Level.SUGGESTION,
    category="queries",
    cadence_seconds=1800,
    min_history_minutes=6 * 60,
    params=RegressionParams,
    open_after=2,
    close_after=2,
)
def query_regression(ctx: RuleContext[RegressionParams]) -> Iterable[Observation]:
    """Compare statement execution cost across the current and baseline windows."""
    window = ctx.params.window_minutes
    counters = [("calls", "bigint"), ("total_exec_time_ms", "float8")]

    def totals(
        minutes: int, *, until_minutes: int | None = None
    ) -> dict[tuple[int, str], SlowQueryTotals]:
        """Calculate per-fingerprint totals for one comparison window."""
        extra = ""
        params: dict[str, SqlParameter] = {}
        if until_minutes is not None:
            extra = "AND sampled_at < %(until)s"
            params = {"until": ctx.since(until_minutes)}
        return {
            (r["fingerprint"], r["database"]): r
            for r in counter_totals(
                ctx,
                group_by=["fingerprint", "database"],
                natural_key=["fingerprint", "database", "username"],
                counters=counters,
                window_minutes=minutes,
                extra_where=extra,
                params=params,
                delta_table="collection_statementdelta",
                identity_table="collection_statementidentity",
                row=SlowQueryTotals,
            )
        }

    recent = totals(window)
    baseline = totals(window * 4, until_minutes=window)

    rows: list[QueryComparison] = []
    for key, r in recent.items():
        b = baseline.get(key)
        if b is None:
            continue
        if (r["calls"] or 0) < ctx.params.min_calls:
            continue
        if (b["calls"] or 0) < ctx.params.min_calls:
            continue
        rows.append(
            {
                "fingerprint": key[0],
                "database": key[1],
                "recent_calls": r["calls"],
                "recent_ms": r["total_exec_time_ms"],
                "base_calls": b["calls"],
                "base_ms": b["total_exec_time_ms"],
            }
        )

    labels = _statement_labels(ctx, rows)
    out = []
    for row in rows:
        recent_mean = (row["recent_ms"] or 0) / max(row["recent_calls"] or 1, 1)
        base_mean = (row["base_ms"] or 0) / max(row["base_calls"] or 1, 1)
        if base_mean <= 0 or recent_mean < ctx.params.min_mean_ms:
            continue
        factor = recent_mean / base_mean
        if factor < ctx.params.factor:
            continue
        fingerprint = row["fingerprint"]
        db_hint = _comment_safe(row["database"])
        out.append(
            Observation(
                subject=f"{row['database']}:{fingerprint}",
                title=f"Query is {factor:.1f}x slower than baseline",
                summary=f"{base_mean:.0f}ms to {recent_mean:.0f}ms in {row['database']}: "
                f"{labels.get(fingerprint, f'query {fingerprint}')}",
                facts={
                    "database": row["database"],
                    "fingerprint": str(fingerprint),
                    "recent_mean_ms": round(recent_mean, 1),
                    "baseline_mean_ms": round(base_mean, 1),
                    "factor": round(factor, 2),
                    "recent_calls": row["recent_calls"],
                },
                subject_ref=statement_ref(row["database"], fingerprint),
                remediation=[
                    prose(
                        "Common causes, in order of likelihood: stale statistics after a bulk "
                        "change, a dropped or invalidated index, or data growth crossing a "
                        "planner threshold that flipped the plan. Open the query to compare its "
                        "history against the moment it slowed."
                    ),
                    sql(
                        f"ANALYZE;  -- or the specific tables in {db_hint}",
                        caption="Rule out stale statistics first, it is the cheapest fix",
                    ),
                ],
            )
        )
    return out


class IoHeavyParams(BaseModel):
    min_blocks_read: int = Field(default=1_000_000, ge=10_000, title="Blocks read in window")
    window_minutes: int = Field(default=180, ge=30, le=1440, title="Window")


@rule(
    key="query.io_heavy",
    discovery_limit=20,
    inputs=("statements",),
    title="High shared-buffer read count",
    description="A statement exceeds the configured number of block reads that "
    "miss shared buffers.",
    level=Level.SUGGESTION,
    category="queries",
    cadence_seconds=3600,
    min_history_minutes=180,
    params=IoHeavyParams,
    open_after=2,
    close_after=2,
)
def io_heavy(ctx: RuleContext[IoHeavyParams]) -> Iterable[Observation]:
    """Find statements whose observed block reads exceed the configured threshold."""
    block_size = resolve_block_size(str(ctx.target.id))
    rows = counter_totals(
        ctx,
        group_by=["fingerprint", "database"],
        natural_key=["fingerprint", "database", "username"],
        counters=[("shared_blks_read", "bigint"), ("calls", "bigint")],
        window_minutes=ctx.params.window_minutes,
        delta_table="collection_statementdelta",
        identity_table="collection_statementidentity",
        row=IoHeavyTotals,
    )
    rows = sorted(rows, key=lambda r: -(r["shared_blks_read"] or 0))
    labels = _statement_labels(ctx, rows)
    out = []
    for row in rows:
        blks = row["shared_blks_read"] or 0
        if blks < ctx.params.min_blocks_read:
            continue
        fingerprint = row["fingerprint"]
        out.append(
            Observation(
                subject=f"{row['database']}:{fingerprint}",
                title=f"Query read {human_count(blks)} blocks into shared buffers",
                summary=f"{human_count(row['calls'])} calls over "
                f"{ctx.params.window_minutes // 60}h in {row['database']}: "
                f"{labels.get(fingerprint, f'query {fingerprint}')}",
                facts={
                    "database": row["database"],
                    "fingerprint": str(fingerprint),
                    "blocks_read": blks,
                    "calls": row["calls"],
                    "bytes_read_estimate": blks * block_size,
                },
                subject_ref=statement_ref(row["database"], fingerprint),
                remediation=[
                    prose(
                        "Either the query scans more than it needs, or its working set does not "
                        "fit in shared_buffers. Check for a missing index on its filter columns "
                        "before considering more memory."
                    ),
                ],
            )
        )
    return out


class TempSpillParams(BaseModel):
    min_bytes: int = Field(
        default=1024**3,
        ge=64 * 1024**2,
        title="Spilled bytes in window",
        description="Total temp-file writes attributed to one statement.",
    )
    window_minutes: int = Field(default=180, ge=30, le=1440, title="Window")


@rule(
    key="query.temp_spill",
    discovery_limit=20,
    inputs=("statements",),
    title="Query spilling to temp files",
    description="A statement's sorts or hashes exceed work_mem and write "
    "large amounts of temporary file data on every run.",
    level=Level.SUGGESTION,
    category="queries",
    cadence_seconds=3600,
    min_history_minutes=180,
    params=TempSpillParams,
    open_after=2,
    close_after=2,
)
def temp_spill(ctx: RuleContext[TempSpillParams]) -> Iterable[Observation]:
    """Attribute temporary block activity to individual statements over the window."""
    block_size = resolve_block_size(str(ctx.target.id))
    rows = counter_totals(
        ctx,
        group_by=["fingerprint", "database"],
        natural_key=["fingerprint", "database", "username"],
        counters=[("temp_blks_written", "bigint"), ("calls", "bigint")],
        window_minutes=ctx.params.window_minutes,
        delta_table="collection_statementdelta",
        identity_table="collection_statementidentity",
        row=TempSpillTotals,
    )
    rows = sorted(rows, key=lambda r: -(r["temp_blks_written"] or 0))
    smap = settings_map(ctx)
    labels = _statement_labels(ctx, rows)
    out = []
    for row in rows:
        spilled = (row["temp_blks_written"] or 0) * block_size
        if spilled < ctx.params.min_bytes:
            continue
        calls = row["calls"] or 0
        fingerprint = row["fingerprint"]
        per_call = spilled // calls if calls else 0
        out.append(
            Observation(
                subject=f"{row['database']}:{fingerprint}",
                title=f"Query spilled {human_bytes(spilled)} to temp files",
                summary=f"{human_count(calls)} calls over {ctx.params.window_minutes // 60}h in "
                f"{row['database']}"
                + (f", about {human_bytes(per_call)} per call" if per_call else "")
                + f": {labels.get(fingerprint, f'query {fingerprint}')}",
                facts={
                    "database": row["database"],
                    "fingerprint": str(fingerprint),
                    "spilled_bytes": spilled,
                    "calls": calls,
                    "spilled_bytes_per_call": per_call,
                },
                subject_ref=statement_ref(row["database"], fingerprint),
                remediation=[
                    prose(
                        "Inspect the plan for operations that spill. A memory change applies per "
                        "operation and can multiply across concurrent sessions."
                    ),
                    *raised_setting_steps(
                        smap,
                        "work_mem",
                        "64MB",
                        "SET LOCAL work_mem = {value};",
                        caption="Inside the transaction that runs it",
                        at_maximum_note="Reduce what the query sorts or hashes instead.",
                    ),
                ],
            )
        )
    return out


class StatsChurnParams(BaseModel):
    max_dealloc: int = Field(
        default=1000,
        ge=10,
        title="Deallocation events in window",
        description="Number of times pg_stat_statements deallocated entries.",
    )
    window_minutes: int = Field(default=24 * 60, ge=60, le=7 * 24 * 60, title="Window")


@rule(
    key="query.stats_churn",
    inputs=("statements_info",),
    title="pg_stat_statements is evicting entries",
    description="The statement table is full, so the least-used entries are "
    "being thrown away to make room. Query statistics - including everything "
    "on the Queries tab - are quietly incomplete while this happens.",
    level=Level.SUGGESTION,
    category="queries",
    cadence_seconds=6 * 3600,
    min_history_minutes=60,
    params=StatsChurnParams,
    open_after=2,
    close_after=2,
)
def stats_churn(ctx: RuleContext[StatsChurnParams]) -> Iterable[Observation]:
    """Measure pg_stat_statements entry churn from observed eviction increments."""
    rows = counter_totals(
        ctx,
        "collection_statementsinfosample",
        group_by=[],
        counters=[("dealloc", "bigint")],
        window_minutes=ctx.params.window_minutes,
        stats_reset_col="stats_reset",
        row=StatsChurnTotals,
    )
    if not rows:
        return []
    evicted = rows[0]["dealloc"] or 0
    if evicted < ctx.params.max_dealloc:
        return []
    hours = ctx.params.window_minutes // 60
    return [
        Observation(
            subject="pg_stat_statements",
            title=f"{human_count(evicted)} statement deallocation events in {hours}h",
            summary="The workload has more distinct statements than "
            "pg_stat_statements.max can hold, so per-query numbers are "
            "undercounting whatever gets evicted and recreated.",
            facts={"deallocation_events": evicted, "window_hours": hours},
            subject_ref=page_ref("queries"),
            remediation=[
                prose(
                    "Compare distinct query structures, databases and roles with the configured "
                    "entry limit. PostgreSQL normally groups plannable statements that differ "
                    "only in literal values."
                ),
                *raised_setting_steps(
                    settings_map(ctx),
                    "pg_stat_statements.max",
                    10_000,
                    "ALTER SYSTEM SET pg_stat_statements.max = {value};",
                    caution="Requires a Postgres restart.",
                    at_maximum_note="Review generated query structures and the scope of tracking.",
                ),
            ],
        )
    ]
