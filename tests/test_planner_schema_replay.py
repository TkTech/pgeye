"""Replay the schema metadata sent by an agent through the signed-in catalog endpoint."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pgwhatif
import pytest
from django.utils import timezone

from apps.collection.api.planner import PlannerCatalogOut
from apps.collection.models import RelationSchemaSnapshot
from apps.ingest.jobs import _schema_snapshot_payload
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


async def test_captured_column_default(authed_client: AsyncClient, target: Target) -> None:
    wire = pgeye_pb2.RelationSchemaSnapshot(database_collation="C", relation="orders")
    wire.columns.add(name="k", data_type="integer", default_expr="41", nullable=True)
    response = await capture(authed_client, target, wire)
    root = replay(response, "INSERT INTO orders DEFAULT VALUES")
    assert root.children[0].properties["Output"] == ["41"]


async def test_ordinary_inheritance_requires_refusal(
    authed_client: AsyncClient, target: Target
) -> None:
    parent = pgeye_pb2.RelationSchemaSnapshot(
        database_collation="C", relation="events", planner_limitations=["ordinary inheritance"]
    )
    response = await capture(authed_client, target, parent)
    assert response.status_code == 422 and "ordinary inheritance" in response.json()["detail"]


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
