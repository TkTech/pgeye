from __future__ import annotations

from typing import TYPE_CHECKING, Required, TypedDict

from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.advisors.rules.indexes import CatalogIndex
from apps.collection.api.schemas import StatsRelationRow
from apps.collection.api.table_detail import PlannerColumn

if TYPE_CHECKING:
    from datetime import datetime

    from django.test import AsyncClient

    from apps.collection.models import RelationColumnStats, RelationSchemaSnapshot, TableStateSample
    from apps.targets.models import Target


class ColumnSpec(TypedDict, total=False):
    name: Required[str]
    data_type: str
    nullable: bool
    default_expr: str
    comment: str


def _catalog_column(spec: ColumnSpec, ordinal: int) -> dict[str, str | bool | int]:
    """Fill a terse test spec out to a full catalog column dict."""
    return {
        "ordinal": ordinal,
        "name": spec["name"],
        "data_type": spec.get("data_type", "text"),
        "nullable": spec.get("nullable", True),
        "default_expr": spec.get("default_expr", ""),
        "comment": spec.get("comment", ""),
    }


def _catalog_index(spec: CatalogIndex) -> CatalogIndex:
    """Fill a terse test spec out to a full catalog index dict."""
    name = spec["index_name"]
    cols = spec.get("columns", [])
    return {
        "index_name": name,
        "definition": spec.get("definition", f"CREATE INDEX {name} ON t ({', '.join(cols)})"),
        "is_unique": spec.get("is_unique", False),
        "is_primary": spec.get("is_primary", False),
        "is_valid": spec.get("is_valid", True),
        "method": spec.get("method", "btree"),
        "columns": cols,
    }


async def _seed_schema(
    target: Target,
    *,
    relation: str,
    columns: list[ColumnSpec],
    indexes: list[CatalogIndex] | None = None,
) -> RelationSchemaSnapshot:
    """Seed a relation schema and its indexes for the statistics view."""
    import datetime as dt

    from apps.collection.models import RelationSchemaSnapshot
    from tests.seeds import seed_table_state

    await sync_to_async(seed_table_state)(
        target,
        relation=relation,
        at=timezone.now() - dt.timedelta(seconds=1),
    )
    return await sync_to_async(RelationSchemaSnapshot.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        database="pgeye",
        schema="public",
        relation=relation,
        columns=[_catalog_column(c, i + 1) for i, c in enumerate(columns)],
        indexes=[_catalog_index(i) for i in (indexes or [])],
    )


async def test_dropped_relation_absent_once_state_ages_out(
    authed_client: AsyncClient, target: Target
) -> None:
    """A relation whose schema snapshot lingers (never pruned) but whose last
    state row is older than the staleness bound - dropped or renamed - must
    not appear in the relation list."""
    import datetime as dt

    from apps.collection.models import RelationSchemaSnapshot
    from tests.seeds import seed_table_state

    await _seed_schema(target, relation="live", columns=[{"name": "id"}])
    await sync_to_async(RelationSchemaSnapshot.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        database="pgeye",
        schema="public",
        relation="ghost",
        columns=[_catalog_column({"name": "id"}, 1)],
    )
    await sync_to_async(seed_table_state)(
        target, relation="ghost", at=timezone.now() - dt.timedelta(hours=7)
    )

    r = await authed_client.get(f"/api/collection/{target.id}/statistics/relations")
    assert r.status_code == 200
    names = {row["relation"] for row in r.json()["items"]}
    assert "live" in names
    assert "ghost" not in names


async def _seed_stats(
    target: Target, *, relation: str, columns: list[PlannerColumn], via_helper: bool = True
) -> RelationColumnStats:
    """Attach planner statistics to the selected relation."""
    from apps.collection.models import RelationColumnStats

    return await sync_to_async(RelationColumnStats.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        database="pgeye",
        schema="public",
        relation=relation,
        columns=columns,
        via_helper=via_helper,
    )


async def _seed_bloat(
    target: Target, *, relation: str, n_live: int, n_mod: int = 0
) -> TableStateSample:
    from tests.seeds import seed_table_state

    return await sync_to_async(seed_table_state)(
        target,
        relation=relation,
        n_live_tup=n_live,
        n_mod_since_analyze=n_mod,
    )


def _col(name: str, *, n_distinct: float = -1.0, correlation: float | None = 0.5) -> PlannerColumn:
    """Build a planner column statistic with explicit overrides."""
    return {
        "name": name,
        "inherited": False,
        "null_frac": 0.0,
        "avg_width": 4,
        "n_distinct": n_distinct,
        "correlation": correlation,
    }


async def test_relation_detail_decodes_negative_n_distinct(
    authed_client: AsyncClient, target: Target
) -> None:
    """Convert PostgreSQL's negative distinct-count fraction using the relation's row estimate."""
    await _seed_schema(
        target,
        relation="users",
        columns=[
            {"name": "id", "data_type": "bigint"},
            {"name": "team_id", "data_type": "bigint"},
        ],
    )
    await _seed_stats(
        target,
        relation="users",
        columns=[_col("id", n_distinct=-1.0), _col("team_id", n_distinct=-0.5)],
    )
    await _seed_bloat(target, relation="users", n_live=1000)

    r = await authed_client.get(f"/api/collection/{target.id}/tables/pgeye/public/users")
    assert r.status_code == 200, r.content
    body = r.json()
    by_name = {c["name"]: c for c in body["columns"]}

    assert by_name["id"]["distinct_estimate"] == 1000
    assert by_name["id"]["selectivity"] == 1.0
    assert by_name["team_id"]["distinct_estimate"] == 500
    assert by_name["team_id"]["selectivity"] == 0.5
    assert by_name["id"]["n_distinct"] == -1.0


async def test_relation_detail_decodes_positive_n_distinct(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_schema(target, relation="orders", columns=[{"name": "status", "data_type": "text"}])
    await _seed_stats(target, relation="orders", columns=[_col("status", n_distinct=5.0)])
    await _seed_bloat(target, relation="orders", n_live=1000)

    r = await authed_client.get(f"/api/collection/{target.id}/tables/pgeye/public/orders")
    body = r.json()
    col = body["columns"][0]
    assert col["distinct_estimate"] == 5.0
    assert col["selectivity"] == 0.005


async def test_never_analyzed_column_is_null_not_zero(
    authed_client: AsyncClient, target: Target
) -> None:
    """n_distinct = 0 is Postgres for "never analyzed", which must not read
    as a column with zero distinct values."""
    await _seed_schema(target, relation="fresh", columns=[{"name": "col", "data_type": "text"}])
    await _seed_stats(target, relation="fresh", columns=[_col("col", n_distinct=0.0)])
    await _seed_bloat(target, relation="fresh", n_live=100)

    r = await authed_client.get(f"/api/collection/{target.id}/tables/pgeye/public/fresh")
    col = r.json()["columns"][0]
    assert col["distinct_estimate"] is None
    assert col["selectivity"] is None


async def test_null_correlation_survives_as_null(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_schema(target, relation="t", columns=[{"name": "c", "data_type": "point"}])
    await _seed_stats(target, relation="t", columns=[_col("c", correlation=None)])
    await _seed_bloat(target, relation="t", n_live=10)

    r = await authed_client.get(f"/api/collection/{target.id}/tables/pgeye/public/t")
    assert r.json()["columns"][0]["correlation"] is None


async def test_index_membership_marks_leading_column(
    authed_client: AsyncClient, target: Target
) -> None:
    """Distinguish the leading key from later columns in a multicolumn index."""
    await _seed_schema(
        target,
        relation="events",
        columns=[
            {"name": "tenant_id", "data_type": "bigint"},
            {"name": "created_at", "data_type": "timestamptz"},
            {"name": "payload", "data_type": "jsonb"},
        ],
        indexes=[
            {"index_name": "events_tenant_created_idx", "columns": ["tenant_id", "created_at"]}
        ],
    )
    await _seed_stats(
        target,
        relation="events",
        columns=[_col("tenant_id"), _col("created_at"), _col("payload")],
    )
    await _seed_bloat(target, relation="events", n_live=100)

    r = await authed_client.get(f"/api/collection/{target.id}/tables/pgeye/public/events")
    by_name = {c["name"]: c for c in r.json()["columns"]}

    assert by_name["tenant_id"]["is_indexed"] is True
    assert by_name["tenant_id"]["is_index_leading"] is True
    assert by_name["created_at"]["is_indexed"] is True
    assert by_name["created_at"]["is_index_leading"] is False
    assert by_name["payload"]["is_indexed"] is False
    assert by_name["payload"]["indexes"] == []
    assert by_name["tenant_id"]["data_type"] == "bigint"


async def test_relation_list_reports_partial_analysis(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_schema(
        target,
        relation="users",
        columns=[{"name": "id"}, {"name": "email"}, {"name": "bio"}],
    )
    await _seed_stats(
        target,
        relation="users",
        columns=[_col("id"), _col("email")],
    )

    r = await authed_client.get(f"/api/collection/{target.id}/statistics/relations")
    assert r.status_code == 200, r.content
    row = r.json()["items"][0]
    assert row["total_columns"] == 3
    assert row["analyzed_columns"] == 2


async def test_analyzed_all_null_column_counts_as_analyzed(
    authed_client: AsyncClient, target: Target
) -> None:
    """n_distinct = 0 is an analyzed all-NULL column, not an unanalyzed one, so
    it must not read as permanently incomplete analysis."""
    await _seed_schema(target, relation="nulls", columns=[{"name": "col"}])
    await _seed_stats(target, relation="nulls", columns=[_col("col", n_distinct=0.0)])

    r = await authed_client.get(f"/api/collection/{target.id}/statistics/relations")
    row = {i["relation"]: i for i in r.json()["items"]}["nulls"]

    assert row["total_columns"] == 1
    assert row["analyzed_columns"] == 1


async def test_relation_without_stats_still_listed(
    authed_client: AsyncClient, target: Target
) -> None:
    """A relation the agent could not read must stay visible, otherwise a
    permissions problem looks like a clean cluster."""
    await _seed_schema(target, relation="secret", columns=[{"name": "id"}])
    await _seed_stats(target, relation="secret", columns=[])

    r = await authed_client.get(f"/api/collection/{target.id}/statistics/relations")
    rows = {i["relation"]: i for i in r.json()["items"]}
    assert "secret" in rows
    assert rows["secret"]["analyzed_columns"] == 0
    assert rows["secret"]["stats_sampled_at"] is None


async def test_missing_stats_filter(authed_client: AsyncClient, target: Target) -> None:
    await _seed_schema(target, relation="full", columns=[{"name": "id"}])
    await _seed_stats(target, relation="full", columns=[_col("id")])
    await _seed_schema(target, relation="partial", columns=[{"name": "id"}, {"name": "other"}])
    await _seed_stats(target, relation="partial", columns=[_col("id")])

    r = await authed_client.get(
        f"/api/collection/{target.id}/statistics/relations?missing_stats=true"
    )
    names = [i["relation"] for i in r.json()["items"]]
    assert names == ["partial"]


async def _seed_compared_scans(target: Target) -> datetime:
    """Two relations scanned in the current hour, one of them in the hour
    before too. Returns the end of that earlier hour."""
    import datetime as dt

    from tests.seeds import seed_table_activity

    now = timezone.now()
    for relation in ("steady", "fresh"):
        await _seed_schema(target, relation=relation, columns=[{"name": "id"}])
        await sync_to_async(seed_table_activity)(
            target, relation=relation, at=now - dt.timedelta(minutes=30), seq_scan=7, idx_scan=70
        )
    await sync_to_async(seed_table_activity)(
        target, relation="steady", at=now - dt.timedelta(minutes=90), seq_scan=1, idx_scan=2
    )
    return now - dt.timedelta(minutes=60)


async def _compared_relations(
    authed_client: AsyncClient, target: Target, compare_until: datetime
) -> dict[str, StatsRelationRow]:
    """Request relations for the current and comparison periods."""
    r = await authed_client.get(
        f"/api/collection/{target.id}/statistics/relations",
        {"minutes": 60, "compare_until": compare_until.isoformat()},
    )
    assert r.status_code == 200, r.content
    rows = (StatsRelationRow.model_validate(item) for item in r.json()["items"])
    return {row.relation: row for row in rows}


async def test_relation_list_compares_with_an_earlier_window(
    authed_client: AsyncClient, target: Target
) -> None:
    rows = await _compared_relations(authed_client, target, await _seed_compared_scans(target))
    assert (rows["steady"].seq_scan, rows["steady"].idx_scan) == (7, 70)
    assert rows["steady"].was is not None
    assert rows["steady"].was.model_dump() == {"seq_scan": 1, "idx_scan": 2}


async def test_relation_list_compares_an_idle_relation_as_zeros(
    authed_client: AsyncClient, target: Target
) -> None:
    rows = await _compared_relations(authed_client, target, await _seed_compared_scans(target))
    assert rows["fresh"].idx_scan == 70
    assert rows["fresh"].was is not None
    assert rows["fresh"].was.model_dump() == {"seq_scan": 0, "idx_scan": 0}


async def test_relation_list_omits_was_without_a_comparison(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_compared_scans(target)
    r = await authed_client.get(f"/api/collection/{target.id}/statistics/relations?minutes=60")
    assert r.status_code == 200, r.content
    assert [i["was"] for i in r.json()["items"]] == [None, None]


async def test_coverage_reports_helper_absence(authed_client: AsyncClient, target: Target) -> None:
    await _seed_schema(target, relation="a", columns=[{"name": "id"}])
    await _seed_schema(target, relation="b", columns=[{"name": "id"}])
    await _seed_stats(target, relation="a", columns=[_col("id")], via_helper=False)

    await _seed_stats(target, relation="b", columns=[], via_helper=True)

    r = await authed_client.get(f"/api/collection/{target.id}/statistics/coverage")
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["relations_total"] == 2
    assert body["relations_with_stats"] == 1
    assert body["via_helper"] is False


async def test_extended_coverage_includes_empty_databases(
    authed_client: AsyncClient, target: Target
) -> None:
    from apps.ingest.coverage import record_reads
    from apps.ingest.jobs import _ts_required
    from apps.ingest.proto.pgeye_pb2 import IngestEnvelope

    envelope = IngestEnvelope()
    members = envelope.database_inventory.databases
    members.add(name="empty", extended_stats_via_helper=True)
    members.add(name="limited", extended_stats_via_helper=False)
    members.add(name="unavailable", failed_collectors=["extended_stats"])
    members.add(name="scalar_failure", failed_collectors=["column_stats"])
    members.add(name="unknown")
    await sync_to_async(record_reads)(target.id, envelope, timezone.now(), _ts_required)
    response = await authed_client.get(f"/api/collection/{target.id}/statistics/coverage")
    assert response.json()["extended_stats_sources"] == {
        "empty": "helper",
        "limited": "direct",
        "unavailable": "failed",
        "scalar_failure": "failed",
    }


async def test_coverage_via_helper_requires_all_relations(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_schema(target, relation="a", columns=[{"name": "id"}])
    await _seed_schema(target, relation="b", columns=[{"name": "id"}])
    await _seed_stats(target, relation="a", columns=[_col("id")], via_helper=True)
    await _seed_stats(target, relation="b", columns=[_col("id")], via_helper=False)

    r = await authed_client.get(f"/api/collection/{target.id}/statistics/coverage")
    assert r.json()["via_helper"] is False


async def test_statistics_requires_authentication(client: AsyncClient, target: Target) -> None:
    r = await client.get(f"/api/collection/{target.id}/statistics/relations")
    assert r.status_code in (401, 403)


async def test_statistics_hidden_across_organizations(
    authed_client: AsyncClient, target: Target
) -> None:
    """Statistics for another org's target must 404, not leak. Column names
    and cardinalities describe a customer's schema, so cross-tenant reads
    matter even though no row values are stored."""
    from apps.accounts.models import Membership, Organization, User
    from apps.targets.models import Target, generate_ingest_token

    other_user = await sync_to_async(User.objects.create_user)(
        email="stats-other@z.com", password="otherpass99"
    )
    other_org = await sync_to_async(Organization.objects.create)(
        name="Other", slug="other-org-stats", created_by=other_user
    )
    await sync_to_async(Membership.objects.create)(
        user=other_user, organization=other_org, role=Membership.Role.OWNER
    )
    _, digest = generate_ingest_token()
    other_target = await sync_to_async(Target.objects.create)(
        organization=other_org, name="other-target", ingest_token_hash=digest
    )
    await _seed_schema(other_target, relation="secrets", columns=[{"name": "ssn_hash"}])
    await _seed_stats(other_target, relation="secrets", columns=[_col("ssn_hash")])

    for path in ("statistics/relations", "statistics/coverage"):
        r = await authed_client.get(f"/api/collection/{other_target.id}/{path}")
        assert r.status_code == 404, f"{path} leaked across orgs: {r.status_code}"

    r = await authed_client.get(f"/api/collection/{other_target.id}/tables/pgeye/public/secrets")
    assert r.status_code == 404

    r = await authed_client.get(f"/api/collection/{target.id}/statistics/relations")
    assert "secrets" not in [i["relation"] for i in r.json()["items"]]


async def test_coverage_counts_never_analyzed_and_stale(
    authed_client: AsyncClient, target: Target
) -> None:
    """The two signals that make statistics untrustworthy: never analyzed,
    and modified far past the point autoanalyze should have fired."""
    await _seed_schema(target, relation="fresh", columns=[{"name": "id"}])
    await _seed_stats(target, relation="fresh", columns=[_col("id")])
    await _seed_bloat(target, relation="fresh", n_live=1000, n_mod=5)

    await _seed_schema(target, relation="unanalyzed", columns=[{"name": "id"}])

    await _seed_schema(target, relation="stale", columns=[{"name": "id"}])
    await _seed_stats(target, relation="stale", columns=[_col("id")])
    await _seed_bloat(target, relation="stale", n_live=1000, n_mod=400)

    r = await authed_client.get(f"/api/collection/{target.id}/statistics/coverage")
    body = r.json()
    assert body["relations_total"] == 3
    assert body["relations_never_analyzed"] == 1
    assert body["relations_stale"] == 1
    assert body["columns_total"] == 3
    assert body["columns_analyzed"] == 2


async def test_coverage_uses_the_server_analyze_gucs(
    authed_client: AsyncClient, target: Target
) -> None:
    """The stale flag falls back to the server's autovacuum GUCs, not the
    built-in 50/0.1, so a raised global threshold makes fewer tables look stale."""
    from apps.collection.models import ServerSettingsSnapshot

    await sync_to_async(ServerSettingsSnapshot.objects.create)(
        target=target,
        sampled_at=timezone.now(),
        settings=[{"name": "autovacuum_analyze_threshold", "value": "100000"}],
    )
    await _seed_schema(target, relation="t", columns=[{"name": "id"}])
    await _seed_stats(target, relation="t", columns=[_col("id")])
    await _seed_bloat(target, relation="t", n_live=1000, n_mod=200)

    r = await authed_client.get(f"/api/collection/{target.id}/statistics/coverage")

    assert r.status_code == 200
    assert r.json()["relations_stale"] == 0


async def test_coverage_respects_per_table_analyze_overrides(
    authed_client: AsyncClient, target: Target
) -> None:
    """A table with a tighter reloption becomes stale sooner than the GUC
    default would say, so the override has to win."""
    from apps.collection.models import RelationSchemaSnapshot

    await _seed_schema(target, relation="tight", columns=[{"name": "id"}])
    await sync_to_async(
        RelationSchemaSnapshot.objects.filter(target=target, relation="tight").update
    )(autovacuum_analyze_threshold=10, autovacuum_analyze_scale_factor=0.01)
    await _seed_stats(target, relation="tight", columns=[_col("id")])
    await _seed_bloat(target, relation="tight", n_live=1000, n_mod=60)

    r = await authed_client.get(f"/api/collection/{target.id}/statistics/coverage")
    assert r.json()["relations_stale"] == 1


async def _seed_past_bloat(
    target: Target, *, relation: str, hours_ago: float | int, n_live: int, n_mod: int = 0
) -> TableStateSample:
    """Store a historical table-state sample for schema statistics."""
    import datetime as dt

    from tests.seeds import seed_table_state

    return await sync_to_async(seed_table_state)(
        target,
        relation=relation,
        at=timezone.now() - dt.timedelta(hours=hours_ago),
        n_live_tup=n_live,
        n_mod_since_analyze=n_mod,
    )


def _until_hours_ago(hours: float) -> dict[str, str]:
    import datetime as dt

    return {"until": (timezone.now() - dt.timedelta(hours=hours)).isoformat()}


async def test_relation_list_reads_state_as_of_a_past_range(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_schema(target, relation="users", columns=[{"name": "id"}])
    await _seed_past_bloat(target, relation="users", hours_ago=3, n_live=10, n_mod=4)
    await _seed_past_bloat(target, relation="users", hours_ago=0.5, n_live=50, n_mod=9)

    r = await authed_client.get(
        f"/api/collection/{target.id}/statistics/relations", {"minutes": 60, **_until_hours_ago(2)}
    )
    assert r.status_code == 200, r.content
    (row,) = r.json()["items"]
    assert (row["n_live_tup"], row["n_mod_since_analyze"]) == (10, 4)


async def test_coverage_reads_staleness_as_of_a_past_instant(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_schema(target, relation="t", columns=[{"name": "id"}])
    await _seed_stats(target, relation="t", columns=[_col("id")])
    await _seed_past_bloat(target, relation="t", hours_ago=3, n_live=1000, n_mod=400)

    url = f"/api/collection/{target.id}/statistics/coverage"
    r = await authed_client.get(url, _until_hours_ago(2))
    assert r.status_code == 200, r.content
    assert r.json()["relations_stale"] == 1
    assert (await authed_client.get(url)).json()["relations_stale"] == 0


async def test_zero_column_relations_excluded(authed_client: AsyncClient, target: Target) -> None:
    """TimescaleDB's invalidation tables genuinely have no columns. Counting
    them would show a permanent, unfixable coverage gap."""
    await _seed_schema(target, relation="real", columns=[{"name": "id"}])
    await _seed_stats(target, relation="real", columns=[_col("id")])
    await _seed_schema(target, relation="cache_inval", columns=[])

    r = await authed_client.get(f"/api/collection/{target.id}/statistics/coverage")
    body = r.json()
    assert body["relations_total"] == 1
    assert body["relations_with_stats"] == 1

    r = await authed_client.get(f"/api/collection/{target.id}/statistics/relations")
    assert [i["relation"] for i in r.json()["items"]] == ["real"]


async def test_table_detail_reports_stats_provenance(
    authed_client: AsyncClient, target: Target
) -> None:
    await _seed_schema(target, relation="users", columns=[{"name": "id"}])
    await _seed_stats(target, relation="users", columns=[_col("id")], via_helper=False)

    r = await authed_client.get(f"/api/collection/{target.id}/tables/pgeye/public/users")
    body = r.json()
    assert body["stats_via_helper"] is False
    assert body["stats_sampled_at"] is not None


async def test_table_detail_without_stats_leaves_columns_null(
    authed_client: AsyncClient, target: Target
) -> None:
    """The catalog columns still render; the statistics cells are simply
    absent rather than zero."""
    await _seed_schema(target, relation="bare", columns=[{"name": "id"}])
    await _seed_stats(target, relation="bare", columns=[])

    r = await authed_client.get(f"/api/collection/{target.id}/tables/pgeye/public/bare")
    col = r.json()["columns"][0]
    assert col["null_frac"] is None
    assert col["n_distinct"] is None
    assert col["selectivity"] is None
    assert r.json()["stats_sampled_at"] is None
