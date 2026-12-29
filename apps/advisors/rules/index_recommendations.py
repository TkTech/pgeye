"""Publish compatible index changes verified against recurring workloads."""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from itertools import batched
from time import monotonic
from typing import TypedDict, override

import pgwhatif
from ninja.errors import HttpError
from pydantic import BaseModel, Field

from apps.advisors.index_replay import (
    Candidate,
    IndexChange,
    QueryEvidence,
    ReplayBudgetExceeded,
    Sample,
    addition,
    candidate_keys,
    check_deadline,
    compare,
    relation_key,
)
from apps.advisors.levels import Level
from apps.advisors.models import Finding, FindingIgnore, IndexRecommendationEvidence
from apps.advisors.remediation import quote_ident
from apps.collection.api._common import RELATION_STATE_STALENESS_MINUTES
from apps.collection.api.planner import (
    PlannerCatalogIn,
    PlannerCatalogOut,
    PlannerReference,
    _catalog,
)
from apps.collection.models import (
    RelationIdentity,
    RelationSchemaSnapshot,
    StatementTableRef,
    StatementText,
)

from ._helpers import counter_totals
from .base import REGISTRY, Observation, RuleContext, catalog_subject, relation_ref, rule
from .indexes import CatalogIndex, UnusedIndexParams, _covers_fk, unused_index

log = logging.getLogger(__name__)

RULE_KEY = "index.recommendation"
MAX_QUERIES = 12
MAX_CANDIDATES = 12
WINDOW_MINUTES = 1440
REPLAY_SECONDS = 15
type Table = tuple[str, str, str]


class RecommendationParams(BaseModel):
    min_calls: int = Field(default=10, ge=1, title="Minimum observed calls")
    min_runtime_ms: float = Field(default=1000, ge=0, title="Minimum observed workload time (ms)")
    min_gain_pct: float = Field(default=5, gt=0, le=100, title="Minimum modeled cost reduction (%)")


@dataclass(frozen=True, kw_only=True)
class Recommendation(Observation):
    queries: list[QueryEvidence]
    samples: list[Sample]

    @override
    def save_evidence(self, finding: Finding) -> None:
        catalogs: list[dict[str, object]] = []
        by_catalog: dict[int, int] = {}
        by_query = {}
        warnings = set()
        for q in self.samples:
            # The same tables can have different search paths.
            key = id(q.catalog)
            if key not in by_catalog:
                by_catalog[key] = len(catalogs)
                catalogs.append(q.catalog.model_dump(mode="json"))
            by_query[str(q.fingerprint)] = by_catalog[key]
            warnings.update([*q.catalog.warnings, *q.baseline.warnings])
        IndexRecommendationEvidence.objects.update_or_create(
            finding=finding,
            defaults={
                "queries": [q.model_dump() for q in self.queries],
                "warnings": sorted(warnings),
                "catalogs": catalogs,
                "catalog_by_query": by_query,
            },
        )


class Usage(TypedDict):
    database: str
    fingerprint: int
    calls: int
    total_exec_time_ms: float


@dataclass
class AttributionGap:
    statements: int = 0
    calls: int = 0


# An empty reference list can also mean the agent could not parse the SQL.
# Exempt only complete statements whose syntax rules out a table lookup.
TABLE_FREE_SQL = (
    r"\A\s*((BEGIN|COMMIT|ROLLBACK|END)(\s+(WORK|TRANSACTION))?"
    r"|START\s+TRANSACTION|SELECT\s+(\$[0-9]+|[0-9]+|TRUE|FALSE|NULL))\s*;?\s*\Z"
)


def plain_btree(index: CatalogIndex, schema: str, table: str) -> bool:
    """A plain B-tree prefix can be retained by a replacement with the same leading keys."""
    keys = index.get("key_columns", [])
    if not keys or not all(keys) or index.get("method") != "btree" or not index.get("is_valid"):
        return False

    # pg_get_indexdef quotes identifiers that require it. Check the complete tail so
    # predicates, expressions, opclasses, collations, INCLUDE and sort options stay protected.
    def ident(name: str) -> str:
        return quote_ident(name) if quote_ident(name) in index.get("definition", "") else name

    tail = f"{ident(schema)}.{ident(table)} USING btree ({', '.join(ident(k) for k in keys)})"
    included = index.get("columns", [])[len(keys) :]
    if included:
        tail += " INCLUDE (" + ", ".join(ident(col) for col in included) + ")"
    unique = "UNIQUE " if index.get("is_unique") else ""
    start = f"CREATE {unique}INDEX {ident(index['index_name'])} ON "
    return index.get("definition") in (start + tail, start + "ONLY " + tail)


def covers_keys(
    index: CatalogIndex, keys: tuple[str, ...] | list[str], include: tuple[str, ...] | list[str]
) -> bool:
    return index["key_columns"][: len(keys)] == list(keys) and set(include).issubset(
        index["columns"]
    )


def candidates(
    row: RelationSchemaSnapshot,
    samples: list[Sample],
    complete: bool,
    occupied: set[str],
    unused: dict[str, int],
) -> list[IndexChange]:
    table = (row.schema, row.relation)
    keys: dict[Candidate, None] = {}
    for sample in samples:
        rel = sample.catalog.snapshot.relation(row.relation, schema=row.schema)
        keys.update(dict.fromkeys(candidate_keys(sample, rel)))
    allow_omit = (
        complete
        and row.foreign_keys_truncated == 0
        and not (row.is_partitioned or row.partition_of_relation)
    )
    existing = [ix for ix in row.indexes if plain_btree(ix, *table)]
    replaceable = [
        ix
        for ix in existing
        if ix.get("is_unique") is False
        and ix.get("is_primary") is False
        and ix.get("is_exclusion") is False
        and ix.get("columns") == ix.get("key_columns")
    ]
    changes: list[IndexChange] = []
    for key, include in keys:
        if include and any(
            ix.get("is_unique") and ix["key_columns"] == list(key) for ix in existing
        ):
            continue
        if any(covers_keys(ix, key, include) for ix in existing):
            continue
        add = addition(*table, key, occupied, include)
        add.partitioned = row.is_partitioned
        changes.append(add)
        # A new leading prefix keeps existing equality/FK lookups available. Test
        # all replaced indexes together, and require a complete replay for any drop.
        if allow_omit:
            prefix = [
                ix["index_name"]
                for ix in replaceable
                if list(key[: len(ix["key_columns"])]) == ix["key_columns"]
            ]
            if prefix:
                changes.append(add.model_copy(update={"action": "change", "omit": sorted(prefix)}))
                # Consolidate a non-leading index only with independent long-term
                # disuse evidence. Check FK coverage for the whole proposed set.
                combined = sorted(
                    set(prefix)
                    | {
                        ix["index_name"]
                        for ix in replaceable
                        if ix["index_name"] in unused and set(ix["key_columns"]).issubset(key)
                    }
                )
                if len(combined) > len(prefix):
                    changes.append(add.model_copy(update={"action": "change", "omit": combined}))
        if len(changes) >= MAX_CANDIDATES:
            break
    if allow_omit:
        for ix in sorted(replaceable, key=lambda ix: -unused.get(ix["index_name"], 0))[
            :MAX_CANDIDATES
        ]:
            name = ix["index_name"]
            if name in unused:
                changes.append(
                    IndexChange(
                        action="remove", index_name=name, keys=ix["key_columns"], omit=[name]
                    )
                )
    return changes


def keeps_foreign_keys(row: RelationSchemaSnapshot, changes: list[IndexChange]) -> bool:
    omitted = {name for c in changes for name in c.omit}
    if not omitted or not row.foreign_keys:
        return True
    kept: list[CatalogIndex] = [ix for ix in row.indexes if ix["index_name"] not in omitted]
    kept.extend(
        {"index_name": c.index_name, "key_columns": c.keys, "is_valid": True}
        for c in changes
        if c.create_sql
    )
    return all(
        not any(_covers_fk(ix, fk["columns"]) for ix in row.indexes)
        or any(_covers_fk(ix, fk["columns"]) for ix in kept)
        for fk in row.foreign_keys
    )


def evaluate_table(
    row: RelationSchemaSnapshot,
    samples: list[Sample],
    total_calls: int,
    total_queries: int,
    gap: AttributionGap,
    occupied: set[str],
    unused: dict[str, int],
    ctx: RuleContext[RecommendationParams],
    deadline: float,
    ignored: set[str],
    usage_params: UnusedIndexParams,
) -> Iterable[Observation]:
    table = (row.schema, row.relation)
    trials = []
    plain_costs: dict[tuple[tuple[str, ...], tuple[str, ...]], float] = {}
    complete = not gap.statements and len(samples) == total_queries
    for change in candidates(row, samples, complete, occupied, unused):
        if any(catalog_subject(row.database, *table, name) in ignored for name in change.omit):
            continue
        queries = compare(samples, table, [change], deadline)
        if not queries or any(q.after > q.before for q in queries):
            continue
        before = sum(q.before * q.calls for q in queries)
        saved = sum((q.before - q.after) * q.calls for q in queries)
        if change.create_sql:
            variant = tuple(change.keys), tuple(change.omit)
            after = before - saved
            if change.include:
                alternative = plain_costs.get(variant, before)
                if (
                    alternative <= 0
                    or 100 * (alternative - after) < ctx.params.min_gain_pct * alternative
                ):
                    continue
            else:
                plain_costs[variant] = after
            improved = [q for q in queries if q.before > q.after]
            if (
                not before
                or 100 * saved / before < ctx.params.min_gain_pct
                or sum(q.calls for q in improved) < ctx.params.min_calls
                or sum(q.runtime_ms for q in improved) < ctx.params.min_runtime_ms
            ):
                continue
        rank = (saved, len(change.omit), unused.get(change.index_name, 0))
        trials.append((rank, change, queries, before, saved))

    selected: list[IndexChange] = []
    claimed_indexes: set[str] = set()
    improved_queries: set[str] = set()
    best_costs = [s.baseline.root.total_cost for s in samples]
    for _, change, queries, before, saved in sorted(
        trials, key=lambda trial: trial[0], reverse=True
    ):
        names = {change.index_name, *change.omit}
        improved = {q.fingerprint for q in queries if q.after < q.before}
        if claimed_indexes & names or improved_queries & improved:
            continue
        together = [*selected, change]
        if not keeps_foreign_keys(row, together):
            continue
        combined = compare(samples, table, together, deadline) if selected else queries
        if not combined or any(
            previous is None or q.after > min(previous, alone.after)
            for previous, alone, q in zip(best_costs, queries, combined, strict=True)
        ):
            continue
        selected.append(change)
        claimed_indexes.update(names)
        improved_queries.update(improved)
        best_costs = [q.after for q in combined]
        action = {"add": "Add", "change": "Replace", "remove": "Remove"}[change.action]
        title = f"{action} {', '.join(change.omit) if change.omit else change.index_name}"
        reason = (
            f"No scans in {usage_params.lookback_days} days. Replay found no cost increase."
            if change.action == "remove"
            else f"Estimated workload cost falls from {before:,.0f} to {before - saved:,.0f}."
        )
        yield Recommendation(
            queries=queries,
            samples=samples,
            subject=catalog_subject(
                row.database, *table, change.index_name, change.action, *change.omit
            ),
            subject_ref=relation_ref(row.database, *table),
            title=title,
            summary=reason,
            facts={
                "database": row.database,
                "schema_name": row.schema,
                "relation": row.relation,
                "change": change.model_dump(),
                "before": before,
                "saved": saved,
                "total_calls": total_calls,
                "total_queries": total_queries,
                "unattributed_queries": gap.statements,
                "unattributed_calls": gap.calls,
                "affected_queries": sum(
                    q.before != q.after or q.current_path != q.proposed_path for q in queries
                ),
                "since": ctx.since(min(WINDOW_MINUTES, ctx.history_minutes)).isoformat(),
                "until": ctx.now.isoformat(),
                "version": samples[0].catalog.snapshot.version,
                "unused_bytes": unused.get(change.index_name, 0),
                **({"unused_policy": usage_params.model_dump()} if change.omit else {}),
            },
        )


@rule(
    key=RULE_KEY,
    inputs=("statements", "relation_schemas", "tables"),
    title="Index recommendation",
    description="Replay recurring statements with hypothetical index changes.",
    level=Level.SUGGESTION,
    category="indexes",
    cadence_seconds=3600,
    params=RecommendationParams,
)
def index_recommendations(ctx: RuleContext[RecommendationParams]) -> Iterable[Observation]:
    version = (ctx.target.server_version_num or 0) // 10000
    if version not in pgwhatif.versions:
        ctx.incomplete_databases.add("*")
        return
    usage = counter_totals(
        ctx,
        row=Usage,
        group_by=["database", "fingerprint"],
        natural_key=["fingerprint", "database", "username"],
        counters=[("calls", "bigint"), ("total_exec_time_ms", "float8")],
        window_minutes=WINDOW_MINUTES,
        delta_table="collection_statementdelta",
        identity_table="collection_statementidentity",
        extra_where="AND sampled_at <= %(until)s",
        params={"until": ctx.now},
    )
    usage.sort(key=lambda q: (-q["total_exec_time_ms"], q["fingerprint"]))
    active = {q["fingerprint"] for q in usage if q["calls"] > 0}
    if not active:
        return
    refs: dict[int, list[tuple[str, str]]] = defaultdict(list)
    for batch in batched(active, 2000):
        for fp, schema, name in StatementTableRef.objects.filter(
            target=ctx.target, fingerprint__in=batch
        ).values_list("fingerprint", "schema_name", "relation"):
            refs[fp].append((schema, name))
    table_free: set[int] = set()
    for batch in batched(active - refs.keys(), 2000):
        table_free.update(
            StatementText.objects.filter(
                target=ctx.target, fingerprint__in=batch, query_text__iregex=TABLE_FREE_SQL
            ).values_list("fingerprint", flat=True)
        )
    names: dict[tuple[str, str], list[str]] = defaultdict(list)
    referenced_names = {name for references in refs.values() for _, name in references}
    for batch in batched(referenced_names, 2000):
        live = RelationIdentity.objects.filter(
            target=ctx.target,
            relation__in=batch,
            stats_cursor__last_sampled_at__gte=ctx.since(RELATION_STATE_STALENESS_MINUTES),
        )
        for db, schema, name in live.values_list("database", "schema", "relation"):
            names[db, name].append(schema)
    by_table: dict[Table, list[Usage]] = defaultdict(list)
    resolved: dict[tuple[str, int], tuple[tuple[str, str], ...]] = {}
    gaps: dict[str, AttributionGap] = defaultdict(AttributionGap)
    for q in usage:
        db, fp = q["database"], q["fingerprint"]
        if q["calls"] <= 0 or fp in table_free:
            continue
        tables: set[tuple[str, str]] = set()
        exact = True
        for schema, name in refs[fp]:
            matches = names[db, name]
            if schema:
                matches = [schema] if schema in matches else []
            exact &= len(matches) == 1
            tables.update((s, name) for s in matches)
        if tables and exact:
            resolved[db, fp] = tuple(sorted(tables))
        else:
            gaps[db].statements += 1
            gaps[db].calls += q["calls"]
        for schema, name in tables:
            by_table[db, schema, name].append(q)
    ctx.incomplete_databases.update(gaps)
    texts: dict[int, str] = {}
    needed = {q["fingerprint"] for group in by_table.values() for q in group[:MAX_QUERIES]}
    for batch in batched(needed, 2000):
        texts.update(
            StatementText.objects.filter(target=ctx.target, fingerprint__in=batch).values_list(
                "fingerprint", "query_text"
            )
        )

    @lru_cache(maxsize=64)
    def catalog(db: str, references: tuple[tuple[str, str], ...]) -> PlannerCatalogOut:
        return _catalog(
            ctx.target,
            PlannerCatalogIn(
                database=db,
                references=[
                    PlannerReference(name=name, schema=schema or None)
                    for schema, name in references
                ],
            ),
            as_of_ms=int(ctx.now.timestamp() * 1000),
            for_recommendation=True,
        )

    @lru_cache(maxsize=64)
    def replay(db: str, fp: int, calls: int, runtime: float) -> Sample | None:
        check_deadline(deadline)
        tables = resolved.get((db, fp))
        sql = texts.get(fp)
        if (
            not tables
            or not sql
            or sql.endswith(StatementText.TRUNCATION_MARKER)
            or len(refs[fp]) > 256
        ):
            return None
        try:
            # Preserve SQL qualification because table counters miss shadowing views.
            capture = catalog(db, tuple(sorted(refs[fp])))
            if not set(tables).issubset({relation_key(r) for r in capture.snapshot.relations}):
                return None
            plan = pgwhatif.plan(sql, snapshot=capture.snapshot, mode="generic", trace=True)
        except pgwhatif.PlanError as error:
            if str(error) == "collation 100 is not included in the snapshot":
                log.debug(
                    "Skipping fingerprint %s on target %s: database collation unavailable",
                    fp,
                    ctx.target.pk,
                )
            return None
        except HttpError:
            return None
        return Sample(fp, sql, calls, runtime, capture, plan)

    removable: dict[Table, dict[str, int]] = defaultdict(dict)
    from apps.advisors.engine import load_settings, resolve_rule

    unused_key = "index.unused"
    overrides = load_settings(str(ctx.organization.pk), str(ctx.target.pk))
    unused_rule = resolve_rule(REGISTRY[unused_key], overrides.get(unused_key, {}))
    usage_params = UnusedIndexParams.model_validate(unused_rule.params.model_dump())
    ignored = set(
        FindingIgnore.objects.filter(target=ctx.target, rule_key=unused_key).values_list(
            "subject", flat=True
        )
    )
    unknown_usage: set[str] = set()
    usage_databases = {
        db
        for (feed, db), stamp in ctx.reads.items()
        if feed == "index_usage" and stamp and ctx.reads.get(("index_sizes", db))
    }
    # unused_index checks the observation window on the individual index cursor.
    if unused_rule.enabled and usage_databases:
        usage_ctx = RuleContext(
            target=ctx.target,
            organization=ctx.organization,
            now=ctx.now,
            history_minutes=ctx.history_minutes,
            params=usage_params,
            reads=ctx.reads,
        )
        for observation in unused_index(usage_ctx):
            ref = observation.subject_ref or {}
            db = ref.get("database", "")
            if db in usage_databases:
                size = observation.facts["size_bytes"]
                if isinstance(size, int):
                    removable[db, ref["schema"], ref["relation"]][ref["index"]] = size
        unknown_usage = usage_ctx.uncertain_subjects

    outstanding: dict[Table, dict[str, IndexChange]] = defaultdict(dict)
    withdrawn: set[str] = set()
    default_policy = UnusedIndexParams().model_dump()
    for f in Finding.objects.filter(target=ctx.target, rule_key=RULE_KEY).exclude(
        status=Finding.Status.RESOLVED
    ):
        ref = f.subject_ref or {}
        identity = ref.get("database", ""), ref.get("schema", ""), ref.get("relation", "")
        change = IndexChange.model_validate(f.facts["change"])
        if change.omit and (
            identity[0] in gaps
            or not unused_rule.enabled
            or f.facts.get("unused_policy", default_policy) != usage_params.model_dump()
            or any(catalog_subject(*identity, old) in ignored for old in change.omit)
        ):
            # Fresh workload or policy evidence invalidates this proposal even
            # if the replay budget runs out before reaching its table.
            withdrawn.add(f.subject)
        outstanding[identity][f.subject] = change
    deadline = monotonic() + REPLAY_SECONDS

    def evaluate_one(table: Table) -> list[Observation]:
        group = by_table[table]
        calls = sum(q["calls"] for q in group)
        runtime = sum(q["total_exec_time_ms"] for q in group)
        if calls < ctx.params.min_calls or runtime < ctx.params.min_runtime_ms:
            return []
        db, schema, name = table
        row = RelationSchemaSnapshot.objects.filter(
            target=ctx.target, database=db, schema=schema, relation=name
        ).first()
        if row is None:
            ctx.uncertain_subjects.update(outstanding[table])
            ctx.incomplete_databases.add(db)
            return []
        pending = set(outstanding[table])
        indexes = {ix["index_name"]: ix for ix in row.indexes}
        if not row.indexes_truncated:
            for subject, change in outstanding[table].items():
                # Fresh catalog evidence can retire a proposal even if replay is unavailable.
                if change.create_sql:
                    covered = any(
                        plain_btree(ix, schema, name)
                        and covers_keys(ix, change.keys, change.include)
                        for ix in row.indexes
                    )
                else:
                    covered = change.index_name not in indexes
                if covered:
                    pending.discard(subject)
                    continue
                for old in change.omit:
                    ix = indexes.get(old)
                    if not ix:
                        continue
                    old_keys = ix.get("key_columns", [])
                    needs_usage = (
                        change.action == "remove" or old_keys != change.keys[: len(old_keys)]
                    )
                    old_subject = catalog_subject(*table, old)
                    if (
                        needs_usage
                        and unused_rule.enabled
                        and old_subject not in ignored
                        and (db not in usage_databases or old_subject in unknown_usage)
                    ):
                        ctx.uncertain_subjects.add(subject)
        samples = [
            s
            for q in group[:MAX_QUERIES]
            if (s := replay(db, q["fingerprint"], q["calls"], q["total_exec_time_ms"]))
        ]
        if len(samples) < len(group):
            withdrawn.update(s for s in pending if outstanding[table][s].omit)
        if (
            row.columns_truncated
            or row.indexes_truncated
            or not samples
            or sum(s.runtime_ms for s in samples) < 0.8 * runtime
        ):
            ctx.uncertain_subjects.update(pending)
            ctx.incomplete_databases.add(db)
            return []
        if any(
            (r.rows is None or r.pages is None) and not r.partition_by
            for s in samples
            for r in s.catalog.snapshot.relations
        ):
            ctx.uncertain_subjects.update(pending)
            ctx.incomplete_databases.add(db)
            return []
        return list(
            evaluate_table(
                row,
                samples,
                calls,
                len(group),
                gaps.get(db, AttributionGap()),
                {r.name for s in samples for r in s.catalog.snapshot.relations}
                | {
                    ix.name
                    for s in samples
                    for r in s.catalog.snapshot.relations
                    for ix in r.indexes or []
                    if ix.name
                },
                removable[table],
                ctx,
                deadline,
                ignored,
                usage_params,
            )
        )

    # Rotate the first table each hour so a large target cannot starve its tail.
    order = sorted(by_table)
    offset = int(ctx.now.timestamp() // 3600) % max(1, len(order))
    order = order[offset:] + order[:offset]
    for pos, table in enumerate(order):
        try:
            check_deadline(deadline)
            yield from evaluate_one(table)
        except ReplayBudgetExceeded:
            for deferred in order[pos:]:
                ctx.incomplete_databases.add(deferred[0])
                ctx.uncertain_subjects.update(outstanding[deferred])
            break
    ctx.uncertain_subjects.difference_update(withdrawn)
    for subjects in outstanding.values():
        ctx.measured_subjects.update(subjects.keys() - ctx.uncertain_subjects)
