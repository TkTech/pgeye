from __future__ import annotations

import datetime as dt

from ninja import Schema

from .activity import BackendRow


class LockEntry(Schema):
    pid: int
    locktype: str
    database: str
    schema_name: str
    relation: str
    mode: str
    granted: bool
    wait_event_type: str
    wait_event: str
    blocking_pids: list[int] = []


class LockSnapshotOut(Schema):
    sampled_at: dt.datetime
    entries: list[LockEntry]
    entries_truncated: int = 0


class LockWait(LockEntry):
    blocker_held_modes: dict[int, list[str]]


class LockContentionOut(Schema):
    sampled_at: dt.datetime | None
    waiters: list[LockWait]
    sessions: list[BackendRow]
    entries_truncated: int


class LockHistoryPoint(Schema):
    bucket: dt.datetime
    samples: int = 0
    contended_samples: int = 0
    latest_at: dt.datetime | None = None
    latest_waiters: int | None = None
    peak_waiters: int | None = None
    peak_at: dt.datetime | None = None


class LockHistoryOut(Schema):
    bucket_seconds: int
    points: list[LockHistoryPoint]


class LocksOut(Schema):
    snapshots: list[LockSnapshotOut]


class LockChainNode(Schema):
    pid: int
    locktype: str
    database: str
    schema_name: str
    relation: str
    mode: str
    granted: bool
    wait_event_type: str
    wait_event: str
    query_text: str | None = None
    query_started_at: dt.datetime | None = None
    xact_started_at: dt.datetime | None = None
    application_name: str | None = None
    username: str | None = None
    state: str | None = None
    backend_xmin: int | None = None


class LockChain(Schema):
    waiter_pid: int
    path: list[LockChainNode]


class LockChainsOut(Schema):
    sampled_at: dt.datetime | None
    chains: list[LockChain]
