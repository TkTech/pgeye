"""Replication, slot and WAL archiving rules."""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable
from typing import TypedDict

from pydantic import BaseModel, Field

from apps.collection.api.replication import replication_snapshot

from ..levels import Level
from ..remediation import prose, quote_literal, sql
from ._helpers import (
    SettingsMap,
    counter_totals,
    human_bytes,
    latest_row,
    latest_rows,
    raised_setting_steps,
    setting_num,
    setting_raw,
    settings_map,
)
from .base import NoParams, Observation, RuleContext, catalog_subject, page_ref, rule


class SlotRetainingWalSample(TypedDict):
    slot_name: str
    slot_type: str
    database: str
    active: bool
    wal_status: str
    retained_wal_bytes: int
    safe_wal_size_bytes: int | None
    sampled_at: dt.datetime


class SlotLostSample(TypedDict):
    slot_name: str
    slot_type: str
    database: str
    active: bool
    wal_status: str
    conflicting: bool
    invalidation_reason: str
    sampled_at: dt.datetime


class ArchiverFailingTotals(TypedDict):
    failed_count: int


class ArchiverFailingSample(TypedDict):
    last_failed_wal: str
    last_failed_time: dt.datetime | None
    last_archived_time: dt.datetime | None
    sampled_at: dt.datetime


class LogicalSpillTotals(TypedDict):
    slot_name: str
    spill_bytes: int
    spill_count: int


@rule(
    params=NoParams,
    key="replication.sync_quorum_unmet",
    inputs=("replication", "settings"),
    title="Synchronous replication quorum not met",
    description="synchronous_standby_names is configured but fewer standbys are "
    "delivering synchronous confirmation than the policy requires. Commits that "
    "wait for sync confirmation are blocking.",
    level=Level.ALARM,
    category="replication",
    cadence_seconds=300,
    open_after=2,
    close_after=2,
)
def sync_quorum_unmet(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Compare the required synchronous quorum with observed eligible senders."""
    from apps.collection.api.replication import (
        parse_sync_standby,
        sync_policy_applies,
        sync_policy_lists,
    )

    if not sync_policy_applies(ctx.target.server_info):
        return []
    raw = setting_raw(settings_map(ctx), "synchronous_standby_names") or ""
    parsed = parse_sync_standby(raw)
    if parsed["mode"] == "unparsed":
        ctx.uncertain_subjects.add("sync_quorum")
        return []
    if parsed["mode"] == "off":
        return []

    replicas = replication_snapshot(ctx.target.pk, ctx.now, live=True)
    syncing = sum(
        1
        for r in replicas
        if sync_policy_lists(parsed["names"], parsed["is_wildcard"], r["application_name"])
        and r["sync_state"] in ("sync", "quorum")
    )
    if syncing >= parsed["required"]:
        return []

    connected = sorted({r["application_name"] or "" for r in replicas} - {""})
    return [
        Observation(
            subject="sync_quorum",
            title=f"Only {syncing} of {parsed['required']} required sync standbys",
            summary=f"Policy is `{parsed['raw']}` but {syncing} listed standby"
            f"{'s are' if syncing != 1 else ' is'} confirming synchronously. "
            "Sessions with synchronous_commit at remote_write or above are "
            "at risk of waiting on commit.",
            facts={
                "policy": parsed["raw"],
                "mode": parsed["mode"],
                "required": parsed["required"],
                "syncing": syncing,
                "connected_standbys": connected,
            },
            subject_ref=page_ref("replication"),
            remediation=[
                prose(
                    "Either the listed standbys are down or their names no longer match the "
                    "policy. Restore the standby (or fix its application_name) first. Only if "
                    "the standbys cannot be brought back and commits are blocked should you "
                    "remove the policy, and set it back as soon as they return."
                ),
                sql(
                    "SELECT application_name, state, sync_state FROM pg_stat_replication;\n"
                    "SHOW synchronous_standby_names;",
                    caption="Who is connected versus who the policy names",
                ),
                sql(
                    "ALTER SYSTEM SET synchronous_standby_names = '';\nSELECT pg_reload_conf();",
                    caption="Last resort: only if the standbys cannot be restored and commits "
                    "are blocked",
                    caution="Removes the synchronous guarantee until you set the policy back: "
                    "commits stop waiting for any standby, so a primary failure can lose "
                    "acknowledged transactions. Note the current value from the query above "
                    "so you can restore it.",
                ),
            ],
        )
    ]


class StandbyMissingParams(BaseModel):
    expected_standbys: int = Field(
        default=0,
        ge=0,
        title="Expected standbys",
        description="How many streaming standbys should be connected. 0 disables the check - "
        "pgeye cannot know your intended topology.",
    )


@rule(
    key="replication.standby_missing",
    inputs=("replication",),
    title="Fewer standbys than expected",
    description="Fewer streaming replicas are connected than the number you said "
    "to expect. A standby that disconnects entirely produces no lag to alarm on, "
    "so absence has to be checked for explicitly.",
    level=Level.ALARM,
    category="replication",
    cadence_seconds=300,
    params=StandbyMissingParams,
    open_after=2,
    close_after=2,
)
def standby_missing(ctx: RuleContext[StandbyMissingParams]) -> Iterable[Observation]:
    """Find configured standbys absent from the current sender snapshot."""
    expected = ctx.params.expected_standbys
    if expected <= 0:
        return []
    replicas = replication_snapshot(ctx.target.pk, ctx.now, live=True)
    active = [r for r in replicas if r["state"] == "streaming"]
    streaming = [r for r in active if r["logical_sender"] is False]
    if len(streaming) < expected <= sum(r["logical_sender"] is not True for r in active):
        ctx.uncertain_subjects.add("standby_count")
        return []
    if len(streaming) >= expected:
        return []
    names = sorted({r["application_name"] or "(unnamed)" for r in streaming})
    return [
        Observation(
            subject="standby_count",
            title=f"{len(streaming)} of {expected} expected standbys connected",
            summary="Connected and streaming: " + (", ".join(names) if names else "none") + ".",
            facts={
                "expected": expected,
                "connected_streaming": len(streaming),
                "streaming_standbys": names,
            },
            subject_ref=page_ref("replication"),
            remediation=[
                prose(
                    "Check the missing standby's host and its WAL receiver. If it was "
                    "decommissioned on purpose, lower the expected count in this rule's "
                    "settings - and drop its replication slot so it stops retaining WAL."
                ),
                sql("SELECT application_name, state FROM pg_stat_replication;"),
            ],
        )
    ]


class LagParams(BaseModel):
    max_bytes: int = Field(
        default=256 * 1024**2, ge=1024**2, title="Replay lag", description="Bytes behind primary."
    )


@rule(
    key="replication.lag",
    inputs=("replication",),
    title="Standby falling behind",
    description="The standby has fallen behind in applying WAL, so reads can be stale. "
    "Some or all of the pending WAL may already be flushed to disk on the standby.",
    level=Level.ALARM,
    category="replication",
    cadence_seconds=300,
    params=LagParams,
    open_after=3,
    close_after=2,
)
def replication_lag(ctx: RuleContext[LagParams]) -> Iterable[Observation]:
    """Compare the observed lag of each sender with the configured threshold."""
    rows = replication_snapshot(ctx.target.pk, ctx.now, live=True)
    out = []
    for row in rows:
        lag = row["replay_lag_bytes"] or 0
        if lag < ctx.params.max_bytes:
            continue
        name = row["application_name"] or row["client_addr"] or f"pid {row['pid']}"
        out.append(
            Observation(
                subject=catalog_subject("slot", row["slot_name"])
                if row["slot_name"]
                else catalog_subject("sender", name, row["client_addr"], str(row["pid"])),
                title=f"Standby {name} is {human_bytes(lag)} behind",
                summary=f"Replay lag {human_bytes(lag)}"
                + (f" ({row['replay_lag_ms'] / 1000:.0f}s)" if row["replay_lag_ms"] else ""),
                facts={
                    "standby": name,
                    "state": row["state"],
                    "sync_state": row["sync_state"],
                    "replay_lag_bytes": lag,
                    "replay_lag_ms": row["replay_lag_ms"],
                },
                subject_ref=page_ref("replication"),
                remediation=[
                    prose(
                        "Work out whether the standby is I/O bound replaying WAL or the network "
                        "is the constraint - the fix is different for each."
                    ),
                    sql("SELECT * FROM pg_stat_replication;", caption="On the primary"),
                    sql("SELECT * FROM pg_stat_wal_receiver;", caption="On the standby"),
                ],
            )
        )
    return out


class SlotParams(BaseModel):
    max_retained_bytes: int = Field(
        default=1024**3, ge=64 * 1024**2, title="Retained WAL", description="Per slot."
    )


@rule(
    key="replication.slot_retaining_wal",
    inputs=("replication_slots",),
    title="Replication slot retaining WAL",
    description="A slot is holding WAL that cannot be recycled. Left alone this "
    "fills the disk and takes the server down.",
    level=Level.ALARM,
    category="replication",
    cadence_seconds=600,
    params=SlotParams,
    open_after=2,
    close_after=2,
)
def slot_retaining_wal(ctx: RuleContext[SlotParams]) -> Iterable[Observation]:
    """Report slots whose retained WAL exceeds the allowed budget."""
    rows = latest_rows(
        ctx,
        "collection_replicationslotsample",
        source="replication_slots",
        key_cols=["slot_name"],
        value_cols=[
            "slot_type",
            "database",
            "active",
            "wal_status",
            "retained_wal_bytes",
            "safe_wal_size_bytes",
        ],
        tier="metrics",
        row=SlotRetainingWalSample,
    )
    out = []
    for row in rows:
        retained = row["retained_wal_bytes"] or 0
        if retained < ctx.params.max_retained_bytes:
            continue
        inactive = not row["active"]
        unreserved = row["wal_status"] == "unreserved"
        out.append(
            Observation(
                subject=row["slot_name"],
                level=Level.ALARM if inactive or unreserved else Level.SUGGESTION,
                title=f"Slot {row['slot_name']} is retaining {human_bytes(retained)} of WAL",
                summary=("Slot is inactive - nothing is consuming it. " if inactive else "")
                + f"WAL status: {row['wal_status'] or 'unknown'}.",
                facts={
                    "slot_name": row["slot_name"],
                    "slot_type": row["slot_type"],
                    "database": row["database"],
                    "active": row["active"],
                    "wal_status": row["wal_status"],
                    "retained_wal_bytes": retained,
                    "safe_wal_size_bytes": row["safe_wal_size_bytes"],
                },
                subject_ref=page_ref("replication"),
                remediation=[
                    prose(
                        "An abandoned slot is the single most common cause of a full WAL volume. "
                        "If the consumer is coming back, leave the slot alone and fix the "
                        "consumer; drop the slot only if the consumer is gone for good."
                        if inactive
                        else "The slot's consumer is connected but behind. Find out why it is "
                        "not keeping up (network, disk, or a stuck apply) rather than touching "
                        "the slot."
                    ),
                    sql(
                        "SELECT slot_name, active, wal_status,\n"
                        "       pg_size_pretty(\n"
                        "         pg_wal_lsn_diff(pg_current_wal_lsn(), restart_lsn))\n"
                        "FROM pg_replication_slots;",
                        caption="See what every slot is holding",
                    ),
                    *(
                        [
                            sql(
                                "SELECT pg_drop_replication_slot("
                                f"{quote_literal(row['slot_name'])});",
                                caption="Only once you are sure the consumer is gone for good",
                                caution="Irreversible: the consumer can never resume from this "
                                "slot. A standby must be rebuilt from a fresh base backup, and a "
                                "logical subscriber re-created and resynced.",
                            )
                        ]
                        if inactive
                        else []
                    ),
                ],
            )
        )
    return out


@rule(
    params=NoParams,
    key="replication.slot_lost",
    inputs=("replication_slots",),
    title="Replication slot is unusable",
    description="PostgreSQL marked the slot lost. Its consumer cannot resume using this slot.",
    level=Level.ALARM,
    category="replication",
    cadence_seconds=600,
)
def slot_lost(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Flag slots PostgreSQL reports as lost."""
    rows = latest_rows(
        ctx,
        "collection_replicationslotsample",
        source="replication_slots",
        key_cols=["slot_name"],
        value_cols=[
            "slot_type",
            "database",
            "active",
            "wal_status",
            "conflicting",
            "invalidation_reason",
        ],
        tier="metrics",
        row=SlotLostSample,
    )
    smap = settings_map(ctx)
    keep_size_steps = _wal_keep_size_steps(smap)
    out = []
    for row in rows:
        if (row["wal_status"] or "").lower() != "lost" and not row["invalidation_reason"]:
            continue
        out.append(
            Observation(
                subject=row["slot_name"],
                title=f"Slot {row['slot_name']} is unusable",
                summary=f"Slot invalidation cause was {row['invalidation_reason'] or 'WAL loss'}. "
                "Replication from this slot cannot resume.",
                facts={
                    "slot_name": row["slot_name"],
                    "slot_type": row["slot_type"],
                    "database": row["database"],
                    "active": row["active"],
                    "wal_status": row["wal_status"],
                    "invalidation_reason": row["invalidation_reason"],
                },
                subject_ref=page_ref("replication"),
                remediation=[
                    prose(
                        "Confirm the invalidation cause and the affected consumer before planning "
                        "its resynchronization. On PostgreSQL 17 and later, inspect "
                        "pg_replication_slots.invalidation_reason."
                    ),
                    sql(
                        f"SELECT pg_drop_replication_slot({quote_literal(row['slot_name'])});",
                        caption="Drop the dead slot",
                        caution="Irreversible. The consumer already cannot resume from this "
                        "slot, but anything still configured to use it will fail until it is "
                        "rebuilt with a new one.",
                    ),
                    *(
                        keep_size_steps
                        if row["invalidation_reason"] in ("", "wal_removed")
                        and not row["conflicting"]
                        else []
                    ),
                ],
            )
        )
    return out


_WAL_DISK_CAUTION = (
    "Slots may then retain this much WAL each, and it all lives on the WAL volume. Make sure "
    "that volume has room for it."
)


def _wal_keep_size_steps(smap: SettingsMap) -> list[dict[str, str]]:
    """Build WAL retention guidance from the measured setting."""
    if setting_num(smap, "max_slot_wal_keep_size") == -1:
        return [
            prose(
                "max_slot_wal_keep_size is unlimited (-1), so that limit did not remove the WAL "
                "and there is nothing to raise. On Postgres 17 and later, the invalidation_reason "
                "column of pg_replication_slots shows why the slot was invalidated."
            )
        ]
    return [
        prose(
            "When max_slot_wal_keep_size is set, it caps how much WAL a slot may hold back; a "
            "larger cap gives a slow consumer more time before its slot is invalidated."
        ),
        *raised_setting_steps(
            smap,
            "max_slot_wal_keep_size",
            None,
            "ALTER SYSTEM SET max_slot_wal_keep_size = {value};\nSELECT pg_reload_conf();",
            caption="Give slots more headroom next time",
            caution=_WAL_DISK_CAUTION,
            unknown_note="If Step 1 printed -1 the size is already unlimited; leave it alone.",
            at_maximum_note="Set it to -1 (unlimited) only if the WAL volume can hold whatever "
            "a stalled slot retains.",
        ),
    ]


class ArchiverParams(BaseModel):
    max_failures: int = Field(default=1, ge=1, title="Failures in window")
    window_minutes: int = Field(default=60, ge=15, le=1440, title="Window")


@rule(
    key="replication.archiver_failing",
    inputs=("archiver",),
    title="Recent WAL archive failures",
    description="The archiver recorded failures during the observation window.",
    level=Level.ALARM,
    category="replication",
    cadence_seconds=600,
    params=ArchiverParams,
    open_after=2,
)
def archiver_failing(ctx: RuleContext[ArchiverParams]) -> Iterable[Observation]:
    """Compare the latest successful archive time with the latest observed failure."""
    rows = counter_totals(
        ctx,
        "collection_archiversample",
        group_by=[],
        counters=[("failed_count", "bigint")],
        window_minutes=ctx.params.window_minutes,
        stats_reset_col="stats_reset",
        row=ArchiverFailingTotals,
    )
    if not rows or (rows[0]["failed_count"] or 0) < ctx.params.max_failures:
        return []
    failures = rows[0]["failed_count"]
    latest = latest_row(
        ctx,
        "collection_archiversample",
        value_cols=["last_failed_wal", "last_failed_time", "last_archived_time"],
        tier="metrics",
        row=ArchiverFailingSample,
    )
    summary = f"{failures} archive failures in the last {ctx.params.window_minutes} minutes."
    if latest and (failed := latest["last_failed_time"]):
        archived = latest["last_archived_time"]
        if archived and archived > failed:
            summary += " A later archive succeeded."
        elif archived is None or failed > archived:
            summary += " The latest recorded attempt failed."
    return [
        Observation(
            subject="archiver",
            title="Recent WAL archive failures",
            summary=summary,
            facts={
                "failures": failures,
                "last_failed_wal": latest["last_failed_wal"] if latest else None,
                "window_minutes": ctx.params.window_minutes,
            },
            subject_ref=page_ref("replication"),
            remediation=[
                prose(
                    "Check the archive logs and destination capacity. Repeated failures can delay "
                    "archival and cause WAL to accumulate on the primary."
                ),
                sql("SELECT * FROM pg_stat_archiver;\nSHOW archive_command;"),
            ],
        )
    ]


class LogicalSpillParams(BaseModel):
    max_spill_bytes: int = Field(default=512 * 1024**2, ge=1024**2, title="Spilled bytes")
    window_minutes: int = Field(default=180, ge=30, le=1440, title="Window")


@rule(
    key="replication.logical_spill",
    inputs=("logical_decoding",),
    title="Logical decoding spilling to disk",
    description="Logical replication is spilling transactions to disk because "
    "they exceed logical_decoding_work_mem.",
    level=Level.SUGGESTION,
    category="replication",
    cadence_seconds=1800,
    params=LogicalSpillParams,
    open_after=2,
    close_after=2,
)
def logical_spill(ctx: RuleContext[LogicalSpillParams]) -> Iterable[Observation]:
    """Measure spill activity separately for each logical decoding slot."""
    rows = counter_totals(
        ctx,
        "collection_logicaldecodingsample",
        group_by=["slot_name"],
        counters=[("spill_bytes", "bigint"), ("spill_count", "bigint")],
        window_minutes=ctx.params.window_minutes,
        stats_reset_col="stats_reset",
        row=LogicalSpillTotals,
    )
    smap = settings_map(ctx)
    out = []
    for row in rows:
        spilled = row["spill_bytes"] or 0
        if spilled < ctx.params.max_spill_bytes:
            continue
        out.append(
            Observation(
                subject=row["slot_name"],
                title=f"Slot {row['slot_name']} spilled {human_bytes(spilled)} to disk",
                summary=f"{row['spill_count']} spill events over the last "
                f"{ctx.params.window_minutes} minutes.",
                facts={
                    "slot_name": row["slot_name"],
                    "spill_bytes": spilled,
                    "spill_count": row["spill_count"],
                },
                subject_ref=page_ref("replication"),
                remediation=[
                    prose(
                        "Large transactions are exceeding the decoding memory budget. Batching "
                        "writes into smaller transactions helps more than raising the limit, but "
                        "the limit buys room in the meantime."
                    ),
                    *raised_setting_steps(
                        smap,
                        "logical_decoding_work_mem",
                        "256MB",
                        "ALTER SYSTEM SET logical_decoding_work_mem = {value};\n"
                        "SELECT pg_reload_conf();",
                        caution="Each walsender decoding a logical slot may use up to this much "
                        "memory.",
                        at_maximum_note="Splitting the large transactions is the only fix left.",
                    ),
                ],
            )
        )
    return out
