"""Vacuum, bloat and transaction-ID wraparound rules."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from typing import Literal, TypedDict

from pydantic import BaseModel, Field

from apps.collection.api._common import RELATION_STATE_STALENESS_MINUTES

from ..levels import Level
from ..remediation import prose, quote_ident, quote_literal, sql
from ._helpers import (
    SESSION_SCOPED_CAUTION,
    SettingsMap,
    cluster_setting_num,
    human_count,
    latest_relation_state,
    latest_row,
    live_relations,
    pct,
    relation_state_source,
    setting_ms,
    setting_num,
    setting_session_scoped,
    settings_map,
)
from .base import NoParams, Observation, RuleContext, catalog_subject, page_ref, relation_ref, rule


class XminHorizonStuckSample(TypedDict):
    oldest_xmin_age: int
    oldest_xmin_source: str
    oldest_xmin_holder: str
    sampled_at: dt.datetime


class DeadTupleRatioState(TypedDict):
    database: str
    schema: str
    relation: str
    n_live_tup: int
    n_dead_tup: int
    last_autovacuum: dt.datetime | None
    last_vacuum: dt.datetime | None
    sampled_at: dt.datetime


class StaleStatisticsState(TypedDict):
    database: str
    schema: str
    relation: str
    n_mod_since_analyze: int
    n_live_tup: int
    last_analyze: dt.datetime | None
    last_autoanalyze: dt.datetime | None
    sampled_at: dt.datetime


class FrozenRelation(TypedDict):
    database: str
    schema: str
    relation: str
    frozen_xid_age: int
    autovacuum_freeze_max_age: int | None


class VacuumOverrides(TypedDict):
    database: str
    schema: str
    relation: str
    autovacuum_vacuum_scale_factor: float | None
    autovacuum_vacuum_threshold: int | None
    autovacuum_analyze_scale_factor: float | None
    autovacuum_analyze_threshold: int | None


class DisabledRelation(TypedDict):
    database: str
    schema: str
    relation: str


class DeadTupleBucket(TypedDict):
    bin: dt.datetime
    dead: int | None


class VacuumCount(TypedDict):
    runs: int


class VacuumInterval(TypedDict):
    pid: int
    backend_start: dt.datetime | None
    query_start: dt.datetime | None
    database: str
    schema: str
    relation: str
    first_seen: dt.datetime
    last_seen: dt.datetime


class VacuumProgress(TypedDict):
    phase: str
    heap_blks_total: int
    heap_blks_scanned: int
    index_vacuum_count: int


SERVER = ""


WRAPAROUND_STOP_LIMIT = 2**31 - 3_000_000


def _vacuum_cost_advice(
    ctx: RuleContext[BaseModel], settings: SettingsMap | None = None
) -> list[dict[str, str]]:
    """Build vacuum cost advice from the observed configuration and its bounds."""
    if settings is None:
        settings = settings_map(ctx)
    limit = setting_num(settings, "autovacuum_vacuum_cost_limit")
    delay = setting_ms(settings, "autovacuum_vacuum_cost_delay")
    notes = []
    if limit is not None:
        notes.append(f"The sampled autovacuum_vacuum_cost_limit was {limit:g}.")
    if delay is not None:
        notes.append(f"The sampled autovacuum_vacuum_cost_delay was {delay:g} ms.")
    notes.append(
        "Check per-table overrides and available I/O capacity before adjusting cost settings. "
        "A limit of -1 inherits vacuum_cost_limit."
    )
    return [
        prose(" ".join(notes)),
        sql(
            "SHOW autovacuum_vacuum_cost_limit;\nSHOW vacuum_cost_limit;\n"
            "SHOW autovacuum_vacuum_cost_delay;"
        ),
    ]


class WraparoundParams(BaseModel):
    overdue_factor: float = Field(
        default=1.5,
        ge=1.0,
        le=10.0,
        title="Overdue factor",
        description="Reaching autovacuum_freeze_max_age is routine - it is what triggers the "
        "freeze. Report only once the age exceeds it by this factor, which means the freeze is "
        "not completing.",
    )
    alarm_pct_of_limit: float = Field(
        default=50.0,
        ge=10.0,
        le=95.0,
        title="Alarm at (% of the shutdown limit)",
        description="Share of the ~2.1 billion transaction ceiling at which this becomes an alarm.",
    )


@rule(
    key="vacuum.wraparound_risk",
    inputs=("tables", "relation_schemas"),
    title="Table transaction ID age",
    description="A table has reached the configured wraparound alarm threshold "
    "or is overdue for a freeze.",
    level=Level.SUGGESTION,
    category="vacuum",
    cadence_seconds=1800,
    params=WraparoundParams,
)
def wraparound_risk(ctx: RuleContext[WraparoundParams]) -> Iterable[Observation]:
    """Compare the oldest observed transaction ages with the wraparound threshold."""
    smap = settings_map(ctx)
    global_max = setting_num(smap, "autovacuum_freeze_max_age") or 200_000_000
    rows = ctx.fetch(
        """
        SELECT s.database, s.schema, s.relation,
               COALESCE(c.frozen_xid_age, s.frozen_xid_age) AS frozen_xid_age,
               s.autovacuum_freeze_max_age
        FROM collection_relationschemasnapshot s
        LEFT JOIN collection_relationidentity i
          ON (i.target_id,i.database,i.schema,i.relation)
           = (s.target_id,s.database,s.schema,s.relation)
        LEFT JOIN collection_tablestatscursor c ON c.identity_id=i.id
        WHERE s.target_id = %(target_id)s AND COALESCE(c.frozen_xid_age, s.frozen_xid_age) > 0
        """,
        {"target_id": str(ctx.target.id)},
        row=FrozenRelation,
    )
    live = live_relations(ctx)
    out = []
    for row in rows:
        if (row["database"], row["schema"], row["relation"]) not in live:
            continue
        # A per-table value can only lower the trigger; NULL means no override.
        table_max = row["autovacuum_freeze_max_age"]
        trigger = global_max if table_max is None else min(table_max, global_max)
        age = row["frozen_xid_age"]
        headroom_used = pct(age, WRAPAROUND_STOP_LIMIT)
        is_alarm = headroom_used >= ctx.params.alarm_pct_of_limit
        if not is_alarm and age < trigger * ctx.params.overdue_factor:
            continue
        ident = f"{row['database']}/{row['schema']}.{row['relation']}"
        out.append(
            Observation(
                subject=catalog_subject(row["database"], row["schema"], row["relation"]),
                level=Level.ALARM if is_alarm else Level.SUGGESTION,
                title=(
                    f"{ident} has high transaction ID age"
                    if is_alarm
                    else f"{ident} is overdue for a freeze"
                ),
                summary=f"Oldest unfrozen XID is {human_count(age)} transactions old - "
                f"{age / trigger:.1f}x the configured freeze trigger. That is "
                f"{headroom_used:.0f}% of the way to the {human_count(WRAPAROUND_STOP_LIMIT)} "
                "ceiling where Postgres stops accepting writes.",
                facts={
                    "database": row["database"],
                    "schema": row["schema"],
                    "relation": row["relation"],
                    "frozen_xid_age": age,
                    "freeze_trigger_age": int(trigger),
                    "overdue_factor": round(age / trigger, 2),
                    "shutdown_limit": WRAPAROUND_STOP_LIMIT,
                    "headroom_used_pct": round(headroom_used, 1),
                },
                subject_ref=relation_ref(row["database"], row["schema"], row["relation"]),
                remediation=[
                    prose(
                        "Check freeze progress and the configured autovacuum trigger. "
                        "The usual blockers are a long-running transaction, an abandoned prepared "
                        "transaction, or an inactive replication slot pinning the xmin horizon. "
                        "Check those first - a manual VACUUM will stall on the same thing."
                    ),
                    sql(
                        "SELECT pid, state, xact_start FROM pg_stat_activity\n"
                        "WHERE backend_xmin IS NOT NULL OR backend_xid IS NOT NULL\n"
                        "ORDER BY GREATEST(age(backend_xmin), age(backend_xid)) DESC LIMIT 5;",
                        caption="Backends holding the horizon back",
                    ),
                    sql(
                        "SELECT slot_name, active FROM pg_replication_slots WHERE NOT active;",
                        caption="Inactive slots doing the same",
                    ),
                    sql(
                        f"VACUUM (FREEZE, VERBOSE) {quote_ident(row['schema'], row['relation'])};",
                        caption="Once the blocker is cleared",
                        caution="Reads and rewrites the whole table. Expect sustained I/O on a "
                        "large one - run it in a quiet window.",
                    ),
                ],
            )
        )
    return out


class XminHorizonParams(BaseModel):
    max_age: int = Field(
        default=50_000_000,
        ge=1_000_000,
        title="Oldest xmin age (transactions)",
        description="Above this, vacuum cannot reclaim recent dead rows.",
    )


@rule(
    key="vacuum.xmin_horizon_stuck",
    inputs=("xmin_horizon",),
    title="Vacuum horizon is being held back",
    description="Something is pinning the oldest visible transaction, so vacuum "
    "cannot reclaim dead rows anywhere in the cluster.",
    level=Level.ALARM,
    category="vacuum",
    cadence_seconds=900,
    params=XminHorizonParams,
    open_after=2,
    close_after=2,
)
def xmin_horizon_stuck(ctx: RuleContext[XminHorizonParams]) -> Iterable[Observation]:
    """Identify transaction horizons that remain pinned across samples."""
    row = latest_row(
        ctx,
        "collection_xminhorizonsample",
        value_cols=["oldest_xmin_age", "oldest_xmin_source", "oldest_xmin_holder"],
        tier="metrics",
        row=XminHorizonStuckSample,
    )
    if row is None or (row["oldest_xmin_age"] or 0) < ctx.params.max_age:
        return []
    source = row["oldest_xmin_source"] or "unknown"
    hints = {
        "backend": "Inspect the transaction and contact its owner to determine when it can finish.",
        "replication_slot": (
            "An inactive or lagging replication slot. Check pg_replication_slots; drop the slot "
            "if its consumer is gone."
        ),
        "prepared_xact": (
            "Identify the prepared transaction and ask its coordinator for the outcome."
        ),
    }
    return [
        Observation(
            subject=SERVER,
            title=f"Vacuum horizon held by {source.replace('_', ' ')}",
            summary=f"Oldest xmin is {human_count(row['oldest_xmin_age'])} transactions behind; "
            "dead rows newer than that cannot be reclaimed.",
            facts={
                "oldest_xmin_age": row["oldest_xmin_age"],
                "source": source,
                "holder": row["oldest_xmin_holder"],
            },
            subject_ref=page_ref("vacuum"),
            remediation=[
                prose(hints.get(source, "Inspect the reported horizon holder.")),
                sql(
                    {
                        "prepared_xact": (
                            "SELECT gid, prepared, owner, database "
                            "FROM pg_prepared_xacts ORDER BY prepared;"
                        ),
                        "replication_slot": (
                            "SELECT slot_name, active, xmin, catalog_xmin "
                            "FROM pg_replication_slots;"
                        ),
                    }.get(
                        source,
                        "SELECT pid, state, xact_start, backend_xmin, backend_xid "
                        "FROM pg_stat_activity "
                        "WHERE backend_xmin IS NOT NULL OR backend_xid IS NOT NULL "
                        "ORDER BY GREATEST(age(backend_xmin), age(backend_xid)) DESC LIMIT 5;",
                    ),
                    caption="Inspect horizon holders",
                ),
            ],
        )
    ]


class DeadTupleParams(BaseModel):
    max_pct: float = Field(default=20.0, ge=1.0, le=100.0, title="Dead tuple share (%)")
    min_dead: int = Field(
        default=100_000, ge=1000, title="Minimum dead tuples", description="Ignore small tables."
    )


@rule(
    key="vacuum.dead_tuple_ratio",
    inputs=("tables",),
    title="High dead tuple ratio",
    description="A table is carrying a large share of dead rows, which wastes "
    "space and slows sequential scans.",
    level=Level.SUGGESTION,
    category="vacuum",
    cadence_seconds=3600,
    params=DeadTupleParams,
    open_after=2,
    close_after=2,
)
def dead_tuple_ratio(ctx: RuleContext[DeadTupleParams]) -> Iterable[Observation]:
    """Compare estimated dead tuples with the relation's live population."""
    rows = latest_relation_state(
        ctx,
        ["n_live_tup", "n_dead_tup", "last_autovacuum", "last_vacuum"],
        row=DeadTupleRatioState,
    )
    smap = settings_map(ctx)
    overrides = None
    out = []
    for row in rows:
        dead = row["n_dead_tup"] or 0
        live = row["n_live_tup"] or 0
        if dead < ctx.params.min_dead:
            continue
        ratio = pct(dead, live + dead)
        if ratio < ctx.params.max_pct:
            continue
        if overrides is None:
            overrides = _vacuum_overrides(ctx)
        override = overrides.get((row["database"], row["schema"], row["relation"]))
        ident = f"{row['database']}/{row['schema']}.{row['relation']}"
        last_vac = row["last_autovacuum"] or row["last_vacuum"]
        out.append(
            Observation(
                subject=catalog_subject(row["database"], row["schema"], row["relation"]),
                title=f"{ident} is {ratio:.0f}% dead tuples",
                summary=f"{human_count(dead)} dead rows against {human_count(live)} live.",
                facts={
                    "database": row["database"],
                    "schema": row["schema"],
                    "relation": row["relation"],
                    "n_dead_tup": dead,
                    "n_live_tup": live,
                    "dead_pct": round(ratio, 1),
                    "last_vacuum": last_vac.isoformat() if last_vac else None,
                },
                subject_ref=relation_ref(row["database"], row["schema"], row["relation"]),
                remediation=_dead_tuple_remediation(ctx, smap, row, override),
            )
        )
    return out


DEAD_TUPLE_SCALE_FACTOR = 0.02
DEAD_TUPLE_THRESHOLD = 1000


def _vacuum_overrides(ctx: RuleContext[BaseModel]) -> dict[tuple[str, str, str], VacuumOverrides]:
    """Read relation-specific overrides before calculating effective autovacuum settings."""
    rows = ctx.fetch(
        """
        SELECT database, schema, relation,
               autovacuum_vacuum_scale_factor, autovacuum_vacuum_threshold,
               autovacuum_analyze_scale_factor, autovacuum_analyze_threshold
        FROM collection_relationschemasnapshot
        WHERE target_id = %(target_id)s AND autovacuum_overrides_known
        """,
        {"target_id": str(ctx.target.id)},
        row=VacuumOverrides,
    )
    return {(r["database"], r["schema"], r["relation"]): r for r in rows}


def _effective_vacuum_option(
    smap: SettingsMap,
    override: VacuumOverrides | None,
    name: Literal[
        "autovacuum_vacuum_threshold",
        "autovacuum_vacuum_scale_factor",
        "autovacuum_analyze_threshold",
        "autovacuum_analyze_scale_factor",
    ],
) -> float | None:
    """The value of ``name`` that applies to the table, or None when unknown."""
    if override is None:
        return None
    if override[name] is not None:
        return override[name]
    return cluster_setting_num(smap, name)


def _dead_tuple_remediation(
    ctx: RuleContext[BaseModel],
    smap: SettingsMap,
    row: DeadTupleRatioState,
    override: VacuumOverrides | None,
) -> list[dict[str, str]]:
    """Per-table tuning that only ever tightens autovacuum on this table."""
    table = quote_ident(row["schema"], row["relation"])
    scale = _effective_vacuum_option(smap, override, "autovacuum_vacuum_scale_factor")
    threshold = _effective_vacuum_option(smap, override, "autovacuum_vacuum_threshold")

    if scale is None or threshold is None:
        scoped = override is not None and any(
            override[name] is None and setting_session_scoped(smap, name)
            for name in ("autovacuum_vacuum_scale_factor", "autovacuum_vacuum_threshold")
        )
        return [
            prose(
                "Autovacuum is not keeping up with the write rate on this table. Tune it "
                "per-table rather than globally, so busy tables get attention without changing "
                "behaviour everywhere else - but only by lowering the scale factor below what "
                "applies today."
            ),
            sql(
                "SHOW autovacuum_vacuum_scale_factor;\n"
                f"SELECT reloptions FROM pg_class WHERE oid = {quote_literal(table)}::regclass;",
                caption="Step 1: the global value and any per-table override",
                caution=SESSION_SCOPED_CAUTION if scoped else "",
            ),
            sql(
                f"ALTER TABLE {table}\n"
                "  SET (autovacuum_vacuum_scale_factor = <smaller than Step 1>);",
                caption="Step 2: a lower scale factor for this table",
                caution="Replace <smaller than Step 1> with a value below the one that applies "
                "now (the per-table override if Step 1 shows one, otherwise the global value).",
            ),
        ]
    options = []
    if scale > DEAD_TUPLE_SCALE_FACTOR:
        options.append(f"autovacuum_vacuum_scale_factor = {DEAD_TUPLE_SCALE_FACTOR:g}")
    if threshold > DEAD_TUPLE_THRESHOLD:
        options.append(f"autovacuum_vacuum_threshold = {DEAD_TUPLE_THRESHOLD}")
    if not options:
        return [
            prose(
                f"Autovacuum is already tuned aggressively for this table (scale factor "
                f"{scale:g}, threshold {int(threshold)}), so lowering it further is unlikely to "
                "help. The usual causes are a long-running transaction or a replication slot "
                "holding back the vacuum horizon, so vacuum runs but cannot remove the dead "
                "rows, or the cost limits throttling the workers."
            ),
            sql(
                "SELECT pid, state, xact_start, backend_xmin FROM pg_stat_activity\n"
                "WHERE backend_xmin IS NOT NULL ORDER BY age(backend_xmin) DESC LIMIT 5;\n"
                "SELECT slot_name, active, xmin, catalog_xmin FROM pg_replication_slots;",
                caption="What is holding back the horizon",
            ),
            *_vacuum_cost_advice(ctx, smap),
        ]
    return [
        prose(
            f"Autovacuum is not keeping up with the write rate on this table (scale factor "
            f"{scale:g} and threshold {int(threshold)} apply today). Tune it per-table rather than "
            "globally, so busy tables get attention without changing behaviour everywhere else."
        ),
        sql(f"ALTER TABLE {table}\n  SET (" + ",\n       ".join(options) + ");"),
    ]


@rule(
    params=NoParams,
    key="vacuum.autovacuum_disabled",
    inputs=("tables", "relation_schemas"),
    title="Autovacuum disabled on a table",
    description="A table has autovacuum switched off in its storage parameters. "
    "Without manual vacuuming it will bloat and eventually risk wraparound.",
    level=Level.ALARM,
    category="vacuum",
    cadence_seconds=3600,
)
def autovacuum_disabled(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Check relation-level autovacuum disablement against the latest schema."""
    rows = ctx.fetch(
        """
        SELECT database, schema, relation
        FROM collection_relationschemasnapshot
        WHERE target_id = %(target_id)s AND autovacuum_enabled = false
        """,
        {"target_id": str(ctx.target.id)},
        row=DisabledRelation,
    )
    live = live_relations(ctx)
    return [
        Observation(
            subject=catalog_subject(r["database"], r["schema"], r["relation"]),
            title=f"Autovacuum is disabled on {r['schema']}.{r['relation']}",
            summary="Routine vacuuming is off for this table, so dead rows accumulate until "
            "something vacuums it by hand.",
            facts={"database": r["database"], "schema": r["schema"], "relation": r["relation"]},
            subject_ref=relation_ref(r["database"], r["schema"], r["relation"]),
            remediation=[
                prose(
                    "Anti-wraparound vacuum still runs on this table regardless of this setting, "
                    "so it will not hit transaction ID wraparound. But nothing reclaims dead rows "
                    "or refreshes statistics in between. Unless you have a manual vacuum "
                    "schedule, turn it back on."
                ),
                sql(
                    f"ALTER TABLE {quote_ident(r['schema'], r['relation'])} "
                    "SET (autovacuum_enabled = true);"
                ),
            ],
        )
        for r in rows
        if (r["database"], r["schema"], r["relation"]) in live
    ]


class StaleStatsParams(BaseModel):
    min_modifications: int = Field(
        default=50_000, ge=1000, title="Minimum rows changed since ANALYZE"
    )


@rule(
    key="vacuum.stale_statistics",
    inputs=("tables", "relation_schemas", "settings"),
    title="Table statistics are stale",
    description="Many rows have changed since the last ANALYZE, so the planner is "
    "working from an out-of-date picture of the data.",
    level=Level.SUGGESTION,
    category="vacuum",
    cadence_seconds=3600,
    params=StaleStatsParams,
    open_after=2,
    close_after=2,
)
def stale_statistics(ctx: RuleContext[StaleStatsParams]) -> Iterable[Observation]:
    """Find relations whose observed changes justify another analyze."""
    smap = settings_map(ctx)
    overrides = _vacuum_overrides(ctx)
    rows = latest_relation_state(
        ctx,
        ["n_mod_since_analyze", "n_live_tup", "last_analyze", "last_autoanalyze"],
        row=StaleStatisticsState,
    )
    out = []
    for row in rows:
        modified = row["n_mod_since_analyze"] or 0
        live = row["n_live_tup"] or 0
        override = overrides.get((row["database"], row["schema"], row["relation"]))
        threshold = _effective_vacuum_option(smap, override, "autovacuum_analyze_threshold")
        scale = _effective_vacuum_option(smap, override, "autovacuum_analyze_scale_factor")
        if (
            threshold is None
            or scale is None
            or modified < ctx.params.min_modifications
            or modified <= threshold + scale * live
        ):
            continue
        ident = f"{row['database']}/{row['schema']}.{row['relation']}"
        last = max(
            (ts for ts in (row["last_autoanalyze"], row["last_analyze"]) if ts), default=None
        )
        out.append(
            Observation(
                subject=catalog_subject(row["database"], row["schema"], row["relation"]),
                title=f"{ident} has {human_count(modified)} unanalyzed changes",
                summary="Planner statistics have not caught up with recent writes.",
                facts={
                    "database": row["database"],
                    "schema": row["schema"],
                    "relation": row["relation"],
                    "n_mod_since_analyze": modified,
                    "n_live_tup": row["n_live_tup"],
                    "last_analyze": last.isoformat() if last else None,
                },
                subject_ref=relation_ref(row["database"], row["schema"], row["relation"]),
                remediation=[
                    prose(
                        "Refresh the planner's statistics for this table. ANALYZE takes only a "
                        "brief lock and is safe to run on a live system."
                    ),
                    sql(f"ANALYZE {quote_ident(row['schema'], row['relation'])};"),
                ],
            )
        )
    return out


class NotKeepingUpParams(BaseModel):
    growth_factor: float = Field(
        default=1.5,
        ge=1.1,
        title="Growth factor",
        description="Recent dead-tuple level versus the start of the window.",
    )
    min_dead: int = Field(
        default=500_000,
        ge=10_000,
        title="Minimum dead tuples",
        description="Ignore clusters whose absolute dead-row count is still small.",
    )
    window_minutes: int = Field(default=1440, ge=240, le=4320, title="Window")


@rule(
    key="vacuum.not_keeping_up",
    inputs=("tables", "vacuum_progress"),
    title="Dead tuples climbing cluster-wide",
    description="The total number of dead rows across the cluster has been rising "
    "for a sustained period. Healthy autovacuum produces a sawtooth; a steady "
    "climb means reclamation is losing to the write rate.",
    level=Level.SUGGESTION,
    category="vacuum",
    cadence_seconds=3600,
    min_history_minutes=24 * 60,
    params=NotKeepingUpParams,
    open_after=2,
    close_after=2,
)
def not_keeping_up(ctx: RuleContext[NotKeepingUpParams]) -> Iterable[Observation]:
    # Per-table latest value per half-hour bin, then summed: a raw GROUP BY
    # sampled_at would split one collection cycle across the per-database
    # fan-out's slightly different timestamps and read as sawtooth noise.
    # State rows are write-on-change, so locf carries a quiet table's last
    # value across empty bins. A relation contributes nothing before its
    # first in-window row (SUM skips NULL), which can undercount the first
    # bins by up to one heartbeat; the trend comparison tolerates that and
    # hysteresis absorbs the transient.
    """Use successive dead tuple measurements to detect accumulating vacuum debt."""
    src = relation_state_source("AND sampled_at >= %(since)s")
    bins = ctx.fetch(
        f"""
        WITH binned AS (
            SELECT time_bucket_gapfill(
                       interval '30 minutes', sampled_at, %(since)s, now()
                   ) AS bin,
                   database, schema, relation,
                   locf(last(n_dead_tup, sampled_at)) AS dead,
                   locf(max(sampled_at)) AS observed_at
            FROM {src} src
            GROUP BY 1, 2, 3, 4
        )
        SELECT bin, SUM(dead) FILTER (WHERE observed_at >=
                   bin - make_interval(mins => %(staleness)s))::bigint AS dead
        FROM binned
        GROUP BY bin
        ORDER BY bin
        """,
        {
            "target_id": str(ctx.target.id),
            "since": ctx.since(ctx.params.window_minutes),
            "staleness": RELATION_STATE_STALENESS_MINUTES,
        },
        row=DeadTupleBucket,
    )
    bins = [b for b in bins if b["dead"] is not None]
    if len(bins) < 8:
        return []
    quarter = max(len(bins) // 4, 1)
    first_avg = sum(b["dead"] or 0 for b in bins[:quarter]) / quarter
    last_avg = sum(b["dead"] or 0 for b in bins[-quarter:]) / quarter
    if last_avg < ctx.params.min_dead:
        return []
    if first_avg > 0 and last_avg < first_avg * ctx.params.growth_factor:
        return []
    if first_avg <= 0 and last_avg < ctx.params.min_dead:
        return []

    runs = ctx.fetch(
        """
        SELECT COUNT(DISTINCT (pid, backend_start)) AS runs
        FROM collection_vacuumprogresssample
        WHERE target_id = %(target_id)s AND sampled_at >= %(since)s
        """,
        {"target_id": str(ctx.target.id), "since": ctx.since(ctx.params.window_minutes)},
        row=VacuumCount,
    )
    vacuum_runs = (runs[0]["runs"] if runs else 0) or 0
    hours = ctx.params.window_minutes // 60
    if vacuum_runs:
        diagnosis = "Vacuum activity was observed while dead tuples increased."
    else:
        diagnosis = (
            "No vacuum activity was observed in the window at all - check that "
            "autovacuum is enabled and its workers are not starved."
        )
    return [
        Observation(
            subject=SERVER,
            title=f"Dead tuples up {last_avg / max(first_avg, 1):.1f}x over {hours}h",
            summary=f"Cluster-wide dead rows went from {human_count(int(first_avg))} to "
            f"{human_count(int(last_avg))} over the last {hours} hours. {diagnosis}",
            facts={
                "first_avg": int(first_avg),
                "last_avg": int(last_avg),
                "growth_factor": round(last_avg / max(first_avg, 1), 2),
                "vacuum_runs_seen": vacuum_runs,
                "window_hours": hours,
            },
            subject_ref=page_ref("vacuum"),
            remediation=[
                prose(
                    "Use the Vacuum tab to identify the tables contributing the most dead tuples."
                ),
                *_vacuum_cost_advice(ctx),
            ],
        )
    ]


class StuckRunParams(BaseModel):
    max_hours: int = Field(
        default=4,
        ge=1,
        le=48,
        title="Run duration (hours)",
        description="A single vacuum of one table running longer than this is worth a look.",
    )


@rule(
    key="vacuum.stuck_run",
    discovery_limit=20,
    inputs=("vacuum_progress",),
    title="Vacuum running for hours on one table",
    description="A single vacuum pass has been working the same table for a very "
    "long time - usually cost limiting throttling it, or repeated index passes "
    "because the dead-tuple workspace is too small.",
    level=Level.SUGGESTION,
    category="vacuum",
    cadence_seconds=1800,
    params=StuckRunParams,
    close_after=2,
)
def stuck_run(ctx: RuleContext[StuckRunParams]) -> Iterable[Observation]:
    """Track a vacuum run by backend and query start before reporting a stalled run."""
    from ._helpers import freshness_horizon

    window_minutes = ctx.params.max_hours * 60 + 24 * 60
    rows = ctx.fetch(
        """
        SELECT pid, backend_start, query_start, database, schema, relation,
               MIN(sampled_at) AS first_seen, MAX(sampled_at) AS last_seen
        FROM collection_vacuumprogresssample
        WHERE target_id = %(target_id)s AND sampled_at >= %(since)s
        GROUP BY pid, backend_start, query_start, database, schema, relation
        HAVING MAX(sampled_at) >= %(horizon)s
           AND MAX(sampled_at) - MIN(sampled_at) >= make_interval(hours => %(max_hours)s)
        ORDER BY MIN(sampled_at), database, schema, relation, pid
        """,
        {
            "target_id": str(ctx.target.id),
            "since": ctx.since(window_minutes),
            "horizon": freshness_horizon("metrics"),
            "max_hours": ctx.params.max_hours,
        },
        row=VacuumInterval,
    )
    if ctx.reads:
        rows = [
            row
            for row in rows
            if row["last_seen"] == ctx.reads.get(("vacuum_progress", row["database"]))
        ]
    cost_advice = _vacuum_cost_advice(ctx) if rows else []
    out = []
    for row in rows:
        latest = ctx.fetch(
            """
            SELECT phase, heap_blks_total, heap_blks_scanned, index_vacuum_count
            FROM collection_vacuumprogresssample
            WHERE target_id = %(target_id)s AND pid = %(pid)s
              AND backend_start IS NOT DISTINCT FROM %(backend_start)s
              AND query_start IS NOT DISTINCT FROM %(query_start)s
              AND database = %(database)s AND schema = %(schema)s AND relation = %(relation)s
            ORDER BY sampled_at DESC
            LIMIT 1
            """,
            {
                "target_id": str(ctx.target.id),
                "pid": row["pid"],
                "backend_start": row["backend_start"],
                "query_start": row["query_start"],
                "database": row["database"],
                "schema": row["schema"],
                "relation": row["relation"],
            },
            row=VacuumProgress,
        )[0]
        hours = (row["last_seen"] - row["first_seen"]).total_seconds() / 3600
        total = latest["heap_blks_total"] or 0
        scanned = latest["heap_blks_scanned"] or 0
        progress = (
            f"{scanned / total * 100:.0f}% of the heap scanned" if total else "progress unknown"
        )
        index_passes = latest["index_vacuum_count"] or 0
        start = row["query_start"] or row["backend_start"]
        started = start.isoformat() if start else "na"
        ident = f"{row['database']}/{row['schema']}.{row['relation']}"
        remediation = [
            prose(
                "Large tables take time to vacuum. Check progress and wait events before tuning."
            ),
            sql(
                "SELECT * FROM pg_stat_progress_vacuum;",
                caption="Watch it live",
            ),
            *cost_advice,
        ]
        if index_passes >= 2:
            remediation.insert(
                1,
                prose(
                    f"It has already made {index_passes} passes over the indexes: the "
                    "dead-tuple workspace may be limiting progress. Review autovacuum_work_mem "
                    "(or maintenance_work_mem for a manual vacuum) and available memory."
                ),
            )
        out.append(
            Observation(
                subject=catalog_subject(
                    row["database"], row["schema"], row["relation"], str(row["pid"]), started
                ),
                title=f"Vacuum on {ident} observed for at least {hours:.1f}h",
                summary=f"Phase {latest['phase'] or 'unknown'}, {progress}, "
                f"{index_passes} index pass{'es' if index_passes != 1 else ''} so far.",
                facts={
                    "database": row["database"],
                    "schema": row["schema"],
                    "relation": row["relation"],
                    "pid": row["pid"],
                    "running_hours": round(hours, 1),
                    "phase": latest["phase"],
                    "heap_blks_total": total,
                    "heap_blks_scanned": scanned,
                    "index_vacuum_count": index_passes,
                },
                subject_ref=relation_ref(row["database"], row["schema"], row["relation"]),
                remediation=remediation,
            )
        )
    return out
