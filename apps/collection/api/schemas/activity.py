from __future__ import annotations

import datetime as dt

from ninja import Schema


class ActivityWaitEvent(Schema):
    wait_event_type: str
    wait_event: str
    count: int


class LongRunningQuery(Schema):
    query_start_unix_micros: int
    xact_start_unix_micros: int
    state: str
    database: str
    username: str
    application_name: str
    fingerprint: str
    query_text: str
    wait_event_type: str
    wait_event: str


class ActivitySampleOut(Schema):
    sampled_at: dt.datetime
    backends_active: int
    backends_idle: int
    backends_idle_in_transaction: int
    backends_waiting: int
    wait_events: list[ActivityWaitEvent]
    longest_running: LongRunningQuery | None


class ActivityLatestOut(Schema):
    sample: ActivitySampleOut | None
    max_connections: int | None = None


class BackendRow(Schema):
    pid: int
    database: str
    username: str
    application_name: str
    client_addr: str
    backend_type: str
    state: str
    wait_event_type: str
    wait_event: str
    fingerprint: str
    query_text: str | None = None
    backend_start: dt.datetime | None = None
    xact_start: dt.datetime | None = None
    query_start: dt.datetime | None = None
    state_change: dt.datetime | None = None
    backend_xmin: int


class BackendsLatestOut(Schema):
    sampled_at: dt.datetime | None
    backends: list[BackendRow]


class ActivitySeriesPoint(Schema):
    bucket: dt.datetime
    backends_active: int | None
    backends_idle: int | None
    backends_idle_in_transaction: int | None
    backends_waiting: int | None


class WaitEventBucketPoint(Schema):
    bucket: dt.datetime
    wait_event_type: str
    wait_event: str
    count: int | None


class ActivitySeriesOut(Schema):
    since: dt.datetime
    bucket_seconds: int
    points: list[ActivitySeriesPoint]
    top_wait_events: list[ActivityWaitEvent]
    wait_events_series: list[WaitEventBucketPoint]


class BackendsByAppPoint(Schema):
    bucket: dt.datetime
    application_name: str
    count: int | None


class BackendsByAppOut(Schema):
    since: dt.datetime
    bucket_seconds: int
    points: list[BackendsByAppPoint]
