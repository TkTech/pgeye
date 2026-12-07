from __future__ import annotations

from typing import NamedTuple
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db.models import Q
from django.http import HttpRequest
from ninja import Schema
from ninja.errors import HttpError
from pydantic import Field

from apps.ingest.coverage import extended_stats_sources
from apps.targets.models import Target

from ..models import IndexIdentity, RelationColumnStats, RelationIdentity, RelationSchemaSnapshot
from ._common import resolve_block_size, resolve_target, router
from .server_config import _server_settings


class PlannerReference(Schema):
    name: str
    schema_name: str | None = None


class PlannerCatalogIn(Schema):
    database: str = Field(max_length=200)
    references: list[PlannerReference] = Field(max_length=256)


class PlannerScalars(Schema):
    null_frac: float | None = None
    n_distinct: float | None = None
    avg_width: int | None = None
    correlation: float | None = None


class PlannerColumn(PlannerScalars):
    name: str
    type: str
    nullable: bool
    inherited_stats: PlannerScalars | None = None


class PlannerPartition(Schema):
    strategy: str
    columns: list[str]


class PlannerParent(Schema):
    schema_name: str
    name: str
    bounds: str


class PlannerForeignKey(Schema):
    name: str
    columns: list[str]
    ref_schema: str
    ref_relation: str
    ref_columns: list[str]


class PlannerDistinctCount(Schema):
    columns: list[str]
    count: float


class PlannerFunctionalDependency(Schema):
    determinants: list[str]
    dependent: str
    degree: float


class PlannerExtendedStatistics(Schema):
    columns: list[str]
    inherited: bool
    ndistinct: list[PlannerDistinctCount]
    dependencies: list[PlannerFunctionalDependency]


class PlannerIndex(Schema):
    primary: bool = False
    immediate: bool = True
    name: str
    definition: str
    columns: list[str]
    pages: int | None = None


class PlannerRelation(Schema):
    schema_name: str
    name: str
    rows: int | None
    pages: int | None
    catalog_tuples: float | None
    catalog_pages: int | None
    all_visible_pages: int | None
    partition_by: PlannerPartition | None
    partition_parent: PlannerParent | None
    extended_statistics: list[PlannerExtendedStatistics] = Field(default_factory=list)
    foreign_keys: list[PlannerForeignKey]
    columns: list[PlannerColumn]
    indexes: list[PlannerIndex]


class PlannerCatalogOut(Schema):
    version: int | None
    relations: list[PlannerRelation]
    settings: dict[str, str]
    warnings: list[str]


_COST_SETTINGS = {
    "search_path",
    "seq_page_cost",
    "random_page_cost",
    "cpu_tuple_cost",
    "cpu_index_tuple_cost",
    "cpu_operator_cost",
    "effective_cache_size",
    "work_mem",
    "hash_mem_multiplier",
    "effective_io_concurrency",
    "parallel_setup_cost",
    "parallel_tuple_cost",
    "parallel_leader_participation",
    "max_parallel_workers_per_gather",
    "min_parallel_table_scan_size",
    "min_parallel_index_scan_size",
    "join_collapse_limit",
    "from_collapse_limit",
    "geqo",
    "geqo_threshold",
    "geqo_seed",
    "cursor_tuple_fraction",
    "recursive_worktable_factor",
}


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


def _catalog(
    target: Target, payload: PlannerCatalogIn, *, for_recommendation: bool = False
) -> PlannerCatalogOut:
    database = dict(target=target, database=payload.database)
    schema_rows = RelationSchemaSnapshot.objects.filter(**database)
    wanted: dict[str, set[str | None]] = {}
    for ref in payload.references:
        wanted.setdefault(ref.name, set()).add(ref.schema_name)
    selected = {
        (rel.schema, rel.relation): rel
        for rel in schema_rows.filter(relation__in=wanted).order_by("schema", "relation")
        if None in wanted[rel.relation] or rel.schema in wanted[rel.relation]
    }
    frontier = list(selected.values())
    warnings: list[str] = []
    while frontier:
        if for_recommendation and any(
            rel.is_hypertable
            or rel.schema == "_timescaledb_internal"
            or rel.columns_truncated
            or rel.indexes_truncated
            or rel.foreign_keys_truncated
            for rel in frontier
        ):
            raise HttpError(422, "Index recommendations require complete, supported relations.")
        frontier = [rel for rel in frontier if rel.is_partitioned and not rel.is_hypertable]
        for rel in frontier:
            if rel.partitions_truncated or not (rel.partition_strategy and rel.partition_key):
                raise HttpError(
                    422,
                    f"Cannot plan {rel.schema}.{rel.relation} with incomplete partition metadata.",
                )
        children = {(p["schema"], p["relation"]) for rel in frontier for p in rel.partitions}
        children.difference_update(selected)
        if for_recommendation and len(selected) + len(children) > 256:
            raise HttpError(422, "The partition hierarchy exceeds the background replay budget.")
        if not children:
            break
        query = Q(pk__in=[])
        for schema in sorted({key[0] for key in children}):
            query |= Q(schema=schema, relation__in=[name for ns, name in children if ns == schema])
        frontier = list(schema_rows.filter(query).order_by("schema", "relation"))
        if len(frontier) != len(children):
            missing = sorted(children - {(rel.schema, rel.relation) for rel in frontier})
            schema, name = missing[0]
            raise HttpError(
                422, f"The collected partition definition for {schema}.{name} is missing."
            )
        selected.update({(rel.schema, rel.relation): rel for rel in frontier})
    for parent_key, parent in selected.items():
        if not parent.is_partitioned or parent.is_hypertable:
            continue
        for child_ref in parent.partitions:
            child = selected[child_ref["schema"], child_ref["relation"]]
            if (
                child.partition_of_schema,
                child.partition_of_relation,
            ) != parent_key or not child.partition_bounds:
                raise HttpError(
                    422,
                    f"The collected partition bounds for {child.schema}.{child.relation} "
                    "are incomplete.",
                )
    scope = {**database, "relation__in": {name for _, name in selected}}
    block_size = resolve_block_size(str(target.pk))
    _, gucs = _server_settings(str(target.pk))
    settings = {
        g["name"]: g["value"]
        for g in gucs
        if (g["name"] in _COST_SETTINGS or g["name"].startswith("enable_")) and g.get("value")
    }
    # pg_settings.setting is already in the GUC's implicit unit. For page-count
    # settings the extracted engines use their compiled block size.
    if block_size != 8192:
        warnings.append(
            f"The target uses {block_size}-byte pages. The planner build uses 8192-byte pages."
        )
    stats = {(s.schema, s.relation): s for s in RelationColumnStats.objects.filter(**scope)}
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
        (schema, table, index): size
        for schema, table, index, size in IndexIdentity.objects.filter(**scope).values_list(
            "schema", "relation", "index_name", "size_cursor__size_bytes"
        )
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
            columns.append(
                PlannerColumn(
                    name=c["name"],
                    type=c["data_type"],
                    nullable=c["nullable"] or c.get("not_null_unvalidated", False),
                    inherited_stats=PlannerScalars.model_validate(inherited) if inherited else None,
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
            stat = PlannerExtendedStatistics.model_validate(obj)
            if rel.is_hypertable:
                if not stat.inherited:
                    continue
                stat.inherited = False  # The synthetic heap represents all chunks.
            extended_statistics.append(stat)
        indexes = []
        for idx in rel.indexes:
            if not idx.get("is_valid", True):
                continue
            name = idx["index_name"]
            if idx.get("is_unique") and idx.get("is_exclusion"):
                warnings.append(f"Temporal index {name} uses WITHOUT OVERLAPS and was omitted.")
                continue
            index_bytes = None if rel.is_hypertable else index_sizes.get((*key, name))
            primary = idx.get("is_primary", False)
            immediate = idx.get("is_immediate")
            if idx.get("is_unique") and immediate is None:
                warnings.append(
                    f"The agent did not capture whether {name} is deferrable. "
                    "The simulation treats it as an ordinary unique index. Update the agent "
                    "to capture its constraint semantics."
                )
            indexes.append(
                PlannerIndex(
                    name=name,
                    primary=primary and immediate is not None,
                    immediate=immediate if idx.get("is_unique") and immediate is not None else True,
                    definition=idx["definition"],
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
            and rel.partition_key
        ):
            partition = PlannerPartition(strategy=rel.partition_strategy, columns=rel.partition_key)
        if (
            rel.partition_of_schema,
            rel.partition_of_relation,
        ) in selected and rel.partition_bounds:
            parent = PlannerParent(
                schema_name=rel.partition_of_schema,
                name=rel.partition_of_relation,
                bounds=rel.partition_bounds,
            )
        if rel.columns_truncated or rel.indexes_truncated or rel.foreign_keys_truncated:
            warnings.append(f"The schema snapshot for {rel.schema}.{rel.relation} is truncated.")
        foreign_keys = []
        for fk in rel.foreign_keys:
            if fk.get("not_enforced") or (fk["ref_schema"], fk["ref_relation"]) not in selected:
                continue
            if fk.get("ref_columns"):
                foreign_keys.append(PlannerForeignKey.model_validate(fk))
            else:
                warnings.append(
                    f"Foreign key {fk['name']} lacks referenced columns in this snapshot."
                )
        relations.append(
            PlannerRelation(
                schema_name=rel.schema,
                name=rel.relation,
                columns=columns,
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
    return PlannerCatalogOut(
        version=target.server_version_num // 10000 if target.server_version_num else None,
        relations=relations,
        settings=settings,
        warnings=warnings,
    )


@router.post(
    "/{target_id}/planner/catalog", response=PlannerCatalogOut, operation_id="planner_catalog"
)
async def planner_catalog(
    request: HttpRequest, target_id: UUID, payload: PlannerCatalogIn
) -> PlannerCatalogOut:
    """Read the latest planning inputs for named relations in a single target database."""
    return await sync_to_async(_catalog)(await resolve_target(request, target_id), payload)


class PlannerTableName(Schema):
    schema_name: str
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
    schema_name: str | None = None,
    table: str | None = None,
) -> PlannerCompletionsOut:
    """Suggest identifiers at the cursor; read column metadata only for an exact table."""
    target = await resolve_target(request, target_id)
    relations = RelationSchemaSnapshot.objects.filter(target=target, database=database)
    scoped = relations.filter(schema=schema_name or "public")
    if table is not None:
        tables = [
            PlannerTableName(schema_name=schema, name=name, columns=[c["name"] for c in columns])
            async for schema, name, columns in scoped.filter(relation=table).values_list(
                "schema", "relation", "columns"
            )
        ]
        return PlannerCompletionsOut(tables=tables, schemas=[])

    limit = 50
    schemas: list[str] = []
    if schema_name is None:
        schemas = [
            schema
            async for schema in relations.filter(schema__istartswith=prefix)
            .order_by("schema")
            .values_list("schema", flat=True)
            .distinct()[:limit]
        ]
    tables = [
        PlannerTableName(schema_name=schema, name=name, columns=[])
        async for schema, name in scoped.filter(relation__istartswith=prefix)
        .order_by("relation")
        .values_list("schema", "relation")[:limit]
    ]
    return PlannerCompletionsOut(tables=tables, schemas=schemas)
