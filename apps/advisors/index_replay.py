"""Compare complete index configurations against captured PostgreSQL workloads."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import permutations
from time import monotonic
from typing import Literal

import pgwhatif
from pydantic import BaseModel

from apps.advisors.remediation import quote_ident
from apps.collection.api.planner import PlannerCatalogOut, PlannerRelation


class IndexChange(BaseModel):
    action: Literal["add", "change", "remove"]
    index_name: str
    keys: list[str]
    include: list[str] = []
    create_sql: str = ""
    omit: list[str] = []
    partitioned: bool = False


class QueryEvidence(BaseModel):
    fingerprint: str
    sql: str
    calls: int
    runtime_ms: float
    before: float
    after: float
    current_path: list[str]
    proposed_path: list[str]


@dataclass
class Sample:
    fingerprint: int
    sql: str
    calls: int
    runtime_ms: float
    catalog: PlannerCatalogOut
    baseline: pgwhatif.PlanResult


def simulate(
    catalog: PlannerCatalogOut,
    sql: str,
    as_of_ms: int,
    table: tuple[str, str] | None = None,
    changes: Sequence[IndexChange] = (),
) -> pgwhatif.PlanResult:
    omitted = {name for change in changes for name in change.omit}
    relations: list[pgwhatif.JSONValue] = []
    for relation in catalog.relations:
        row = relation.model_dump(exclude_none=True)
        row["schema"] = row.pop("schema_name")
        if parent := row.get("partition_parent"):
            parent["schema"] = parent.pop("schema_name")
        if omitted and (relation.schema_name, relation.name) == table:
            row["indexes"] = [idx for idx in row["indexes"] if idx["name"] not in omitted]
        relations.append(row)
    return pgwhatif.plan(
        sql,
        version=catalog.version,
        mode="generic",
        trace=not changes,
        snapshot={
            "relations": relations,
            "settings": dict(catalog.settings),
            "as_of_unix_ms": as_of_ms,
        },
        hypothetical_indexes=[c.create_sql for c in changes if c.create_sql],
    )


def walk(node: pgwhatif.PlanNode) -> Iterator[pgwhatif.PlanNode]:
    yield node
    for child in node.children:
        yield from walk(child)


def family(catalog: PlannerCatalogOut, table: tuple[str, str]) -> set[tuple[str, str]]:
    """Include descendant scans when scoring an index on a partitioned parent."""
    members = {table}
    children: dict[tuple[str, str], list[tuple[str, str]]] = {}
    for r in catalog.relations:
        if parent := r.partition_parent:
            children.setdefault((parent.schema_name, parent.name), []).append(
                (r.schema_name, r.name)
            )
    pending = [table]
    while pending:
        for child in children.get(pending.pop(), []):
            if child not in members:
                members.add(child)
                pending.append(child)
    return members


def access_paths(plan: pgwhatif.PlanResult, members: set[tuple[str, str]]) -> list[str]:
    paths = []
    for node in walk(plan.root):
        if (node.schema, node.relation_name) in members:
            indexes = [node.index_name] if node.index_name else []
            if node.node_type == "Bitmap Heap Scan":
                indexes.extend(n.index_name for n in walk(node) if n.index_name)
            paths.append(" · ".join([node.node_type, *indexes]))
    return list(dict.fromkeys(paths))


type Candidate = tuple[tuple[str, ...], tuple[str, ...]]

# A small average width cannot rule out a large individual value in a B-tree tuple.
INCLUDE_TYPES = frozenset(
    {
        "boolean",
        "smallint",
        "integer",
        "bigint",
        "real",
        "double precision",
        "uuid",
        "date",
        "timestamp without time zone",
        "timestamp with time zone",
        "interval",
    }
)


def candidate_keys(sample: Sample, rel: PlannerRelation) -> Iterator[Candidate]:
    """Use planner-resolved columns. Rank equality keys before ordering and range keys."""
    fields = {col.name for col in rel.columns}
    narrow = {col.name for col in rel.columns if col.type in INCLUDE_TYPES}
    members = family(sample.catalog, (rel.schema_name, rel.name))
    aliases = {name for _, name in members}
    for node in walk(sample.baseline.root):
        if (node.schema, node.relation_name) in members and node.alias:
            aliases.add(node.alias)
    qualified = {
        a + "." + c: col
        for alias in aliases
        for a in (alias, quote_ident(alias))
        for col in fields
        for c in (col, quote_ident(col))
    }
    equal: list[str] = []
    ranges: list[str] = []
    for event in sample.baseline.trace:
        if isinstance(event, pgwhatif.EstimatorEvent) and event.operator in (
            "=",
            "<",
            ">",
            "<=",
            ">=",
        ):
            dest = equal if event.operator == "=" else ranges
            for ref in event.columns:
                if ref in qualified and qualified[ref] not in dest:
                    dest.append(qualified[ref])
    local = {**qualified, **{s: c for c in fields for s in (c, quote_ident(c))}}
    output: list[str] = []
    order = []
    for node in walk(sample.baseline.root):
        if (node.schema, node.relation_name) in members:
            columns = node.properties.get("Output")
            if isinstance(columns, list):
                output.extend(local[c] for c in columns if isinstance(c, str) and c in local)
        keys = node.properties.get("Sort Key")
        if isinstance(keys, list):
            for key in keys:
                if isinstance(key, str):
                    field = (
                        key.removesuffix(" NULLS LAST")
                        .removesuffix(" NULLS FIRST")
                        .removesuffix(" DESC")
                        .removesuffix(" ASC")
                    )
                    if field in qualified:
                        order.append(qualified[field])
    keys_in_order = dict.fromkeys(
        [
            *((a, b) for a in equal for b in [*order, *ranges] if a != b),
            *permutations(equal[:4], 2),
            *((col,) for col in [*equal, *order, *ranges]),
        ]
    )
    for key in keys_in_order:
        yield key, ()
        include = tuple(dict.fromkeys(c for c in output if c not in key))
        if 0 < len(include) <= 3 and narrow.issuperset(include):
            yield key, include


def addition(
    schema: str,
    table: str,
    keys: tuple[str, ...],
    occupied: set[str],
    include: tuple[str, ...] = (),
) -> IndexChange:
    digest = hashlib.sha256(json.dumps([table, keys, include]).encode()).hexdigest()[:8]
    stem = "_".join((table, *keys)).encode()[:40].decode(errors="ignore")
    name = f"{stem}_{digest}_idx"
    suffix = 1
    while name in occupied:
        name = f"{stem}_{digest}_{suffix}_idx"
        suffix += 1
    columns = ", ".join(quote_ident(k) for k in keys)
    ddl = f"CREATE INDEX {quote_ident(name)} ON {quote_ident(schema, table)} ({columns})"
    if include:
        ddl += " INCLUDE (" + ", ".join(quote_ident(c) for c in include) + ")"
    return IndexChange(
        action="add", index_name=name, keys=list(keys), include=list(include), create_sql=ddl
    )


class ReplayBudgetExceeded(Exception):
    pass


def check_deadline(deadline: float) -> None:
    if monotonic() >= deadline:
        raise ReplayBudgetExceeded


def compare(
    samples: list[Sample],
    table: tuple[str, str],
    changes: Sequence[IndexChange],
    as_of_ms: int,
    deadline: float,
) -> list[QueryEvidence] | None:
    evidence = []
    for sample in samples:
        check_deadline(deadline)
        try:
            proposed = simulate(sample.catalog, sample.sql, as_of_ms, table, changes)
        except pgwhatif.PlanError:
            return None
        before, after = sample.baseline.root.total_cost, proposed.root.total_cost
        if before is None or after is None or not all(map(math.isfinite, (before, after))):
            return None
        members = family(sample.catalog, table)
        evidence.append(
            QueryEvidence(
                fingerprint=str(sample.fingerprint),
                sql=sample.sql,
                calls=sample.calls,
                runtime_ms=sample.runtime_ms,
                before=before,
                after=after,
                current_path=access_paths(sample.baseline, members),
                proposed_path=access_paths(proposed, members),
            )
        )
    return evidence
