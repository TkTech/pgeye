"""Publish changes observed in PostgreSQL relation catalogs and maintenance counters."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import TYPE_CHECKING

from apps.collection.models import Annotation

from .annotations import identity_key, observed_time, scope

if TYPE_CHECKING:
    from uuid import UUID

    from apps.collection.models import RelationSchemaSnapshot, TableStatsCursor


@dataclass(slots=True)
class TableCounters:
    sampled_at_unix_micros: int
    source_epoch: int
    database: str
    schema: str
    relation: str
    parent_schema: str
    parent_relation: str
    seq_scan: int
    seq_tup_read: int
    idx_scan: int
    idx_tup_fetch: int
    n_tup_ins: int
    n_tup_upd: int
    n_tup_del: int
    n_tup_hot_upd: int
    vacuum_count: int
    autovacuum_count: int
    analyze_count: int
    autoanalyze_count: int
    n_live_tup: int
    n_dead_tup: int
    n_mod_since_analyze: int
    last_vacuum: dt.datetime | None
    last_autovacuum: dt.datetime | None
    last_analyze: dt.datetime | None
    last_autoanalyze: dt.datetime | None
    frozen_xid_age: int | None


@dataclass(frozen=True)
class RelationSubject:
    database: str
    schema: str
    relation: str

    def scopes(self, role: str, *parts: str) -> list[str]:
        """Include the database, table and producer-specific filter for this subject."""
        tags = [scope("database", self.database)] if self.database else []
        if self.relation:
            tags.append(scope("table", self.database, self.schema, self.relation))
        return [*tags, scope(role, self.database, self.schema, self.relation, *parts)]

    def payload(self) -> dict[str, str]:
        """Identify the relation using the names reported by the collector."""
        return {
            k: v
            for k, v in {
                "database": self.database,
                "schema_name": self.schema,
                "relation": self.relation,
            }.items()
            if v
        }


def index_changes(
    target_id: str | UUID, old: RelationSchemaSnapshot, new: RelationSchemaSnapshot
) -> list[Annotation]:
    """Report indexes that appeared or disappeared between complete catalogs."""
    before = {index["index_name"] for index in old.indexes if index.get("index_name")}
    after = {index["index_name"] for index in new.indexes if index.get("index_name")}
    table = RelationSubject(new.database, new.schema, new.relation)
    return [
        Annotation(
            target_id=target_id,
            at=new.sampled_at,
            end=new.sampled_at,
            kind="index_added" if name in after else "index_removed",
            priority="high",
            key=identity_key(new.database, new.schema, new.relation, name),
            scopes=table.scopes("index", name),
            payload={
                **table.payload(),
                "object_name": name,
                "observed_after": old.sampled_at.isoformat(),
            },
        )
        for name in before ^ after
    ]


def analyze_changes(
    target_id: str | UUID, sample: TableCounters, cursor: TableStatsCursor, sampled: dt.datetime
) -> list[Annotation]:
    """Report manual and automatic analyze timestamps that changed since the last read."""
    events = []
    for kind, reported, previous in (
        ("analyze", sample.last_analyze, cursor.last_analyze),
        ("autoanalyze", sample.last_autoanalyze, cursor.last_autoanalyze),
    ):
        if reported is None or reported == previous:
            continue
        at, timing = observed_time(reported, cursor.last_sampled_at, sampled)
        table = RelationSubject(sample.database, sample.schema, sample.relation)
        events.append(
            Annotation(
                target_id=target_id,
                at=at,
                end=at,
                kind=kind,
                priority="low",
                key=identity_key(sample.database, sample.schema, sample.relation, ""),
                scopes=table.scopes("maintenance"),
                payload={**table.payload(), **timing},
            )
        )
    return events
