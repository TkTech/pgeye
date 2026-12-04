"""Connection pool and session-state rules."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from decimal import Decimal
from typing import TypedDict

from pydantic import BaseModel, Field

from ..levels import Level
from ..remediation import prose, sql
from ._helpers import (
    SESSION_SCOPED_CAUTION,
    SettingsMap,
    counter_totals,
    freshness_horizon,
    human_count,
    latest_row,
    pct,
    setting_ms,
    setting_num,
    setting_session_scoped,
    settings_map,
)
from .base import Observation, RuleContext, page_ref, rule


class SaturationSample(TypedDict):
    backends_active: int
    backends_idle: int
    backends_idle_in_transaction: int
    sampled_at: dt.datetime


class ChurnTotals(TypedDict):
    database: str
    sessions: int
    sessions_abandoned: int
    sessions_fatal: int
    sessions_killed: int


class SessionCount(TypedDict):
    n: int


class RunningQuery(TypedDict):
    pid: int
    database: str
    username: str
    application_name: str
    state: str
    query_start: dt.datetime
    backend_start: dt.datetime | None
    wait_event_type: str
    wait_event: str
    sampled_at: dt.datetime
    duration_seconds: Decimal


class OpenTransaction(TypedDict):
    pid: int
    database: str
    username: str
    application_name: str
    state: str
    xact_start: dt.datetime
    backend_xmin: int
    sampled_at: dt.datetime
    age_seconds: Decimal


SERVER = ""

_IDLE_TX_CAUTION = (
    "Sessions idle in a transaction past this are disconnected, rolling back their open work."
)


def _pg_duration(ms: float) -> str:
    """Format a PostgreSQL timeout in the largest exact time unit."""
    for unit, size in (("h", 3_600_000), ("min", 60_000), ("s", 1000)):
        if ms % size == 0:
            return f"{int(ms // size)}{unit}"
    return f"{ms:g}ms"


def _idle_tx_timeout_steps(smap: SettingsMap, caption: str) -> list[dict[str, str]]:
    """Offer the backstop only where none is set, so pasting it can never loosen one."""
    scoped = setting_session_scoped(smap, "idle_in_transaction_session_timeout")
    entry = smap.get("idle_in_transaction_session_timeout")
    current = (
        setting_ms(smap, "idle_in_transaction_session_timeout")
        if entry and entry.get("source") and not scoped
        else None
    )
    if current is None:
        return [
            sql(
                "SHOW idle_in_transaction_session_timeout;",
                caption="Step 1: connect as the affected role to the affected database",
                caution=SESSION_SCOPED_CAUTION if scoped else "",
            ),
            sql(
                'ALTER ROLE "<role>" IN DATABASE "<database>"\n'
                "  SET idle_in_transaction_session_timeout = '<timeout>';",
                caption=f"Step 2: {caption}",
                caution="Only if Step 1 printed 0. Use the role and database you checked "
                "in Step 1 and set the timeout for their new connections. " + _IDLE_TX_CAUTION,
            ),
        ]
    if current > 0:
        return [
            prose(
                f"idle_in_transaction_session_timeout is already {_pg_duration(current)} here. "
                "Check the effective timeout in the affected application session."
            )
        ]
    return [
        sql(
            "ALTER SYSTEM SET idle_in_transaction_session_timeout = '5min';\n"
            "SELECT pg_reload_conf();",
            caption=caption,
            caution="Confirm the effective value as the affected role in its database first. "
            + _IDLE_TX_CAUTION,
        )
    ]


class SaturationParams(BaseModel):
    warn_pct: float = Field(
        default=80.0,
        ge=10.0,
        le=100.0,
        title="Connection usage (%)",
        description="Share of max_connections that opens an alarm.",
    )


@rule(
    key="connections.saturation",
    inputs=("activity", "settings"),
    title="Connection pool near capacity",
    description="Backends in use are approaching max_connections. Hitting the "
    "ceiling refuses new connections outright.",
    level=Level.ALARM,
    category="connections",
    cadence_seconds=60,
    params=SaturationParams,
    open_after=3,
    close_after=2,
)
def saturation(ctx: RuleContext[SaturationParams]) -> Iterable[Observation]:
    """Compare client connections with the capacity remaining after reserved slots."""
    smap = settings_map(ctx)
    max_conn = setting_num(smap, "max_connections")
    if not max_conn:
        return []
    # Reserved slots are carved out of max_connections for superusers and (on
    # PG16+) for a named role. A normal application can never reach the raw
    # ceiling, so measuring against it understates how close to refusal the
    # pool actually is.
    reserved = (setting_num(smap, "superuser_reserved_connections") or 0) + (
        setting_num(smap, "reserved_connections") or 0
    )
    available = max(max_conn - reserved, 1)

    row = latest_row(
        ctx,
        "collection_activitysample",
        value_cols=["backends_active", "backends_idle", "backends_idle_in_transaction"],
        tier="activity",
        row=SaturationSample,
    )
    if row is None:
        return []
    used = (
        (row["backends_active"] or 0)
        + (row["backends_idle"] or 0)
        + (row["backends_idle_in_transaction"] or 0)
    )
    usage = pct(used, available)
    if usage < ctx.params.warn_pct:
        return []
    return [
        Observation(
            subject=SERVER,
            title=f"Connections at {usage:.0f}% of the available slots",
            summary=f"{used} of {int(available)} slots in use"
            + (
                f" ({int(max_conn)} max_connections less {int(reserved)} reserved)."
                if reserved
                else "."
            ),
            facts={
                "used": used,
                "max_connections": int(max_conn),
                "reserved_connections": int(reserved),
                "available_slots": int(available),
                "usage_pct": round(usage, 1),
                "active": row["backends_active"],
                "idle": row["backends_idle"],
                "idle_in_transaction": row["backends_idle_in_transaction"],
            },
            subject_ref=page_ref("backends"),
            remediation=[
                prose(
                    "Raising max_connections costs memory per slot and rarely helps. A pooler "
                    "(PgBouncer in transaction mode) in front is almost always the answer. First "
                    "check whether idle-in-transaction sessions are holding the slots."
                ),
                sql("SELECT count(*), state FROM pg_stat_activity GROUP BY state;"),
            ],
        )
    ]


class IdleInTxParams(BaseModel):
    min_idle_seconds: int = Field(default=300, ge=1, title="Minimum idle duration (seconds)")
    max_sessions: int = Field(default=5, ge=1, title="Idle-in-transaction sessions")


@rule(
    key="connections.idle_in_transaction",
    inputs=("backend_activity",),
    title="Sessions idle in transaction",
    description="Several client sessions have remained idle in the same transaction for the "
    "configured duration.",
    level=Level.ALARM,
    category="connections",
    cadence_seconds=300,
    params=IdleInTxParams,
    open_after=3,
    close_after=2,
)
def idle_in_transaction(ctx: RuleContext[IdleInTxParams]) -> Iterable[Observation]:
    """Identify idle transactions that exceed the configured age."""
    rows = ctx.fetch(
        """
        WITH newest AS (
            SELECT COALESCE(%(scan)s, max(sampled_at)) AS at FROM collection_backendactivitysample
            WHERE target_id = %(target_id)s AND sampled_at BETWEEN %(horizon)s AND %(now)s
        )
        SELECT count(*) AS n FROM collection_backendactivitysample b, newest n
        WHERE b.target_id = %(target_id)s AND b.sampled_at = n.at
          AND n.at BETWEEN %(horizon)s AND %(now)s
          AND b.backend_type = 'client backend'
          AND b.state IN ('idle in transaction', 'idle in transaction (aborted)')
          AND EXISTS (
              SELECT FROM collection_backendactivitysample prior
              WHERE prior.target_id = b.target_id AND prior.pid = b.pid
                AND prior.backend_start = b.backend_start AND prior.state_change = b.state_change
                AND prior.state = b.state
                AND prior.sampled_at BETWEEN n.at - make_interval(secs => %(seconds)s)
                                                  - interval '30 seconds'
                                         AND n.at - make_interval(secs => %(seconds)s)
          )
        """,
        {
            "target_id": str(ctx.target.id),
            "scan": ctx.reads.get(("backend_activity", "")),
            "horizon": freshness_horizon("activity", ctx.now),
            "now": ctx.now,
            "seconds": ctx.params.min_idle_seconds,
        },
        row=SessionCount,
    )
    count = rows[0]["n"]
    if count < ctx.params.max_sessions:
        return []
    return [
        Observation(
            subject=SERVER,
            title=f"{count} sessions idle in transaction",
            summary=(
                f"{count} sessions have held transactions idle for at least "
                f"{ctx.params.min_idle_seconds} seconds."
            ),
            facts={"idle_in_transaction": count, "min_idle_seconds": ctx.params.min_idle_seconds},
            subject_ref=page_ref("backends"),
            remediation=[
                prose(
                    "Inspect the sessions and fix application paths that leave transactions open."
                ),
                *_idle_tx_timeout_steps(settings_map(ctx), "Server-side backstop"),
            ],
        )
    ]


class LongQueryParams(BaseModel):
    max_seconds: int = Field(default=300, ge=10, title="Query duration (seconds)")


@rule(
    key="connections.long_running_query",
    discovery_limit=20,
    inputs=("backend_activity",),
    title="Long-running query",
    description="A statement has been executing far longer than expected.",
    level=Level.ALARM,
    category="connections",
    cadence_seconds=300,
    params=LongQueryParams,
    open_after=2,
)
def long_running_query(ctx: RuleContext[LongQueryParams]) -> Iterable[Observation]:
    """Find active statements whose observed runtime exceeds the threshold."""
    rows = ctx.fetch(
        """
        WITH newest AS (
            SELECT COALESCE(%(scan)s, MAX(sampled_at)) AS sampled_at
            FROM collection_backendactivitysample
            WHERE target_id = %(target_id)s AND sampled_at >= %(horizon)s
        )
        SELECT b.pid, b.database, b.username, b.application_name, b.state,
               b.query_start, b.backend_start, b.wait_event_type, b.wait_event,
               b.sampled_at,
               EXTRACT(EPOCH FROM (b.sampled_at - b.query_start)) AS duration_seconds
        FROM collection_backendactivitysample b, newest n
        WHERE b.target_id = %(target_id)s
          AND b.sampled_at = n.sampled_at
          AND b.query_start IS NOT NULL
          AND b.state = 'active'
          -- Autovacuum workers and background processes legitimately run for
          -- hours; only a client session running this long is a finding.
          AND b.backend_type = 'client backend'
          AND b.sampled_at - b.query_start >= make_interval(secs => %(max_seconds)s)
        ORDER BY duration_seconds DESC
        """,
        {
            "target_id": str(ctx.target.id),
            "horizon": freshness_horizon("activity", ctx.now),
            "scan": ctx.reads.get(("backend_activity", "")),
            "max_seconds": ctx.params.max_seconds,
        },
        row=RunningQuery,
    )
    out = []
    for row in rows:
        seconds = float(row["duration_seconds"] or 0)
        subject = f"pid:{row['pid']}@{row['query_start'].isoformat()}"
        out.append(
            Observation(
                subject=subject,
                title=f"Query running for {seconds / 60:.0f} minutes",
                summary=f"A statement in {row['database'] or 'unknown'} has been running for "
                f"{seconds / 60:.1f} minutes.",
                facts={
                    "pid": row["pid"],
                    "duration_seconds": round(seconds, 1),
                    "database": row["database"],
                    "username": row["username"],
                    "application_name": row["application_name"],
                    "wait_event_type": row["wait_event_type"],
                    "wait_event": row["wait_event"],
                    "query_start": row["query_start"].isoformat(),
                },
                subject_ref=page_ref("backends"),
                remediation=[
                    prose(
                        "Inspect it before cancelling - a long query may be legitimate "
                        "maintenance such as a migration or a reporting job."
                    ),
                    sql(
                        "SELECT query, state, wait_event_type FROM pg_stat_activity "
                        f"WHERE pid = {row['pid']} "
                        f"AND query_start = '{row['query_start'].isoformat()}'::timestamptz;",
                        caption="See what it is doing",
                    ),
                ],
            )
        )
    return out


class LongTransactionParams(BaseModel):
    max_minutes: int = Field(
        default=30,
        ge=1,
        title="Transaction age (minutes)",
        description="An open transaction older than this pins the xmin horizon.",
    )


@rule(
    key="connections.long_transaction",
    discovery_limit=20,
    inputs=("backend_activity",),
    title="Long-open transaction",
    description="A client session has held a transaction open beyond the configured duration.",
    level=Level.ALARM,
    category="connections",
    cadence_seconds=300,
    params=LongTransactionParams,
    open_after=2,
    close_after=2,
)
def long_transaction(ctx: RuleContext[LongTransactionParams]) -> Iterable[Observation]:
    """Find long-lived transactions even when the current statement is short."""
    rows = ctx.fetch(
        """
        WITH newest AS (
            SELECT COALESCE(%(scan)s, MAX(sampled_at)) AS sampled_at
            FROM collection_backendactivitysample
            WHERE target_id = %(target_id)s AND sampled_at >= %(horizon)s
        )
        SELECT b.pid, b.database, b.username, b.application_name, b.state,
               b.xact_start, b.backend_xmin, b.sampled_at,
               EXTRACT(EPOCH FROM (b.sampled_at - b.xact_start)) AS age_seconds
        FROM collection_backendactivitysample b, newest n
        WHERE b.target_id = %(target_id)s
          AND b.sampled_at = n.sampled_at
          AND b.xact_start IS NOT NULL
          AND b.backend_type = 'client backend'
          AND b.sampled_at - b.xact_start >= make_interval(mins => %(max_minutes)s)
        ORDER BY age_seconds DESC
        """,
        {
            "target_id": str(ctx.target.id),
            "horizon": freshness_horizon("activity", ctx.now),
            "scan": ctx.reads.get(("backend_activity", "")),
            "max_minutes": ctx.params.max_minutes,
        },
        row=OpenTransaction,
    )
    smap = settings_map(ctx)
    out = []
    for row in rows:
        seconds = float(row["age_seconds"] or 0)
        subject = f"pid:{row['pid']}@{row['xact_start'].isoformat()}"
        out.append(
            Observation(
                subject=subject,
                title=f"Transaction open for {seconds / 60:.0f} minutes",
                summary=f"A {row['state'] or 'unknown-state'} session in "
                f"{row['database'] or 'unknown'} has held a transaction open for "
                f"{seconds / 60:.1f} minutes.",
                facts={
                    "pid": row["pid"],
                    "xact_age_seconds": round(seconds, 1),
                    "state": row["state"],
                    "database": row["database"],
                    "username": row["username"],
                    "application_name": row["application_name"],
                    "xact_start": row["xact_start"].isoformat(),
                    "backend_xmin": row["backend_xmin"],
                },
                subject_ref=page_ref("backends"),
                remediation=[
                    prose(
                        "Check the transaction owner, locks, backend_xid and backend_xmin. "
                        "If the session is idle, confirm whether the application intends "
                        "to keep this transaction open."
                    ),
                    sql(
                        "SELECT pid, state, xact_start, query FROM pg_stat_activity "
                        f"WHERE pid = {row['pid']} "
                        f"AND xact_start = '{row['xact_start'].isoformat()}'::timestamptz;",
                        caption="See what it is (not) doing",
                    ),
                    *_idle_tx_timeout_steps(smap, "Backstop for leaked idle transactions"),
                ],
            )
        )
    return out


class ChurnParams(BaseModel):
    max_per_hour: float = Field(
        default=3600.0,
        ge=60.0,
        title="New sessions per hour",
        description="Sustained connection creation above this suggests no pooler.",
    )
    window_minutes: int = Field(default=180, ge=30, le=1440, title="Window")


@rule(
    key="connections.churn",
    inputs=("databases",),
    title="High connection churn",
    description="Sessions are being created at a rate that says every request "
    "opens its own connection. Each new backend is a forked process and a "
    "fresh cache - a pooler removes almost all of this cost.",
    level=Level.SUGGESTION,
    category="connections",
    cadence_seconds=1800,
    min_history_minutes=60,
    params=ChurnParams,
    open_after=2,
    close_after=2,
)
def churn(ctx: RuleContext[ChurnParams]) -> Iterable[Observation]:
    # sessions counters are PG14+; older servers (and older agents) report
    # zeros, so the rule is naturally silent there.
    """Calculate new sessions per hour from database counter increments."""
    rows = counter_totals(
        ctx,
        "collection_databasesample",
        group_by=["database"],
        counters=[
            ("sessions", "bigint"),
            ("sessions_abandoned", "bigint"),
            ("sessions_fatal", "bigint"),
            ("sessions_killed", "bigint"),
        ],
        window_minutes=ctx.params.window_minutes,
        stats_reset_col="stats_reset",
        row=ChurnTotals,
    )
    hours = ctx.params.window_minutes / 60
    out = []
    for row in rows:
        sessions = row["sessions"] or 0
        rate = sessions / hours
        if rate < ctx.params.max_per_hour:
            continue
        abandoned = row["sessions_abandoned"] or 0
        out.append(
            Observation(
                subject=row["database"],
                title=f"{rate:.0f} new sessions/hour in {row['database']}",
                summary=f"{human_count(sessions)} sessions created over the last "
                f"{ctx.params.window_minutes // 60}h"
                + (
                    f", {human_count(abandoned)} of them abandoned by the client."
                    if abandoned
                    else "."
                ),
                facts={
                    "database": row["database"],
                    "sessions": sessions,
                    "per_hour": round(rate, 1),
                    "abandoned": abandoned,
                    "fatal": row["sessions_fatal"] or 0,
                    "killed": row["sessions_killed"] or 0,
                },
                subject_ref=page_ref("backends"),
                remediation=[
                    prose(
                        "Put a pooler (PgBouncer in transaction mode) between the "
                        "application and Postgres, or enable your driver's built-in pool. "
                        "A high abandoned count on top of the churn usually means a load "
                        "balancer or client timeout is severing connections mid-use."
                    ),
                    sql(
                        "SELECT datname, sessions, sessions_abandoned\n"
                        "FROM pg_stat_database WHERE datname IS NOT NULL;",
                        caption="The raw counters",
                    ),
                ],
            )
        )
    return out
