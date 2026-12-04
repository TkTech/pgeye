from __future__ import annotations

import datetime as dt
import re
from typing import NotRequired, TypedDict, cast
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import connection
from django.http import HttpRequest

from apps.api.sql import fetch_models, fetch_rows
from apps.ingest.models import CollectorRead

from ..models import ServerSettingsSnapshot
from ._common import (
    BUCKET_GRID_CTE,
    METRICS_SERIES_SEED,
    UNTIL_WHERE,
    cumulative_delta_cte,
    freshness_horizon,
    latest_ceiling,
    resolve_as_of,
    resolve_bucket_seconds,
    resolve_target,
    resolve_window,
    router,
    server_setting,
)
from .schemas import (
    ArchiverOut,
    ArchiverSeriesOut,
    ArchiverSeriesPoint,
    LogicalDecodingOut,
    LogicalDecodingRow,
    PublicationRow,
    PublicationsOut,
    PublicationTableEntry,
    ReplicationOut,
    ReplicationRow,
    ReplicationSeries,
    ReplicationSeriesOut,
    ReplicationSeriesPoint,
    ReplicationSlotRow,
    ReplicationSlotSeries,
    ReplicationSlotSeriesPoint,
    ReplicationSlotsOut,
    ReplicationSlotsSeriesOut,
    SyncQuorum,
    SyncStateChangesOut,
    SyncStateTransition,
    WalStatusChangesOut,
    WalStatusTransition,
)


class ReplicaSnapshot(TypedDict):
    pid: int
    usename: str
    application_name: str
    client_addr: str
    state: str
    sync_state: str
    write_lag_bytes: int
    flush_lag_bytes: int
    replay_lag_bytes: int
    write_lag_ms: float
    flush_lag_ms: float
    replay_lag_ms: float
    sampled_at: dt.datetime
    logical_sender: bool | None
    slot_name: str
    in_quorum: NotRequired[bool]


class StandbyPolicy(TypedDict):
    raw: str
    mode: str
    required: int
    names: list[str]
    is_wildcard: bool


def replication_snapshot(
    target_id: str | UUID, as_of: dt.datetime, *, live: bool
) -> list[ReplicaSnapshot]:
    """Read replica state at the requested snapshot time."""
    return fetch_rows(
        """
            SELECT
                pid, usename, application_name, client_addr,
                state, sync_state, logical_sender, slot_name,
                write_lag_bytes, flush_lag_bytes, replay_lag_bytes,
                write_lag_ms, flush_lag_ms, replay_lag_ms,
                sampled_at
            FROM collection_replicationsample
            WHERE target_id = %(target)s AND sampled_at >= %(since)s AND sampled_at = GREATEST(
                (SELECT MAX(sampled_at) FROM collection_replicationsample
                 WHERE target_id = %(target)s AND sampled_at BETWEEN %(since)s AND %(until)s),
                (SELECT sampled_at FROM ingest_collectorread WHERE target_id = %(target)s
                 AND source = 'replication' AND database = '' AND sampled_at <= %(until)s)
            )
            ORDER BY pid
            """,
        {
            "target": target_id,
            "since": freshness_horizon("metrics", as_of),
            "until": latest_ceiling(as_of) if live else as_of,
        },
        ReplicaSnapshot,
    )


_SYNC_POLICY = re.compile(r"(?:(FIRST|ANY)\s+)?(\d+)\s*\((.*)\)", re.I | re.S)
_SYNC_NAME = re.compile(r'\s*("(?:[^"]|"")*"|[\w$]+|\*)\s*([,]|$)')


def parse_sync_standby(raw: str) -> StandbyPolicy:
    """Parse the synchronous standby policy and retain the raw text for unsupported forms."""
    value = (raw or "").strip()
    result: StandbyPolicy = {
        "raw": value,
        "mode": "off" if not value else "unparsed",
        "required": 0,
        "names": [],
        "is_wildcard": False,
    }
    if not value:
        return result
    group = _SYNC_POLICY.fullmatch(value)
    items = group[3] if group else value
    names = []
    wildcard = False
    pos = 0
    while pos < len(items):
        match = _SYNC_NAME.match(items, pos)
        if not match:
            return result
        token, comma = match.groups()
        if token == "*":
            wildcard = True
        else:
            names.append(token[1:-1].replace('""', '"') if token.startswith('"') else token)
        pos = match.end()
        if comma and pos == len(items):
            return result
    required = int(group[2]) if group else 1
    if required > 0 and (names or wildcard):
        result.update(
            mode=(group[1] or "first").lower() if group else "first",
            required=required,
            names=names,
            is_wildcard=wildcard,
        )
    return result


def sync_policy_lists(names: list[str], is_wildcard: bool, application_name: str | None) -> bool:
    """Whether the policy names this standby. Postgres compares case-insensitively."""
    if is_wildcard:
        return True
    app = (application_name or "").lower()
    return any(name.lower() == app for name in names)


def sync_policy_applies(server_info: dict[str, object] | None) -> bool:
    """Whether synchronous_standby_names governs commits on this server.

    Standbys often carry the primary's policy for failover parity, but it only
    takes effect once promoted.
    """
    return (server_info or {}).get("primary_or_replica") != "replica"


def _sync_quorum_for(
    target_id: str, server_info: dict[str, object] | None, replicas: list[ReplicaSnapshot]
) -> SyncQuorum | None:
    """Resolve the quorum policy when settings cover the requested time."""
    if not ServerSettingsSnapshot.objects.filter(
        target_id=target_id, sampled_at__gte=freshness_horizon("full")
    ).exists():
        return None
    raw = server_setting(target_id, "synchronous_standby_names")
    if raw is None:
        return None
    parsed = parse_sync_standby(raw)
    if parsed["mode"] == "off":
        return SyncQuorum(
            raw="",
            mode="off",
            required=0,
            names=[],
            is_wildcard=False,
            syncing=0,
            met=True,
            applies=True,
        )
    if not sync_policy_applies(server_info):
        return SyncQuorum(
            raw=parsed["raw"],
            mode=parsed["mode"],
            required=parsed["required"],
            names=parsed["names"],
            is_wildcard=parsed["is_wildcard"],
            syncing=0,
            met=True,
            applies=False,
        )
    if (
        parsed["mode"] == "unparsed"
        or (server_info or {}).get("all_session_stats_visible") is False
    ):
        return None
    if (
        not replicas
        and not CollectorRead.objects.filter(
            target_id=target_id,
            source="replication",
            database="",
            sampled_at__gte=freshness_horizon("metrics"),
        ).exists()
    ):
        return None
    syncing = 0
    for r in replicas:
        in_list = sync_policy_lists(
            parsed["names"], parsed["is_wildcard"], r.get("application_name")
        )
        is_sync = r.get("sync_state") in ("sync", "quorum")
        if in_list and is_sync:
            syncing += 1
    return SyncQuorum(
        raw=parsed["raw"],
        mode=parsed["mode"],
        required=parsed["required"],
        names=parsed["names"],
        is_wildcard=parsed["is_wildcard"],
        syncing=syncing,
        met=syncing >= parsed["required"],
        applies=True,
    )


def _annotate_in_quorum(replicas: list[ReplicaSnapshot], quorum: SyncQuorum) -> None:
    """Mark replicas that match the synchronous standby policy."""
    for r in replicas:
        r["in_quorum"] = quorum.applies and sync_policy_lists(
            quorum.names, quorum.is_wildcard, r.get("application_name")
        )


@router.get("/{target_id}/replication", response=ReplicationOut, operation_id="replication")
async def replication(
    request: HttpRequest, target_id: UUID, until: dt.datetime | None = None
) -> ReplicationOut:
    """Return the replica snapshot. Quorum information is available only for live requests."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, 1, until)
    tid = str(target.id)
    rows = await sync_to_async(replication_snapshot)(tid, window.until, live=window.live)
    quorum = None
    if window.live:
        quorum = await sync_to_async(_sync_quorum_for)(tid, target.server_info, rows)
        if quorum is not None:
            _annotate_in_quorum(rows, quorum)
    return ReplicationOut(
        items=[ReplicationRow(**r) for r in rows],
        sync_quorum=quorum,
    )


class ReplicaBucket(TypedDict):
    pid: int
    application_name: str
    client_addr: str
    bucket: dt.datetime
    replay_lag_bytes: int | None
    replay_lag_ms: float | None
    flush_lag_bytes: int | None
    flush_lag_ms: float | None
    write_lag_bytes: int | None
    write_lag_ms: float | None


def _replication_series(
    target_id: str, since_dt: dt.datetime, until_dt: dt.datetime, bs: int
) -> list[ReplicaBucket]:
    """Bucketed per-replica lag. MAX inside the bucket because lag is a
    point-in-time value, not a counter, and the operationally useful
    signal is the peak in the bucket (same approach as the slot
    retention chart and the backend-state chart)."""
    return fetch_rows(
        f"""
            WITH {BUCKET_GRID_CTE},
            agg AS (
                SELECT
                    date_bin(make_interval(secs => %(bs)s), sampled_at, 'epoch') AS bucket,
                    pid,
                    MAX(write_lag_bytes)::bigint        AS write_lag_bytes,
                    MAX(flush_lag_bytes)::bigint        AS flush_lag_bytes,
                    MAX(replay_lag_bytes)::bigint       AS replay_lag_bytes,
                    MAX(write_lag_ms)::float8           AS write_lag_ms,
                    MAX(flush_lag_ms)::float8           AS flush_lag_ms,
                    MAX(replay_lag_ms)::float8          AS replay_lag_ms
                FROM collection_replicationsample
                WHERE target_id = %(target)s
                  AND sampled_at >= %(since)s AND sampled_at < %(until)s
                GROUP BY bucket, pid
            ),
            replicas AS (
                SELECT DISTINCT ON (pid)
                    pid, application_name, client_addr
                FROM collection_replicationsample
                WHERE target_id = %(target)s
                  AND sampled_at >= %(since)s AND sampled_at < %(until)s
                ORDER BY pid, sampled_at DESC
            )
            SELECT r.pid, r.application_name, r.client_addr,
                   g.bucket,
                   a.write_lag_bytes, a.flush_lag_bytes, a.replay_lag_bytes,
                   a.write_lag_ms, a.flush_lag_ms, a.replay_lag_ms
            FROM replicas r
            CROSS JOIN grid g
            LEFT JOIN agg a ON a.pid = r.pid AND a.bucket = g.bucket
            ORDER BY r.pid, g.bucket
            """,
        {"bs": bs, "target": target_id, "since": since_dt, "until": until_dt},
        ReplicaBucket,
    )


@router.get(
    "/{target_id}/replication/series",
    response=ReplicationSeriesOut,
    operation_id="replication_series",
)
async def replication_series(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 60 * 24,
    until: dt.datetime | None = None,
    bucket_seconds: int | None = None,
) -> ReplicationSeriesOut:
    """Return replica lag over the effective history window."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    bs = resolve_bucket_seconds(bucket_seconds, minutes=window.minutes, tier="metrics")
    rows = await sync_to_async(_replication_series)(str(target.id), window.since, window.until, bs)

    by_pid: dict[int, ReplicationSeries] = {}
    for r in rows:
        pid = r["pid"]
        entry = by_pid.get(pid)
        if entry is None:
            entry = ReplicationSeries(
                pid=pid,
                application_name=r["application_name"] or "",
                client_addr=r["client_addr"] or "",
                points=[],
            )
            by_pid[pid] = entry
        entry.points.append(
            ReplicationSeriesPoint(
                bucket=r["bucket"],
                write_lag_bytes=r["write_lag_bytes"],
                flush_lag_bytes=r["flush_lag_bytes"],
                replay_lag_bytes=r["replay_lag_bytes"],
                write_lag_ms=r["write_lag_ms"],
                flush_lag_ms=r["flush_lag_ms"],
                replay_lag_ms=r["replay_lag_ms"],
            )
        )

    items = list(by_pid.values())
    return ReplicationSeriesOut(since=window.since, bucket_seconds=bs, items=items)


def _sync_state_changes(
    target_id: str, since_dt: dt.datetime, until_dt: dt.datetime
) -> list[SyncStateTransition]:
    """Walk every replication sample in the window per pid, ordered by
    time, and emit a row each time sync_state differs from the previous
    sample. The first observation in the window is emitted with an empty
    from_state so the operator can see the starting value as well."""
    return fetch_models(
        """
            WITH s AS (
                SELECT
                    pid, application_name, client_addr,
                    sync_state, sampled_at,
                    LAG(sync_state) OVER (PARTITION BY pid ORDER BY sampled_at) AS prev_state
                FROM collection_replicationsample
                WHERE target_id = %s AND sampled_at >= %s AND sampled_at < %s
            )
            SELECT pid, application_name, client_addr,
                   sampled_at AS at, COALESCE(prev_state, '') AS from_state,
                   sync_state AS to_state
            FROM s
            WHERE prev_state IS DISTINCT FROM sync_state
            ORDER BY sampled_at DESC, pid
            """,
        [target_id, since_dt, until_dt],
        SyncStateTransition,
    )


@router.get(
    "/{target_id}/replication/sync-state-changes",
    response=SyncStateChangesOut,
    operation_id="replication_sync_state_changes",
)
async def replication_sync_state_changes(
    request: HttpRequest, target_id: UUID, minutes: int = 60 * 24, until: dt.datetime | None = None
) -> SyncStateChangesOut:
    """List observed replica synchronization state transitions."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    rows = await sync_to_async(_sync_state_changes)(str(target.id), window.since, window.until)
    return SyncStateChangesOut(since=window.since, items=rows)


def _wal_status_changes(
    target_id: str, since_dt: dt.datetime, until_dt: dt.datetime
) -> list[WalStatusTransition]:
    """Per-slot wal_status transitions in the window. Same shape as the
    sync_state version; the first observation per slot is emitted with an
    empty from_status."""
    return fetch_models(
        """
            WITH s AS (
                SELECT
                    slot_name, slot_type, database,
                    wal_status, sampled_at,
                    LAG(wal_status) OVER (PARTITION BY slot_name ORDER BY sampled_at) AS prev_status
                FROM collection_replicationslotsample
                WHERE target_id = %s AND sampled_at >= %s AND sampled_at < %s
            )
            SELECT slot_name, slot_type, database,
                   sampled_at AS at, COALESCE(prev_status, '') AS from_status,
                   wal_status AS to_status
            FROM s
            WHERE prev_status IS DISTINCT FROM wal_status
            ORDER BY sampled_at DESC, slot_name
            """,
        [target_id, since_dt, until_dt],
        WalStatusTransition,
    )


@router.get(
    "/{target_id}/replication-slots/wal-status-changes",
    response=WalStatusChangesOut,
    operation_id="replication_slots_wal_status_changes",
)
async def replication_slots_wal_status_changes(
    request: HttpRequest, target_id: UUID, minutes: int = 60 * 24, until: dt.datetime | None = None
) -> WalStatusChangesOut:
    """List changes in WAL status for each replication slot."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    rows = await sync_to_async(_wal_status_changes)(str(target.id), window.since, window.until)
    return WalStatusChangesOut(since=window.since, items=rows)


_LOGICAL_DECODING_COUNTERS = [
    ("spill_txns", "bigint"),
    ("spill_count", "bigint"),
    ("spill_bytes", "bigint"),
    ("stream_txns", "bigint"),
    ("stream_count", "bigint"),
    ("stream_bytes", "bigint"),
    ("total_txns", "bigint"),
    ("total_bytes", "bigint"),
]


class SlotCounters(TypedDict):
    slot_name: str
    sampled_at: dt.datetime
    spill_bytes: int
    spill_txns: int
    spill_count: int
    stream_bytes: int
    stream_txns: int
    stream_count: int
    total_bytes: int
    total_txns: int


def _logical_decoding(
    target_id: str, since_dt: dt.datetime, until_dt: dt.datetime
) -> list[SlotCounters]:
    """Sum the per-slot deltas from successive cumulative samples in the
    window. Counter resets (stats_reset, server restart) are detected by
    the helper - a counter going backwards splits the series and the
    pre-reset segment is dropped."""
    cte = cumulative_delta_cte(
        name="diffs",
        table="collection_logicaldecodingsample",
        natural_key=["slot_name"],
        counters=_LOGICAL_DECODING_COUNTERS,
        reset_counter="total_bytes",
        stats_reset_col="stats_reset",
        extra_where=UNTIL_WHERE,
    )
    sums = ",\n                   ".join(
        f"COALESCE(SUM({c}), 0)::{cast} AS {c}" for c, cast in _LOGICAL_DECODING_COUNTERS
    )
    sql = f"""
            WITH {cte},
            latest AS (
                SELECT DISTINCT ON (slot_name)
                    slot_name, sampled_at
                FROM collection_logicaldecodingsample
                WHERE target_id = %(target_id)s
                  AND sampled_at >= %(since)s AND sampled_at < %(until)s
                ORDER BY slot_name, sampled_at DESC
            )
            SELECT d.slot_name, l.sampled_at,
                   {sums}
            FROM diffs d JOIN latest l USING (slot_name)
            GROUP BY d.slot_name, l.sampled_at
            ORDER BY SUM(total_bytes) DESC NULLS LAST, d.slot_name
            """
    return fetch_rows(
        sql, {"target_id": target_id, "since": since_dt, "until": until_dt}, SlotCounters
    )


@router.get(
    "/{target_id}/logical-decoding",
    response=LogicalDecodingOut,
    operation_id="logical_decoding",
)
async def logical_decoding(
    request: HttpRequest, target_id: UUID, minutes: int = 60 * 24, until: dt.datetime | None = None
) -> LogicalDecodingOut:
    """Summarize logical decoding counters for each slot over the window."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    rows = await sync_to_async(_logical_decoding)(str(target.id), window.since, window.until)
    items: list[LogicalDecodingRow] = []
    for r in rows:
        total = r["total_bytes"] or 0
        ratio = (r["spill_bytes"] / total) if total > 0 else None
        items.append(
            LogicalDecodingRow(
                slot_name=r["slot_name"],
                spill_bytes=r["spill_bytes"],
                spill_txns=r["spill_txns"],
                spill_count=r["spill_count"],
                stream_bytes=r["stream_bytes"],
                stream_txns=r["stream_txns"],
                stream_count=r["stream_count"],
                total_bytes=total,
                total_txns=r["total_txns"],
                spill_ratio=ratio,
                sampled_at=r["sampled_at"],
            )
        )
    return LogicalDecodingOut(since=window.since, items=items)


def _replication_slots(target_id: str, as_of: dt.datetime) -> list[ReplicationSlotRow]:
    """Read the latest visible slot samples for the requested time."""
    return fetch_models(
        """
            SELECT DISTINCT ON (slot_name)
                slot_name, slot_type, database, active, wal_status,
                retained_wal_bytes, safe_wal_size_bytes,
                restart_lsn, confirmed_flush_lsn, sampled_at,
                conflicting, failover
            FROM collection_replicationslotsample
            WHERE target_id = %s AND sampled_at >= %s AND sampled_at <= %s
            ORDER BY slot_name, sampled_at DESC
            """,
        [target_id, freshness_horizon("metrics", as_of), latest_ceiling(as_of)],
        ReplicationSlotRow,
    )


@router.get(
    "/{target_id}/replication-slots",
    response=ReplicationSlotsOut,
    operation_id="replication_slots",
)
async def replication_slots(
    request: HttpRequest, target_id: UUID, until: dt.datetime | None = None
) -> ReplicationSlotsOut:
    """Return the slots visible at the selected snapshot."""
    target = await resolve_target(request, target_id)
    as_of = resolve_as_of(request, until)
    rows = await sync_to_async(_replication_slots)(str(target.id), as_of)
    return ReplicationSlotsOut(items=rows)


class SlotBucket(TypedDict):
    slot_name: str
    slot_type: str
    database: str
    bucket: dt.datetime
    retained_wal_bytes: int | None
    safe_wal_size_bytes: int | None


def _replication_slots_series(
    target_id: str, since_dt: dt.datetime, until_dt: dt.datetime, bs: int
) -> list[SlotBucket]:
    """Return peak retained and safe WAL bytes for each slot and bucket, including empty
    buckets for slots seen elsewhere in the window.
    """
    return fetch_rows(
        f"""
            WITH {BUCKET_GRID_CTE},
            agg AS (
                SELECT
                    date_bin(make_interval(secs => %(bs)s), sampled_at, 'epoch') AS bucket,
                    slot_name,
                    MAX(retained_wal_bytes)::bigint  AS retained_wal_bytes,
                    MAX(safe_wal_size_bytes)::bigint AS safe_wal_size_bytes
                FROM collection_replicationslotsample
                WHERE target_id = %(target)s
                  AND sampled_at >= %(since)s AND sampled_at < %(until)s
                GROUP BY bucket, slot_name
            ),
            slots AS (
                SELECT DISTINCT ON (slot_name)
                    slot_name, slot_type, database
                FROM collection_replicationslotsample
                WHERE target_id = %(target)s
                  AND sampled_at >= %(since)s AND sampled_at < %(until)s
                ORDER BY slot_name, sampled_at DESC
            )
            SELECT s.slot_name, s.slot_type, s.database,
                   g.bucket,
                   a.retained_wal_bytes, a.safe_wal_size_bytes
            FROM slots s
            CROSS JOIN grid g
            LEFT JOIN agg a
              ON a.slot_name = s.slot_name AND a.bucket = g.bucket
            ORDER BY s.slot_name, g.bucket
            """,
        {"bs": bs, "target": target_id, "since": since_dt, "until": until_dt},
        SlotBucket,
    )


@router.get(
    "/{target_id}/replication-slots/series",
    response=ReplicationSlotsSeriesOut,
    operation_id="replication_slots_series",
)
async def replication_slots_series(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 60 * 24,
    until: dt.datetime | None = None,
    bucket_seconds: int | None = None,
) -> ReplicationSlotsSeriesOut:
    """Return retained WAL by slot across the requested time buckets."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    bs = resolve_bucket_seconds(bucket_seconds, minutes=window.minutes, tier="metrics")
    rows = await sync_to_async(_replication_slots_series)(
        str(target.id), window.since, window.until, bs
    )

    by_slot: dict[str, ReplicationSlotSeries] = {}
    for r in rows:
        name = r["slot_name"]
        entry = by_slot.get(name)
        if entry is None:
            entry = ReplicationSlotSeries(
                slot_name=name,
                slot_type=r["slot_type"] or "",
                database=r["database"] or "",
                points=[],
            )
            by_slot[name] = entry
        entry.points.append(
            ReplicationSlotSeriesPoint(
                bucket=r["bucket"],
                retained_wal_bytes=r["retained_wal_bytes"],
                safe_wal_size_bytes=r["safe_wal_size_bytes"],
            )
        )

    items = list(by_slot.values())
    return ReplicationSlotsSeriesOut(since=window.since, bucket_seconds=bs, items=items)


class ArchiveState(TypedDict):
    sampled_at: dt.datetime
    archived_count: int
    failed_count: int
    last_archived_wal: str
    last_archived_time: dt.datetime | None
    last_failed_wal: str
    last_failed_time: dt.datetime | None
    stats_reset: dt.datetime | None


def _archiver(target_id: str, as_of: dt.datetime) -> ArchiveState | None:
    """Read the archive counters available at the snapshot time."""
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT sampled_at, archived_count, failed_count,
                   last_archived_wal, last_archived_time,
                   last_failed_wal, last_failed_time, stats_reset
            FROM collection_archiversample
            WHERE target_id = %s AND sampled_at <= %s
            ORDER BY sampled_at DESC LIMIT 1
            """,
            [target_id, latest_ceiling(as_of)],
        )
        row = cur.fetchone()
        if not row:
            return None
        cols = [c[0] for c in cur.description]
        return cast(ArchiveState, dict(zip(cols, row, strict=True)))


@router.get(
    "/{target_id}/archiver",
    response=ArchiverOut,
    operation_id="archiver",
)
async def archiver(
    request: HttpRequest, target_id: UUID, until: dt.datetime | None = None
) -> ArchiverOut:
    """Return the WAL archiver's latest state within the selected window."""
    target = await resolve_target(request, target_id)
    as_of = resolve_as_of(request, until)
    row = await sync_to_async(_archiver)(str(target.id), as_of)
    if row is None:
        return ArchiverOut(
            sampled_at=None,
            archived_count=0,
            failed_count=0,
            last_archived_wal="",
            last_archived_time=None,
            last_failed_wal="",
            last_failed_time=None,
            stats_reset=None,
            failing=False,
        )
    failing = bool(
        row["last_failed_time"]
        and (
            row["last_archived_time"] is None or row["last_failed_time"] > row["last_archived_time"]
        )
    )
    return ArchiverOut(
        sampled_at=row["sampled_at"],
        archived_count=row["archived_count"] or 0,
        failed_count=row["failed_count"] or 0,
        last_archived_wal=row["last_archived_wal"] or "",
        last_archived_time=row["last_archived_time"],
        last_failed_wal=row["last_failed_wal"] or "",
        last_failed_time=row["last_failed_time"],
        stats_reset=row["stats_reset"],
        failing=failing,
    )


_ARCHIVER_COUNTERS = [
    ("archived_count", "bigint"),
    ("failed_count", "bigint"),
]


def _archiver_series(
    target_id: str, since_dt: dt.datetime, until_dt: dt.datetime, bs: int
) -> list[ArchiverSeriesPoint]:
    """Per-bucket archiver-event counts. cumulative_delta_cte handles
    counter reset detection (a pg_stat_reset() blowing both counters
    back to 0 won't show as a huge negative; the next sample's value is
    treated as the start of a new partition)."""
    cte = cumulative_delta_cte(
        name="diffs",
        table="collection_archiversample",
        natural_key=["target_id"],
        counters=_ARCHIVER_COUNTERS,
        reset_counter="archived_count",
        extra_where=UNTIL_WHERE,
        seed_lookback_seconds=METRICS_SERIES_SEED,
    )
    return fetch_models(
        f"""
            WITH {cte},
{BUCKET_GRID_CTE},
            agg AS (
                SELECT
                    date_bin(make_interval(secs => %(bs)s), sampled_at, 'epoch') AS bucket,
                    SUM(archived_count)::bigint           AS archived,
                    SUM(failed_count)::bigint             AS failed
                FROM diffs
                GROUP BY bucket
            )
            SELECT g.bucket, a.archived, a.failed
            FROM grid g LEFT JOIN agg a USING (bucket)
            ORDER BY g.bucket
            """,
        {"bs": bs, "target_id": target_id, "since": since_dt, "until": until_dt},
        ArchiverSeriesPoint,
    )


@router.get(
    "/{target_id}/archiver/series",
    response=ArchiverSeriesOut,
    operation_id="archiver_series",
)
async def archiver_series(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 60 * 24,
    until: dt.datetime | None = None,
    bucket_seconds: int | None = None,
) -> ArchiverSeriesOut:
    """Return archive successes and failures across time buckets."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    bs = resolve_bucket_seconds(bucket_seconds, minutes=window.minutes, tier="metrics")
    rows = await sync_to_async(_archiver_series)(str(target.id), window.since, window.until, bs)
    return ArchiverSeriesOut(since=window.since, bucket_seconds=bs, points=rows)


def _publications(target_id: str) -> list[PublicationRow]:
    """Read publication definitions and their member relations."""
    from ..models import PublicationSnapshot

    snapshots = PublicationSnapshot.objects.filter(target_id=target_id).order_by(
        "database", "pubname"
    )
    return [
        PublicationRow.model_construct(
            database=snapshot.database,
            pubname=snapshot.pubname,
            pubowner=snapshot.pubowner,
            puballtables=snapshot.puballtables,
            pubinsert=snapshot.pubinsert,
            pubupdate=snapshot.pubupdate,
            pubdelete=snapshot.pubdelete,
            pubtruncate=snapshot.pubtruncate,
            pubviaroot=snapshot.pubviaroot,
            tables=[PublicationTableEntry.model_construct(**table) for table in snapshot.tables],
            sampled_at=snapshot.sampled_at,
        )
        for snapshot in snapshots
    ]


@router.get(
    "/{target_id}/publications",
    response=PublicationsOut,
    operation_id="publications",
)
async def publications(request: HttpRequest, target_id: UUID) -> PublicationsOut:
    """Return the logical replication publications in the target's databases."""
    target = await resolve_target(request, target_id)
    rows = await sync_to_async(_publications)(str(target.id))
    return PublicationsOut(items=rows)
