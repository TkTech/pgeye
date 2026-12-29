"""Replay the schema metadata sent by an agent through the signed-in catalog endpoint."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pgwhatif
import pytest
from asgiref.sync import sync_to_async
from django.db import connection, transaction
from django.utils import timezone

from apps.collection.api.planner import (
    PlannerCatalogIn,
    PlannerCatalogOut,
    PlannerReference,
    _catalog,
)
from apps.collection.models import RelationSchemaSnapshot, ServerSettingsSnapshot
from apps.ingest.jobs import _schema_snapshot_payload, _upsert_relation_schemas
from apps.ingest.proto import pgeye_pb2

if TYPE_CHECKING:
    from django.test import AsyncClient
    from django.test.client import _MonkeyPatchedASGIResponse as ClientResponse
    from pgwhatif import PlanNode

    from apps.targets.models import Target


async def capture(
    client: AsyncClient, target: Target, *tables: pgeye_pb2.RelationSchemaSnapshot
) -> ClientResponse:
    target.server_version_num = 180000
    await target.asave(update_fields=["server_version_num"])
    for table in tables:
        await RelationSchemaSnapshot.objects.acreate(
            target=target,
            database="shop",
            schema="public",
            relation=table.relation,
            sampled_at=timezone.now(),
            **_schema_snapshot_payload(table),
        )
    return await client.post(
        f"/api/collection/{target.pk}/planner/catalog",
        {"database": "shop", "references": [{"schema": "public", "name": tables[0].relation}]},
        content_type="application/json",
    )


def replay(response: ClientResponse, sql: str) -> PlanNode:
    assert response.status_code == 200, response.content
    catalog = PlannerCatalogOut.model_validate(response.json())
    return pgwhatif.plan(sql, snapshot=catalog.snapshot, mode="generic").explain.plan


async def test_replay_cannot_use_the_collectors_session(
    authed_client: AsyncClient, target: Target
) -> None:
    wire = pgeye_pb2.RelationSchemaSnapshot(database_collation="C", relation="orders")
    wire.columns.add(name="id", data_type="integer")
    await capture(authed_client, target, wire)
    now = timezone.now()
    wire.planner_limitations.append("row-level security")
    await RelationSchemaSnapshot.objects.acreate(
        target=target,
        database="shop",
        schema="sales",
        relation="orders",
        sampled_at=now,
        **_schema_snapshot_payload(wire),
    )
    await ServerSettingsSnapshot.objects.acreate(
        target=target,
        sampled_at=now,
        settings=[
            {"name": "search_path", "value": "sales, public"},
            {"name": "TimeZone", "value": "America/New_York"},
        ],
    )
    endpoint = f"/api/collection/{target.pk}/planner/catalog"
    payload = {"database": "shop", "references": [{"name": "orders"}]}
    response = await authed_client.post(endpoint, payload, content_type="application/json")
    assert response.status_code == 422 and "resolved search_path" in response.json()["detail"]

    async def resolve(path: str) -> ClientResponse:
        return await authed_client.post(
            endpoint, {**payload, "search_path": path}, content_type="application/json"
        )

    response = await resolve("public, sales")
    snapshot = PlannerCatalogOut.model_validate(response.json()).snapshot
    assert snapshot.settings is not None and "TimeZone" not in snapshot.settings
    assert [r.schema for r in snapshot.relations] == ["public"]
    assert pgwhatif.plan("SELECT * FROM orders", snapshot=snapshot).root.schema == "public"
    blocked = await resolve("sales, public")
    assert blocked.status_code == 422 and "row-level security" in blocked.json()["detail"]
    invalid = await resolve("public,")
    assert invalid.status_code == 422 and "invalid search_path" in invalid.json()["detail"]


async def test_captured_column_default(authed_client: AsyncClient, target: Target) -> None:
    wire = pgeye_pb2.RelationSchemaSnapshot(database_collation="C", relation="orders")
    wire.columns.add(name="k", data_type="integer", default_expr="41", nullable=True)
    response = await capture(authed_client, target, wire)
    root = replay(response, "INSERT INTO orders DEFAULT VALUES")
    assert root.children[0].properties["Output"] == ["41"]


@pytest.mark.parametrize("limitation", ["ordinary inheritance", "row-level security"])
async def test_unsupported_relation_requires_refusal(
    authed_client: AsyncClient, target: Target, limitation: str
) -> None:
    parent = pgeye_pb2.RelationSchemaSnapshot(
        database_collation="C", relation="events", planner_limitations=[limitation]
    )
    response = await capture(authed_client, target, parent)
    assert response.status_code == 422 and limitation in response.json()["detail"]


async def test_direct_partition_replay(authed_client: AsyncClient, target: Target) -> None:
    parent = pgeye_pb2.RelationSchemaSnapshot(
        relation="events", is_partitioned=True, partition_strategy="range", partition_key=["day"]
    )
    leaf, sibling, fallback = [
        pgeye_pb2.RelationSchemaSnapshot(
            relation=name,
            partition_of_schema="public",
            partition_of_relation="events",
            partition_bounds=bounds,
        )
        for name, bounds in [
            ("e0", "FOR VALUES FROM (0) TO (10)"),
            ("e1", "FOR VALUES FROM (10) TO (20)"),
            ("fallback", "DEFAULT"),
        ]
    ]
    for child in (leaf, sibling, fallback):
        parent.partitions.add(
            schema="public", relation=child.relation, bounds=child.partition_bounds
        )
    for table in (parent, leaf, sibling, fallback):
        table.database_collation = "C"
        table.columns.add(name="day", data_type="integer")
    sibling.planner_limitations.append("row-level security")
    response = await capture(authed_client, target, leaf, parent, sibling, fallback)
    assert replay(response, "SELECT * FROM public.e0").relation_name == "e0"

    url = f"/api/collection/{target.pk}/planner/catalog"

    async def request(name: str) -> ClientResponse:
        return await authed_client.post(
            url,
            {"database": "shop", "references": [{"schema": "public", "name": name}]},
            content_type="application/json",
        )

    blocked = await request("events")
    assert blocked.status_code == 422 and "public.e1" in blocked.json()["detail"]
    rows = RelationSchemaSnapshot.objects.filter(target=target, database="shop")
    sibling.ClearField("planner_limitations")
    await rows.filter(relation="e1").aupdate(**_schema_snapshot_payload(sibling))
    default = await request("fallback")
    snapshot = PlannerCatalogOut.model_validate(default.json()).snapshot
    snapshot.settings = {"constraint_exclusion": "on"}
    sql = "SELECT * FROM public.fallback WHERE day = 12"
    assert pgwhatif.plan(sql, snapshot=snapshot).root.node_type == "Result"

    # Exceed the advisor's 256-relation budget with siblings alone.
    for n in range(2, 260):
        parent.partitions.add(
            schema="public",
            relation=f"e{n}",
            bounds=f"FOR VALUES FROM ({10 * n}) TO ({10 * n + 10})",
        )
    await rows.filter(relation="events").aupdate(**_schema_snapshot_payload(parent))
    catalog = await sync_to_async(_catalog)(
        target,
        PlannerCatalogIn(database="shop", references=[PlannerReference(name="e0")]),
        for_recommendation=True,
    )
    assert {r.name for r in catalog.snapshot.relations} == {"events", "e0"}


async def test_captured_check_prunes_partition(authed_client: AsyncClient, target: Target) -> None:
    parent = pgeye_pb2.RelationSchemaSnapshot(
        database_collation="C",
        relation="events",
        is_partitioned=True,
        partition_strategy="range",
        partition_key=["day"],
    )
    child = pgeye_pb2.RelationSchemaSnapshot(
        database_collation="C",
        relation="recent",
        partition_of_schema="public",
        partition_of_relation="events",
        partition_bounds="FOR VALUES FROM (0) TO (100)",
    )
    child.checks.add(name="positive", expression="v >= 0", validated=True)
    parent.partitions.add(schema="public", relation="recent", bounds=child.partition_bounds)
    for table in (parent, child):
        for name in ("day", "v"):
            table.columns.add(name=name, data_type="integer", nullable=True)
    response = await capture(authed_client, target, parent, child)
    assert replay(response, "SELECT * FROM events WHERE day = 1").relation_name == "recent"
    root = replay(response, "SELECT * FROM events WHERE v < 0")
    assert root.node_type == "Result"
    leaf = await authed_client.post(
        f"/api/collection/{target.pk}/planner/catalog",
        {"database": "shop", "references": [{"schema": "public", "name": "recent"}]},
        content_type="application/json",
    )
    snapshot = PlannerCatalogOut.model_validate(leaf.json()).snapshot
    snapshot.settings = {"constraint_exclusion": "on"}
    assert (
        pgwhatif.plan(
            "SELECT * FROM public.recent WHERE day = 101", snapshot=snapshot
        ).root.node_type
        == "Result"
    )

    # The parent and child are collected independently during partition DDL.
    url = f"/api/collection/{target.pk}/planner/catalog"
    payload = {"database": "shop", "references": [{"schema": "public", "name": "events"}]}
    for table in (parent, child):
        table.database, table.schema = "shop", "public"
    parent.partitions[0].bounds = "FOR VALUES FROM (100) TO (200)"
    await sync_to_async(_upsert_relation_schemas)(target.pk, [parent], timezone.now())
    mixed = await authed_client.post(url, payload, content_type="application/json")
    assert mixed.status_code == 422 and "recent" in mixed.json()["detail"]
    child.partition_bounds = parent.partitions[0].bounds
    await sync_to_async(_upsert_relation_schemas)(target.pk, [child], timezone.now())
    refreshed = await authed_client.post(url, payload, content_type="application/json")
    assert replay(refreshed, "SELECT * FROM events WHERE day = 101").relation_name == "recent"
    parent.ClearField("partitions")
    await sync_to_async(_upsert_relation_schemas)(target.pk, [parent], timezone.now())
    await sync_to_async(_upsert_relation_schemas)(target.pk, [child], timezone.now())
    missing = await authed_client.post(url, payload, content_type="application/json")
    assert (
        missing.status_code == 422
        and "does not list partition public.recent" in missing.json()["detail"]
    )


async def test_non_c_collation_refuses_only_when_needed(
    authed_client: AsyncClient, target: Target
) -> None:
    wire = pgeye_pb2.RelationSchemaSnapshot(
        database_collation="c:en_US.UTF-8/en_US.UTF-8", relation="people"
    )
    wire.columns.add(name="name", data_type="text", nullable=True)
    wire.indexes.add(
        index_name="people_name",
        definition="CREATE INDEX people_name ON public.people (name)",
        is_valid=True,
        columns=["name"],
        key_columns=["name"],
        method="btree",
    )
    response = await capture(authed_client, target, wire)
    assert replay(response, "SELECT * FROM people WHERE name = 'Bob'").relation_name == "people"
    for predicate in ("name LIKE 'bo%'", "lower(name) = lower('Bob')"):
        with pytest.raises(pgwhatif.PlanError, match="collation 100 is not included"):
            replay(response, f"SELECT * FROM people WHERE {predicate}")


async def test_captured_exclusion_uses_constraint_ddl(
    authed_client: AsyncClient, target: Target
) -> None:
    wire = pgeye_pb2.RelationSchemaSnapshot(database_collation="C", relation="bookings")
    wire.columns.add(name="slot", data_type="int4range", nullable=True)
    ddl = (
        "ALTER TABLE public.bookings ADD CONSTRAINT no_overlap "
        "EXCLUDE USING gist (slot WITH &&) DEFERRABLE"
    )
    wire.indexes.add(
        index_name="no_overlap",
        definition="CREATE INDEX no_overlap ON public.bookings USING gist (slot)",
        exclusion_definition=ddl,
        is_valid=True,
        is_exclusion=True,
        constraint_backed=True,
        is_immediate=False,
        columns=["slot"],
        key_columns=["slot"],
    )
    response = await capture(authed_client, target, wire)
    assert response.status_code == 200, response.content
    index = response.json()["snapshot"]["relations"][0]["indexes"][0]
    assert index["definition"] == ddl
    assert index["constraint"] and index["immediate"] is False


async def test_temporal_key_refuses_partial_catalog(
    authed_client: AsyncClient, target: Target
) -> None:
    wire = pgeye_pb2.RelationSchemaSnapshot(database_collation="C", relation="bookings")
    wire.columns.add(name="room", data_type="int4range")
    wire.columns.add(name="slot", data_type="daterange")
    wire.indexes.add(
        index_name="room_slot_key",
        definition="CREATE UNIQUE INDEX room_slot_key ON public.bookings USING gist (room, slot)",
        is_valid=True,
        is_unique=True,
        is_exclusion=True,
        constraint_backed=True,
    )
    response = await capture(authed_client, target, wire)
    assert response.status_code == 422
    assert "room_slot_key uses WITHOUT OVERLAPS" in response.json()["detail"]


type StockCapture = tuple[pgeye_pb2.RelationSchemaSnapshot, str, str, dict[str, str]]


@pytest.fixture
def stock_capture() -> StockCapture:
    relation = "planner_capture_probe"
    select = "SELECT id FROM public.planner_capture_probe"
    collector = (
        Path(__file__).resolve().parents[1]
        / "agent/crates/pgeye-agent/src/collectors/core/relation_schemas.sql"
    )
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(
            "CREATE TABLE public.planner_capture_probe(id integer) WITH (parallel_workers=0)"
        )
        cursor.execute(
            "CREATE RULE skip_insert AS ON INSERT TO public.planner_capture_probe "
            "DO INSTEAD NOTHING"
        )
        cursor.execute('CREATE SCHEMA "View, Shadow"')
        cursor.execute(
            'CREATE VIEW "View, Shadow".planner_capture_probe AS '
            "SELECT * FROM public.planner_capture_probe WHERE false"
        )
        cursor.execute(
            "CREATE RULE skip_delete AS ON DELETE TO public.planner_capture_probe "
            "DO INSTEAD NOTHING"
        )
        cursor.execute("ALTER TABLE public.planner_capture_probe DISABLE RULE skip_delete")
        cursor.execute(
            collector.read_text().replace("{excl}", "c.relname = 'planner_capture_probe'")
        )
        row = dict(zip([col.name for col in cursor.description], cursor.fetchone(), strict=True))
        wire = pgeye_pb2.RelationSchemaSnapshot(
            relation=relation,
            database_collation="C",
            access_method=row["access_method"],
            relation_options=row["relation_options"],
            rewrite_rules=row["rewrite_rules"],
            unmodeled_schemas=row["unmodeled_schemas"],
        )
        wire.columns.add(name="id", data_type="integer", nullable=True)
        gucs = {
            "min_parallel_table_scan_size": "0",
            "parallel_setup_cost": "0",
            "parallel_tuple_cost": "0",
        }
        for name, value in gucs.items():
            cursor.execute("SELECT set_config(%s, %s, true)", [name, value])
        cursor.execute("EXPLAIN (FORMAT JSON) " + select)
        expected = cursor.fetchone()[0]
        if isinstance(expected, str):
            expected = json.loads(expected)
        transaction.set_rollback(True)
    return wire, select, expected[0]["Plan"]["Node Type"], gucs


async def test_stock_capture_replay(
    authed_client: AsyncClient, target: Target, stock_capture: StockCapture
) -> None:
    wire, sql, expected, gucs = stock_capture
    response = await capture(authed_client, target, wire)
    catalog = PlannerCatalogOut.model_validate(response.json()).snapshot
    catalog.settings = gucs
    catalog.relation(wire.relation).resize(10000, pages=45)
    assert pgwhatif.plan(sql, snapshot=catalog).root.node_type == expected == "Seq Scan"
    assert (
        pgwhatif.plan("DELETE FROM public.planner_capture_probe", snapshot=catalog).root.node_type
        == "ModifyTable"
    )

    async def unqualified(path: str | None) -> ClientResponse:
        return await authed_client.post(
            f"/api/collection/{target.pk}/planner/catalog",
            {"database": "shop", "references": [{"name": wire.relation}], "search_path": path},
            content_type="application/json",
        )

    for path in (None, '"View, Shadow", public'):
        blocked = await unqualified(path)
        assert blocked.status_code == 422 and "Qualify" in blocked.json()["detail"]
    for path in ("public", 'PUBLIC, "View, Shadow"'):
        resolved = await unqualified(path)
        assert replay(resolved, "SELECT id FROM planner_capture_probe").schema == "public"
    with pytest.raises(pgwhatif.PlanError, match="INSERT rewrite rule"):
        pgwhatif.plan("INSERT INTO public.planner_capture_probe VALUES (1)", snapshot=catalog)
