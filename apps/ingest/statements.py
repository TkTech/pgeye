"""Publish discontinuities observed in statement counters."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import TYPE_CHECKING

from apps.collection.models import Annotation, StatementsInfoSample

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


@dataclass(frozen=True, slots=True)
class MarkerChange:
    reported: dt.datetime
    previous: dt.datetime
    sampled: dt.datetime
    confirmed: bool

    def publish(self, target_id: str | UUID) -> None:
        """Share one annotation per marker and upgrade a gap when another read confirms a reset."""
        key = self.reported.isoformat()
        kind = "stats_reset" if self.confirmed else "query_gap"
        existing = Annotation.objects.filter(
            target_id=target_id, key=key, kind__in=["query_gap", "stats_reset"]
        ).first()
        if existing is not None and (existing.kind == kind or not self.confirmed):
            return
        at, timing = observed_time(self.reported, self.previous, self.sampled)
        if existing is None:
            Annotation.objects.create(
                target_id=target_id,
                at=at,
                end=at,
                kind=kind,
                key=key,
                priority="high",
                scopes=["statement-counters"],
                payload=timing,
            )
        else:
            existing.at = existing.end = at
            existing.kind = kind
            existing.payload = timing
            existing.save(update_fields=["at", "end", "kind", "payload"])


def marker_change(
    reported: dt.datetime,
    last_marker: dt.datetime | None,
    previous: dt.datetime,
    sampled: dt.datetime,
) -> MarkerChange | None:
    """A first marker ahead of the sample clock makes the counter interval uncertain."""
    if reported == last_marker or (last_marker is None and reported <= previous):
        return None
    return MarkerChange(reported, previous, sampled, last_marker is not None or reported <= sampled)


def observe_info_marker(target_id: str | UUID, info: StatementsInfoSample) -> None:
    """Compare cluster-wide markers while retaining the last known value across missing reads."""
    if info.stats_reset is None:
        return
    history = StatementsInfoSample.objects.filter(
        target_id=target_id,
        sampled_at__lt=info.sampled_at,
    ).order_by("-sampled_at")
    latest = history.values_list("sampled_at", "stats_reset").first()
    if latest is None:
        return
    previous, last_marker = latest
    if last_marker is None:
        known = (
            history.filter(stats_reset__isnull=False)
            .values_list("sampled_at", "stats_reset")
            .first()
        )
        if known is not None:
            previous, last_marker = known
    change = marker_change(info.stats_reset, last_marker, previous, info.sampled_at)
    if change is not None:
        change.publish(target_id)
