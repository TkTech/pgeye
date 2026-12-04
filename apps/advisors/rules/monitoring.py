"""Advisor checks driven by bounded, successful PostgreSQL catalog reads."""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterable, Iterator, Mapping
from typing import NotRequired, TypedDict

from pydantic import BaseModel, Field, TypeAdapter

from apps.advisors.rules.base import RuleContext
from apps.ingest.models import MonitoringSnapshot

from ..levels import Level
from ..remediation import prose
from ._helpers import counter_totals, human_bytes, settings_map
from .base import NoParams, Observation, catalog_subject, page_ref, rule, statement_ref


class SlotHeadroomSample(TypedDict):
    slot_name: str
    safe_wal_size_bytes: int | None
    wal_status: str
    sampled_at: dt.datetime


class SessionEndingsTotals(TypedDict):
    database: str
    sessions: int
    sessions_fatal: int
    sessions_abandoned: int


class RecoveryConflictsTotals(TypedDict):
    database: str
    conflicts: int


class WalHeavyTotals(TypedDict):
    database: str
    fingerprint: int
    calls: int
    wal_bytes: int


class PlanningDominatedTotals(TypedDict):
    database: str
    fingerprint: int
    calls: int
    total_plan_time_ms: float
    total_exec_time_ms: float


class IdleSession(TypedDict):
    pid: int
    database: str
    username: str
    state_change: dt.datetime
    xact_start: dt.datetime
    seconds: int


def observation(
    subject: str, title: str, facts: Mapping[str, object], guidance: str, page: str
) -> Observation:
    return Observation(
        subject=subject,
        title=title,
        summary=guidance,
        facts=dict(facts),
        subject_ref=page_ref(page),
        remediation=[prose(guidance)],
    )


class DatabaseInventory(TypedDict):
    connection_limit: NotRequired[int]
    reachable: bool
    failed_collectors: list[str]
    xid_age: int
    multixact_age: int


class PreparedTransaction(TypedDict):
    xid: str
    database: str
    age_seconds: int


PREPARED_TRANSACTIONS_ROWS = TypeAdapter(PreparedTransaction)


class RoleConnections(TypedDict):
    role: str
    capacity: int
    used: int


ROLE_CONNECTIONS_ROWS = TypeAdapter(RoleConnections)


class ArchiveQueue(TypedDict):
    ready: int
    oldest_seconds: int | None


ARCHIVE_QUEUE_ROWS = TypeAdapter(ArchiveQueue)


class StandbyReplay(TypedDict):
    paused: bool
    pending_bytes: int | None


STANDBY_REPLAY_ROWS = TypeAdapter(StandbyReplay)


class VacuumWorkers(TypedDict):
    used: int
    capacity: int


VACUUM_WORKERS_ROWS = TypeAdapter(VacuumWorkers)


class SubscriptionWorker(TypedDict):
    database: str
    subscription: str
    running: bool


SUBSCRIPTION_WORKERS_ROWS = TypeAdapter(SubscriptionWorker)


class LockWait(TypedDict):
    waiter: int
    blocker: int
    database: str | None
    wait_start: str
    seconds: int


LOCK_WAITS_ROWS = TypeAdapter(LockWait)


class MaintenanceHistory(TypedDict):
    database: str
    schema: str
    relation: str
    inserts: NotRequired[int]
    live_rows: NotRequired[int]
    unvacuumed: NotRequired[bool]
    unanalyzed: NotRequired[bool]


MAINTENANCE_HISTORY_ROWS = TypeAdapter(MaintenanceHistory)


class MissingPrimaryKey(TypedDict):
    database: str
    schema: str
    relation: str
    estimated_rows: int


MISSING_PRIMARY_KEYS_ROWS = TypeAdapter(MissingPrimaryKey)


class DuplicateIndexes(TypedDict):
    database: str
    schema: str
    relation: str
    names: list[str]


DUPLICATE_INDEXES_ROWS = TypeAdapter(DuplicateIndexes)


class TimescalePolicy(TypedDict):
    database: str
    job_id: int
    policy: str
    overdue_seconds: int


TIMESCALE_POLICIES_ROWS = TypeAdapter(TimescalePolicy)


class ClusterCollector(TypedDict):
    collector: str
    ok: bool | None


CLUSTER_COLLECTORS_ROWS = TypeAdapter(ClusterCollector)


def inventory(ctx: RuleContext[BaseModel]) -> Iterable[tuple[str, DatabaseInventory]]:
    """Return database names and states from the latest monitored inventory."""
    snap = MonitoringSnapshot.objects.filter(target=ctx.target, source="database_inventory").first()
    return snap.data.items() if snap else ()


def records[Row](
    ctx: RuleContext[BaseModel],
    source: str,
    row_type: TypeAdapter[Row],
    *,
    subject: Callable[[Row], str] | None = None,
    below_threshold: Callable[[Row], bool] | None = None,
) -> Iterator[Row]:
    """Yield current probe rows and track subjects whose absence a truncated result cannot
    establish.
    """
    for snap in MonitoringSnapshot.objects.filter(target=ctx.target, source=source).iterator():
        if ctx.reads and ctx.reads.get((source, snap.database)) != snap.sampled_at:
            continue
        rows = [
            row_type.validate_python(
                {**record, **({"database": snap.database} if snap.database else {})},
                strict=True,
                extra="allow",
            )
            for record in snap.data["records"]
        ]
        if snap.data["truncated"] and not (rows and below_threshold and below_threshold(rows[-1])):
            ctx.incomplete_databases.add(snap.database or "*")
        for row in rows:
            if subject:
                ctx.measured_subjects.add(subject(row))
            yield row


@rule(
    params=NoParams,
    key="health.postgres_unreachable",
    inputs=("connection_probe",),
    title="Postgres connection failed",
    description="The agent is reporting failed connections to its configured PostgreSQL server.",
    level=Level.ALARM,
    category="health",
    cadence_seconds=60,
    open_after=2,
)
def postgres_unreachable(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Distinguish a reporting agent's failed cluster connection from missing telemetry."""
    probe = MonitoringSnapshot.objects.filter(target=ctx.target, source="connection_probe").first()
    if probe and not probe.data["reachable"]:
        yield observation(
            "server",
            "The agent cannot connect to Postgres",
            {},
            "Check the database listener, network route, credentials and available connections.",
            "overview",
        )


@rule(
    params=NoParams,
    key="health.database_unreachable",
    inputs=("database_inventory",),
    title="Monitored database unreachable",
    description="The database is in the monitored inventory and its connection failed.",
    level=Level.ALARM,
    category="health",
    cadence_seconds=600,
    open_after=2,
)
def database_unreachable(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Report connection failures for databases present in the monitored inventory."""
    for db, state in inventory(ctx):
        if not state["reachable"]:
            yield observation(
                db,
                f"Cannot connect to {db}",
                {"database": db},
                "Check whether this database accepts connections and the monitoring role "
                "has CONNECT.",
                "overview",
            )


@rule(
    params=NoParams,
    key="health.collector_failure",
    inputs=("database_inventory",),
    title="Database collector failed",
    description="An enabled collector returned an error on successive full scans.",
    level=Level.SUGGESTION,
    category="health",
    cadence_seconds=600,
    open_after=2,
)
def collector_failure(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Identify failed feeds and mark unreachable databases as incomplete."""
    for db, state in inventory(ctx):
        if not state["reachable"]:
            ctx.incomplete_databases.add(db)
        for feed in state["failed_collectors"]:
            yield observation(
                catalog_subject(db, feed),
                f"{feed} collection failed in {db}",
                {"database": db, "collector": feed},
                "Inspect the agent log for this collector and database.",
                "overview",
            )


class FreezeAge(BaseModel):
    minimum_age: int = Field(
        default=1_000_000_000,
        ge=100_000_000,
        le=2_000_000_000,
        title="Minimum transaction or multixact age",
    )


@rule(
    key="vacuum.database_freeze_age",
    inputs=("database_inventory",),
    title="Database freeze age",
    description=(
        "The oldest unfrozen transaction or multixact in the database is approaching wraparound."
    ),
    level=Level.ALARM,
    category="vacuum",
    cadence_seconds=600,
    params=FreezeAge,
)
def database_freeze_age(ctx: RuleContext[FreezeAge]) -> Iterable[Observation]:
    """Compare transaction and multixact ages with the wraparound warning threshold."""
    for db, state in inventory(ctx):
        for kind, age in (("xid_age", state["xid_age"]), ("multixact_age", state["multixact_age"])):
            if age >= ctx.params.minimum_age:
                yield observation(
                    catalog_subject(db, kind),
                    f"{db} has a {kind.replace('_', ' ')} of {age:,}",
                    {"database": db, kind: age},
                    "Inspect the oldest heap and TOAST relations and confirm anti-wraparound "
                    "vacuum can finish.",
                    "vacuum",
                )


class Age(BaseModel):
    minutes: int = Field(default=60, ge=1, title="Minimum age in minutes")


@rule(
    key="vacuum.prepared_transaction_age",
    inputs=("prepared_transactions",),
    title="Long-lived prepared transaction",
    description="A transaction is still waiting for its two-phase coordinator.",
    level=Level.SUGGESTION,
    category="vacuum",
    cadence_seconds=300,
    params=Age,
)
def prepared_age(ctx: RuleContext[Age]) -> Iterable[Observation]:
    """Report prepared transactions still waiting past the configured age."""
    for row in records(
        ctx,
        "prepared_transactions",
        PREPARED_TRANSACTIONS_ROWS,
        below_threshold=lambda r: r["age_seconds"] < ctx.params.minutes * 60,
    ):
        if row["age_seconds"] >= ctx.params.minutes * 60:
            yield observation(
                catalog_subject(row["database"], row["xid"]),
                f"Prepared transaction {row['xid']} is still open",
                row,
                "Ask the transaction coordinator to verify the outcome before taking action.",
                "vacuum",
            )


@rule(
    key="replication.archive_backlog",
    inputs=("archive_queue",),
    title="WAL archive queue is behind",
    description="Completed WAL files have remained ready for archiving beyond the configured age.",
    level=Level.ALARM,
    category="replication",
    cadence_seconds=300,
    params=Age,
    open_after=2,
)
def archive_backlog(ctx: RuleContext[Age]) -> Iterable[Observation]:
    """Compare the observed archive queue with the backlog threshold."""
    for row in records(ctx, "archive_queue", ARCHIVE_QUEUE_ROWS):
        if row["ready"] and (row["oldest_seconds"] or 0) >= ctx.params.minutes * 60:
            yield observation(
                "archive",
                f"{row['ready']} WAL files await archiving",
                row,
                "Check archive throughput, destination availability and free space on "
                "the WAL volume.",
                "replication",
            )


@rule(
    params=NoParams,
    key="connections.role_limit",
    inputs=("role_connections",),
    title="Role near its connection limit",
    description="Connections for a login role are using at least 90% of its finite allowance.",
    level=Level.SUGGESTION,
    category="connections",
    cadence_seconds=60,
    open_after=3,
)
def role_limit(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Compare role connections with the role's own connection limit."""
    for row in records(
        ctx,
        "role_connections",
        ROLE_CONNECTIONS_ROWS,
        subject=lambda r: r["role"],
        below_threshold=lambda r: r["used"] < 0.9 * r["capacity"],
    ):
        if row["used"] >= 0.9 * row["capacity"]:
            yield observation(
                row["role"],
                f"{row['role']} uses {row['used']} of {row['capacity']} connections",
                row,
                "Review pool sizing and idle sessions for this login role.",
                "backends",
            )


@rule(
    params=NoParams,
    key="connections.database_limit",
    inputs=("databases", "database_inventory"),
    title="Database near its connection limit",
    description=(
        "The database has a finite connection limit and its backend count is near that limit."
    ),
    level=Level.SUGGESTION,
    category="connections",
    cadence_seconds=60,
    open_after=3,
)
def database_limit(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Compare database connections with the database-specific limit."""
    from apps.collection.models import DatabaseSample

    states = dict(inventory(ctx))
    samples = DatabaseSample.objects.filter(
        target=ctx.target, sampled_at=ctx.reads.get(("databases", ""))
    )
    for db, used in samples.values_list("database", "numbackends"):
        state = states.get(db)
        limit = state.get("connection_limit", -1) if state else -1
        if limit > 0 and used >= 0.9 * limit:
            yield observation(
                db,
                f"{db} has {used} backends against a connection limit of {limit}",
                {"database": db, "backends": used, "limit": limit},
                "Inspect pool and session counts before adjusting the database limit.",
                "backends",
            )


@rule(
    params=NoParams,
    key="vacuum.workers_busy",
    inputs=("vacuum_workers",),
    title="All autovacuum workers busy",
    description=(
        "All configured autovacuum worker slots were occupied across repeated measurements."
    ),
    level=Level.INFO,
    category="vacuum",
    cadence_seconds=60,
    open_after=5,
    enabled_by_default=False,
)
def workers_busy(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Flag observed vacuum worker pressure against the configured threshold."""
    for row in records(ctx, "vacuum_workers", VACUUM_WORKERS_ROWS):
        if row["used"] >= row["capacity"] > 0:
            yield observation(
                "workers",
                "All autovacuum workers are occupied",
                row,
                "Check pending maintenance and dead-tuple trends to see if tables are waiting.",
                "vacuum",
            )


@rule(
    params=NoParams,
    key="replication.subscription_worker",
    inputs=("subscription_workers",),
    title="Subscription apply worker absent",
    description="An enabled logical subscription has no visible apply worker across full scans.",
    level=Level.SUGGESTION,
    category="replication",
    cadence_seconds=600,
    open_after=2,
)
def subscription_worker(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Report subscriptions whose expected worker is absent from the sampled database."""
    for row in records(
        ctx,
        "subscription_workers",
        SUBSCRIPTION_WORKERS_ROWS,
        subject=lambda r: catalog_subject(r["database"], r["subscription"]),
    ):
        if not row["running"]:
            yield observation(
                catalog_subject(row["database"], row["subscription"]),
                f"No apply worker for {row['subscription']}",
                row,
                "Check subscriber logs, worker capacity and publisher connectivity.",
                "replication",
            )


@rule(
    params=NoParams,
    key="replication.replay_paused",
    inputs=("standby_replay",),
    title="Standby replay paused with WAL queued",
    description="Recovery is paused while this standby has received WAL left to replay.",
    level=Level.SUGGESTION,
    category="replication",
    cadence_seconds=60,
    open_after=2,
)
def replay_paused(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Identify standby servers that report paused WAL replay."""
    for row in records(ctx, "standby_replay", STANDBY_REPLAY_ROWS):
        if row["paused"] and (row["pending_bytes"] or 0) > 0:
            yield observation(
                "standby",
                "Replay is paused with WAL queued",
                row,
                "Confirm the reason for the pause with the recovery operator.",
                "replication",
            )


@rule(
    key="connections.root_blocker",
    inputs=("lock_waits",),
    title="Long lock wait with root blocker",
    description="Follow blocking sessions to the root of an observed heavyweight lock wait.",
    level=Level.SUGGESTION,
    category="connections",
    cadence_seconds=60,
    params=Age,
)
def root_blocker(ctx: RuleContext[Age]) -> Iterable[Observation]:
    """Report root blocking sessions from the measured lock graph."""
    for row in records(
        ctx,
        "lock_waits",
        LOCK_WAITS_ROWS,
        below_threshold=lambda r: r["seconds"] < ctx.params.minutes * 60,
    ):
        if row["seconds"] >= ctx.params.minutes * 60:
            blocker = row["blocker"] or "a prepared transaction"
            yield observation(
                catalog_subject(str(row["waiter"]), row["wait_start"], str(blocker)),
                f"Backend {row['waiter']} is waiting behind {blocker}",
                row,
                "Inspect the blocking transaction and coordinate with its owner.",
                "locks",
            )


@rule(
    params=NoParams,
    key="index.exact_duplicate",
    inputs=("duplicate_indexes",),
    title="Matching index definitions",
    description=(
        "Independent ordinary indexes on the same table have equivalent catalog definitions."
    ),
    level=Level.INFO,
    category="indexes",
    cadence_seconds=3600,
    enabled_by_default=False,
)
def duplicate_indexes(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Find distinct indexes with matching catalog definitions on the same table."""
    for row in records(ctx, "duplicate_indexes", DUPLICATE_INDEXES_ROWS):
        names = row["names"]
        yield observation(
            catalog_subject(row["database"], row["schema"], row["relation"], *names),
            f"Matching indexes on {row['schema']}.{row['relation']}",
            row,
            "Compare definitions, dependencies, usage and storage requirements "
            "before considering removal.",
            "indexes",
        )


@rule(
    params=NoParams,
    key="config.pending_restart",
    inputs=("settings",),
    title="Setting awaiting restart",
    description="Postgres reports that a configuration change is waiting for a restart.",
    level=Level.INFO,
    category="configuration",
    cadence_seconds=600,
)
def pending_restart(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Identify configuration changes that PostgreSQL still needs a restart to apply."""
    for name, setting in settings_map(ctx).items():
        if setting.get("pending_restart"):
            yield observation(
                name,
                f"{name} awaits a restart",
                {"setting": name},
                "Coordinate the restart with the normal maintenance window.",
                "configuration",
            )


class Headroom(BaseModel):
    max_bytes: int = Field(default=256 * 1024**2, ge=0, title="Maximum remaining safe WAL bytes")


@rule(
    key="replication.slot_headroom",
    inputs=("replication_slots",),
    title="Replication slot near WAL loss",
    description=(
        "A usable slot has a measured, finite WAL allowance below the configured threshold."
    ),
    level=Level.SUGGESTION,
    category="replication",
    cadence_seconds=60,
    params=Headroom,
    open_after=2,
)
def slot_headroom(ctx: RuleContext[Headroom]) -> Iterable[Observation]:
    """Evaluate the WAL headroom reported for each replication slot."""
    from ._helpers import latest_rows

    for row in latest_rows(
        ctx,
        "collection_replicationslotsample",
        source="replication_slots",
        key_cols=["slot_name"],
        value_cols=["safe_wal_size_bytes", "wal_status"],
        tier="metrics",
        row=SlotHeadroomSample,
    ):
        size = row["safe_wal_size_bytes"]
        if (
            size is not None
            and size <= ctx.params.max_bytes
            and row["wal_status"] in {"reserved", "extended", "unreserved"}
        ):
            yield observation(
                row["slot_name"],
                f"Slot {row['slot_name']} has {human_bytes(max(0, size))} of WAL headroom",
                row,
                "Check consumer progress and available WAL disk space before changing retention.",
                "replication",
            )


class SessionErrors(BaseModel):
    minimum: int = Field(default=10, ge=1, title="Minimum abnormal endings per hour")
    share_pct: float = Field(default=5, gt=0, le=100, title="Minimum share of session starts (%)")


@rule(
    key="health.abnormal_session_endings",
    inputs=("databases",),
    title="Abnormal session endings",
    description=(
        "Fatal or abandoned sessions are frequent relative to new sessions in the same hour."
    ),
    level=Level.SUGGESTION,
    category="health",
    cadence_seconds=600,
    params=SessionErrors,
    open_after=2,
    enabled_by_default=False,
)
def session_endings(ctx: RuleContext[SessionErrors]) -> Iterable[Observation]:
    """Count abnormal session endings relative to all completed sessions."""
    rows = counter_totals(
        ctx,
        "collection_databasesample",
        group_by=["database"],
        counters=[(k, "bigint") for k in ("sessions", "sessions_fatal", "sessions_abandoned")],
        window_minutes=60,
        stats_reset_col="stats_reset",
        row=SessionEndingsTotals,
    )
    for row in rows:
        errors = (row["sessions_abandoned"] or 0) + (row["sessions_fatal"] or 0)
        if (
            errors >= ctx.params.minimum
            and row["sessions"]
            and 100 * errors >= ctx.params.share_pct * row["sessions"]
        ):
            yield observation(
                row["database"],
                f"{errors} abnormal session endings in {row['database']}",
                row,
                "Compare server logs with client disconnects and workload changes during "
                "this hour.",
                "backends",
            )


@rule(
    params=NoParams,
    key="replication.recovery_conflicts",
    inputs=("databases",),
    title="Queries canceled by recovery conflicts",
    description="The per-database recovery conflict counter advanced in the last hour.",
    level=Level.SUGGESTION,
    category="replication",
    cadence_seconds=600,
    open_after=2,
)
def recovery_conflicts(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Report changes in recovery conflict counters over the observed interval."""
    for row in counter_totals(
        ctx,
        "collection_databasesample",
        group_by=["database"],
        counters=[("conflicts", "bigint")],
        window_minutes=60,
        stats_reset_col="stats_reset",
        row=RecoveryConflictsTotals,
    ):
        if row["conflicts"]:
            yield observation(
                row["database"],
                f"{row['conflicts']} recovery conflicts in {row['database']}",
                row,
                "Inspect pg_stat_database_conflicts on the standby for the cancellation cause.",
                "replication",
            )


class StatementWindow(BaseModel):
    min_calls: int = Field(default=100, ge=1, title="Minimum executions per hour")
    min_wal_bytes: int = Field(default=1024**3, ge=1, title="Minimum WAL bytes per hour")


def statement_windows[Row: Mapping[str, object]](
    ctx: RuleContext[BaseModel], columns: list[tuple[str, str]], *, row: type[Row]
) -> list[Row]:
    """Aggregate statement counters by database and fingerprint over the configured window."""
    return counter_totals(
        ctx,
        row=row,
        group_by=["database", "fingerprint"],
        natural_key=["fingerprint", "database", "username"],
        counters=[("calls", "bigint"), *columns],
        window_minutes=60,
        delta_table="collection_statementdelta",
        identity_table="collection_statementidentity",
    )


def statement_observation(
    row: WalHeavyTotals | PlanningDominatedTotals, title: str, guidance: str
) -> Observation:
    """Attach the statement reference to the observation so the UI can resolve the query."""
    db, fingerprint = row["database"], row["fingerprint"]
    return Observation(
        subject=catalog_subject(db, str(fingerprint)),
        title=title,
        summary=guidance,
        facts={**row, "fingerprint": str(fingerprint)},
        subject_ref=statement_ref(db, fingerprint),
        remediation=[prose(guidance)],
    )


@rule(
    key="query.wal_heavy",
    inputs=("statements",),
    title="WAL-heavy statement",
    description="A statement generated substantial WAL over an hour.",
    level=Level.INFO,
    category="queries",
    cadence_seconds=1800,
    params=StatementWindow,
    enabled_by_default=False,
    discovery_limit=20,
)
def wal_heavy(ctx: RuleContext[StatementWindow]) -> Iterable[Observation]:
    """Identify statements with enough calls and WAL output to cross both thresholds."""
    rows = statement_windows(ctx, [("wal_bytes", "bigint")], row=WalHeavyTotals)
    for row in sorted(rows, key=lambda r: r["wal_bytes"] or 0, reverse=True):
        if row["calls"] >= ctx.params.min_calls and row["wal_bytes"] >= ctx.params.min_wal_bytes:
            yield statement_observation(
                row,
                f"Statement generated {human_bytes(row['wal_bytes'])} of WAL",
                "Review write volume, indexes and batching for this statement.",
            )


@rule(
    params=NoParams,
    key="query.planning_dominated",
    inputs=("statements",),
    title="Planning dominates statement time",
    description="Measured planning time exceeds execution time across repeated calls over an hour.",
    level=Level.INFO,
    category="queries",
    cadence_seconds=1800,
    enabled_by_default=False,
    discovery_limit=20,
)
def planning_dominated(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Compare measured planning time with execution time for qualifying statements."""
    rows = statement_windows(
        ctx,
        [("total_plan_time_ms", "float8"), ("total_exec_time_ms", "float8")],
        row=PlanningDominatedTotals,
    )
    for row in sorted(rows, key=lambda r: r["total_plan_time_ms"] or 0, reverse=True):
        if (
            row["calls"] >= 100
            and row["total_plan_time_ms"] >= 1000
            and row["total_plan_time_ms"] > row["total_exec_time_ms"]
        ):
            yield statement_observation(
                row,
                "Planning accounts for most measured statement time",
                "Inspect planning statistics, plan reuse and parameterization.",
            )


def table_key(row: MaintenanceHistory | MissingPrimaryKey) -> str:
    return catalog_subject(row["database"], row["schema"], row["relation"])


def maintenance_records(ctx: RuleContext[TableRows]) -> Iterator[MaintenanceHistory]:
    """Read table maintenance history and mark incomplete results when the cutoff is ambiguous."""
    return records(
        ctx,
        "maintenance_history",
        MAINTENANCE_HISTORY_ROWS,
        subject=table_key,
        below_threshold=lambda r: max(r["live_rows"], r["inserts"]) < ctx.params.minimum_rows,
    )


class TableRows(BaseModel):
    minimum_rows: int = Field(default=100_000, ge=1, title="Minimum estimated rows or inserts")


@rule(
    key="vacuum.no_observed_vacuum",
    inputs=("maintenance_history",),
    title="Inserts without an observed vacuum",
    description=(
        "Inserts have accumulated with no recorded vacuum since statistics collection began."
    ),
    level=Level.INFO,
    category="vacuum",
    cadence_seconds=3600,
    params=TableRows,
    enabled_by_default=False,
)
def no_observed_vacuum(ctx: RuleContext[TableRows]) -> Iterable[Observation]:
    """Report tables with observed inserts and no recorded vacuum."""
    for row in maintenance_records(ctx):
        if row["unvacuumed"] and row["inserts"] >= ctx.params.minimum_rows:
            yield table_observation(
                row,
                "Inserts without a recorded vacuum",
                "Inspect the visibility map, statistics reset time and insert-triggered "
                "autovacuum settings.",
            )


@rule(
    key="vacuum.no_observed_analyze",
    inputs=("maintenance_history",),
    title="Table without an observed analyze",
    description=(
        "A populated table has no recorded manual "
        "or automatic analyze since statistics collection began."
    ),
    level=Level.INFO,
    category="vacuum",
    cadence_seconds=3600,
    params=TableRows,
    enabled_by_default=False,
)
def no_observed_analyze(ctx: RuleContext[TableRows]) -> Iterable[Observation]:
    """Report populated tables without an observed analyze."""
    for row in maintenance_records(ctx):
        if row["unanalyzed"] and row["live_rows"] >= ctx.params.minimum_rows:
            yield table_observation(
                row,
                "No recorded analyze",
                "Check statistics reset time and planner estimates for this table.",
            )


def table_observation(
    row: MaintenanceHistory | MissingPrimaryKey, title: str, guidance: str
) -> Observation:
    """Attach the database and relation identity to a table-level finding."""
    from .base import relation_ref

    identity = row["database"], row["schema"], row["relation"]
    return Observation(
        subject=catalog_subject(*identity),
        title=f"{title} on {identity[1]}.{identity[2]}",
        summary=guidance,
        facts=dict(row),
        subject_ref=relation_ref(*identity),
        remediation=[prose(guidance)],
    )


@rule(
    key="storage.missing_primary_key",
    inputs=("missing_primary_keys",),
    title="Table without a primary key",
    description="A sizable permanent table has no declared primary key.",
    level=Level.INFO,
    category="storage",
    cadence_seconds=3600,
    params=TableRows,
    enabled_by_default=False,
)
def missing_primary_key(ctx: RuleContext[TableRows]) -> Iterable[Observation]:
    """Report sufficiently large relations whose sampled schema lacks a primary key."""
    for row in records(
        ctx,
        "missing_primary_keys",
        MISSING_PRIMARY_KEYS_ROWS,
        subject=table_key,
        below_threshold=lambda r: r["estimated_rows"] < ctx.params.minimum_rows,
    ):
        if row["estimated_rows"] >= ctx.params.minimum_rows:
            yield table_observation(
                row,
                "No primary key",
                "Check how applications and replication identify rows and whether the "
                "table needs a primary key.",
            )


@rule(
    key="timescale.policy_overdue",
    inputs=("timescale_policies",),
    title="Overdue TimescaleDB policy",
    description=(
        "A scheduled policy is past its next start and the scheduler does not report it running."
    ),
    level=Level.SUGGESTION,
    category="timescale",
    cadence_seconds=600,
    open_after=2,
    params=Age,
)
def overdue_policy(ctx: RuleContext[Age]) -> Iterable[Observation]:
    """Identify scheduled TimescaleDB policies overdue beyond the configured delay."""
    for row in records(
        ctx,
        "timescale_policies",
        TIMESCALE_POLICIES_ROWS,
        below_threshold=lambda r: r["overdue_seconds"] < ctx.params.minutes * 60,
    ):
        if row["overdue_seconds"] >= ctx.params.minutes * 60:
            yield observation(
                catalog_subject(row["database"], str(row["job_id"])),
                f"Overdue {row['policy']} job {row['job_id']}",
                row,
                "Inspect job history, scheduler workers and maintenance windows.",
                "timescale",
            )


@rule(
    key="connections.session_idle_in_transaction",
    inputs=("backend_activity",),
    title="Session left idle in a transaction",
    description=(
        "One client session has stayed idle in the same transaction beyond the configured duration."
    ),
    level=Level.SUGGESTION,
    category="connections",
    cadence_seconds=60,
    params=Age,
    discovery_limit=20,
)
def idle_session(ctx: RuleContext[Age]) -> Iterable[Observation]:
    """Use the start of the current idle state to measure session age."""
    rows = ctx.fetch(
        """
        SELECT pid,database,username,state_change,xact_start,
               extract(epoch FROM sampled_at-state_change)::bigint AS seconds
        FROM collection_backendactivitysample
        WHERE target_id=%(target)s AND sampled_at=%(stamp)s AND backend_type='client backend'
          AND state IN ('idle in transaction','idle in transaction (aborted)')
          AND xact_start IS NOT NULL
          AND sampled_at-state_change >= make_interval(mins => %(minutes)s)
        ORDER BY seconds DESC,pid""",
        {
            "target": ctx.target.pk,
            "stamp": ctx.reads.get(("backend_activity", "")),
            "minutes": ctx.params.minutes,
        },
        row=IdleSession,
    )
    for row in rows:
        yield observation(
            catalog_subject(
                str(row["pid"]), row["state_change"].isoformat(), row["xact_start"].isoformat()
            ),
            f"Session {row['pid']} idle in transaction for {row['seconds'] // 60} minutes",
            row,
            "Check this session's transaction owner, locks and effective "
            "idle-in-transaction timeout.",
            "backends",
        )


@rule(
    params=NoParams,
    key="health.cluster_collector_failure",
    inputs=("cluster_collectors",),
    title="Cluster collector failed",
    description="An enabled cluster collector reported errors across full scans.",
    level=Level.SUGGESTION,
    category="health",
    cadence_seconds=600,
    open_after=2,
)
def cluster_collector_failure(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Report failed cluster-wide collectors separately from per-database failures."""
    for row in records(ctx, "cluster_collectors", CLUSTER_COLLECTORS_ROWS):
        if row["ok"] is None:
            ctx.uncertain_subjects.add(row["collector"])
        elif not row["ok"]:
            yield observation(
                row["collector"],
                f"{row['collector']} collection failed",
                row,
                "Inspect the agent log and the monitoring role's access for this collector.",
                "overview",
            )
