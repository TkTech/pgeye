"""Translate collector observations into annotations during publication of a complete scan."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections import defaultdict
from collections.abc import Iterable
from typing import TYPE_CHECKING, Literal
from urllib.parse import quote

from apps.collection.models import Annotation, VacuumProgressSample

from .coverage import valid_publication_database
from .models import CollectorRead, MonitoringSnapshot

if TYPE_CHECKING:
    from uuid import UUID

    from apps.collection.models import ServerSetting


def scope(*parts: str) -> str:
    """Encode a resource path as one opaque annotation filter."""
    return "/".join(quote(p, safe="") for p in parts)


def observation(
    *,
    target_id: str | UUID,
    at: dt.datetime,
    kind: str,
    database: str = "",
    schema: str = "",
    relation: str = "",
    object_name: str = "",
    observed_after: dt.datetime | None = None,
) -> Annotation:
    """Build the subject, links and filter tags for a PostgreSQL observation."""
    tags = [scope("database", database)] if database else []
    if relation:
        tags.append(scope("table", database, schema, relation))
    if kind.startswith("index_"):
        tags.append(scope("index", database, schema, relation, object_name))
    elif kind in {"analyze", "autoanalyze", "vacuum"}:
        tags.append(scope("maintenance", database, schema, relation))
    elif kind == "query_gap":
        tags.extend([scope("query", object_name), scope("query", database, object_name)])
    elif kind == "stats_reset":
        tags.append("statement-counters")
    payload = {
        k: v
        for k, v in {
            "database": database,
            "schema_name": schema,
            "relation": relation,
            "object_name": object_name,
            "observed_after": observed_after.isoformat() if observed_after else "",
        }.items()
        if v
    }
    identity = json.dumps([database, schema, relation, object_name], ensure_ascii=False)
    priority = {"analyze": "low", "autoanalyze": "low", "vacuum": "normal"}.get(kind, "high")
    return Annotation(
        target_id=target_id,
        at=at,
        end=at,
        kind=kind,
        key=hashlib.sha256(identity.encode()).hexdigest(),
        scopes=tags,
        payload=payload,
        priority=priority,
    )


def _setting_value(
    setting: ServerSetting | None, field: Literal["value", "reset_val"]
) -> str | None:
    """Format the agent-reported value and unit, preserving empty values and absent settings."""
    if setting is None:
        return None
    value = setting.get("value", "") if field == "value" else setting.get("reset_val", "")
    unit = setting.get("unit", "")
    return f"{value} {unit}" if value and unit else value


def setting_changes(
    previous: list[ServerSetting], current: list[ServerSetting]
) -> list[dict[str, object]]:
    """Compare effective settings and restart flags by name across two complete snapshots."""
    before = {row["name"]: row for row in previous}
    after = {row["name"]: row for row in current}
    changes = []
    for name in sorted(before.keys() | after.keys()):
        old, new = before.get(name), after.get(name)
        if old == new:
            continue
        fields: dict[str, object] = {}
        values = [_setting_value(old, "value"), _setting_value(new, "value")]
        if values[0] != values[1]:
            fields["value"] = values
        if old is not None and new is not None:
            reset = [_setting_value(old, "reset_val"), _setting_value(new, "reset_val")]
            if reset != values and reset[0] != reset[1]:
                fields["reset"] = reset
        if new is not None and new.get("pending_restart", False) != bool(
            old and old.get("pending_restart")
        ):
            fields["pending_restart"] = new.get("pending_restart", False)
        if fields:
            changes.append({"name": name, **fields})
    return changes


def sampled_event(
    target_id: str | UUID,
    kind: str,
    reported: dt.datetime,
    previous: dt.datetime,
    sampled: dt.datetime,
    *,
    database: str = "",
    schema: str = "",
    relation: str = "",
) -> Annotation:
    """Place a database-clock event within the interval in which the agent observed it."""
    in_interval = previous < reported <= sampled
    item = observation(
        target_id=target_id,
        kind=kind,
        at=reported if in_interval else sampled,
        observed_after=None if in_interval else previous,
        database=database,
        schema=schema,
        relation=relation,
    )
    if not in_interval:
        item.payload["reported_at"] = reported.isoformat()
    return item


def record_statement_reset(
    target_id: str | UUID, reported: dt.datetime, previous: dt.datetime, sampled: dt.datetime
) -> None:
    """Record a shared reset once even when different statements observe it in later scans."""
    key = reported.isoformat()
    if not Annotation.objects.filter(target_id=target_id, kind="stats_reset", key=key).exists():
        item = sampled_event(target_id, "stats_reset", reported, previous, sampled)
        item.key = key
        item.save(force_insert=True)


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
                target_id=target_id, source="annotation_vacuums", database__in=self.watermarks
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
                    item = observation(
                        target_id=target_id,
                        at=stamp,
                        kind="vacuum",
                        database=database,
                        schema=row.schema,
                        relation=row.relation,
                    )
                    item.end = None
                    item.last_observed_at = stamp
                    item.key = key
                    item.save(force_insert=True)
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
                    source="annotation_vacuums",
                    defaults={"sampled_at": stamp, "data": active},
                )
            elif snapshot:
                snapshot.delete()
                del snapshots[database]
