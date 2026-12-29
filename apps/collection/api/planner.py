from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple
from uuid import UUID

import pgwhatif
from asgiref.sync import sync_to_async
from django.db.models import Max, Q, QuerySet
from django.http import HttpRequest
from ninja import Schema
from ninja.errors import HttpError
from ninja.params.functions import Query
from pydantic import Field, TypeAdapter

from apps.ingest.coverage import extended_stats_sources
from apps.targets.models import Target

from ..models import IndexIdentity, RelationColumnStats, RelationIdentity, RelationSchemaSnapshot
from ._common import resolve_block_size, resolve_target, router
from .server_config import _server_settings


@dataclass
class PlannerReference:
    name: str
    schema: str | None = None


class PlannerCatalogIn(Schema):
    database: str = Field(max_length=200)
    references: list[PlannerReference] = Field(max_length=256)
    search_path: str | None = Field(default=None, max_length=4096)


class PlannerCatalogOut(Schema):
    snapshot: pgwhatif.Snapshot
    warnings: list[str]


# Read only planner fields from the JSON stored by the collector.
_column_stats = TypeAdapter(pgwhatif.ColumnStats)
_extended_stat = TypeAdapter(pgwhatif.ExtendedStatistics)
_foreign_key = TypeAdapter(pgwhatif.ForeignKey)
_checks = TypeAdapter(list[pgwhatif.Check])


class _Size(NamedTuple):
    rows: int | None = None
    pages: int | None = None
    catalog_tuples: float | None = None
    catalog_pages: int | None = None
    visible: int | None = None


def _size(
    rows: int | None,
    heap: int | None,
    tuples: float | None,
    analyzed_pages: int | None,
    visible: int | None,
    block_size: int,
) -> _Size:
    pages = None if heap is None else (heap + block_size - 1) // block_size
    if tuples is not None and tuples >= 0 and pages is not None and analyzed_pages:
        rows = round(tuples * pages / analyzed_pages)
    return _Size(rows, pages, tuples, analyzed_pages, visible)


def _total(values: list[int | None]) -> int | None:
    if any(v is None for v in values):
        return None
    return sum(v for v in values if v is not None)


def _relation_filter(keys: set[tuple[str, str]]) -> Q:
    by_schema: dict[str, list[str]] = {}
    for schema, name in sorted(keys):
        by_schema.setdefault(schema, []).append(name)
    query = Q(pk__in=[])
    for schema, names in by_schema.items():
        query |= Q(schema=schema, relation__in=names)
    return query


def _resolve_references(
    rows: QuerySet[RelationSchemaSnapshot], payload: PlannerCatalogIn, major: int
) -> tuple[set[tuple[str, str]], list[str] | None]:
    wanted = {(r.schema, r.name) for r in payload.references if r.schema is not None}
    unqualified = {r.name for r in payload.references if r.schema is None}
    if not unqualified:
        return wanted, None

    captured: dict[str, set[str]] = {}
    omitted: dict[str, set[str]] = {}
    for name, schema, others in rows.filter(relation__in=unqualified).values_list(
        "relation", "schema", "planner_metadata__unmodeled_schemas"
    ):
        captured.setdefault(name, set()).add(schema)
        omitted.setdefault(name, set()).update(others or [])

    if payload.search_path is None:
        inferred = set()
        for name, schemas in captured.items():
            if len(schemas) != 1 or omitted[name]:
                raise HttpError(
                    422, f"Qualify {name} or supply the executing session's resolved search_path."
                )
            (schema,) = schemas
            wanted.add((schema, name))
            inferred.add(schema)
        return wanted, sorted(inferred) if inferred - {"public"} else None

    try:
        path = pgwhatif.parse_search_path(payload.search_path, version=major)
    except pgwhatif.PlanError as exc:
        raise HttpError(422, str(exc)) from exc
    lookup = path if "pg_catalog" in path else ["pg_catalog", *path]

    # Changing the path requires a new catalog if it could select another relation.
    pin_path = False
    for name, schemas in captured.items():
        candidates = schemas | omitted[name]
        first = next((ns for ns in lookup if ns in candidates), None)
        if first in omitted[name]:
            raise HttpError(
                422,
                f"Qualify {name} or supply the executing session's resolved search_path "
                "with a supported table first.",
            )
        if first is not None:
            wanted.add((first, name))
        if candidates != {first}:
            pin_path = True
    return wanted, path if pin_path else None


def _catalog(
    target: Target,
    payload: PlannerCatalogIn,
    *,
    as_of_ms: int | None = None,
    for_recommendation: bool = False,
) -> PlannerCatalogOut:
    database = dict(target=target, database=payload.database)
    schema_rows = RelationSchemaSnapshot.objects.filter(**database)
    major = (
        target.server_version_num // 10000 if target.server_version_num else max(pgwhatif.versions)
    )
    if major not in pgwhatif.versions:
        raise HttpError(422, f"PostgreSQL {major} is unavailable for replay.")
    wanted, resolved_path = _resolve_references(schema_rows, payload, major)
    selected = {
        (rel.schema, rel.relation): rel
        for rel in schema_rows.filter(_relation_filter(wanted)).order_by("schema", "relation")
    }
    warnings: list[str] = []

    def validate_partitions(rows: list[RelationSchemaSnapshot]) -> None:
        if for_recommendation and any(
            rel.is_hypertable or rel.schema == "_timescaledb_internal" for rel in rows
        ):
            raise HttpError(422, "Index recommendations require complete, supported relations.")
        for rel in rows:
            if not rel.is_partitioned or rel.is_hypertable:
                continue
            if rel.partitions_truncated or not (
                rel.partition_strategy
                and (rel.partition_key or rel.planner_metadata.get("partition_definition"))
            ):
                raise HttpError(
                    422,
                    f"Cannot plan {rel.schema}.{rel.relation} with incomplete partition metadata.",
                )

    def load(keys: set[tuple[str, str]]) -> list[RelationSchemaSnapshot]:
        keys.difference_update(selected)
        if for_recommendation and len(selected) + len(keys) > 256:
            raise HttpError(422, "The partition hierarchy exceeds the background replay budget.")
        if not keys:
            return []
        frontier = list(schema_rows.filter(_relation_filter(keys)).order_by("schema", "relation"))
        if len(frontier) != len(keys):
            missing = sorted(keys - {(rel.schema, rel.relation) for rel in frontier})
            schema, name = missing[0]
            raise HttpError(
                422, f"The collected partition definition for {schema}.{name} is missing."
            )
        validate_partitions(frontier)
        selected.update({(rel.schema, rel.relation): rel for rel in frontier})
        return frontier

    def load_children(frontier: list[RelationSchemaSnapshot]) -> list[RelationSchemaSnapshot]:
        frontier = [rel for rel in frontier if rel.is_partitioned and not rel.is_hypertable]
        children = {(p["schema"], p["relation"]) for rel in frontier for p in rel.partitions}
        if frontier:
            parents = {(rel.schema, rel.relation): rel for rel in frontier}
            # Newer rows can reflect ATTACH. Older rows may describe detached partitions.
            child_rows = schema_rows.filter(
                partition_of_relation__in={rel.relation for rel in frontier},
                sampled_at__gte=min(rel.sampled_at for rel in frontier),
            ).values_list(
                "partition_of_schema", "partition_of_relation", "schema", "relation", "sampled_at"
            )
            for ns, name, child_ns, child_name, stamp in child_rows:
                parent = parents.get((ns, name))
                if parent and stamp >= parent.sampled_at:
                    children.add((child_ns, child_name))
        return load(children)

    frontier = list(selected.values())
    validate_partitions(frontier)
    while frontier:
        frontier = load_children(frontier)
    scanned = set(selected)

    # Query Lab can enable constraint_exclusion after loading the catalog.
    frontier = list(selected.values())
    while frontier:
        frontier = load(
            {
                (rel.partition_of_schema, rel.partition_of_relation)
                for rel in frontier
                if rel.partition_of_schema and rel.partition_of_relation
            }
        )

    # A DEFAULT bound is the complement of its siblings' bounds.
    default_parents = {
        (rel.partition_of_schema, rel.partition_of_relation)
        for rel in selected.values()
        if rel.partition_bounds == "DEFAULT"
    }
    load_children([selected[key] for key in default_parents - scanned if key in selected])

    for relation in selected.values():
        if (
            relation.columns_truncated
            or relation.indexes_truncated
            or relation.foreign_keys_truncated
        ):
            raise HttpError(
                422, f"The schema snapshot for {relation.schema}.{relation.relation} is truncated."
            )
        limitations = relation.planner_metadata.get("limitations", [])
        if limitations:
            name = f"{relation.schema}.{relation.relation}"
            raise HttpError(422, f"Cannot replay {name} with {', '.join(limitations)}.")
    linked_children = set()
    for parent_key, parent in selected.items():
        if not parent.is_partitioned or parent.is_hypertable:
            continue
        for child_ref in parent.partitions:
            child = selected.get((child_ref["schema"], child_ref["relation"]))
            if child is None:
                continue
            if (
                (child.partition_of_schema, child.partition_of_relation) != parent_key
                or not child.partition_bounds
                or child.partition_bounds != child_ref.get("bounds")
            ):
                raise HttpError(
                    422,
                    f"The collected partition bounds for {child.schema}.{child.relation} "
                    "are missing or disagree with the parent.",
                )
            linked_children.add((child.schema, child.relation))
    for key, child in selected.items():
        parent = selected.get((child.partition_of_schema, child.partition_of_relation))
        if parent and not parent.is_hypertable and key not in linked_children:
            raise HttpError(
                422, f"The parent snapshot does not list partition {child.schema}.{child.relation}."
            )
    scope = {**database, "relation__in": {name for _, name in selected}}
    block_size = resolve_block_size(str(target.pk))
    _, gucs = _server_settings(str(target.pk))
    supported = pgwhatif.planner_settings(major)
    settings = {g["name"]: g["value"] for g in gucs if g["name"] in supported and g.get("value")}
    # The collector's session settings can differ from the application's.
    settings.pop("TimeZone", None)
    settings.pop("timezone_abbreviations", None)
    settings.pop("DateStyle", None)
    settings.pop("IntervalStyle", None)
    if resolved_path is not None:
        settings.pop("search_path", None)
    else:
        settings["search_path"] = (
            payload.search_path if payload.search_path is not None else "public"
        )
    # pg_settings.setting is already in the GUC's implicit unit. For page-count
    # settings the extracted engines use their compiled block size.
    if block_size != 8192:
        warnings.append(
            f"The target uses {block_size}-byte pages. The planner build uses 8192-byte pages."
        )
    stats_names = {name for _, name in selected} | {
        idx["index_name"]
        for rel in selected.values()
        for idx in rel.indexes
        if "" in idx.get("key_columns", [])
    }
    stats = {
        (s.schema, s.relation): s
        for s in RelationColumnStats.objects.filter(**database, relation__in=stats_names)
    }
    size_names = {name for _, name in selected}
    for rel in selected.values():
        if rel.is_hypertable and not rel.partitions_truncated:
            size_names.update(child["relation"] for child in rel.partitions)
    sizes = {
        (schema, name): _size(rows, heap, tuples, pages, visible, block_size)
        for schema, name, rows, heap, tuples, pages, visible in RelationIdentity.objects.filter(
            **database, relation__in=size_names
        ).values_list(
            "schema",
            "relation",
            "stats_cursor__n_live_tup",
            "size_cursor__heap_bytes",
            "size_cursor__catalog_tuples",
            "size_cursor__catalog_pages",
            "size_cursor__all_visible_pages",
        )
    }
    index_sizes = {
        (schema, name, oid): size
        for schema, name, oid, size in IndexIdentity.objects.filter(
            **scope, size_cursor__index_oid__isnull=False
        ).values_list("schema", "index_name", "size_cursor__index_oid", "size_cursor__size_bytes")
    }
    relations = []
    for key, rel in selected.items():
        collected = stats.get(key)
        scalar_stats = (
            {(c["name"], bool(c.get("inherited"))): c for c in collected.columns}
            if collected
            else {}
        )
        size = sizes.get(key, _Size())
        if rel.is_hypertable:
            # A Timescale chunk is an inheritance child. Model the heap footprint
            # as one ordinary relation; never attach those children as SQL partitions.
            parts = [
                size,
                *(sizes.get((c["schema"], c["relation"]), _Size()) for c in rel.partitions),
            ]
            size = (
                _Size()
                if rel.partitions_truncated
                else _Size(
                    rows=_total([0 if part.pages == 0 else part.rows for part in parts]),
                    pages=_total([part.pages for part in parts]),
                    visible=_total([part.visible for part in parts]),
                )
            )
            warnings.append(
                f"{rel.schema}.{rel.relation} uses collected chunk totals as one table. "
                "TimescaleDB chunk pruning, compression paths, and individual chunk indexes "
                "are unavailable."
            )
            if size.rows is None or size.pages is None:
                warnings.append(f"Chunk totals for {rel.schema}.{rel.relation} are incomplete.")
        elif size.catalog_tuples is None:
            warnings.append(
                f"{rel.schema}.{rel.relation} uses the live-tuple counter. "
                "The catalog row estimate and visibility were unavailable."
            )
        columns = []
        for c in rel.columns:
            s = scalar_stats.get((c["name"], False), {})
            inherited = scalar_stats.get((c["name"], True))
            if rel.is_hypertable and inherited:
                s = inherited
            generated = c.get("generated")
            columns.append(
                pgwhatif.Column(
                    name=c["name"],
                    type=c["data_type"],
                    default_expr=None if generated else c.get("default_expr") or None,
                    generation_expr=c.get("default_expr") if generated else None,
                    generated={"s": "stored", "v": "virtual"}.get(generated),
                    identity={"a": "always", "d": "by default"}.get(c.get("identity")),
                    collation=c.get("collation"),
                    nullable=c["nullable"] or c.get("not_null_unvalidated", False),
                    inherited_stats=_column_stats.validate_python(inherited) if inherited else None,
                    null_frac=s.get("null_frac"),
                    avg_width=s.get("avg_width"),
                    n_distinct=s.get("n_distinct"),
                    correlation=s.get("correlation"),
                )
            )
        column_names = {c.name for c in columns}
        extended_statistics = []
        for obj in collected.extended_statistics if collected else []:
            # Schema and ANALYZE snapshots arrive independently.
            if not column_names.issuperset(obj["columns"]):
                continue
            stat = _extended_stat.validate_python(obj)
            if rel.is_hypertable:
                if not stat.inherited:
                    continue
                stat.inherited = False  # The synthetic heap represents all chunks.
            extended_statistics.append(stat)
        indexes: list[pgwhatif.Index | pgwhatif.IndexDefinition] = []
        for idx in rel.indexes:
            if not idx.get("is_valid", True):
                continue
            name = idx["index_name"]
            exclusion = idx.get("is_exclusion")
            if idx.get("is_unique") and exclusion:
                raise HttpError(
                    422,
                    f"Cannot replay {rel.schema}.{rel.relation} because its constraint "
                    f"{name} uses WITHOUT OVERLAPS, which the planner snapshot cannot represent.",
                )
            definition = idx.get("exclusion_definition") if exclusion else idx["definition"]
            if not definition and exclusion:
                raise HttpError(
                    422, f"The exclusion constraint definition for {name} was not captured."
                )
            index_bytes = (
                None
                if rel.is_hypertable or rel.is_partitioned
                else index_sizes.get((rel.schema, name, idx.get("index_oid")))
            )
            primary = idx.get("is_primary", False)
            immediate = idx.get("is_immediate")
            if idx.get("is_unique") and immediate is None:
                raise HttpError(422, f"The captured index {name} is missing constraint metadata.")
            measured = stats.get((rel.schema, name))
            by_attribute = (
                {c["name"]: c for c in measured.columns if not c.get("inherited")}
                if measured and measured.index_oid and measured.index_oid == idx.get("index_oid")
                else {}
            )
            expression_stats = [
                pgwhatif.IndexColumnStats(
                    position=pos,
                    **{
                        k: values[k]
                        for k in ("null_frac", "avg_width", "n_distinct", "correlation")
                        if k in values
                    },
                )
                for pos, (key_column, attribute) in enumerate(
                    zip(idx.get("key_columns", []), idx.get("attribute_names", []), strict=False), 1
                )
                if not key_column and (values := by_attribute.get(attribute))
            ]
            indexes.append(
                pgwhatif.IndexDefinition(
                    name=name,
                    expression_stats=expression_stats or None,
                    tablespace_options=idx.get("tablespace_options"),
                    constraint=idx.get("constraint"),
                    referenced_by_fk=idx.get("referenced_by_fk", False),
                    constraint_keys=idx.get("key_columns")
                    if not exclusion and (primary or idx.get("constraint"))
                    else None,
                    parent_index=idx.get("parent_index"),
                    parent_schema=idx.get("parent_schema"),
                    primary=primary,
                    immediate=immediate if idx.get("is_unique") or exclusion else True,
                    definition=definition,
                    columns=idx.get("columns", []),
                    pages=None
                    if index_bytes is None
                    else (index_bytes + block_size - 1) // block_size,
                )
            )
        partition = None
        parent = None
        if (
            rel.is_partitioned
            and not rel.is_hypertable
            and rel.partition_strategy
            and (rel.partition_key or rel.planner_metadata.get("partition_definition"))
        ):
            strategy = rel.partition_strategy
            if strategy not in ("range", "list", "hash"):
                raise HttpError(
                    422, f"Unknown partition strategy {strategy!r} on {rel.schema}.{rel.relation}."
                )
            definition = rel.planner_metadata.get("partition_definition") or None
            partition = pgwhatif.PartitionKey(
                strategy=strategy,
                columns=[] if definition else rel.partition_key,
                definition=definition,
            )
        if (
            rel.partition_of_schema,
            rel.partition_of_relation,
        ) in selected and rel.partition_bounds:
            parent = pgwhatif.PartitionParent(
                schema=rel.partition_of_schema,
                name=rel.partition_of_relation,
                bounds=rel.partition_bounds,
            )
        foreign_keys = []
        for fk in rel.foreign_keys:
            if fk.get("not_enforced") or (fk["ref_schema"], fk["ref_relation"]) not in selected:
                continue
            if fk.get("ref_columns"):
                foreign_keys.append(_foreign_key.validate_python(fk))
            else:
                warnings.append(
                    f"Foreign key {fk['name']} lacks referenced columns in this snapshot."
                )
        relations.append(
            pgwhatif.Relation(
                schema=rel.schema,
                name=rel.relation,
                columns=columns,
                reloptions=rel.planner_metadata.get("reloptions") or None,
                access_method=rel.planner_metadata.get("access_method") or None,
                tablespace_options=rel.planner_metadata.get("tablespace_options"),
                rewrite_rules=rel.planner_metadata.get("rewrite_rules") or None,
                checks_incomplete=rel.planner_metadata.get("checks_incomplete", False),
                checks=_checks.validate_python(rel.planner_metadata.get("checks", [])),
                indexes=indexes,
                rows=size.rows,
                pages=size.pages,
                catalog_pages=size.catalog_pages,
                catalog_tuples=size.catalog_tuples,
                all_visible_pages=size.visible,
                partition_by=partition,
                partition_parent=parent,
                foreign_keys=foreign_keys,
                extended_statistics=extended_statistics,
            )
        )
    if relations:
        source = extended_stats_sources(target.pk).get(payload.database)
        if source == "direct":
            warnings.append(
                "Extended statistics cover only tables the monitoring role can see in pg_stats_ext."
            )
        elif source == "failed":
            warnings.append(
                "The latest extended statistics read failed. Earlier estimates may be stale."
            )
        warnings.append(
            "The snapshot uses the latest collected metadata. Session settings can differ."
        )
    metadata = [rel.planner_metadata for rel in selected.values()]
    if not metadata:
        # A table-free expression can still depend on the database collation.
        metadata = [
            schema_rows.order_by("-sampled_at").values_list("planner_metadata", flat=True).first()
            or {}
        ]
    collations = {m.get("collation") or "unknown" for m in metadata}
    if len(collations) > 1:
        raise HttpError(422, "The captured database collations disagree.")
    tablespaces = {tuple(sorted(m.get("database_tablespace_options", []))) for m in metadata}
    if len(tablespaces) > 1:
        raise HttpError(422, "The captured default tablespace settings disagree.")
    return PlannerCatalogOut(
        snapshot=pgwhatif.Snapshot(
            database_collation=collations.pop(),
            search_path=resolved_path,
            require_session_timezone=True,
            require_session_datestyle=True,
            require_session_intervalstyle=True,
            tablespace_options=list(tablespaces.pop()) or None,
            version=target.server_version_num // 10000 if target.server_version_num else None,
            relations=relations,
            settings=settings,
            as_of_unix_ms=as_of_ms,
        ),
        warnings=warnings,
    )


class PlannerDatabase(Schema):
    database: str
    schema_sampled_at: datetime


@router.get(
    "/{target_id}/planner/databases",
    response=list[PlannerDatabase],
    operation_id="planner_databases",
)
async def planner_databases(request: HttpRequest, target_id: UUID) -> list[PlannerDatabase]:
    target = await resolve_target(request, target_id)
    captures = (
        RelationSchemaSnapshot.objects.filter(target=target)
        .values("database")
        .annotate(schema_sampled_at=Max("sampled_at"))
        .order_by("database")
    )
    return [PlannerDatabase(**capture) async for capture in captures]


@router.post(
    "/{target_id}/planner/catalog", response=PlannerCatalogOut, operation_id="planner_catalog"
)
async def planner_catalog(
    request: HttpRequest, target_id: UUID, payload: PlannerCatalogIn
) -> PlannerCatalogOut:
    """Read the latest planning inputs for named relations in a single target database."""
    return await sync_to_async(_catalog)(await resolve_target(request, target_id), payload)


@dataclass
class PlannerTableName:
    schema: str
    name: str
    columns: list[str]


class PlannerCompletionsOut(Schema):
    tables: list[PlannerTableName]
    schemas: list[str]


@router.get(
    "/{target_id}/planner/completions",
    response=PlannerCompletionsOut,
    operation_id="planner_completions",
)
async def planner_completions(
    request: HttpRequest,
    target_id: UUID,
    database: str,
    prefix: str = "",
    namespace: str | None = Query(None, alias="schema"),
    table: str | None = None,
) -> PlannerCompletionsOut:
    """Suggest identifiers at the cursor; read column metadata only for an exact table."""
    target = await resolve_target(request, target_id)
    relations = RelationSchemaSnapshot.objects.filter(target=target, database=database)
    scoped = relations.filter(schema=namespace or "public")
    if table is not None:
        tables = [
            PlannerTableName(schema=table_schema, name=name, columns=[c["name"] for c in columns])
            async for table_schema, name, columns in scoped.filter(relation=table).values_list(
                "schema", "relation", "columns"
            )
        ]
        return PlannerCompletionsOut(tables=tables, schemas=[])

    limit = 50
    schemas: list[str] = []
    if namespace is None:
        schemas = [
            schema
            async for schema in relations.filter(schema__istartswith=prefix)
            .order_by("schema")
            .values_list("schema", flat=True)
            .distinct()[:limit]
        ]
    tables = [
        PlannerTableName(schema=table_schema, name=name, columns=[])
        async for table_schema, name in scoped.filter(relation__istartswith=prefix)
        .order_by("relation")
        .values_list("schema", "relation")[:limit]
    ]
    return PlannerCompletionsOut(tables=tables, schemas=schemas)
