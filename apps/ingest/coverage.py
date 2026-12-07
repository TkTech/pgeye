"""Freshness of committed collector reads, including successful empty scans."""

from __future__ import annotations

import datetime as dt
import json
from typing import TYPE_CHECKING, Literal

from django.db import connection

from .models import CollectorRead, MonitoringSnapshot, display_label

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from uuid import UUID

    from apps.ingest.proto.pgeye_pb2 import IngestEnvelope
    from apps.targets.models import Target

CLUSTER_PROBES = {
    "cluster_collectors",
    "prepared_transactions",
    "role_connections",
    "archive_queue",
    "standby_replay",
    "vacuum_workers",
    "lock_waits",
}
DATABASE_PROBES = {
    "subscription_workers",
    "duplicate_indexes",
    "missing_primary_keys",
    "maintenance_history",
    "timescale_policies",
    "timescale_dimensions",
}
PER_DATABASE = DATABASE_PROBES | set(
    "tables index_usage index_sizes relation_sizes database_sizes relation_schemas sequences "
    "vacuum_progress timescale_jobs continuous_aggregates hypertables publications".split()
)
ACTIVITY = {"activity", "backend_activity", "vacuum_progress"}
METRICS = (CLUSTER_PROBES - {"cluster_collectors"}) | set(
    "archiver bgwriter statements statements_info databases replication "
    "replication_slots logical_decoding xmin_horizon connection_probe".split()
)
SOURCES = (
    PER_DATABASE
    | ACTIVITY
    | METRICS
    | {"settings", "server_info", "database_inventory", "connection_probe"}
)


def valid_publication_database(database: str) -> bool:
    return bool(database) and display_label(CollectorRead, "database", database) == database


type ExtendedStatsSource = Literal["direct", "helper", "failed"]


def extended_stats_sources(target_id: str | UUID) -> dict[str, ExtendedStatsSource]:
    """Latest full scan, including databases that emitted no relation snapshots."""
    inventory = (
        MonitoringSnapshot.objects.filter(target_id=target_id, source="database_inventory")
        .values_list("data", flat=True)
        .first()
    )
    sources: dict[str, ExtendedStatsSource] = {}
    for name, member in (inventory or {}).items():
        if {"extended_stats", "column_stats"}.intersection(member.get("failed_collectors", ())):
            sources[name] = "failed"
        elif member.get("extended_stats_via_helper") is not None:
            sources[name] = "helper" if member["extended_stats_via_helper"] else "direct"
    return sources


def record_reads(
    target_id: str | UUID,
    envelope: IngestEnvelope,
    received_at: dt.datetime,
    sample_time: Callable[[int, dt.datetime], dt.datetime],
) -> None:
    """Track the earliest and latest observations per source and monitored database."""
    for source in ("connection_probe", "database_inventory"):
        if not envelope.HasField(source):
            continue
        sample = getattr(envelope, source)
        stamp = sample_time(sample.sampled_at_unix_micros, received_at)
        previous = MonitoringSnapshot.objects.filter(target_id=target_id, source=source).first()
        if previous and previous.sampled_at >= stamp:
            continue
        if source == "connection_probe":
            data = {"reachable": sample.reachable}
        else:
            data = {}
            for member in sample.databases:
                old = previous.data.get(member.name) if previous else None
                same_database = old and old["oid"] == member.oid
                since = old["since"] if old and same_database else stamp.isoformat()
                # First discovery establishes current membership. Only a later addition
                # or OID change proves the start of a different monitored incarnation.
                new_incarnation = (
                    old.get("new_incarnation", False)
                    if old and same_database
                    else previous is not None
                )
                data[member.name] = dict(
                    oid=member.oid,
                    since=since,
                    new_incarnation=new_incarnation,
                    reachable=member.reachable,
                    xid_age=member.xid_age,
                    multixact_age=member.multixact_age,
                    connection_limit=member.connection_limit,
                    failed_collectors=list(member.failed_collectors),
                    extended_stats_via_helper=member.extended_stats_via_helper
                    if member.HasField("extended_stats_via_helper")
                    else None,
                    timescale_installed=member.timescale_installed
                    if member.HasField("timescale_installed")
                    else None,
                )
        MonitoringSnapshot.objects.update_or_create(
            target_id=target_id, source=source, defaults={"sampled_at": stamp, "data": data}
        )
    bounds: dict[tuple[str, str], tuple[int, int]] = {}

    def record(source: str, database: str, micros: int) -> None:
        """Bound database names and merge timestamps for repeated reads of the same source."""
        if source == "publications" and not valid_publication_database(database):
            return
        key = (source, database[:128] if source in PER_DATABASE else "")
        earliest, latest = bounds.get(key, (micros, micros))
        bounds[key] = min(earliest, micros), max(latest, micros)

    for probe in envelope.diagnostics:
        source = probe.source
        if source not in CLUSTER_PROBES | DATABASE_PROBES or bool(probe.database) != (
            source in DATABASE_PROBES
        ):
            continue
        database = probe.database[:128]
        at = sample_time(probe.sampled_at_unix_micros, received_at)
        key = dict(target_id=target_id, source=source, database=database)
        if MonitoringSnapshot.objects.filter(**key, sampled_at__gte=at).exists():
            continue
        records = [json.loads(value) for value in probe.records[:200]]
        if any(not isinstance(row, dict) for row in records):
            raise ValueError("Invalid diagnostic record")
        MonitoringSnapshot.objects.update_or_create(
            **key,
            defaults={
                "sampled_at": at,
                "data": {
                    "records": records,
                    "truncated": probe.truncated or len(probe.records) > 200,
                },
            },
        )
        record(source, database, probe.sampled_at_unix_micros)
    for field, value in envelope.ListFields():
        source = field.name
        if source not in SOURCES:
            continue
        for row in value if field.is_repeated else (value,):
            record(
                source,
                getattr(row, "database", ""),
                getattr(row, "sampled_at_unix_micros", envelope.sent_at_unix_micros),
            )
    for read in envelope.empty_reads:
        if read.source in SOURCES:
            record(read.source, read.database, read.sampled_at_unix_micros)

    if bounds:
        with connection.cursor() as cur:
            cur.executemany(
                """INSERT INTO ingest_collectorread
                       (target_id, source, database, first_sampled_at, sampled_at)
                   VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (target_id, source, database) DO UPDATE
                   SET sampled_at = GREATEST(ingest_collectorread.sampled_at, EXCLUDED.sampled_at),
                       first_sampled_at = LEAST(ingest_collectorread.first_sampled_at,
                                                ingest_collectorread.sampled_at,
                                                EXCLUDED.first_sampled_at)""",
                [
                    (
                        target_id,
                        source,
                        database,
                        sample_time(first, received_at),
                        sample_time(last, received_at),
                    )
                    for (source, database), (first, last) in sorted(bounds.items())
                ],
            )


TIMESCALE_FEEDS = {
    "timescale_jobs",
    "continuous_aggregates",
    "hypertables",
    "timescale_dimensions",
    "timescale_policies",
}


def supports_feed(member: Mapping[str, object], source: str) -> bool:
    return source not in TIMESCALE_FEEDS or member.get("timescale_installed") is not False


class ReadCoverage(dict[tuple[str, str], dt.datetime | None]):
    def __init__(self) -> None:
        super().__init__()
        self.starts: dict[tuple[str, str], dt.datetime] = {}
        self.latest: dict[tuple[str, str], dt.datetime] = {}


def fresh_reads(target: Target, now: dt.datetime) -> ReadCoverage:
    """Resolve usable collector reads against the latest database inventory and freshness limits."""
    from apps.collection.api._common import SAMPLE_INTERVAL_SECONDS

    inventory = MonitoringSnapshot.objects.filter(
        target=target, source="database_inventory"
    ).first()
    fresh = ReadCoverage()
    if inventory:
        for db in inventory.data:
            for source in PER_DATABASE:
                if supports_feed(inventory.data[db], source):
                    fresh[source, db] = None
    for source, database, first, at in CollectorRead.objects.filter(target=target).values_list(
        "source", "database", "first_sampled_at", "sampled_at"
    ):
        member = None
        if inventory and source in PER_DATABASE:
            member = inventory.data.get(database)
            if (
                not member
                or not supports_feed(member, source)
                or at < dt.datetime.fromisoformat(member["since"])
            ):
                continue
            if member.get("new_incarnation"):
                first = max(first or at, dt.datetime.fromisoformat(member["since"]))
        key = (source, database)
        fresh.starts[key] = first or at
        fresh.latest[key] = at
        if member and inventory:
            failed = member.get("failed_collectors", ())
            alias = {
                "timescale_jobs": "ts_jobs",
                "hypertables": "ts_hypertables",
                "continuous_aggregates": "ts_caggs",
            }.get(source, source)
            if not member["reachable"] or (
                (alias in failed or "capabilities" in failed) and at <= inventory.sampled_at
            ):
                continue
        tier = "activity" if source in ACTIVITY else "metrics" if source in METRICS else "full"
        cutoff = now - dt.timedelta(seconds=3 * SAMPLE_INTERVAL_SECONDS[tier])
        fresh[source, database] = at if at >= cutoff else None
    return fresh


def evidence_time(
    reads: ReadCoverage,
    inputs: Iterable[str],
    database: str | None,
    now: dt.datetime,
    min_history_minutes: int = 0,
) -> dt.datetime | None:
    """The driving scan may advance only while its dependencies are fresh."""
    inputs = tuple(inputs)
    scoped = set(inputs) & PER_DATABASE
    databases = {db for (feed, db) in reads if feed in scoped} if not database else {database}
    primary = now
    for i, source in enumerate(inputs):
        scope = databases if source in PER_DATABASE else {""}
        stamps: list[dt.datetime] = []
        for db in scope:
            stamp = reads.get((source, db))
            if stamp is None:
                return None
            if i == 0 and min_history_minutes:
                start = reads.starts.get((source, db))
                if start is None or stamp - start < dt.timedelta(minutes=min_history_minutes):
                    return None
            stamps.append(stamp)
        if not stamps:
            return None
        if i == 0:
            primary = min(stamps)
    return primary
