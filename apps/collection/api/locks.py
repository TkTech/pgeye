"""Lock snapshots and the per-waiter blocking-chain walk."""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import TypedDict
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import connection
from django.http import HttpRequest

from apps.api.sql import fetch_rows
from apps.targets.models import Target

from ..models import LockSnapshot
from ._common import (
    Window,
    bucket_grid,
    resolve_as_of,
    resolve_bucket_seconds,
    resolve_target,
    resolve_window,
    router,
    statement_previews,
)
from .activity import backend_rows_at
from .schemas import (
    LockChain,
    LockChainNode,
    LockChainsOut,
    LockContentionOut,
    LockEntry,
    LockHistoryOut,
    LockHistoryPoint,
    LockSnapshotOut,
    LocksOut,
    LockWait,
)


class StoredLock(TypedDict, total=False):
    pid: int
    locktype: str
    database: str
    schema: str
    relation: str
    mode: str
    granted: bool
    wait_event_type: str
    wait_event: str
    blocking_pids: list[int]


class StoredSnapshot(TypedDict):
    sampled_at: dt.datetime
    entries: list[StoredLock]
    entries_truncated: int


def _locks(target_id: str, since_dt: dt.datetime, until_dt: dt.datetime) -> list[StoredSnapshot]:
    """Read the window's lock snapshots in reverse chronological order."""
    return fetch_rows(
        """SELECT sampled_at, entries, entries_truncated FROM collection_locksnapshot
           WHERE target_id = %(target)s AND sampled_at >= %(since)s AND sampled_at < %(until)s
           ORDER BY sampled_at DESC LIMIT 20""",
        {"target": target_id, "since": since_dt, "until": until_dt},
        StoredSnapshot,
    )


DEFAULT_RESPONSE_LOCK_ENTRIES = 50
MAX_RESPONSE_LOCK_ENTRIES = 200


def _lock_entry(e: StoredLock) -> LockEntry:
    return LockEntry(
        pid=e.get("pid", 0),
        locktype=e.get("locktype", ""),
        database=e.get("database", ""),
        schema_name=e.get("schema", ""),
        relation=e.get("relation", ""),
        mode=e.get("mode", ""),
        granted=e.get("granted", False),
        wait_event_type=e.get("wait_event_type", ""),
        wait_event=e.get("wait_event", ""),
        blocking_pids=list(e.get("blocking_pids", []) or []),
    )


@router.get("/{target_id}/locks", response=LocksOut, operation_id="locks")
async def locks(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 60,
    until: dt.datetime | None = None,
    entries_limit: int = DEFAULT_RESPONSE_LOCK_ENTRIES,
) -> LocksOut:
    """Limit the number of entries returned for each lock snapshot."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    cap = max(1, min(entries_limit, MAX_RESPONSE_LOCK_ENTRIES))
    rows = await sync_to_async(_locks)(str(target.id), window.since, window.until)
    snapshots: list[LockSnapshotOut] = []
    for r in rows:
        raw_entries = r["entries"] or []
        response_truncated = max(0, len(raw_entries) - cap)
        snapshots.append(
            LockSnapshotOut(
                sampled_at=r["sampled_at"],
                entries=[_lock_entry(e) for e in raw_entries[:cap]],
                entries_truncated=r["entries_truncated"] + response_truncated,
            )
        )
    return LocksOut(snapshots=snapshots)


def _lock_history(target_id: UUID, window: Window, bucket_seconds: int) -> list[LockHistoryPoint]:
    """Align lock samples to the time grid and preserve gaps in observations."""
    with connection.cursor() as cur:
        cur.execute(
            """
            SELECT date_bin(make_interval(secs => %s), a.sampled_at, 'epoch') AS bucket,
                   count(*), count(*) FILTER (WHERE waiters > 0),
                   max(a.sampled_at), (array_agg(waiters ORDER BY a.sampled_at DESC))[1],
                   max(waiters),
                   (array_agg(a.sampled_at ORDER BY waiters DESC, a.sampled_at DESC)
                       FILTER (WHERE waiters > 0))[1]
            FROM collection_activitysample a
            CROSS JOIN LATERAL (
                SELECT coalesce(sum((event->>'count')::int), 0) AS waiters
                FROM jsonb_array_elements(a.wait_events) event
                WHERE event->>'wait_event_type' = 'Lock'
            ) counts
            WHERE a.target_id = %s AND a.sampled_at >= %s AND a.sampled_at < %s
            GROUP BY bucket
            """,
            [bucket_seconds, target_id, window.since, window.until],
        )
        rows: list[tuple[dt.datetime, int, int, dt.datetime, int, int, dt.datetime | None]] = (
            cur.fetchall()
        )
        points = {
            bucket: LockHistoryPoint(
                bucket=bucket,
                samples=samples,
                contended_samples=contended,
                latest_at=latest_at,
                latest_waiters=latest,
                peak_waiters=peak,
                peak_at=peak_at,
            )
            for bucket, samples, contended, latest_at, latest, peak, peak_at in rows
        }
    return [
        points.get(bucket) or LockHistoryPoint(bucket=bucket)
        for bucket in bucket_grid(window, bucket_seconds)
    ]


@router.get("/{target_id}/locks/history", response=LockHistoryOut, operation_id="lock_history")
async def lock_history(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 60,
    until: dt.datetime | None = None,
    bucket_seconds: int | None = None,
) -> LockHistoryOut:
    """Return bucketed lock counts for the selected window."""
    target = await resolve_target(request, target_id)
    window = resolve_window(request, minutes, until)
    width = resolve_bucket_seconds(bucket_seconds, minutes=window.minutes, tier="activity")
    points = await sync_to_async(_lock_history)(target.id, window, width)
    return LockHistoryOut(bucket_seconds=width, points=points)


async def _latest_lock_snapshot(target: Target, window: Window) -> LockSnapshot | None:
    return await (
        LockSnapshot.objects.filter(
            target=target,
            sampled_at__gte=window.since,
            sampled_at__lt=window.until,
        )
        .order_by("-sampled_at")
        .afirst()
    )


@router.get(
    "/{target_id}/lock-contention", response=LockContentionOut, operation_id="lock_contention"
)
async def lock_contention(
    request: HttpRequest,
    target_id: UUID,
    minutes: int = 15,
    until: dt.datetime | None = None,
    sampled_at: dt.datetime | None = None,
) -> LockContentionOut:
    """Direct blockers at an exact sample, or the latest lock snapshot in the window."""
    target = await resolve_target(request, target_id)
    if sampled_at is None:
        snap = await _latest_lock_snapshot(target, resolve_window(request, minutes, until))
    else:
        instant = resolve_as_of(request, sampled_at)
        snap = await LockSnapshot.objects.filter(target=target, sampled_at=instant).afirst()
    if snap is None:
        return LockContentionOut(sampled_at=None, waiters=[], sessions=[], entries_truncated=0)

    held_modes: dict[tuple[int, tuple[str, str, str, str]], set[str]] = defaultdict(set)
    requests: dict[int, StoredLock] = {}
    blockers: dict[int, set[int]] = defaultdict(set)
    for entry in snap.entries or []:
        pid = entry.get("pid")
        if not pid:
            continue
        if entry.get("granted"):
            if entry.get("locktype") == "relation" and entry.get("relation") and entry.get("mode"):
                held_modes[pid, _lock_key(entry)].add(entry["mode"])
        elif entry.get("blocking_pids"):
            requests.setdefault(pid, entry)
            blockers[pid].update(entry["blocking_pids"])

    waiting = []
    for pid, entry in sorted(requests.items()):
        direct = sorted(blockers[pid] - {pid})
        if direct:
            waiter = _lock_entry(entry)
            waiter.blocking_pids = direct
            key = _lock_key(entry)
            waiting.append(
                LockWait(
                    **waiter.model_dump(),
                    blocker_held_modes={
                        b: sorted(held_modes[b, key]) for b in direct if (b, key) in held_modes
                    },
                )
            )
    pids = {pid for waiter in waiting for pid in (waiter.pid, *waiter.blocking_pids)}
    pids.discard(0)
    return LockContentionOut(
        sampled_at=snap.sampled_at,
        waiters=waiting,
        sessions=await backend_rows_at(target, snap.sampled_at, pids) if pids else [],
        entries_truncated=snap.entries_truncated,
    )


# Hard cap on a single chain length. Real-world contention chains are
# almost always depth 1-3; cycles get broken by Postgres's deadlock
# detector. The cap is a safety belt for malformed data.
_MAX_CHAIN_DEPTH = 16


def _lock_key(e: StoredLock) -> tuple[str, str, str, str]:
    """Identify a lock resource across entries with different holders and wait modes."""
    return (
        e.get("locktype") or "",
        e.get("database") or "",
        e.get("schema") or "",
        e.get("relation") or "",
    )


def _synthesize_node(pid: int) -> StoredLock:
    """Stand-in entry for a blocker PID whose row didn't make it into the
    snapshot (e.g. truncated, or process gone between lock + activity samples).
    Surfaces the PID so the chain still terminates somewhere meaningful."""
    return {
        "pid": pid,
        "locktype": "",
        "database": "",
        "schema": "",
        "relation": "",
        "mode": "",
        "granted": True,
        "wait_event_type": "",
        "wait_event": "",
        "blocking_pids": [],
    }


def _pick_blocker_entry(
    entries_for_pid: list[StoredLock],
    target_lock: tuple[str, str, str, str],
    pid: int,
) -> StoredLock:
    """Pick the entry that best explains why this PID is blocking the
    waiter: prefer a granted lock on the same target; otherwise any entry
    by this PID (preferring one that's itself waiting, so the chain can
    keep walking); fall back to a synthesized stub if the PID isn't in
    the snapshot at all."""
    same_target_granted = next(
        (e for e in entries_for_pid if _lock_key(e) == target_lock and e.get("granted")),
        None,
    )
    if same_target_granted is not None:
        return same_target_granted
    same_target = next(
        (e for e in entries_for_pid if _lock_key(e) == target_lock),
        None,
    )
    if same_target is not None:
        return same_target
    if entries_for_pid:
        waiting = next(
            (e for e in entries_for_pid if not e.get("granted") and e.get("blocking_pids")),
            None,
        )
        return waiting or entries_for_pid[0]
    return _synthesize_node(pid)


class BlockingChain(TypedDict):
    waiter_pid: int
    path: list[StoredLock]


def _build_chains(entries: list[StoredLock]) -> list[BlockingChain]:
    """For every waiter in the snapshot, walk back through blocking_pids
    to its root holder. Returns one chain per waiter; chains that share a
    root will appear multiple times - the frontend can choose to group."""
    by_pid: dict[int, list[StoredLock]] = {}
    for e in entries:
        pid = e.get("pid")
        if not pid:
            continue
        by_pid.setdefault(pid, []).append(e)

    waiters = [e for e in entries if not e.get("granted") and e.get("blocking_pids")]

    chains: list[BlockingChain] = []
    for waiter in waiters:
        path = [waiter]
        visited = {waiter["pid"]}
        current = waiter
        for _ in range(_MAX_CHAIN_DEPTH):
            next_pid = next(
                (p for p in current.get("blocking_pids", []) if p not in visited),
                None,
            )
            if next_pid is None:
                break
            blocker = _pick_blocker_entry(
                by_pid.get(next_pid, []),
                _lock_key(current),
                next_pid,
            )
            path.append(blocker)
            visited.add(next_pid)
            current = blocker
        chains.append({"waiter_pid": waiter["pid"], "path": path})
    return chains


@router.get(
    "/{target_id}/lock-chains",
    response=LockChainsOut,
    operation_id="lock_chains",
)
async def lock_chains(
    request: HttpRequest, target_id: UUID, minutes: int = 60, until: dt.datetime | None = None
) -> LockChainsOut:
    """Latest lock snapshot in the window, expanded into per-waiter chains
    of blocking PIDs. Every node is enriched from the same-sample
    BackendActivitySample rows - query (via fingerprint → StatementText),
    transaction age, application, state, and the backend's xmin."""
    from ..models import BackendActivitySample

    target = await resolve_target(request, target_id)
    window = resolve_window(request, min(minutes, 60 * 24 * 7), until)

    snap = await _latest_lock_snapshot(target, window)
    if snap is None:
        return LockChainsOut(sampled_at=None, chains=[])

    entries = snap.entries or []
    chains = _build_chains(entries)

    chain_pids = {n["pid"] for c in chains for n in c["path"]}
    chain_pids.discard(0)

    by_pid: dict[int, BackendActivitySample] = {}
    if chain_pids:
        async for b in BackendActivitySample.objects.filter(
            target=target, sampled_at=snap.sampled_at, pid__in=chain_pids
        ):
            by_pid.setdefault(b.pid, b)

    fps = {b.fingerprint for b in by_pid.values() if b.fingerprint}
    text_by_fp = await statement_previews(target, fps)

    def _node(e: StoredLock) -> LockChainNode:
        """Resolve backend details and query text for a node in the blocking chain."""
        pid = e["pid"]
        b = by_pid.get(pid)
        query_text = None
        if b is not None and b.fingerprint:
            query_text = text_by_fp.get(b.fingerprint)
        return LockChainNode(
            pid=pid,
            locktype=e.get("locktype") or "",
            database=e.get("database") or (b.database if b else "") or "",
            schema_name=e.get("schema") or "",
            relation=e.get("relation") or "",
            mode=e.get("mode") or "",
            granted=bool(e.get("granted")),
            wait_event_type=e.get("wait_event_type") or "",
            wait_event=e.get("wait_event") or "",
            query_text=query_text,
            query_started_at=b.query_start if b else None,
            xact_started_at=b.xact_start if b else None,
            application_name=(b.application_name or None) if b else None,
            username=(b.username or None) if b else None,
            state=(b.state or None) if b else None,
            backend_xmin=(b.backend_xmin or None) if b else None,
        )

    return LockChainsOut(
        sampled_at=snap.sampled_at,
        chains=[
            LockChain(waiter_pid=c["waiter_pid"], path=[_node(e) for e in c["path"]])
            for c in chains
        ],
    )
