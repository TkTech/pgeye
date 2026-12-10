from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.collection.models import (
    RelationColumnStats,
    RelationIdentity,
    RelationSchemaSnapshot,
    RelationSizeCursor,
    TableStatsCursor,
)
from apps.ingest.jobs import _schema_snapshot_payload
from apps.ingest.proto import pgeye_pb2
from apps.targets.models import Target

if TYPE_CHECKING:
    from django.test import AsyncClient


async def test_planner_catalog_scopes_relations_and_excludes_sampled_values(
    authed_client: AsyncClient, target: Target
) -> None:
    now = timezone.now()
    for database, schema in (("shop", "sales"), ("shop", "private"), ("other", "sales")):
        await RelationSchemaSnapshot.objects.acreate(
            planner_metadata={"collation": "C"},
            target=target,
            database=database,
            schema=schema,
            relation="orders",
            sampled_at=now,
            columns=[
                {"name": name, "data_type": "bigint", "nullable": False}
                for name in ("id", "account")
            ],
        )
    response = await authed_client.post(
        f"/api/collection/{target.pk}/planner/catalog",
        {"database": "shop", "references": []},
        content_type="application/json",
    )
    assert response.json()["snapshot"]["database_collation"] == "C"
    ident = await RelationIdentity.objects.acreate(
        target=target, database="shop", schema="sales", relation="orders"
    )
    await RelationSizeCursor.objects.acreate(
        identity=ident,
        last_sampled_at=now,
        heap_bytes=8192 * 64,
        catalog_tuples=1000,
        catalog_pages=32,
        all_visible_pages=10,
    )
    await RelationColumnStats.objects.acreate(
        target=target,
        database="shop",
        schema="sales",
        relation="orders",
        sampled_at=now,
        extended_statistics=[
            {
                "columns": ["id", "account"],
                "inherited": False,
                "ndistinct": [{"columns": ["id", "account"], "count": 100}],
                "dependencies": [{"determinants": ["id"], "dependent": "account", "degree": 0.8}],
                "most_common_vals": ["private sample"],
            },
            {"columns": ["id", "dropped_column"]},
        ],
        columns=[
            {
                "name": "id",
                "n_distinct": -1,
                "avg_width": 8,
                "null_frac": 0,
                "correlation": 1,
                "most_common_vals": ["private sample"],
            }
        ],
    )
    url = f"/api/collection/{target.pk}/planner/catalog"
    payload = {"database": "shop", "references": [{"schema": "sales", "name": "orders"}]}
    response = await authed_client.post(url, payload, content_type="application/json")
    assert response.status_code == 200, response.content
    (relation,) = response.json()["snapshot"]["relations"]
    assert (relation["schema"], relation["rows"], relation["pages"]) == ("sales", 2000, 64)
    assert relation["all_visible_pages"] == 10
    assert relation["columns"][0]["n_distinct"] == -1
    (stats,) = relation["extended_statistics"]
    assert stats["ndistinct"] == [{"columns": ["id", "account"], "count": 100}]
    assert stats["dependencies"] == [
        {"determinants": ["id"], "dependent": "account", "degree": 0.8}
    ]
    assert b"private sample" not in response.content
    assert b"most_common_vals" not in response.content
    databases = await authed_client.get(f"/api/collection/{target.pk}/planner/databases")
    assert [entry["database"] for entry in databases.json()] == ["other", "shop"]
    assert all(entry["schema_sampled_at"] for entry in databases.json())
    names = await authed_client.get(
        f"/api/collection/{target.pk}/planner/completions", {"database": "shop"}
    )
    assert names.status_code == 200
    assert names.json() == {"tables": [], "schemas": ["private", "sales"]}
    endpoint = f"/api/collection/{target.pk}/planner/completions"
    names = await authed_client.get(
        endpoint, {"database": "shop", "schema": "sales", "prefix": "ORD"}
    )
    assert names.json()["tables"] == [{"schema": "sales", "name": "orders", "columns": []}]
    columns = await authed_client.get(
        endpoint, {"database": "shop", "schema": "sales", "table": "orders"}
    )
    assert columns.json()["tables"][0]["columns"] == ["id", "account"]
    await authed_client.alogout()
    unauthorized = await authed_client.post(url, payload, content_type="application/json")
    assert unauthorized.status_code in (401, 403)


async def test_planner_rejects_incomplete_partition_hierarchy(
    authed_client: AsyncClient, target: Target
) -> None:
    parent = await RelationSchemaSnapshot.objects.acreate(
        planner_metadata={"collation": "C"},
        target=target,
        database="shop",
        schema="public",
        relation="events",
        sampled_at=timezone.now(),
        is_partitioned=True,
        partition_strategy="range",
        partition_key=["day"],
        partitions=[{"schema": "public", "relation": "events_1"}],
    )
    url = f"/api/collection/{target.pk}/planner/catalog"
    payload = {"database": "shop", "references": [{"name": "events"}]}
    missing = await authed_client.post(url, payload, content_type="application/json")
    assert missing.status_code == 422
    assert "events_1" in missing.json()["detail"]
    await RelationSchemaSnapshot.objects.acreate(
        planner_metadata={"collation": "C"},
        target=target,
        database="shop",
        schema="public",
        relation="events_1",
        sampled_at=timezone.now(),
        partition_of_schema="public",
        partition_of_relation="events",
    )
    unbounded = await authed_client.post(url, payload, content_type="application/json")
    assert unbounded.status_code == 422
    assert "partition bounds" in unbounded.json()["detail"]
    parent.partitions_truncated = True
    await parent.asave(update_fields=["partitions_truncated"])
    truncated = await authed_client.post(url, payload, content_type="application/json")
    assert truncated.status_code == 422
    assert "incomplete partition metadata" in truncated.json()["detail"]


async def test_hypertable_models_chunk_totals_without_partition_bounds(
    authed_client: AsyncClient, target: Target
) -> None:
    now = timezone.now()
    await RelationSchemaSnapshot.objects.acreate(
        planner_metadata={"collation": "C"},
        target=target,
        database="shop",
        schema="public",
        relation="sales",
        sampled_at=now,
        is_hypertable=True,
        partitions=[{"schema": "chunks", "relation": "s1", "bounds": ""}],
        columns=[{"name": "id", "data_type": "integer", "nullable": False}],
    )
    for schema, name, pages, rows in (("public", "sales", 0, 0), ("chunks", "s1", 10, 240)):
        identity = await RelationIdentity.objects.acreate(
            target=target, database="shop", schema=schema, relation=name
        )
        await RelationSizeCursor.objects.acreate(
            identity=identity,
            last_sampled_at=now,
            catalog_pages=pages,
            catalog_tuples=rows,
            heap_bytes=pages * 8192,
            all_visible_pages=pages,
        )
        await TableStatsCursor.objects.acreate(
            identity=identity, last_sampled_at=now, n_live_tup=rows
        )
    response = await authed_client.post(
        f"/api/collection/{target.pk}/planner/catalog",
        {"database": "shop", "references": [{"name": "sales"}]},
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    (relation,) = response.json()["snapshot"]["relations"]
    assert (relation["rows"], relation["pages"], relation["all_visible_pages"]) == (240, 10, 10)
    assert relation["partition_by"] is None
    assert any("chunk pruning" in warning for warning in response.json()["warnings"])


@pytest.mark.parametrize("immediate", [True, False, None])
async def test_primary_key_metadata(
    authed_client: AsyncClient, target: Target, immediate: bool | None
) -> None:
    index = pgeye_pb2.TableIndexDef(
        index_name="orders_pkey",
        definition="CREATE UNIQUE INDEX orders_pkey ON public.orders (id)",
        is_valid=True,
        is_primary=True,
        is_unique=True,
    )
    if immediate is not None:
        index.is_immediate = immediate
    wire = pgeye_pb2.RelationSchemaSnapshot(database_collation="C", indexes=[index])
    await RelationSchemaSnapshot.objects.acreate(
        target=target,
        database="shop",
        schema="public",
        relation="orders",
        sampled_at=timezone.now(),
        **_schema_snapshot_payload(wire),
    )
    result = await authed_client.post(
        f"/api/collection/{target.pk}/planner/catalog",
        {"database": "shop", "references": [{"name": "orders"}]},
        content_type="application/json",
    )
    if immediate is None:
        assert result.status_code == 422
        return
    assert result.status_code == 200, result.content
    captured = result.json()["snapshot"]["relations"][0]["indexes"][0]
    assert captured["primary"] and captured["immediate"] is immediate


async def test_planner_constraint_metadata(authed_client: AsyncClient, target: Target) -> None:
    wire = pgeye_pb2.RelationSchemaSnapshot(
        database_collation="C",
    )
    wire.columns.add(name="during", data_type="daterange", not_null_unvalidated=True)
    wire.indexes.add(
        index_name="history_pkey",
        definition="CREATE UNIQUE INDEX history_pkey ON public.history USING gist (tenant, during)",
        is_valid=True,
        is_primary=True,
        is_unique=True,
        is_exclusion=True,
    )
    wire.foreign_keys.add(
        name="prior",
        columns=["tenant"],
        ref_schema="public",
        ref_relation="history",
        ref_columns=["tenant"],
        not_enforced=True,
    )
    wire.foreign_keys.add(
        name="parent_fk",
        columns=["tenant"],
        ref_schema="public",
        ref_relation="history",
        ref_columns=["id"],
        inherited=True,
    )
    await RelationSchemaSnapshot.objects.acreate(
        target=target,
        database="shop",
        schema="public",
        relation="history",
        sampled_at=timezone.now(),
        **_schema_snapshot_payload(wire),
    )
    response = await authed_client.post(
        f"/api/collection/{target.pk}/planner/catalog",
        {"database": "shop", "references": [{"name": "history"}]},
        content_type="application/json",
    )
    assert response.status_code == 200, response.content
    result = response.json()
    table = result["snapshot"]["relations"][0]
    assert table["columns"][0]["nullable"] is True
    assert table["indexes"] == []
    assert [fk["name"] for fk in table["foreign_keys"]] == ["parent_fk"]
    assert any("history_pkey" in message for message in result["warnings"])
