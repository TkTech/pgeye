"""Publish discontinuities observed in statement counters."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from apps.collection.models import Annotation

from .annotations import identity_key, observed_time, scope

if TYPE_CHECKING:
    from uuid import UUID


def query_gap(
    target_id: str | UUID, database: str, fingerprint: int, previous: dt.datetime, at: dt.datetime
) -> Annotation:
    """Mark the first sample after a statement's counters decreased."""
    name = str(fingerprint)
    scopes = [scope("database", database)] if database else []
    payload = {"database": database} if database else {}
    return Annotation(
        target_id=target_id,
        at=at,
        end=at,
        kind="query_gap",
        priority="high",
        key=identity_key(database, "", "", name),
        scopes=[*scopes, scope("query", name), scope("query", database, name)],
        payload={**payload, "object_name": name, "observed_after": previous.isoformat()},
    )


def record_statement_reset(
    target_id: str | UUID, reported: dt.datetime, previous: dt.datetime, sampled: dt.datetime
) -> None:
    """Record a shared reset once even when statements observe it in different scans."""
    key = reported.isoformat()
    if Annotation.objects.filter(target_id=target_id, kind="stats_reset", key=key).exists():
        return
    at, timing = observed_time(reported, previous, sampled)
    Annotation.objects.create(
        target_id=target_id,
        at=at,
        end=at,
        kind="stats_reset",
        key=key,
        priority="high",
        scopes=["statement-counters"],
        payload=timing,
    )
