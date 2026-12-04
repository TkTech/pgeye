"""Server-wide health rules."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from typing import TypedDict

from pydantic import BaseModel, Field

from ..levels import Level
from ..remediation import prose, quote_literal, shell, sql
from ._helpers import (
    counter_totals,
    human_bytes,
    human_count,
    pct,
    raised_setting_steps,
    setting_raw,
    settings_map,
)
from .base import NoParams, Observation, RuleContext, page_ref, rule


class DeadlocksTotals(TypedDict):
    database: str
    deadlocks: int


class CacheHitRatioTotals(TypedDict):
    database: str
    blks_hit: int
    blks_read: int


class TempFileSpillTotals(TypedDict):
    database: str
    temp_bytes: int
    temp_files: int


class RollbackRatioTotals(TypedDict):
    database: str
    xact_commit: int
    xact_rollback: int


class ContentionSample(TypedDict):
    sampled_at: dt.datetime
    blocked: int


class BlockedSession(TypedDict):
    pid: int
    database: str
    username: str
    wait_event: str
    blocking_pids: list[int]


SERVER = ""  # subject for whole-server findings


class StaleParams(BaseModel):
    after_minutes: int = Field(
        default=10, ge=2, le=1440, title="Alert after", description="Minutes without a heartbeat."
    )


@rule(
    key="health.agent_stale",
    title="Agent has stopped reporting",
    description="The pgeye agent has not delivered telemetry recently, so every "
    "other check is running blind.",
    level=Level.ALARM,
    category="health",
    cadence_seconds=300,
    params=StaleParams,
    runs_when_stale=True,
)
def agent_stale(ctx: RuleContext[StaleParams]) -> Iterable[Observation]:
    """Measure the elapsed time since the target's last agent receipt."""
    last_seen = ctx.target.last_seen_at
    if last_seen is None:
        return []  # never connected: that's onboarding, not an outage
    minutes = (ctx.now - last_seen).total_seconds() / 60
    if minutes < ctx.params.after_minutes:
        return []
    return [
        Observation(
            subject=SERVER,
            title="Agent has stopped reporting",
            summary=f"No telemetry for {minutes:.0f} minutes. "
            "Monitoring is blind until it returns.",
            facts={
                "last_seen_at": last_seen.isoformat(),
                "minutes_since": round(minutes, 1),
                "agent_version": ctx.target.agent_version,
            },
            subject_ref=page_ref("settings"),
            remediation=[
                prose("Check the process and logs on the host or container where the agent runs."),
                shell(
                    "systemctl status pgeye-agent\njournalctl -u pgeye-agent -n 100",
                    caption="Inspect the service and its recent log",
                ),
            ],
        )
    ]


class DeadlockParams(BaseModel):
    per_hour: float = Field(
        default=5.0, ge=0.1, title="Deadlocks per hour", description="Rate that opens an alarm."
    )
    window_minutes: int = Field(default=60, ge=10, le=1440, title="Window")


@rule(
    key="health.deadlocks",
    inputs=("databases",),
    title="Deadlocks detected",
    description="Transactions are deadlocking, which means queries are being "
    "aborted and retried by the application.",
    level=Level.ALARM,
    category="health",
    cadence_seconds=600,
    params=DeadlockParams,
    open_after=2,
)
def deadlocks(ctx: RuleContext[DeadlockParams]) -> Iterable[Observation]:
    """Count new deadlocks within the configured observation window."""
    window = ctx.params.window_minutes
    rows = counter_totals(
        ctx,
        "collection_databasesample",
        group_by=["database"],
        counters=[("deadlocks", "bigint")],
        window_minutes=window,
        stats_reset_col="stats_reset",
        row=DeadlocksTotals,
    )
    out = []
    for row in rows:
        if not row["deadlocks"]:
            continue
        rate = row["deadlocks"] / (window / 60)
        if rate < ctx.params.per_hour:
            continue
        out.append(
            Observation(
                subject=row["database"],
                title=f"Deadlocks in {row['database']}",
                summary=f"{row['deadlocks']} deadlocks in the last {window} minutes "
                f"({rate:.1f}/hour).",
                facts={
                    "database": row["database"],
                    "deadlocks": row["deadlocks"],
                    "per_hour": round(rate, 2),
                    "window_minutes": window,
                },
                remediation=[
                    prose(
                        "Deadlocks are an application-side lock-ordering problem. Postgres always "
                        "logs them, so the log will name both statements. The fix is to make the "
                        "conflicting transactions acquire locks in a consistent order."
                    ),
                    sql(
                        "SHOW log_lock_waits;",
                        caption="Turning this on also logs the waits that precede a deadlock",
                    ),
                ],
            )
        )
    return out


class CacheHitParams(BaseModel):
    min_ratio_pct: float = Field(
        default=95.0, ge=50.0, le=100.0, title="Minimum cache hit ratio (%)"
    )
    min_blocks: int = Field(
        default=100_000, ge=1000, title="Minimum blocks read", description="Ignore idle databases."
    )
    window_minutes: int = Field(default=180, ge=30, le=1440, title="Window")


@rule(
    key="health.cache_hit_ratio",
    inputs=("databases",),
    title="Low shared buffer cache hit ratio",
    description="A large share of reads are missing shared buffers and going to the OS or disk.",
    level=Level.SUGGESTION,
    category="health",
    cadence_seconds=1800,
    params=CacheHitParams,
    open_after=2,
    close_after=2,
)
def cache_hit_ratio(ctx: RuleContext[CacheHitParams]) -> Iterable[Observation]:
    """Calculate the cache hit ratio from increments in database reads and hits."""
    rows = counter_totals(
        ctx,
        "collection_databasesample",
        group_by=["database"],
        counters=[("blks_hit", "bigint"), ("blks_read", "bigint")],
        window_minutes=ctx.params.window_minutes,
        stats_reset_col="stats_reset",
        row=CacheHitRatioTotals,
    )
    out = []
    for row in rows:
        hits, reads = row["blks_hit"] or 0, row["blks_read"] or 0
        total = hits + reads
        if total < ctx.params.min_blocks:
            continue
        ratio = pct(hits, total)
        if ratio >= ctx.params.min_ratio_pct:
            continue
        out.append(
            Observation(
                subject=row["database"],
                title=f"Cache hit ratio {ratio:.1f}% in {row['database']}",
                summary=f"{human_count(reads)} of {human_count(total)} block reads missed shared "
                f"buffers over the last {ctx.params.window_minutes} minutes.",
                facts={
                    "database": row["database"],
                    "hit_ratio_pct": round(ratio, 2),
                    "blocks_hit": hits,
                    "blocks_read": reads,
                },
                subject_ref=page_ref("io"),
                remediation=[
                    prose(
                        "Either the working set outgrew shared_buffers or a few queries are "
                        "scanning more than they need. Check the top queries by shared_blks_read "
                        "on the Queries tab before resizing anything."
                    ),
                    sql("SHOW shared_buffers;", caption="Current setting"),
                ],
            )
        )
    return out


class TempBytesParams(BaseModel):
    min_bytes: int = Field(
        default=1024**3, ge=1024**2, title="Temp bytes threshold", description="Per window."
    )
    window_minutes: int = Field(default=180, ge=30, le=1440, title="Window")


@rule(
    key="health.temp_file_spill",
    inputs=("databases",),
    title="Queries spilling to temporary files",
    description="Sorts or hashes are exceeding work_mem and writing to disk.",
    level=Level.SUGGESTION,
    category="health",
    cadence_seconds=1800,
    params=TempBytesParams,
    open_after=2,
    close_after=2,
)
def temp_file_spill(ctx: RuleContext[TempBytesParams]) -> Iterable[Observation]:
    """Compare temporary file growth with the spill threshold for the window."""
    rows = counter_totals(
        ctx,
        "collection_databasesample",
        group_by=["database"],
        counters=[("temp_bytes", "bigint"), ("temp_files", "bigint")],
        window_minutes=ctx.params.window_minutes,
        stats_reset_col="stats_reset",
        row=TempFileSpillTotals,
    )
    smap = settings_map(ctx)
    out = []
    for row in rows:
        spilled = row["temp_bytes"] or 0
        if spilled < ctx.params.min_bytes:
            continue
        out.append(
            Observation(
                subject=row["database"],
                title=f"{human_bytes(spilled)} spilled to temp files in {row['database']}",
                summary=f"{row['temp_files']} temporary files totalling "
                f"{human_bytes(spilled)} over the last {ctx.params.window_minutes} minutes.",
                facts={
                    "database": row["database"],
                    "temp_bytes": spilled,
                    "temp_files": row["temp_files"],
                },
                remediation=[
                    prose(
                        "Identify the statements that spill and inspect their plans. Work memory "
                        "is allocated per sort or hash node, per connection, so a global increase "
                        "multiplies across every session."
                    ),
                    *raised_setting_steps(
                        smap,
                        "work_mem",
                        "64MB",
                        "SET LOCAL work_mem = {value};",
                        caption="Inside the transaction that needs it",
                        at_maximum_note="Reduce what the query sorts or hashes instead.",
                    ),
                    sql(
                        "ALTER SYSTEM SET log_temp_files = 0;\nSELECT pg_reload_conf();",
                        caption="Log every spill so you can find the offending statements",
                    ),
                ],
            )
        )
    return out


class RollbackParams(BaseModel):
    max_pct: float = Field(default=15.0, ge=1.0, le=100.0, title="Maximum rollback share (%)")
    min_transactions: int = Field(default=10_000, ge=100, title="Minimum transactions")
    window_minutes: int = Field(default=180, ge=30, le=1440, title="Window")


@rule(
    key="health.rollback_ratio",
    inputs=("databases",),
    title="High transaction rollback rate",
    description="An unusual share of transactions are ending in ROLLBACK, including "
    "both intentional aborts and transactions that encountered errors.",
    level=Level.SUGGESTION,
    category="health",
    cadence_seconds=1800,
    params=RollbackParams,
    open_after=2,
    close_after=2,
)
def rollback_ratio(ctx: RuleContext[RollbackParams]) -> Iterable[Observation]:
    """Measure rollbacks as a share of completed transactions in the window."""
    rows = counter_totals(
        ctx,
        "collection_databasesample",
        group_by=["database"],
        counters=[("xact_commit", "bigint"), ("xact_rollback", "bigint")],
        window_minutes=ctx.params.window_minutes,
        stats_reset_col="stats_reset",
        row=RollbackRatioTotals,
    )
    out = []
    for row in rows:
        commits, rollbacks = row["xact_commit"] or 0, row["xact_rollback"] or 0
        total = commits + rollbacks
        if total < ctx.params.min_transactions:
            continue
        share = pct(rollbacks, total)
        if share < ctx.params.max_pct:
            continue
        out.append(
            Observation(
                subject=row["database"],
                title=f"{share:.1f}% of transactions rolled back in {row['database']}",
                summary=f"{human_count(rollbacks)} rollbacks out of {human_count(total)} "
                f"transactions in the last {ctx.params.window_minutes} minutes.",
                facts={
                    "database": row["database"],
                    "rollback_pct": round(share, 2),
                    "rollbacks": rollbacks,
                    "commits": commits,
                },
                remediation=[
                    prose(
                        "Compare rollbacks with logs and expected transaction behavior. "
                        "Look for deliberate aborts, constraint violations and timeouts."
                    ),
                ],
            )
        )
    return out


@rule(
    params=NoParams,
    key="health.pg_stat_statements_missing",
    inputs=("server_info",),
    title="pg_stat_statements is not installed",
    description="Without pg_stat_statements pgeye cannot show per-query "
    "statistics, which is most of the value of query monitoring.",
    level=Level.SUGGESTION,
    category="health",
    cadence_seconds=3600,
)
def pg_stat_statements_missing(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Check whether statement statistics are available for this target."""
    info = ctx.target.server_info or {}
    if info.get("pg_stat_statements_present", True):
        return []
    current = setting_raw(settings_map(ctx), "shared_preload_libraries")
    return [
        Observation(
            subject=SERVER,
            title="pg_stat_statements is not installed",
            summary="Query-level statistics are unavailable on this server.",
            facts={"extension": "pg_stat_statements"},
            subject_ref=page_ref("queries"),
            remediation=_preload_remediation(current),
        )
    ]


def _parse_preload_list(raw: str) -> list[str] | None:
    """Split a shared_preload_libraries value the way Postgres does.

    Commas separate elements only outside double quotes, and ``""`` inside quotes
    is a literal quote. None when the value cannot be split reliably.
    """
    if not raw.strip():
        return []
    libs: list[str] = []
    i, n = 0, len(raw)
    while True:
        while i < n and raw[i].isspace():
            i += 1
        quoted = i < n and raw[i] == '"'
        if quoted:
            lib, i = "", i + 1
            while True:
                end = raw.find('"', i)
                if end < 0:
                    return None  # Unbalanced quote.
                lib += raw[i:end]
                if raw.startswith('""', end):
                    lib += '"'
                    i = end + 2
                    continue
                i = end + 1
                break
            while i < n and raw[i].isspace():
                i += 1
        else:
            end = raw.find(",", i)
            end = n if end < 0 else end
            lib = raw[i:end].strip()
            i = end
        if not lib or (i < n and raw[i] != ",") or (not quoted and '"' in lib):
            return None
        libs.append(lib)
        if i >= n:
            return libs
        i += 1


def _preload_remediation(current: str | None) -> list[dict[str, str]]:
    """Preserve existing preload libraries in the pg_stat_statements setup steps."""
    create = sql("CREATE EXTENSION IF NOT EXISTS pg_stat_statements;", caption="After the restart")
    libs = None if current is None else _parse_preload_list(current)
    if libs is None:
        return [
            prose(
                "Add pg_stat_statements to the preload list without dropping the libraries "
                "already there, restart, then create the extension."
            ),
            sql("SHOW shared_preload_libraries;", caption="Step 1: note the current value"),
            sql(
                "ALTER SYSTEM SET shared_preload_libraries = '<library 1>', '<library 2>', "
                "'pg_stat_statements';",
                caption="Step 2: every library from Step 1, then pg_stat_statements",
                caution="List each library Step 1 printed as its own quoted value, separated "
                "by commas - never one quoted string containing commas, or Postgres will "
                "fail to start. If Step 1 printed nothing, use only 'pg_stat_statements'. "
                "Requires a restart.",
            ),
            create,
        ]
    if "pg_stat_statements" in libs:
        return [
            prose("The library is already preloaded; create the extension to enable it."),
            sql("CREATE EXTENSION IF NOT EXISTS pg_stat_statements;"),
        ]
    merged = ", ".join(quote_literal(lib) for lib in [*libs, "pg_stat_statements"])
    return [
        prose(
            "Add pg_stat_statements to the preload list (keeping the libraries already "
            "there), restart, then create the extension."
        ),
        sql(
            f"ALTER SYSTEM SET shared_preload_libraries = {merged};",
            caption="Step 1",
            caution="Requires a Postgres restart to take effect.",
        ),
        create,
    ]


@rule(
    params=NoParams,
    key="health.track_io_timing_off",
    inputs=("server_info",),
    title="track_io_timing is disabled",
    description="Without I/O timing, query time cannot be split into CPU versus block-read time.",
    level=Level.INFO,
    category="health",
    cadence_seconds=3600,
)
def track_io_timing_off(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Flag unavailable I/O timing when PostgreSQL reports the setting as disabled."""
    info = ctx.target.server_info or {}
    if info.get("track_io_timing", True):
        return []
    return [
        Observation(
            subject=SERVER,
            title="track_io_timing is disabled",
            summary="I/O wait time is not being recorded for queries.",
            facts={"setting": "track_io_timing"},
            subject_ref=page_ref("configuration"),
            remediation=[
                prose(
                    "Overhead is negligible on any modern kernel with a fast clock source. "
                    "Check yours with pg_test_timing if you want to confirm before enabling."
                ),
                sql("ALTER SYSTEM SET track_io_timing = on;\nSELECT pg_reload_conf();"),
            ],
        )
    ]


class LockContentionParams(BaseModel):
    min_blocked: int = Field(
        default=3,
        ge=1,
        title="Blocked backends",
        description="How many backends must be blocked at once to count as contention.",
    )
    min_samples: int = Field(
        default=3,
        ge=1,
        title="Sustained for samples",
        description="Contention must appear in this many samples before reporting. A single "
        "blocked instant is normal.",
    )
    window_minutes: int = Field(default=15, ge=1, le=180, title="Window")


@rule(
    key="health.lock_contention",
    inputs=("backend_activity",),
    title="Backends blocked on locks",
    description="Backends are waiting to acquire locks held by other transactions, "
    "for long enough that it is not a passing blip.",
    level=Level.ALARM,
    category="health",
    cadence_seconds=300,
    params=LockContentionParams,
    close_after=2,
)
def lock_contention(ctx: RuleContext[LockContentionParams]) -> Iterable[Observation]:
    """Require recent consecutive lock-wait samples before opening a contention finding."""
    rows = ctx.fetch(
        """
        SELECT sampled_at, count(*) FILTER (WHERE jsonb_array_length(blocking_pids) > 0) AS blocked
        FROM collection_backendactivitysample
        WHERE target_id = %(target_id)s
          AND sampled_at >= %(since)s
        GROUP BY sampled_at
        ORDER BY sampled_at DESC
        LIMIT %(min_samples)s
        """,
        {
            "target_id": str(ctx.target.id),
            "since": ctx.since(ctx.params.window_minutes),
            "min_samples": ctx.params.min_samples,
        },
        row=ContentionSample,
    )
    stamp = ctx.reads.get(("backend_activity", ""))
    if stamp and (not rows or rows[0]["sampled_at"] != stamp):
        return []
    if len(rows) < ctx.params.min_samples or any(
        r["blocked"] < ctx.params.min_blocked for r in rows
    ):
        return []

    peak = max(r["blocked"] for r in rows)
    detail = ctx.fetch(
        """
        SELECT b.pid, b.database, b.username, b.wait_event, b.blocking_pids
        FROM collection_backendactivitysample b
        WHERE b.target_id = %(target_id)s
          AND b.sampled_at = %(at)s
          AND b.blocking_pids IS NOT NULL
          AND jsonb_array_length(b.blocking_pids::jsonb) > 0
        LIMIT 10
        """,
        {"target_id": str(ctx.target.id), "at": rows[0]["sampled_at"]},
        row=BlockedSession,
    )
    blockers = sorted({p for d in detail for p in d["blocking_pids"]})
    databases = sorted({d["database"] for d in detail if d["database"]})

    return [
        Observation(
            subject=SERVER,
            title=f"{peak} backends blocked on locks",
            summary=f"Up to {peak} backends were waiting to acquire locks, across "
            f"{len(rows)} samples in the last {ctx.params.window_minutes} minutes.",
            facts={
                "peak_blocked": peak,
                "samples_with_contention": len(rows),
                "window_minutes": ctx.params.window_minutes,
                "blocking_pids": blockers[:20],
                "databases": databases,
            },
            subject_ref=page_ref("locks"),
            remediation=[
                prose(
                    "The pids listed in blocking_pids are the ones holding the locks. They are "
                    "usually a single long transaction rather than the queries stuck behind it, "
                    "so start there."
                ),
                sql(
                    "SELECT pid, pg_blocking_pids(pid), wait_event_type, wait_event, query\n"
                    "FROM pg_stat_activity WHERE cardinality(pg_blocking_pids(pid)) > 0;",
                    caption="See the whole blocking chain",
                ),
                sql(
                    "SELECT pid, state, xact_start, query FROM pg_stat_activity\n"
                    f"WHERE pid IN ({', '.join(str(p) for p in blockers[:5]) or '<holder>'});",
                    caption="Inspect the holders",
                ),
            ],
        )
    ]
