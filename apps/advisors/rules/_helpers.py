from __future__ import annotations

import datetime as dt
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypedDict

from django.utils import timezone
from pydantic import BaseModel

from apps.api.sql import SqlParameter
from apps.collection.api._common import (
    INDEX_USAGE_COVERAGE,
    RELATION_STATE_STALENESS_MINUTES,
    SAMPLE_INTERVAL_SECONDS,
    UNUSED_INDEX_PREDICATE,
    UNUSED_MIN_WINDOW_MINUTES,
    ZERO_SCAN_INDEX_PREDICATE,
    cumulative_delta_cte,
    freshness_horizon,
    identity_delta_cte,
    index_size_source,
    relation_size_source,
    relation_state_source,
    resolve_block_size,
)
from apps.collection.models import ServerSetting

from ..remediation import prose, sql

if TYPE_CHECKING:
    from apps.advisors.rules.base import RuleContext


class SettingsDocument(TypedDict):
    settings: list[ServerSetting]


class LiveRelation(TypedDict):
    database: str
    schema: str
    relation: str


__all__ = [
    "CLUSTER_SOURCES",
    "SAMPLE_INTERVAL_SECONDS",
    "SESSION_SCOPED_CAUTION",
    "RaisedSetting",
    "cluster_setting_num",
    "setting_session_scoped",
    "UNUSED_INDEX_PREDICATE",
    "UNUSED_MIN_WINDOW_MINUTES",
    "ZERO_SCAN_INDEX_PREDICATE",
    "age_days",
    "counter_totals",
    "cumulative_delta_cte",
    "freshness_horizon",
    "human_bytes",
    "INDEX_USAGE_COVERAGE",
    "identity_delta_cte",
    "index_size_source",
    "relation_size_source",
    "resolve_block_size",
    "human_count",
    "latest_relation_state",
    "latest_row",
    "latest_rows",
    "live_relations",
    "relation_state_source",
    "pct",
    "raised_setting",
    "raised_setting_steps",
    "setting_bool",
    "setting_bytes",
    "setting_ms",
    "setting_num",
    "setting_raw",
    "settings_map",
]

_BYTE_UNITS = {
    "B": 1,
    "kB": 1024,
    "MB": 1024**2,
    "GB": 1024**3,
    "TB": 1024**4,
    "8kB": 8 * 1024,
    "16kB": 16 * 1024,
    "32kB": 32 * 1024,
    "64kB": 64 * 1024,
}

_TIME_UNITS = {"us": 0.001, "ms": 1, "s": 1000, "min": 60_000, "h": 3_600_000, "d": 86_400_000}


type SettingsMap = dict[str, ServerSetting]


def settings_map(ctx: RuleContext[BaseModel]) -> SettingsMap:
    """The target's latest pg_settings snapshot, keyed by setting name."""
    rows = ctx.fetch(
        """
        SELECT settings
        FROM collection_serversettingssnapshot
        WHERE target_id = %(target_id)s AND sampled_at >= %(since)s
        """,
        {"target_id": str(ctx.target.id), "since": freshness_horizon("full", ctx.now)},
        row=SettingsDocument,
    )
    if not rows:
        return {}
    entries = rows[0]["settings"]
    return {s["name"]: s for s in entries if isinstance(s, dict)}


def setting_raw(smap: SettingsMap, name: str) -> str | None:
    """Return the stored setting as text, or None when absent."""
    entry = smap.get(name)
    if entry is None:
        return None
    value = entry.get("value")
    return value


def setting_num(smap: SettingsMap, name: str) -> float | None:
    """Parse a numeric setting and preserve missing or nonnumeric values as None."""
    raw = setting_raw(smap, name)
    if raw is None:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def setting_bytes(smap: SettingsMap, name: str) -> int | None:
    """Resolve a memory setting to bytes, honouring its pg_settings unit."""
    value = setting_num(smap, name)
    if value is None:
        return None
    unit = (smap.get(name) or {}).get("unit") or ""
    return int(value * _BYTE_UNITS.get(unit, 1))


def setting_ms(smap: SettingsMap, name: str) -> float | None:
    """Use the reported PostgreSQL unit to convert the setting to milliseconds."""
    value = setting_num(smap, name)
    if value is None:
        return None
    unit = (smap.get(name) or {}).get("unit") or ""
    return value * _TIME_UNITS.get(unit, 1)


def setting_bool(smap: SettingsMap, name: str) -> bool | None:
    """Interpret PostgreSQL's boolean spellings and preserve a missing value."""
    raw = setting_raw(smap, name)
    if raw is None:
        return None
    return raw.lower() in {"on", "true", "yes", "1"}


CLUSTER_SOURCES = frozenset(
    {
        "",
        "default",
        "configuration file",
        "command line",
        "environment variable",
        "global",
        "override",
    }
)

SESSION_SCOPED_CAUTION = (
    "The monitoring connection sees a value set for its own role, database or session, so the "
    "server-wide value is unknown. Check the value that applies to the affected role and "
    "database (connect as that role, to that database); your own session may show an "
    "override too."
)


def setting_session_scoped(smap: SettingsMap, name: str) -> bool:
    """Whether the sampled ``name`` may not be the cluster-wide value."""
    entry = smap.get(name)
    if entry is None:
        return False
    return (entry.get("source") or "") not in CLUSTER_SOURCES


def cluster_setting_num(smap: SettingsMap, name: str) -> float | None:
    """``setting_num`` for advice: None when the sampled value is session-scoped."""
    return None if setting_session_scoped(smap, name) else setting_num(smap, name)


_MEMORY_FLOOR = re.compile(r"^(\d+)(kB|MB|GB|TB)$")


def _pg_memory(value: int) -> str:
    """Format a byte count in PostgreSQL memory units."""
    for unit in ("TB", "GB", "MB", "kB"):
        if value % _BYTE_UNITS[unit] == 0:
            return f"{value // _BYTE_UNITS[unit]}{unit}"
    return f"{-(-value // 1024)}kB"


@dataclass(frozen=True)
class RaisedSetting:
    """What :func:`raised_setting` can say about raising a setting.

    ``literal`` is the SQL value to set. ``at_maximum`` means the current value
    is already the setting's maximum. Without either, the current value or its
    upper bound is unknown.
    """

    literal: str | None = None
    at_maximum: bool = False
    session_scoped: bool = False


def _setting_max(entry: ServerSetting) -> float | None:
    """Read a finite upper bound from the setting metadata."""
    try:
        value = entry.get("max_val")
        if value is None:
            return None
        maximum = float(value)
    except (KeyError, TypeError, ValueError):
        return None
    return maximum if math.isfinite(maximum) else None


def raised_setting(smap: SettingsMap, name: str, floor: int | str | None) -> RaisedSetting:
    """A value for ``name`` above its current one, at least ``floor``, at most its max.

    ``floor`` is a memory string (``"64MB"``), an int for a plain count, or None
    to double whatever is set.
    """
    entry = smap.get(name)
    if setting_session_scoped(smap, name):
        return RaisedSetting(session_scoped=True)
    current = setting_num(smap, name)
    if entry is None or current is None or current < 0:
        return RaisedSetting()
    unit = entry.get("unit") or ""
    maximum = _setting_max(entry)
    if maximum is None:
        return RaisedSetting()
    if isinstance(floor, int):
        if unit:
            return RaisedSetting()
        target = floor if current < floor else int(current) * 2
        if current >= maximum:
            return RaisedSetting(at_maximum=True)
        target = min(target, int(maximum))
        return RaisedSetting(literal=str(target))
    if unit not in _BYTE_UNITS:
        return RaisedSetting()
    floor_bytes = 0
    if floor is not None:
        match = _MEMORY_FLOOR.match(floor)
        if match is None:
            raise ValueError(f"Not a memory floor: {floor!r}")
        floor_bytes = int(match[1]) * _BYTE_UNITS[match[2]]
    current_bytes = int(current * _BYTE_UNITS[unit])
    target = floor_bytes if current_bytes < floor_bytes else current_bytes * 2
    max_bytes = int(maximum * _BYTE_UNITS[unit])
    if current_bytes >= max_bytes:
        return RaisedSetting(at_maximum=True)
    target = min(target, max_bytes)
    return RaisedSetting(literal=f"'{_pg_memory(target)}'") if target > 0 else RaisedSetting()


def raised_setting_steps(
    smap: SettingsMap,
    name: str,
    floor: int | str | None,
    statement: str,
    *,
    caption: str = "",
    caution: str = "",
    unknown_note: str = "",
    at_maximum_note: str = "",
) -> list[dict[str, str]]:
    """Remediation raising ``name`` via ``statement`` (with a ``{value}`` slot).

    An unknown current value gets a SHOW step and a placeholder, never a number;
    one already at its maximum gets prose only.
    """
    raised = raised_setting(smap, name, floor)
    if name in {"work_mem", "logical_decoding_work_mem"}:
        caution = (
            f"Check the effective value for the affected role and database first. {caution}".strip()
        )
    if raised.literal is not None:
        return [sql(statement.format(value=raised.literal), caption=caption, caution=caution)]
    if raised.at_maximum:
        return [
            prose(
                " ".join(
                    part
                    for part in (
                        f"{name} is already at its maximum, so there is nothing to raise.",
                        at_maximum_note,
                    )
                    if part
                )
            )
        ]
    placeholder = "<larger than Step 1>" if isinstance(floor, int) else "'<larger than Step 1>'"
    note = f"Replace {placeholder} with a larger value within the reported limit."
    show_caution = SESSION_SCOPED_CAUTION if raised.session_scoped else ""
    return [
        sql(
            f"SHOW {name};\nSELECT max_val, unit FROM pg_settings WHERE name = '{name}';",
            caption="Step 1: the current value and upper limit",
            caution=show_caution,
        ),
        sql(
            statement.format(value=placeholder),
            caption=f"Step 2: {caption}" if caption else "Step 2",
            caution=" ".join(part for part in (note, unknown_note, caution) if part),
        ),
    ]


def counter_totals[Row: Mapping[str, object]](
    ctx: RuleContext[BaseModel],
    table: str | None = None,
    *,
    row: type[Row],
    group_by: list[str],
    counters: list[tuple[str, str]],
    window_minutes: int,
    natural_key: list[str] | None = None,
    reset_counter: str | None = None,
    stats_reset_col: str | None = None,
    extra_where: str = "",
    params: dict[str, SqlParameter] | None = None,
    delta_table: str | None = None,
    identity_table: str | None = None,
) -> list[Row]:
    """Sum counter increments across the window. A reset starts a new series segment whose
    first sample contributes no increment.

    :param natural_key: Columns that identify an individual series before aggregation.
        Defaults to the grouping columns.
    :param delta_table: Use stored increments when supplied with the identity table.
        Otherwise calculate increments from cumulative samples.
    """
    key = natural_key or group_by or ["target_id"]
    if delta_table is not None:
        if identity_table is None:
            raise ValueError("Counter deltas require an identity table")
        cte = identity_delta_cte(
            name="deltas",
            delta_table=delta_table,
            identity_table=identity_table,
            natural_key=key,
            counters=counters,
            extra_where=extra_where,
        )
    else:
        if table is None:
            raise ValueError("Cumulative counters require a sample table")
        cte = cumulative_delta_cte(
            name="deltas",
            table=table,
            natural_key=key,
            counters=counters,
            reset_counter=reset_counter,
            stats_reset_col=stats_reset_col,
            extra_where=extra_where,
        )
    sums = ",\n               ".join(
        f"COALESCE(SUM({col}), 0)::{cast} AS {col}" for col, cast in counters
    )
    keys = ", ".join(group_by)
    select_keys = f"{keys}," if group_by else ""
    group_clause = f"GROUP BY {keys}" if group_by else ""
    return ctx.fetch(
        f"""
        WITH {cte}
        SELECT {select_keys}
               {sums}
        FROM deltas
        {group_clause}
        """,
        {
            "target_id": str(ctx.target.id),
            "since": ctx.since(window_minutes),
            **(params or {}),
        },
        row=row,
    )


def latest_rows[Row: Mapping[str, object]](
    ctx: RuleContext[BaseModel],
    table: str,
    *,
    row: type[Row],
    key_cols: list[str],
    source: str,
    value_cols: list[str],
    tier: str,
    extra_where: str = "",
    params: dict[str, SqlParameter] | None = None,
) -> list[Row]:
    """Most recent sample per natural key, within the tier's freshness window.

    DISTINCT ON gives "current state" without scanning the whole retention
    window, and the horizon means a server that stopped reporting stops
    producing findings instead of freezing the last value forever.
    """
    cols = ", ".join(key_cols + value_cols)
    keys = ", ".join(key_cols)
    query = {
        "target_id": str(ctx.target.id),
        "horizon": freshness_horizon(tier),
        **(params or {}),
    }
    rows = ctx.fetch(
        f"""
        SELECT DISTINCT ON ({keys}) {cols}, sampled_at
        FROM {table}
        WHERE target_id = %(target_id)s
          AND sampled_at >= %(horizon)s
          {extra_where}
        ORDER BY {keys}, sampled_at DESC
        """,
        query,
        row=row,
    )
    if ctx.reads:
        from apps.ingest.coverage import PER_DATABASE

        return [
            row
            for row in rows
            if row["sampled_at"]
            == ctx.reads.get((source, str(row["database"]) if source in PER_DATABASE else ""))
        ]
    return rows


def latest_row[Row: Mapping[str, object]](
    ctx: RuleContext[BaseModel],
    table: str,
    *,
    row: type[Row],
    value_cols: list[str],
    tier: str,
    extra_where: str = "",
) -> Row | None:
    """Most recent sample for a whole-server table (no natural key)."""
    cols = ", ".join(value_cols)
    rows = ctx.fetch(
        f"""
        SELECT {cols}, sampled_at
        FROM {table}
        WHERE target_id = %(target_id)s
          AND sampled_at >= %(horizon)s
          {extra_where}
        ORDER BY sampled_at DESC
        LIMIT 1
        """,
        {"target_id": str(ctx.target.id), "horizon": freshness_horizon(tier)},
        row=row,
    )
    return rows[0] if rows else None


def live_relations(ctx: RuleContext[BaseModel], tier: str = "full") -> set[tuple[str, str, str]]:
    """Return database, schema and relation keys with recent state. Intersect catalog snapshots
    with these keys because dropped relations retain their last schema snapshot.
    """
    horizon = timezone.now() - dt.timedelta(minutes=RELATION_STATE_STALENESS_MINUTES)
    src = relation_state_source("AND sampled_at >= %(horizon)s")
    rows = ctx.fetch(
        f"""
        SELECT DISTINCT database, schema, relation
        FROM {src} src
        """,
        {"target_id": str(ctx.target.id), "horizon": horizon},
        row=LiveRelation,
    )
    return {(r["database"], r["schema"], r["relation"]) for r in rows}


def latest_relation_state[Row: Mapping[str, object]](
    ctx: RuleContext[BaseModel], value_cols: list[str], *, row: type[Row]
) -> list[Row]:
    """Most recent point-in-time gauges per relation, state-pipeline aware.

    The tablesample replacement for :func:`latest_rows`: state rows are
    write-on-change, so "recent" means within the staleness bound (twice the
    write heartbeat), not within the collection cadence. A server that stops
    reporting ages out on the same bound.
    """
    cols = ", ".join(value_cols)
    horizon = timezone.now() - dt.timedelta(minutes=RELATION_STATE_STALENESS_MINUTES)
    src = relation_state_source("AND sampled_at >= %(horizon)s")
    return ctx.fetch(
        f"""
        SELECT DISTINCT ON (database, schema, relation)
               database, schema, relation, {cols}, sampled_at
        FROM {src} src
        ORDER BY database, schema, relation, sampled_at DESC
        """,
        {"target_id": str(ctx.target.id), "horizon": horizon},
        row=row,
    )


def human_bytes(value: float | int | None) -> str:
    """Format a byte count in binary units for display."""
    if value is None:
        return "unknown"
    size = float(value)
    for unit in ("B", "kB", "MB", "GB", "TB"):
        if abs(size) < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def human_count(value: float | int | None) -> str:
    """Format the count with a decimal magnitude suffix."""
    if value is None:
        return "unknown"
    n = float(value)
    for suffix, threshold in (("B", 1e9), ("M", 1e6), ("k", 1e3)):
        if abs(n) >= threshold:
            return f"{n / threshold:.1f}{suffix}"
    return f"{n:.0f}"


def pct(numerator: float, denominator: float) -> float:
    return 0.0 if denominator <= 0 else (numerator / denominator) * 100.0


def age_days(value: dt.datetime | None, now: dt.datetime) -> float | None:
    if value is None:
        return None
    return (now - value).total_seconds() / 86400.0
