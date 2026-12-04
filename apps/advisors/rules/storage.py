"""Storage growth rules."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from typing import TypedDict

from pydantic import BaseModel, Field, model_validator

from ..levels import Level
from ..remediation import prose, quote_ident, quote_literal, sql
from ._helpers import counter_totals, human_bytes, human_count, pct, relation_size_source
from .base import Observation, RuleContext, catalog_subject, relation_ref, rule


class LowHotRatioTotals(TypedDict):
    database: str
    schema: str
    relation: str
    n_tup_upd: int
    n_tup_hot_upd: int


class DatabaseGrowth(TypedDict):
    database: str
    first_at: dt.datetime
    last_at: dt.datetime
    first_bytes: int
    last_bytes: int


class ToastSizes(TypedDict):
    database: str
    schema: str
    relation: str
    total_bytes: int
    toast_bytes: int
    heap_bytes: int


class SequencePosition(TypedDict):
    database: str
    schema: str
    sequence: str
    sampled_at: dt.datetime
    position_known: bool | None
    scan_size: int | None
    last_value: int
    max_value: int
    min_value: int
    increment_by: int
    start_value: int
    owned_column_type: str
    received_count: int


class GrowthParams(BaseModel):
    growth_pct: float = Field(default=25.0, ge=5.0, title="Growth over window (%)")
    min_bytes: int = Field(default=1024**3, ge=100 * 1024**2, title="Minimum database size")
    window_days: int = Field(default=7, ge=2, le=30, title="Window (days)")


@rule(
    key="storage.database_growth",
    inputs=("database_sizes",),
    title="Database growing quickly",
    description="A database has grown sharply over the window. Useful as early "
    "warning for capacity planning.",
    level=Level.INFO,
    category="storage",
    cadence_seconds=12 * 3600,
    min_history_minutes=2 * 24 * 60,
    params=GrowthParams,
)
def database_growth(ctx: RuleContext[GrowthParams]) -> Iterable[Observation]:
    """Compare measured database sizes across the available lookback interval."""
    window = min(ctx.params.window_days * 24 * 60, ctx.history_minutes)
    rows = ctx.fetch(
        """
        WITH bounds AS (
            SELECT database, MIN(sampled_at) AS first_at, MAX(sampled_at) AS last_at
            FROM collection_databasesizesnapshot
            WHERE target_id = %(target_id)s AND sampled_at BETWEEN %(since)s AND %(now)s
            GROUP BY database
            HAVING MAX(sampled_at) - MIN(sampled_at) >= interval '1 day'
        )
        SELECT b.database, b.first_at, b.last_at, f.size_bytes AS first_bytes,
               l.size_bytes AS last_bytes
        FROM bounds b
        JOIN collection_databasesizesnapshot f
          ON f.target_id = %(target_id)s AND f.database = b.database
         AND f.sampled_at = b.first_at
        JOIN collection_databasesizesnapshot l
          ON l.target_id = %(target_id)s AND l.database = b.database
         AND l.sampled_at = b.last_at
        """,
        {"target_id": str(ctx.target.id), "since": ctx.since(window), "now": ctx.now},
        row=DatabaseGrowth,
    )
    out = []
    for row in rows:
        days = (row["last_at"] - row["first_at"]).total_seconds() / 86400
        first, last = row["first_bytes"] or 0, row["last_bytes"] or 0
        if first <= 0 or last < ctx.params.min_bytes:
            continue
        growth = ((last - first) / first) * 100
        if growth < ctx.params.growth_pct:
            continue
        per_day = (last - first) / days
        out.append(
            Observation(
                subject=row["database"],
                title=f"{row['database']} grew {growth:.0f}% in {days:.1f} days",
                summary=f"{human_bytes(first)} to {human_bytes(last)}, about "
                f"{human_bytes(per_day)}/day.",
                facts={
                    "database": row["database"],
                    "first_sample_at": row["first_at"],
                    "last_sample_at": row["last_at"],
                    "first_bytes": first,
                    "last_bytes": last,
                    "growth_pct": round(growth, 1),
                    "bytes_per_day": int(per_day),
                },
                remediation=[
                    prose(
                        "Check the Storage tab for which relations are responsible. Compare table, "
                        "index and TOAST sizes over the same interval."
                    ),
                ],
            )
        )
    return out


class ToastParams(BaseModel):
    min_total_bytes: int = Field(default=1024**3, ge=100 * 1024**2, title="Minimum table size")
    toast_share_pct: float = Field(default=70.0, ge=10.0, le=99.0, title="TOAST share (%)")


@rule(
    key="storage.toast_heavy",
    inputs=("relation_sizes",),
    title="Table dominated by TOAST storage",
    description="Most of a table's size is out-of-line TOAST data, which means "
    "large values are being read and written on every row access that touches them.",
    level=Level.INFO,
    category="storage",
    cadence_seconds=12 * 3600,
    params=ToastParams,
)
def toast_heavy(ctx: RuleContext[ToastParams]) -> Iterable[Observation]:
    """Roll up relation sizes before calculating the share attributable to TOAST."""
    rows = ctx.fetch(
        f"""
        WITH latest AS (
            SELECT DISTINCT ON (database, schema, relation)
                   database, schema, relation, parent_schema, parent_relation,
                   total_bytes, toast_bytes, heap_bytes
            FROM {relation_size_source("AND sampled_at >= %(since)s")} src
            ORDER BY database, schema, relation, sampled_at DESC
        )
        SELECT database,
               COALESCE(NULLIF(parent_schema, ''), schema)     AS schema,
               COALESCE(NULLIF(parent_relation, ''), relation) AS relation,
               SUM(total_bytes)::bigint AS total_bytes,
               SUM(toast_bytes)::bigint AS toast_bytes,
               SUM(heap_bytes)::bigint  AS heap_bytes
        FROM latest
        WHERE NOT EXISTS (
            SELECT FROM collection_hypertablesnapshot h
            WHERE h.target_id = %(target_id)s AND h.database = latest.database
              AND h.schema = COALESCE(NULLIF(latest.parent_schema, ''), latest.schema)
              AND h.hypertable = COALESCE(NULLIF(latest.parent_relation, ''), latest.relation)
              AND h.sampled_at >= %(since)s AND h.num_compressed_chunks > 0
        ) AND NOT (schema = '_timescaledb_internal' AND parent_relation = '')
        GROUP BY 1, 2, 3
        HAVING SUM(total_bytes) >= %(min_total)s
        """,
        {
            "target_id": str(ctx.target.id),
            "since": ctx.since(24 * 60),
            "min_total": ctx.params.min_total_bytes,
        },
        row=ToastSizes,
    )
    out = []
    for row in rows:
        total, toast = row["total_bytes"] or 0, row["toast_bytes"] or 0
        if total <= 0:
            continue
        share = (toast / total) * 100
        if share < ctx.params.toast_share_pct:
            continue
        ident = f"{row['database']}/{row['schema']}.{row['relation']}"
        out.append(
            Observation(
                subject=catalog_subject(row["database"], row["schema"], row["relation"]),
                title=f"{ident} is {share:.0f}% TOAST",
                summary=f"{human_bytes(toast)} of {human_bytes(total)} is out-of-line storage.",
                facts={
                    "database": row["database"],
                    "schema": row["schema"],
                    "relation": row["relation"],
                    "total_bytes": total,
                    "toast_bytes": toast,
                    "toast_share_pct": round(share, 1),
                },
                subject_ref=relation_ref(row["database"], row["schema"], row["relation"]),
                remediation=[
                    prose(
                        "Large text or JSON columns are being stored out of line. If they are "
                        "rarely read alongside the rest of the row this is fine. If they are read "
                        "on every query, moving them to a side table avoids the TOAST fetch."
                    ),
                ],
            )
        )
    return out


class HotRatioParams(BaseModel):
    min_updates: int = Field(
        default=100_000,
        ge=1000,
        title="Minimum updates in window",
        description="Ignore tables without meaningful update volume.",
    )
    max_hot_pct: float = Field(
        default=10.0,
        ge=0.0,
        le=100.0,
        title="HOT share below (%)",
        description="Report tables whose HOT update share is below this.",
    )
    window_minutes: int = Field(default=24 * 60, ge=60, le=7 * 24 * 60, title="Window")


@rule(
    key="storage.low_hot_ratio",
    inputs=("tables",),
    title="Updates rarely HOT on a busy table",
    description="Nearly every update on this table writes a new index entry in "
    "every index instead of updating in place, multiplying write amplification "
    "and index bloat.",
    level=Level.SUGGESTION,
    category="storage",
    cadence_seconds=6 * 3600,
    min_history_minutes=24 * 60,
    params=HotRatioParams,
    open_after=2,
    close_after=2,
)
def low_hot_ratio(ctx: RuleContext[HotRatioParams]) -> Iterable[Observation]:
    """Use observed update counters to calculate the HOT update ratio."""
    rows = counter_totals(
        ctx,
        group_by=["database", "schema", "relation"],
        counters=[("n_tup_upd", "bigint"), ("n_tup_hot_upd", "bigint")],
        window_minutes=ctx.params.window_minutes,
        delta_table="collection_tableactivitydelta",
        identity_table="collection_relationidentity",
        row=LowHotRatioTotals,
    )
    out = []
    for row in rows:
        upd = row["n_tup_upd"] or 0
        hot = row["n_tup_hot_upd"] or 0
        if upd < ctx.params.min_updates:
            continue
        share = pct(hot, upd)
        if share >= ctx.params.max_hot_pct:
            continue
        ident = f"{row['database']}/{row['schema']}.{row['relation']}"
        table_name = quote_literal(quote_ident(row["schema"], row["relation"]))
        out.append(
            Observation(
                subject=catalog_subject(row["database"], row["schema"], row["relation"]),
                title=f"{share:.0f}% of updates on {ident} are HOT",
                summary=f"{human_count(upd)} updates over the last "
                f"{ctx.params.window_minutes // 60}h, only {human_count(hot)} in place.",
                facts={
                    "database": row["database"],
                    "schema": row["schema"],
                    "relation": row["relation"],
                    "updates": upd,
                    "hot_updates": hot,
                    "hot_pct": round(share, 1),
                },
                subject_ref=relation_ref(row["database"], row["schema"], row["relation"]),
                remediation=[
                    prose(
                        "An update is HOT only when it changes no indexed column and the "
                        "page has free space. Check whether one of the churned columns "
                        "carries an index it does not need; if the columns are right, "
                        "lowering fillfactor leaves the in-page room HOT needs."
                    ),
                    sql(
                        "SELECT reloptions FROM pg_catalog.pg_class WHERE oid = "
                        f"pg_catalog.to_regclass({table_name});",
                        caption="Inspect the table storage options in the affected database",
                        caution="An absent fillfactor option uses the access method default.",
                    ),
                ],
            )
        )
    return out


class SequenceExhaustionParams(BaseModel):
    suggestion_pct: float = Field(default=75.0, ge=1.0, le=100.0, title="Suggest at (% used)")
    alarm_pct: float = Field(default=90.0, ge=1.0, le=100.0, title="Alarm at (% used)")

    @model_validator(mode="after")
    def ordered_levels(self) -> SequenceExhaustionParams:
        """Require the alarm threshold to follow the warning threshold."""
        if self.alarm_pct < self.suggestion_pct:
            raise ValueError("Alarm threshold must be at least the suggestion threshold.")
        return self


@rule(
    key="storage.sequence_exhaustion",
    inputs=("sequences",),
    title="Sequence approaching its limit",
    description="A sequence is approaching its effective bound in the direction it increments.",
    level=Level.SUGGESTION,
    category="storage",
    cadence_seconds=6 * 3600,
    params=SequenceExhaustionParams,
)
def sequence_exhaustion(ctx: RuleContext[SequenceExhaustionParams]) -> Iterable[Observation]:
    """Estimate remaining sequence capacity only when the current position is known."""
    from ._helpers import freshness_horizon

    rows = ctx.fetch(
        """
        SELECT database, schema, sequence, sampled_at, position_known, scan_size,
               last_value, max_value, min_value, increment_by, start_value, owned_column_type,
               count(*) OVER (PARTITION BY database, sampled_at) AS received_count
        FROM collection_sequencesnapshot
        WHERE target_id = %(target_id)s
          AND sampled_at >= %(horizon)s
        """,
        {"target_id": str(ctx.target.id), "horizon": freshness_horizon("full")},
        row=SequencePosition,
    )
    out = []
    for row in rows:
        database = row["database"]
        latest = ctx.reads.get(("sequences", database))
        if latest and latest != row["sampled_at"]:
            continue
        subject = catalog_subject(database, row["schema"], row["sequence"])
        if row["scan_size"] != row["received_count"]:
            ctx.incomplete_databases.add(database)
        step = row["increment_by"]
        if not row["position_known"] or not step:
            ctx.uncertain_subjects.add(subject)
            continue
        bound = row["max_value"] if step > 0 else row["min_value"]
        if bound is None or row["start_value"] is None:
            ctx.uncertain_subjects.add(subject)
            continue
        bits = {"smallint": 16, "integer": 32, "bigint": 64}.get(row["owned_column_type"])
        if bits:
            bound = min(bound, 2 ** (bits - 1) - 1) if step > 0 else max(bound, -(2 ** (bits - 1)))
        ctx.measured_subjects.add(subject)
        capacity = max(0, (bound - row["start_value"]) // step) + 1
        remaining = max(0, (bound - row["last_value"]) // step)
        used = max(0.0, (1 - remaining / capacity) * 100)
        if used < ctx.params.suggestion_pct:
            continue
        is_alarm = used >= ctx.params.alarm_pct
        ident = f"{row['database']}/{row['schema']}.{row['sequence']}"
        quoted_sequence = quote_ident(row["schema"], row["sequence"])
        out.append(
            Observation(
                subject=subject,
                level=Level.ALARM if is_alarm else Level.SUGGESTION,
                title=f"{ident} is {used:.0f}% consumed",
                summary=f"About {human_count(remaining)} of {human_count(capacity)} allocations "
                "remain at the last stored position.",
                facts={
                    "database": row["database"],
                    "schema": row["schema"],
                    "sequence": row["sequence"],
                    "last_value": row["last_value"],
                    "max_value": row["max_value"],
                    "bound": bound,
                    "increment_by": step,
                    "owned_column_type": row["owned_column_type"],
                    "pct_used": round(used, 1),
                    "remaining": remaining,
                },
                remediation=[
                    prose(
                        "Check the sequence bounds, increment and dependent columns. "
                        "Plan capacity for each consumer before changing the generator."
                    ),
                    sql(
                        f"SELECT * FROM pg_sequences\n"
                        f"WHERE schemaname = {quote_literal(row['schema'])} "
                        f"AND sequencename = {quote_literal(row['sequence'])};",
                        caption="Confirm the position and ceiling",
                    ),
                    *(
                        [
                            sql(
                                "ALTER TABLE <owning table> ALTER COLUMN <column> TYPE bigint;\n"
                                f"ALTER SEQUENCE {quoted_sequence} AS bigint;",
                                caption="The durable fix for an int4-backed key",
                                caution="Rewrites the whole table under ACCESS EXCLUSIVE. Run in a "
                                "maintenance window, or use a staged online migration.",
                            )
                        ]
                        if row["owned_column_type"] in {"integer", "smallint"}
                        else []
                    ),
                ],
            )
        )
    return out
