from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from uuid import uuid4

import pgwhatif
import pytest
from asgiref.sync import async_to_sync, sync_to_async
from django.db import connection
from django.utils import timezone

from apps.advisors.engine import _run_one, resolve_rule
from apps.advisors.index_replay import access_paths, addition
from apps.advisors.models import (
    Finding,
    FindingIgnore,
    IndexRecommendationEvidence,
    RuleRunState,
    RuleSetting,
)
from apps.advisors.rules.base import REGISTRY
from apps.advisors.rules.index_recommendations import RULE_KEY
from apps.advisors.rules.indexes import CatalogIndex
from apps.collection.api.index_recommendations import partition_commands
from apps.collection.api.planner import PlannerCatalogOut
from apps.collection.models import (
    RelationColumnStats,
    RelationIdentity,
    RelationSchemaSnapshot,
    RelationSizeCursor,
    StatementTableRef,
    StatementText,
    TableStatsCursor,
)
from apps.ingest.models import CollectorRead
from tests.advisors.rules.helpers import index_def, seed_index
from tests.seeds import seed_statement_delta

if TYPE_CHECKING:
    from django.test import AsyncClient

    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def seed_workload(
    target: Target, sql: str, indexes: list[CatalogIndex], *, schema: str = "public"
) -> RelationSchemaSnapshot:
    now = timezone.now()
    target.server_version_num = 180002
    target.save(update_fields=["server_version_num"])
    row = RelationSchemaSnapshot.objects.create(
        planner_metadata={"collation": "C"},
        target=target,
        database="app",
        schema=schema,
        relation="orders",
        sampled_at=now,
        indexes=indexes,
        foreign_keys_truncated=0,
        columns=[
            {"name": name, "data_type": "integer", "nullable": False} for name in ("id", "status")
        ],
    )
    identity = RelationIdentity.objects.create(
        target=target, database="app", schema=schema, relation="orders"
    )
    TableStatsCursor.objects.create(identity=identity, last_sampled_at=now, n_live_tup=1000000)
    RelationSizeCursor.objects.create(
        identity=identity,
        last_sampled_at=now,
        catalog_tuples=1000000,
        catalog_pages=10000,
        all_visible_pages=8000,
        heap_bytes=81920000,
    )
    RelationColumnStats.objects.create(
        target=target,
        database="app",
        schema=schema,
        relation="orders",
        sampled_at=now,
        columns=[{"name": "id", "n_distinct": -1}, {"name": "status", "n_distinct": 5}],
    )
    StatementText.objects.create(target=target, fingerprint=21, query_text=sql)
    StatementTableRef.objects.create(
        target=target, fingerprint=21, schema_name=schema, relation="orders"
    )
    seed_statement_delta(target, database="app", fingerprint=21, calls=500, total_exec_time_ms=3000)
    for source in ("statements", "relation_schemas", "tables", "index_usage", "index_sizes"):
        CollectorRead.objects.create(
            target=target,
            source=source,
            database="" if source == "statements" else "app",
            sampled_at=now,
            first_sampled_at=now - timedelta(days=20),
        )
    return row


def evaluate(target: Target, now: datetime | None = None, *, expected_status: str = "ok") -> None:
    rule = resolve_rule(REGISTRY[RULE_KEY], {})
    state = RuleRunState.objects.filter(target=target, rule_key=RULE_KEY).first()
    _run_one(target, rule, state, now or timezone.now(), notify=False)
    state = RuleRunState.objects.get(target=target, rule_key=RULE_KEY)
    assert state.last_status == expected_status, state.last_error


def advance_collector_reads(target: Target) -> datetime:
    now = timezone.now() + timedelta(seconds=10)
    CollectorRead.objects.filter(target=target).update(sampled_at=now)
    return now


async def test_saved_recommendation_and_replay_survive_resolution(
    target: Target, authed_client: AsyncClient
) -> None:
    row = await sync_to_async(seed_workload)(
        target, "SELECT id FROM public.orders WHERE id = $1", []
    )
    await sync_to_async(evaluate)(target)
    root = f"/api/collection/{target.pk}/index-recommendations"
    listing = await authed_client.get(root)
    assert listing.status_code == 200
    (rec,) = listing.json()["items"]
    assert rec["change"]["action"] == "add"
    assert rec["saved"] > 0 and rec["affected_queries"] == 1
    assert "queries" not in rec
    detail = root + "/" + rec["id"]
    evidence = (await authed_client.get(detail)).json()
    (q,) = evidence["queries"]
    assert q["calls"] == 500 and q["after"] < q["before"]
    replay_url = detail + "/queries/21"
    original = (await authed_client.get(replay_url)).json()

    row.indexes = [index_def("orders_id_idx", ["id"])]
    await row.asave(update_fields=["indexes"])
    now = await sync_to_async(advance_collector_reads)(target)
    await sync_to_async(evaluate)(target, now)
    assert (await authed_client.get(root)).json()["items"] == []
    assert (await authed_client.get(detail)).json()["status"] == "resolved"
    assert (await authed_client.get(replay_url)).json() == original
    assert (await authed_client.get(detail + "/queries/22")).status_code == 404
    await authed_client.alogout()
    assert (await authed_client.get(replay_url)).status_code in (401, 403)


@pytest.fixture
def open_removal(target: Target) -> Finding:
    name = "orders_status_idx"
    seed_workload(target, "SELECT sum(id) FROM public.orders", [index_def(name, ["status"])])
    seed_index(target, relation="orders", name=name)
    # The index already has a full usage history when statement collection starts.
    CollectorRead.objects.filter(target=target, source="statements").update(
        first_sampled_at=timezone.now() - timedelta(days=1)
    )
    evaluate(target)
    finding = Finding.objects.get(target=target, rule_key=RULE_KEY)
    assert finding.status == Finding.Status.OPEN and finding.facts["change"]["action"] == "remove"
    assert finding.facts["change"]["omit"] == [name]
    assert finding.facts["saved"] == 0 and finding.facts["unused_bytes"] > 0
    return finding


@pytest.mark.parametrize("has_text", [True, False])
def test_missing_references_withdraw_an_open_removal(
    target: Target, open_removal: Finding, has_text: bool
) -> None:
    if has_text:
        StatementText.objects.create(
            target=target, fingerprint=22, query_text="SELECT status FROM orders WHERE status = $1"
        )
    seed_statement_delta(
        target, database="app", fingerprint=22, calls=5000, total_exec_time_ms=9000
    )
    evaluate(target, advance_collector_reads(target), expected_status="partial")
    open_removal.refresh_from_db()
    assert open_removal.status == Finding.Status.RESOLVED
    assert not Finding.objects.filter(target=target, rule_key=RULE_KEY, status="open").exists()


def test_saved_replay_preserves_inferred_search_path(target: Target) -> None:
    seed_workload(
        target, 'SELECT id FROM "Sales, East".orders WHERE id = $1', [], schema="Sales, East"
    )
    StatementText.objects.create(
        target=target, fingerprint=22, query_text="SELECT id FROM orders WHERE id = $1"
    )
    StatementTableRef.objects.create(target=target, fingerprint=22, relation="orders")
    seed_statement_delta(target, database="app", fingerprint=22, calls=500, total_exec_time_ms=3000)
    evaluate(target)

    evidence = IndexRecommendationEvidence.objects.get(finding__target=target)
    assert {q["fingerprint"] for q in evidence.queries} == {"21", "22"}
    for query in evidence.queries:
        key = evidence.catalog_by_query[query["fingerprint"]]
        snapshot = PlannerCatalogOut.model_validate(evidence.catalogs[key]).snapshot
        assert snapshot.search_path == (["Sales, East"] if query["fingerprint"] == "22" else None)
        plan = pgwhatif.plan(query["sql"], snapshot=snapshot)
        assert access_paths(plan, {("Sales, East", "orders")})


def test_unqualified_query_can_be_shadowed_by_a_view(target: Target) -> None:
    row = seed_workload(target, "SELECT id FROM public.orders WHERE id = $1", [])
    row.planner_metadata["unmodeled_schemas"] = ["archive"]
    row.save(update_fields=["planner_metadata"])
    StatementText.objects.create(
        target=target, fingerprint=22, query_text="SELECT id FROM orders WHERE id = $1"
    )
    StatementTableRef.objects.create(target=target, fingerprint=22, relation="orders")
    seed_statement_delta(target, database="app", fingerprint=22, calls=100, total_exec_time_ms=300)
    evaluate(target)
    evidence = IndexRecommendationEvidence.objects.get(finding__target=target)
    assert [q["fingerprint"] for q in evidence.queries] == ["21"]


def test_incomplete_attribution_allows_only_additions(
    target: Target, authed_client: AsyncClient
) -> None:
    seed_workload(
        target,
        "SELECT id FROM orders WHERE status = $1 ORDER BY id LIMIT 10",
        [index_def("orders_status_idx", ["status"])],
    )
    evaluate(target)
    replacement = Finding.objects.get(target=target, rule_key=RULE_KEY)
    change = replacement.facts["change"]
    assert change["action"] == "change" and change["omit"] == ["orders_status_idx"]
    assert change["keys"] == ["status", "id"]
    (query,) = IndexRecommendationEvidence.objects.get(finding=replacement).queries
    assert query["after"] < query["before"]

    # The first statement has no references. The second names a relation for
    # which we have no catalog. Neither can safely be assigned to a table.
    for fp, sql in [(22, "SELECT look_up_orders()"), (23, "SELECT * FROM archived_orders")]:
        StatementText.objects.create(target=target, fingerprint=fp, query_text=sql)
        seed_statement_delta(
            target, database="app", fingerprint=fp, calls=100, total_exec_time_ms=5
        )
    StatementTableRef.objects.create(target=target, fingerprint=23, relation="archived_orders")
    evaluate(target, advance_collector_reads(target), expected_status="partial")
    replacement.refresh_from_db()
    assert replacement.status == Finding.Status.RESOLVED
    addition = Finding.objects.get(target=target, rule_key=RULE_KEY, status="open")
    report = async_to_sync(authed_client.get)(
        f"/api/collection/{target.pk}/index-recommendations/{addition.pk}"
    ).json()
    assert report["change"]["action"] == "add" and not report["change"]["omit"]
    assert (report["total_queries"], report["total_calls"]) == (1, 500)
    assert (report["unattributed_queries"], report["unattributed_calls"]) == (2, 200)


def test_only_unattributed_work_in_the_same_database_blocks_removals(target: Target) -> None:
    name = "orders_status_idx"
    seed_workload(target, "SELECT sum(id) FROM public.orders", [index_def(name, ["status"])])
    seed_index(target, relation="orders", name=name)
    for fp, sql in [(22, "begin transaction;"), (23, "SELECT $1"), (24, "SELECT 1; SELECT f()")]:
        StatementText.objects.create(target=target, fingerprint=fp, query_text=sql)
        seed_statement_delta(
            target,
            database="other" if fp == 24 else "app",
            fingerprint=fp,
            calls=100,
            total_exec_time_ms=10,
        )
    evaluate(target, expected_status="partial")
    finding = Finding.objects.get(target=target, rule_key=RULE_KEY, status="open")
    assert finding.facts["change"]["action"] == "remove"
    assert finding.facts["unattributed_queries"] == 0


@pytest.mark.parametrize("scans, unique", [(30, False), (0, True)], ids=["used", "unique"])
def test_used_or_unique_index_is_kept(target: Target, scans: int, unique: bool) -> None:
    ix = index_def("orders_status_idx", ["status"], is_unique=unique)
    seed_workload(target, "SELECT sum(id) FROM public.orders", [ix])
    seed_index(target, relation="orders", name="orders_status_idx", scans=scans, is_unique=unique)
    evaluate(target)
    assert not Finding.objects.filter(target=target, rule_key=RULE_KEY).exists()


def test_partitioned_parent_recommends_one_index_and_replays_leaf_scans(
    target: Target, authed_client: AsyncClient
) -> None:
    parent = seed_workload(target, "SELECT id FROM public.orders WHERE id = $1", [])
    parent.is_partitioned = True
    parent.partition_strategy = "range"
    parent.partition_key = ["status"]
    parent.partitions = [{"schema": "public", "relation": "orders_active", "bounds": "DEFAULT"}]
    parent.save()
    now = timezone.now()
    RelationSchemaSnapshot.objects.create(
        planner_metadata={"collation": "C"},
        target=target,
        database="app",
        schema="public",
        relation="orders_active",
        sampled_at=now,
        partition_of_schema="public",
        partition_of_relation="orders",
        partition_bounds="DEFAULT",
        columns=parent.columns,
    )
    ident = RelationIdentity.objects.create(
        target=target, database="app", schema="public", relation="orders_active"
    )
    RelationSizeCursor.objects.create(
        identity=ident,
        last_sampled_at=now,
        catalog_pages=20000,
        catalog_tuples=1000000,
        heap_bytes=20000 * 8192,
        all_visible_pages=10000,
    )
    evaluate(target)
    finding = Finding.objects.get(target=target, rule_key=RULE_KEY)
    assert finding.facts["relation"] == "orders"
    assert finding.facts["change"]["partitioned"] is True
    query = IndexRecommendationEvidence.objects.get(finding=finding).queries[0]
    assert query["after"] < query["before"] and query["proposed_path"]
    response = async_to_sync(authed_client.get)(
        f"/api/collection/{target.pk}/index-recommendations/{finding.pk}"
    )
    assert response.status_code == 200
    parent_sql, leaf_sql, attach = response.json()["commands"]
    assert ' ON ONLY "public"."orders" ' in parent_sql
    assert (
        leaf_sql.startswith("CREATE INDEX CONCURRENTLY ") and '"public"."orders_active"' in leaf_sql
    )
    assert attach.startswith("ALTER INDEX ") and " ATTACH PARTITION " in attach

    # A missing leaf index can change the plan even when the parent catalog is complete.
    RelationSchemaSnapshot.objects.filter(target=target, relation="orders_active").update(
        indexes_truncated=1
    )
    later = advance_collector_reads(target)
    previous = finding.last_evidence_at
    _run_one(target, resolve_rule(REGISTRY[RULE_KEY], {}), None, later, notify=False)
    finding.refresh_from_db()
    assert finding.status == Finding.Status.OPEN and finding.last_evidence_at == previous


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT absent_extension(id) FROM public.orders",
        "SELECT id FROM public.orders WHERE id = $1 /* truncated */",
    ],
)
def test_incomplete_replay_keeps_previous_evidence(target: Target, sql: str) -> None:
    seed_workload(target, "SELECT id FROM public.orders WHERE id = $1", [])
    evaluate(target)
    finding = Finding.objects.get(target=target, rule_key=RULE_KEY)
    before = finding.last_evidence_at
    StatementText.objects.filter(target=target).update(query_text=sql)
    now = advance_collector_reads(target)
    _run_one(target, resolve_rule(REGISTRY[RULE_KEY], {}), None, now, notify=False)
    finding.refresh_from_db()
    assert finding.status == "open" and finding.last_evidence_at == before
    assert RuleRunState.objects.get(target=target, rule_key=RULE_KEY).last_status in (
        "partial",
        "skipped",
    )
    # Applying an equivalent index under a different name retires the advice even
    # when this query still cannot replay.
    RelationSchemaSnapshot.objects.filter(target=target).update(
        indexes=[index_def("applied", ["id"])]
    )
    _run_one(target, resolve_rule(REGISTRY[RULE_KEY], {}), None, now, notify=False)
    finding.refresh_from_db()
    assert finding.status == Finding.Status.RESOLVED


def test_usage_outage_preserves_removal(target: Target, open_removal: Finding) -> None:
    previous = open_removal.last_evidence_at
    now = advance_collector_reads(target)
    CollectorRead.objects.filter(target=target, source="index_usage").update(
        sampled_at=now - timedelta(days=1)
    )
    _run_one(target, resolve_rule(REGISTRY[RULE_KEY], {}), None, now, notify=False)
    open_removal.refresh_from_db()
    assert open_removal.status == Finding.Status.OPEN and open_removal.last_evidence_at == previous


@pytest.mark.parametrize(
    "enabled, params",
    [(False, {}), (True, {"lookback_days": 35}), (True, {"min_size_bytes": 1024**3})],
    ids=["disabled", "longer-lookback", "minimum-size"],
)
def test_policy_withdraws_removal(
    target: Target, open_removal: Finding, enabled: bool, params: dict[str, int]
) -> None:
    RuleSetting.objects.create(
        organization=target.organization,
        target=target,
        rule_key="index.unused",
        enabled=enabled,
        params=params,
    )
    evaluate(target, advance_collector_reads(target))
    open_removal.refresh_from_db()
    assert open_removal.status == Finding.Status.RESOLVED


def test_ignoring_unused_index_withdraws_removal(target: Target, open_removal: Finding) -> None:
    FindingIgnore.objects.create(
        organization=target.organization,
        target=target,
        rule_key="index.unused",
        subject="app/public.orders.orders_status_idx",
    )
    evaluate(target, advance_collector_reads(target))
    open_removal.refresh_from_db()
    assert open_removal.status == Finding.Status.RESOLVED


def test_replay_budget_preserves_previous_finding(
    target: Target, monkeypatch: pytest.MonkeyPatch
) -> None:
    from importlib import import_module

    seed_workload(target, "SELECT id FROM public.orders WHERE id = $1", [])
    evaluate(target)
    finding = Finding.objects.get(target=target, rule_key=RULE_KEY)
    before = finding.last_evidence_at
    monkeypatch.setattr(
        import_module("apps.advisors.rules.index_recommendations"), "REPLAY_SECONDS", 0
    )
    now = advance_collector_reads(target)
    _run_one(target, resolve_rule(REGISTRY[RULE_KEY], {}), None, now, notify=False)
    finding.refresh_from_db()
    assert finding.status == Finding.Status.OPEN and finding.last_evidence_at == before


def test_variable_width_projection_is_not_an_include_candidate(target: Target) -> None:
    row = seed_workload(target, "SELECT payload FROM public.orders WHERE id = $1", [])
    row.columns.append({"name": "payload", "data_type": "jsonb", "nullable": True})
    row.save()
    evaluate(target)
    change = Finding.objects.get(target=target, rule_key=RULE_KEY).facts["change"]
    assert change["keys"] == ["id"] and change["include"] == []


def test_partition_commands_build_a_valid_multilevel_index() -> None:
    schema = "advisor_" + uuid4().hex
    rows = []
    for name, parent, key in [
        ("root", None, "day"),
        ("branch", "root", "id"),
        ("leaf", "branch", None),
    ]:
        rows.append(
            pgwhatif.Relation(
                schema=schema,
                name=name,
                rows=0,
                pages=0,
                catalog_tuples=0,
                catalog_pages=0,
                all_visible_pages=0,
                partition_by=pgwhatif.PartitionKey(strategy="range", columns=[key])
                if key
                else None,
                partition_parent=pgwhatif.PartitionParent(
                    schema=schema, name=parent, bounds="DEFAULT"
                )
                if parent
                else None,
                foreign_keys=[],
                indexes=[],
                columns=[],
            )
        )
    catalog = PlannerCatalogOut(snapshot=pgwhatif.Snapshot(version=18, relations=rows), warnings=[])
    change = addition(schema, "root", ("id",), set(), ("day",))
    with connection.cursor() as cursor:
        cursor.execute(f"CREATE SCHEMA {schema}")
        try:
            cursor.execute(
                f"CREATE TABLE {schema}.root (id int, day date) PARTITION BY RANGE (day)"
            )
            cursor.execute(
                f"CREATE TABLE {schema}.branch PARTITION OF {schema}.root DEFAULT "
                "PARTITION BY RANGE (id)"
            )
            cursor.execute(f"CREATE TABLE {schema}.leaf PARTITION OF {schema}.branch DEFAULT")
            for command in partition_commands(change, schema, "root", catalog):
                cursor.execute(command)
            cursor.execute(
                "SELECT count(*), bool_and(indisvalid) FROM pg_index "
                "JOIN pg_class ON oid=indexrelid WHERE relnamespace=%s::regnamespace",
                [schema],
            )
            assert cursor.fetchone() == (3, True)
        finally:
            cursor.execute(f"DROP SCHEMA {schema} CASCADE")


def test_independent_lookups_on_one_table_can_both_be_recommended(target: Target) -> None:
    seed_workload(target, "SELECT id FROM public.orders WHERE id = $1", [])
    RelationColumnStats.objects.filter(target=target).update(
        columns=[{"name": "id", "n_distinct": -1}, {"name": "status", "n_distinct": -1}]
    )
    StatementText.objects.create(
        target=target,
        fingerprint=22,
        query_text="SELECT status FROM public.orders WHERE status = $1",
    )
    StatementTableRef.objects.create(
        target=target, fingerprint=22, schema_name="public", relation="orders"
    )
    seed_statement_delta(target, database="app", fingerprint=22, calls=500, total_exec_time_ms=3000)
    evaluate(target)
    changes = Finding.objects.filter(target=target, rule_key=RULE_KEY).values_list(
        "facts__change", flat=True
    )
    assert {tuple(c["keys"]) for c in changes} == {("id",), ("status",)}
