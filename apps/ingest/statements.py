"""Publish confirmed resets of cluster-wide statement statistics."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import TYPE_CHECKING

from apps.collection.models import Annotation, StatementsInfoSample

from .annotations import observed_time

if TYPE_CHECKING:
    from uuid import UUID


@dataclass(frozen=True, slots=True)
class MarkerChange:
    reported: dt.datetime
    previous: dt.datetime
    sampled: dt.datetime
    confirmed: bool

    def publish(self, target_id: str | UUID) -> None:
        """Record a cluster-wide reset once, even when several sources report it."""
        at, timing = observed_time(self.reported, self.previous, self.sampled)
        Annotation.objects.get_or_create(
            target_id=target_id,
            kind="stats_reset",
            key=self.reported.isoformat(),
            defaults={
                "at": at,
                "end": at,
                "priority": "high",
                "scopes": ["statement-counters"],
                "payload": timing,
            },
        )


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
    if change is not None and change.confirmed:
        change.publish(target_id)
