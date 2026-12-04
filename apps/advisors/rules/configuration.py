"""Server configuration rules, read from the latest pg_settings snapshot."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TypedDict

from pydantic import BaseModel, Field

from ..levels import Level
from ..remediation import prose, sql
from ._helpers import (
    counter_totals,
    human_bytes,
    setting_bool,
    setting_bytes,
    setting_ms,
    setting_num,
    settings_map,
)
from .base import NoParams, Observation, RuleContext, page_ref, rule

SERVER = ""


class CheckpointPressureTotals(TypedDict):
    checkpoints_timed: int
    checkpoints_req: int


@rule(
    params=NoParams,
    key="config.autovacuum_off",
    inputs=("settings",),
    title="Autovacuum is disabled cluster-wide",
    description="Disabling autovacuum can increase bloat and leave planner statistics stale.",
    level=Level.ALARM,
    category="configuration",
    cadence_seconds=3600,
)
def autovacuum_off(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Flag an explicit cluster-wide autovacuum disablement."""
    smap = settings_map(ctx)
    if setting_bool(smap, "autovacuum") is not False:
        return []
    return [
        Observation(
            subject="autovacuum",
            title="Autovacuum is disabled cluster-wide",
            summary="Dead rows can accumulate and planner statistics can become stale.",
            facts={"setting": "autovacuum", "value": "off"},
            subject_ref=page_ref("configuration"),
            remediation=[
                prose(
                    "PostgreSQL still runs anti-wraparound vacuum. Enable routine vacuum and "
                    "analyze, or schedule equivalent maintenance."
                ),
                sql("ALTER SYSTEM SET autovacuum = on;\nSELECT pg_reload_conf();"),
            ],
        )
    ]


@rule(
    params=NoParams,
    key="config.fsync_off",
    inputs=("settings",),
    title="fsync is disabled",
    description="With fsync off, any crash or power loss can corrupt the database beyond repair.",
    level=Level.ALARM,
    category="configuration",
    cadence_seconds=3600,
)
def fsync_off(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Report the loss of crash durability when fsync is off."""
    smap = settings_map(ctx)
    if setting_bool(smap, "fsync") is not False:
        return []
    return [
        Observation(
            subject="fsync",
            title="fsync is disabled",
            summary="A crash will likely leave this database unrecoverable.",
            facts={"setting": "fsync", "value": "off"},
            subject_ref=page_ref("configuration"),
            remediation=[
                prose(
                    "This is acceptable only on a throwaway instance you can rebuild from "
                    "scratch. On anything holding real data it should be on."
                ),
                prose(
                    "Enable fsync and reload the configuration. Flush outstanding "
                    "operating-system writes to durable storage before relying on crash recovery."
                ),
            ],
        )
    ]


@rule(
    params=NoParams,
    key="config.full_page_writes_off",
    inputs=("settings",),
    title="full_page_writes is disabled",
    description="Without full page writes, a crash during a write can leave torn "
    "pages that recovery cannot repair.",
    level=Level.ALARM,
    category="configuration",
    cadence_seconds=3600,
)
def full_page_writes_off(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Flag configurations that disable full-page writes."""
    smap = settings_map(ctx)
    if setting_bool(smap, "full_page_writes") is not False:
        return []
    return [
        Observation(
            subject="full_page_writes",
            title="full_page_writes is disabled",
            summary="Torn pages after a crash would not be recoverable.",
            facts={"setting": "full_page_writes", "value": "off"},
            subject_ref=page_ref("configuration"),
            remediation=[
                prose(
                    "Safe to disable only on storage that guarantees atomic writes at the page "
                    "level. Very little storage actually does."
                ),
                sql("ALTER SYSTEM SET full_page_writes = on;\nSELECT pg_reload_conf();"),
            ],
        )
    ]


class SharedBuffersParams(BaseModel):
    min_bytes: int = Field(
        default=256 * 1024**2,
        ge=16 * 1024**2,
        title="Minimum shared_buffers",
        description="Below this looks like an untuned default.",
    )


@rule(
    key="config.shared_buffers_default",
    inputs=("settings",),
    title="Small shared buffer allocation",
    description="The measured buffer allocation is below the configured review threshold.",
    level=Level.SUGGESTION,
    category="configuration",
    cadence_seconds=6 * 3600,
    params=SharedBuffersParams,
)
def shared_buffers_default(ctx: RuleContext[SharedBuffersParams]) -> Iterable[Observation]:
    """Compare the observed shared buffer allocation with the rule's minimum."""
    smap = settings_map(ctx)
    value = setting_bytes(smap, "shared_buffers")
    if value is None or value >= ctx.params.min_bytes:
        return []
    return [
        Observation(
            subject="shared_buffers",
            title=f"shared_buffers is only {human_bytes(value)}",
            summary="Compare this allocation with available memory and observed workload.",
            facts={"setting": "shared_buffers", "bytes": value},
            subject_ref=page_ref("configuration"),
            remediation=[
                prose(
                    "Review the instance RAM budget, provider guidance and physical reads under "
                    "representative load before scheduling a change."
                ),
            ],
        )
    ]


@rule(
    params=NoParams,
    key="config.log_min_duration_disabled",
    inputs=("settings",),
    title="Slow query logging is off",
    description="log_min_duration_statement is disabled, so slow statements leave "
    "no trace in the Postgres log.",
    level=Level.INFO,
    category="configuration",
    cadence_seconds=6 * 3600,
)
def log_min_duration_disabled(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Read the effective slow-query logging threshold before reporting missing coverage."""
    smap = settings_map(ctx)
    value = setting_ms(smap, "log_min_duration_statement")
    if value is None or value >= 0:
        return []
    return [
        Observation(
            subject="log_min_duration_statement",
            title="Slow query logging is disabled",
            summary="Duration-based logging via log_min_duration_statement is disabled.",
            facts={"setting": "log_min_duration_statement", "value": -1},
            subject_ref=page_ref("configuration"),
            remediation=[
                prose("Log the genuinely slow statements without flooding the log."),
                sql(
                    "ALTER SYSTEM SET log_min_duration_statement = '1s';\nSELECT pg_reload_conf();"
                ),
            ],
        )
    ]


class StatementTimeoutParams(BaseModel):
    max_ms: int = Field(
        default=0,
        ge=0,
        title="Expected statement_timeout (ms)",
        description="0 means 'flag when unset'.",
    )


@rule(
    key="config.statement_timeout_unset",
    inputs=("settings",),
    title="Collector session statement timeout",
    description="The collector reports its effective statement_timeout setting.",
    level=Level.SUGGESTION,
    category="configuration",
    cadence_seconds=6 * 3600,
    params=StatementTimeoutParams,
)
def statement_timeout_unset(ctx: RuleContext[StatementTimeoutParams]) -> Iterable[Observation]:
    """Inspect the sampled statement timeout and its configuration scope."""
    smap = settings_map(ctx)
    value = setting_ms(smap, "statement_timeout")
    if value is None or (value > 0 and (not ctx.params.max_ms or value <= ctx.params.max_ms)):
        return []
    return [
        Observation(
            subject="statement_timeout",
            title="Collector session has no statement timeout"
            if value == 0
            else "Collector session exceeds the expected statement timeout",
            summary="The collector observed statement_timeout = 0 in its database session."
            if value == 0
            else f"The collector session observed statement_timeout = {value:g} ms.",
            facts={"setting": "statement_timeout", "value": value},
            subject_ref=page_ref("configuration"),
            remediation=[
                prose(
                    "Review the effective timeout for each application role and workload. "
                    "Choose a limit that allows legitimate long-running statements to finish."
                )
            ],
        )
    ]


class MaxConnectionsParams(BaseModel):
    max_reasonable: int = Field(default=500, ge=50, title="Connections above which to warn")


@rule(
    key="config.max_connections_high",
    inputs=("settings",),
    title="max_connections is very high",
    description="A high connection ceiling costs memory per slot and usually "
    "indicates a missing connection pooler.",
    level=Level.SUGGESTION,
    category="configuration",
    cadence_seconds=6 * 3600,
    params=MaxConnectionsParams,
)
def max_connections_high(ctx: RuleContext[MaxConnectionsParams]) -> Iterable[Observation]:
    """Compare the configured connection ceiling with the review threshold."""
    smap = settings_map(ctx)
    value = setting_num(smap, "max_connections")
    if value is None or value <= ctx.params.max_reasonable:
        return []
    return [
        Observation(
            subject="max_connections",
            title=f"max_connections is {int(value)}",
            summary="Each slot reserves memory whether or not it is used.",
            facts={"setting": "max_connections", "value": int(value)},
            subject_ref=page_ref("configuration"),
            remediation=[
                prose(
                    "Check peak client connections, reserved slots and the instance memory budget. "
                    "If idle application connections dominate, review pool sizing before changing "
                    "the server limit."
                ),
            ],
        )
    ]


@rule(
    params=NoParams,
    key="config.checkpoint_pressure",
    inputs=("bgwriter",),
    title="Requested checkpoints outnumber timed checkpoints",
    description="Frequent requested checkpoints may indicate WAL pressure. Check the "
    "checkpoint logs to identify the cause.",
    level=Level.SUGGESTION,
    category="configuration",
    cadence_seconds=3600,
    min_history_minutes=120,
    open_after=2,
    close_after=2,
)
def checkpoint_pressure(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Use the proportion of requested checkpoints to detect sustained checkpoint pressure."""
    rows = counter_totals(
        ctx,
        "collection_bgwritersample",
        group_by=[],
        counters=[("checkpoints_timed", "bigint"), ("checkpoints_req", "bigint")],
        window_minutes=180,
        reset_counter="checkpoints_timed",
        row=CheckpointPressureTotals,
    )
    if not rows:
        return []
    timed, requested = rows[0]["checkpoints_timed"] or 0, rows[0]["checkpoints_req"] or 0
    total = timed + requested
    if total < 5 or requested <= timed:
        return []
    budget = setting_bytes(settings_map(ctx), "max_wal_size")
    budget_note = f"The last observed max_wal_size was {human_bytes(budget)}. " if budget else ""
    return [
        Observation(
            subject="checkpoints",
            title=f"{requested} of {total} checkpoints were requested",
            summary="Requested checkpoints outnumber timed ones in the sampled interval.",
            facts={"checkpoints_timed": timed, "checkpoints_requested": requested},
            subject_ref=page_ref("configuration"),
            remediation=[
                prose(
                    budget_note + "Check the checkpoint logs for WAL pressure. If WAL volume "
                    "is forcing checkpoints, review the WAL generation rate and available disk "
                    "space before increasing max_wal_size."
                ),
                sql("SHOW max_wal_size;"),
            ],
        )
    ]
