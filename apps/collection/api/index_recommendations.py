from __future__ import annotations

from collections import defaultdict, deque
from datetime import datetime
from typing import Literal
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db.models import JSONField
from django.db.models.expressions import RawSQL
from django.http import HttpRequest
from ninja import Schema
from ninja.errors import HttpError

from apps.advisors.index_replay import IndexChange, QueryEvidence, addition, relation_key
from apps.advisors.models import Finding, IndexRecommendationEvidence, RuleRunState
from apps.advisors.remediation import quote_ident
from apps.targets.models import Target

from ._common import resolve_target, router
from .planner import PlannerCatalogOut, PlannerReference


class IndexRecommendationRow(Schema):
    id: UUID
    database: str
    schema_name: str
    relation: str
    change: IndexChange
    before: float
    saved: float
    affected_queries: int
    unused_bytes: int


class IndexRecommendationsOut(Schema):
    items: list[IndexRecommendationRow]
    evaluated_at: datetime | None
    state: Literal["waiting", "ok", "partial", "error", "disabled", "unsupported"]


class IndexRecommendationDetail(IndexRecommendationRow):
    commands: list[str]
    queries: list[QueryEvidence]
    total_calls: int
    total_queries: int
    unattributed_queries: int = 0
    unattributed_calls: int = 0
    since: datetime
    until: datetime
    version: int
    warnings: list[str]
    status: str
    summary: str


def partition_commands(
    change: IndexChange, schema: str, table: str, catalog: PlannerCatalogOut
) -> list[str]:
    """Build leaves concurrently and attach each complete subtree to its parent."""
    relations = {relation_key(r): r for r in catalog.snapshot.relations}
    root = (schema, table)
    if root not in relations or not relations[root].partition_by:
        return []
    occupied = (
        {r.name for r in catalog.snapshot.relations}
        | {ix.name for r in catalog.snapshot.relations for ix in r.indexes or [] if ix.name}
        | {change.index_name}
    )
    # Reuse the saved key and INCLUDE clauses, including captures from older releases.
    prefix = f"CREATE INDEX {quote_ident(change.index_name)} ON {quote_ident(*root)} "
    if not change.create_sql.startswith(prefix):
        return []
    definition = change.create_sql.removeprefix(prefix)
    children: dict[tuple[str, str], list[tuple[str, str]]] = defaultdict(list)
    for child_key, child in relations.items():
        if parent := child.partition_parent:
            children[relation_key(parent)].append(child_key)
    nodes = deque([(root, change.index_name)])
    seen = {root}
    commands: list[str] = []
    attachments: list[str] = []
    while nodes:
        key, name = nodes.popleft()
        rel = relations[key]
        mode = "" if rel.partition_by else "CONCURRENTLY "
        only = "ONLY " if rel.partition_by else ""
        commands.append(
            f"CREATE INDEX {mode}{quote_ident(name)} ON {only}{quote_ident(*key)} {definition};"
        )
        for child_key in children[key]:
            if child_key in seen:
                return []
            seen.add(child_key)
            child_name = addition(
                *child_key, tuple(change.keys), occupied, tuple(change.include)
            ).index_name
            occupied.add(child_name)
            nodes.append((child_key, child_name))
            attachments.append(
                f"ALTER INDEX {quote_ident(key[0], name)} "
                f"ATTACH PARTITION {quote_ident(child_key[0], child_name)};"
            )
    return commands + list(reversed(attachments))


def _recommendations(target: Target) -> IndexRecommendationsOut:
    import pgwhatif

    from apps.advisors.engine import load_settings
    from apps.advisors.rules.index_recommendations import RULE_KEY

    state = RuleRunState.objects.filter(target=target, rule_key=RULE_KEY).first()
    items = [
        IndexRecommendationRow(id=pk, **facts)
        for pk, facts in Finding.objects.filter(
            target=target, rule_key=RULE_KEY, status=Finding.Status.OPEN
        ).values_list("pk", "facts")
    ]
    items.sort(
        key=lambda row: (-row.saved, -row.unused_bytes, row.database, row.schema_name, row.relation)
    )
    enabled = (
        load_settings(str(target.organization_id), str(target.pk))
        .get(RULE_KEY, {})
        .get("enabled", True)
    )
    status: Literal["waiting", "ok", "partial", "error", "disabled", "unsupported"]
    if not enabled:
        status = "disabled"
    elif (target.server_version_num or 0) // 10000 not in pgwhatif.versions:
        status = "unsupported" if target.server_version_num else "waiting"
    elif state and state.last_status in ("ok", "partial", "error"):
        status = state.last_status
    else:
        status = "waiting"
    return IndexRecommendationsOut(
        items=items if status not in ("disabled", "unsupported") else [],
        evaluated_at=state.last_usable_at if state else None,
        state=status,
    )


@router.get(
    "/{target_id}/index-recommendations",
    response=IndexRecommendationsOut,
    operation_id="list_index_recommendations",
)
async def list_index_recommendations(
    request: HttpRequest, target_id: UUID
) -> IndexRecommendationsOut:
    target = await resolve_target(request, target_id)
    return await sync_to_async(_recommendations)(target)


@router.get(
    "/{target_id}/index-recommendations/{recommendation_id}",
    response=IndexRecommendationDetail,
    operation_id="get_index_recommendation",
)
async def get_index_recommendation(
    request: HttpRequest, target_id: UUID, recommendation_id: UUID
) -> IndexRecommendationDetail:
    target = await resolve_target(request, target_id)
    evidence = await (
        IndexRecommendationEvidence.objects.select_related("finding")
        .defer("catalogs", "catalog_by_query")
        .filter(finding_id=recommendation_id, finding__target=target)
        .exclude(finding__status=Finding.Status.PENDING)
        .afirst()
    )
    if evidence is None:
        raise HttpError(404, "Index recommendation not found")
    finding = evidence.finding
    change = IndexChange.model_validate(finding.facts["change"])
    commands = []
    if change.partitioned:
        catalog = (
            await IndexRecommendationEvidence.objects.filter(pk=evidence.pk)
            .values_list("catalogs__0", flat=True)
            .aget()
        )
        commands = partition_commands(
            change,
            finding.facts["schema_name"],
            finding.facts["relation"],
            PlannerCatalogOut.model_validate(catalog),
        )
    elif change.create_sql:
        commands.append(
            change.create_sql.replace("CREATE INDEX ", "CREATE INDEX CONCURRENTLY ", 1) + ";"
        )
    commands.extend(
        f"DROP INDEX CONCURRENTLY {quote_ident(finding.facts['schema_name'], name)};"
        for name in change.omit
    )
    return IndexRecommendationDetail(
        commands=commands,
        id=finding.pk,
        status=finding.status,
        summary=finding.summary,
        queries=evidence.queries,
        warnings=evidence.warnings,
        **finding.facts,
    )


class IndexReplayOut(Schema):
    catalog: PlannerCatalogOut
    change: IndexChange
    sql: str
    as_of: datetime
    table: PlannerReference
    database: str


@router.get(
    "/{target_id}/index-recommendations/{recommendation_id}/queries/{fingerprint}",
    response=IndexReplayOut,
    operation_id="get_index_replay",
)
async def get_index_replay(
    request: HttpRequest, target_id: UUID, recommendation_id: UUID, fingerprint: str
) -> IndexReplayOut:
    target = await resolve_target(request, target_id)
    evidence = (
        await IndexRecommendationEvidence.objects.annotate(
            replay_catalog=RawSQL(
                "catalogs -> ((catalog_by_query ->> %s)::integer)",
                (fingerprint,),
                output_field=JSONField(),
            )
        )
        .filter(finding_id=recommendation_id, finding__target=target)
        .exclude(finding__status=Finding.Status.PENDING)
        .values("finding__facts", "queries", "replay_catalog")
        .afirst()
    )
    if evidence is None or evidence["replay_catalog"] is None:
        raise HttpError(404, "Recommendation query not found")
    facts = evidence["finding__facts"]
    query = next(q for q in evidence["queries"] if q["fingerprint"] == fingerprint)
    return IndexReplayOut(
        catalog=evidence["replay_catalog"],
        change=facts["change"],
        sql=query["sql"],
        as_of=facts["until"],
        table=PlannerReference(schema=facts["schema_name"], name=facts["relation"]),
        database=facts["database"],
    )
