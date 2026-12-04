from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from apps.advisors.rules.indexes import CatalogIndex
from tests.advisors.rules.helpers import index_def, run

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def seed_fk_schema(
    target: Target,
    *,
    fk_cols: list[str],
    index_cols_list: Sequence[list[str]] = (),
    indexes: list[CatalogIndex] | None = None,
    relation: str = "orders",
    rows: int = 50_000,
    parents: tuple[str, str] = ("", ""),
) -> None:
    """Pair the child table's foreign-key definition with its index inventory."""
    from apps.collection.models import RelationSchemaSnapshot
    from tests.seeds import seed_table_state

    RelationSchemaSnapshot.objects.create(
        target=target,
        sampled_at=timezone.now(),
        database="app",
        schema="public",
        relation=relation,
        indexes=indexes
        or [
            index_def(f"ix_{i}", cols, relation=relation) for i, cols in enumerate(index_cols_list)
        ],
        foreign_keys=[
            {
                "name": f"{relation}_customer_fk",
                "columns": fk_cols,
                "ref_schema": "public",
                "ref_relation": "customers",
            }
        ],
    )
    seed_table_state(target, database="app", relation=relation, n_live_tup=rows, parents=parents)


def test_unindexed_fk_is_reported(target: Target) -> None:
    seed_fk_schema(target, fk_cols=["customer_id"], index_cols_list=[["created_at"]])

    found = run(target, "index.fk_unindexed")

    assert len(found) == 1
    assert found[0].facts["constraint"] == "orders_customer_fk"
    assert 'CREATE INDEX CONCURRENTLY "orders_customer_id_idx"' in render_text(found[0].remediation)


def test_covered_fk_is_quiet(target: Target) -> None:
    seed_fk_schema(target, fk_cols=["customer_id"], index_cols_list=[["customer_id", "created_at"]])

    assert run(target, "index.fk_unindexed") == []


def test_permuted_prefix_covers_composite_fk(target: Target) -> None:
    seed_fk_schema(
        target,
        fk_cols=["tenant_id", "customer_id"],
        index_cols_list=[["customer_id", "tenant_id", "created_at"]],
    )

    assert run(target, "index.fk_unindexed") == []


def test_trailing_expression_key_still_covers(target: Target) -> None:
    seed_fk_schema(
        target,
        fk_cols=["customer_id"],
        indexes=[index_def("ix_expr", ["customer_id", ""])],
    )

    assert run(target, "index.fk_unindexed") == []


def test_leading_expression_key_does_not_cover(target: Target) -> None:
    seed_fk_schema(
        target,
        fk_cols=["customer_id"],
        indexes=[index_def("ix_expr", ["", "customer_id"])],
    )

    assert len(run(target, "index.fk_unindexed")) == 1


def test_include_column_does_not_cover(target: Target) -> None:
    seed_fk_schema(
        target,
        fk_cols=["tenant_id", "customer_id"],
        indexes=[index_def("ix_inc", ["tenant_id"], include=["customer_id"])],
    )

    assert len(run(target, "index.fk_unindexed")) == 1


def test_partial_index_does_not_cover(target: Target) -> None:
    index = index_def("ix_part", ["customer_id"])
    index["definition"] += " WHERE (deleted_at IS NULL)"
    seed_fk_schema(target, fk_cols=["customer_id"], indexes=[index])

    assert len(run(target, "index.fk_unindexed")) == 1


def test_snapshot_without_key_columns_is_not_judged(target: Target) -> None:
    seed_fk_schema(
        target,
        fk_cols=["customer_id"],
        indexes=[index_def("ix_0", ["created_at"], legacy=True)],
    )

    assert run(target, "index.fk_unindexed") == []


def test_small_table_fk_is_quiet(target: Target) -> None:
    seed_fk_schema(target, fk_cols=["customer_id"], index_cols_list=[["created_at"]], rows=500)

    assert run(target, "index.fk_unindexed") == []


def test_dropped_table_fk_is_quiet(target: Target) -> None:
    seed_fk_schema(target, fk_cols=["customer_id"], index_cols_list=[["created_at"]])
    from apps.collection.models import TableStateSample

    TableStateSample.objects.all().delete()

    assert run(target, "index.fk_unindexed") == []


def test_truncated_indexes_cannot_establish_a_missing_fk_index(target: Target) -> None:
    from apps.collection.models import RelationSchemaSnapshot

    seed_fk_schema(target, fk_cols=["customer_id"], index_cols_list=[["created_at"]])
    RelationSchemaSnapshot.objects.filter(target=target).update(indexes_truncated=1)
    assert run(target, "index.fk_unindexed") == []


@pytest.mark.parametrize("covered", [0, 1, 2])
def test_partition_fk_uses_family_rows_and_leaf_indexes(target: Target, covered: int) -> None:
    """Combine family row estimates with the index coverage of individual leaves."""
    from apps.collection.models import RelationSchemaSnapshot

    seed_fk_schema(target, relation="root", fk_cols=["customer"], rows=0)
    RelationSchemaSnapshot.objects.filter(target=target, relation="root").update(
        is_partitioned=True
    )
    seed_fk_schema(
        target, relation="middle", fk_cols=["customer"], rows=0, parents=("public", "root")
    )
    RelationSchemaSnapshot.objects.filter(target=target, relation="middle").update(
        is_partitioned=True, partition_of_schema="public", partition_of_relation="root"
    )
    for i, name in enumerate(("child1", "child2")):
        seed_fk_schema(
            target,
            relation=name,
            fk_cols=["customer"],
            rows=6000,
            parents=("public", "root"),
            index_cols_list=[["customer"]] if i < covered else [],
        )
        RelationSchemaSnapshot.objects.filter(target=target, relation=name).update(
            partition_of_schema="public", partition_of_relation="middle"
        )
    findings = run(target, "index.fk_unindexed")
    assert [o.facts["relation"] for o in findings] == ([] if covered == 2 else ["root"])
    if findings:
        assert findings[0].facts["live_rows"] == 12000
        assert "CONCURRENTLY" not in render_text(findings[0].remediation)
