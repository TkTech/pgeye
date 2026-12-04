from __future__ import annotations

import datetime as dt

from ninja import Schema


class XminHorizonOut(Schema):
    sampled_at: dt.datetime | None
    oldest_xmin_age: int
    oldest_xmin_source: str
    oldest_xmin_holder: str
    backend_xmin_age: int
    replication_slot_xmin_age: int
    prepared_xact_xmin_age: int


class XminHorizonSeriesPoint(Schema):
    bucket: dt.datetime
    oldest_xmin_age: int | None
    backend_xmin_age: int | None
    replication_slot_xmin_age: int | None
    prepared_xact_xmin_age: int | None
    oldest_xmin_source: str
    oldest_xmin_holder: str


class XminHorizonHolder(Schema):
    """A distinct holder seen in the window, with the windows it held."""

    source: str
    holder: str
    last_seen: dt.datetime
    peak_age: int
    database: str | None = None
    application_name: str | None = None
    client_addr: str | None = None
    query_text: str | None = None
    query_fingerprint: str | None = None
    xact_age_seconds: float | None = None


class XminHorizonSeriesOut(Schema):
    since: dt.datetime
    bucket_seconds: int
    points: list[XminHorizonSeriesPoint]
    holders: list[XminHorizonHolder]
