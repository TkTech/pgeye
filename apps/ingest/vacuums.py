"""Track vacuum runs across complete progress scans."""

from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Iterable
from typing import TYPE_CHECKING

from apps.collection.models import Annotation, VacuumProgressSample

from .coverage import valid_publication_database
from .models import CollectorRead, MonitoringSnapshot
from .relations import RelationSubject

if TYPE_CHECKING:
    from uuid import UUID


_SNAPSHOT_SOURCE = "annotation_vacuums"


def prune_vacuum_snapshots(target_id: str | UUID, cutoff: dt.datetime) -> None:
    """Expire tracking state when its last observed vacuum has aged out of history."""
    MonitoringSnapshot.objects.filter(
        target_id=target_id, source=_SNAPSHOT_SOURCE, sampled_at__lt=cutoff
    ).delete()


class VacuumObservations:
    """Collect all parts of a scan before using absence as evidence that a vacuum finished."""

    def __init__(self) -> None:
        self.scans: dict[tuple[str, dt.datetime], dict[int, VacuumProgressSample]] = defaultdict(
            dict
        )
        self.watermarks: dict[str, dt.datetime | None] = {}

    def collect(
        self,
        target_id: str | UUID,
        rows: Iterable[VacuumProgressSample],
        empty: Iterable[tuple[str, dt.datetime]],
    ) -> None:
        """Capture the previous successful read before the ingest watermark advances."""
        databases: set[str] = set()
        for row in rows:
            if not valid_publication_database(row.database):
                continue
            self.scans[row.database, row.sampled_at][row.pid] = row
            databases.add(row.database)
        for database, stamp in empty:
            if not valid_publication_database(database):
                continue
            self.scans.setdefault((database, stamp), {})
            databases.add(database)
        new = databases.difference(self.watermarks)
        if new:
            self.watermarks.update(dict.fromkeys(new))
            self.watermarks.update(
                CollectorRead.objects.filter(
                    target_id=target_id, source="vacuum_progress", database__in=new
                ).values_list("database", "sampled_at")
            )

    def publish(self, target_id: str | UUID) -> None:
        """Open, advance and close ranges only on newer successful per-database reads."""
        if not self.scans:
            return
        snapshots = {
            r.database: r
            for r in MonitoringSnapshot.objects.filter(
                target_id=target_id, source=_SNAPSHOT_SOURCE, database__in=self.watermarks
            )
        }
        for (database, stamp), rows in sorted(self.scans.items()):
            watermark = self.watermarks[database]
            if watermark and stamp <= watermark:
                continue
            self.watermarks[database] = stamp
            snapshot = snapshots.get(database)
            previous = snapshot.data.copy() if snapshot else {}
            active = {}
            continuing = []
            interrupted = []
            for pid, row in rows.items():
                key = str(pid)
                state = previous.get(key)
                identity = [
                    row.schema,
                    row.relation,
                    row.backend_start.isoformat() if row.backend_start else "",
                    row.query_start.isoformat() if row.query_start else "",
                ]
                same_run = (
                    state
                    and state["identity"] == identity
                    and row.heap_blks_scanned >= state["scanned"]
                    and row.index_vacuum_count >= state["passes"]
                )
                prior_id = previous.pop(key)["id"] if same_run else None
                if (
                    prior_id is not None
                    and snapshot
                    and stamp - snapshot.sampled_at <= dt.timedelta(minutes=1)
                ):
                    annotation_id = prior_id
                    continuing.append(annotation_id)
                else:
                    if prior_id is not None:
                        interrupted.append(prior_id)
                    table = RelationSubject(database, row.schema, row.relation)
                    item = Annotation.objects.create(
                        target_id=target_id,
                        at=stamp,
                        end=None,
                        last_observed_at=stamp,
                        kind="vacuum",
                        key=key,
                        priority="normal",
                        scopes=table.scopes("maintenance"),
                        payload=table.payload(),
                    )
                    annotation_id = item.pk
                active[key] = {
                    "id": annotation_id,
                    "identity": identity,
                    "scanned": row.heap_blks_scanned,
                    "passes": row.index_vacuum_count,
                }
            if continuing:
                Annotation.objects.filter(target_id=target_id, pk__in=continuing).update(
                    last_observed_at=stamp
                )
            if interrupted and snapshot is not None:
                Annotation.objects.filter(target_id=target_id, pk__in=interrupted).update(
                    end=snapshot.sampled_at
                )
            if previous:
                Annotation.objects.filter(
                    target_id=target_id,
                    end__isnull=True,
                    pk__in=[state["id"] for state in previous.values()],
                ).update(end=stamp)
            if active:
                snapshots[database], _ = MonitoringSnapshot.objects.update_or_create(
                    target_id=target_id,
                    database=database,
                    source=_SNAPSHOT_SOURCE,
                    defaults={"sampled_at": stamp, "data": active},
                )
            elif snapshot:
                snapshot.delete()
                del snapshots[database]
