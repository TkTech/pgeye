from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from apps.advisors.rules.indexes import CatalogIndex
from tests.advisors.rules.helpers import index_def, run, seed_index, seed_schema

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_unused_index_is_reported(target: Target) -> None:
    seed_index(target, name="idx_users_email", scans=0)

    seed_schema(target, indexes=[index_def("idx_users_email", ["email"])])

    found = run(target, "index.unused")

    assert [o.facts["index_name"] for o in found] == ["idx_users_email"]
    assert "DROP INDEX CONCURRENTLY" in render_text(found[0].remediation)


def test_index_size_alone_cannot_establish_unused_history(target: Target) -> None:
    from tests.seeds import seed_index_size_state

    seed_index_size_state(target, relation="orders", index_name="recent", size_bytes=50 * 1024**2)
    assert run(target, "index.unused", history_days=30) == []


def test_unused_index_snippet_quotes_the_identifier(target: Target) -> None:
    seed_index(target, name='Mixed"Case', relation="Users", scans=0)
    seed_schema(target, relation="Users", indexes=[index_def('Mixed"Case', ["email"])])

    found = run(target, "index.unused")

    assert len(found) == 1
    assert 'DROP INDEX CONCURRENTLY "public"."Mixed""Case";' in render_text(found[0].remediation)


def test_used_index_is_not_reported(target: Target) -> None:
    seed_index(target, name="idx_users_email", scans=5000)
    assert run(target, "index.unused") == []


def test_primary_and_unique_indexes_are_never_unused(target: Target) -> None:
    seed_index(target, name="users_pkey", scans=0, is_primary=True)
    seed_index(target, name="users_email_key", scans=0, is_unique=True)

    assert run(target, "index.unused") == []


def test_small_index_is_below_the_size_floor(target: Target) -> None:
    seed_index(target, name="idx_tiny", scans=0, size=1024)
    assert run(target, "index.unused") == []


def test_partition_leaf_scans_roll_up_to_the_parent(target: Target) -> None:
    """The regression from _NEW_REVIEW.md: a hot partitioned index must never
    read as unused just because the parent row itself shows zero scans."""
    seed_index(target, name="events_ts_idx", relation="events", scans=0)
    seed_index(
        target,
        name="events_2026_01_ts_idx",
        relation="events_2026_01",
        scans=90_000,
        parent_schema="public",
        parent_relation="events",
        parent_index_name="events_ts_idx",
    )

    assert run(target, "index.unused") == []


def _seed_fk_table(
    target: Target,
    *,
    indexes: dict[str, list[str] | CatalogIndex],
    fk_cols: tuple[str, ...] = ("customer_id",),
    legacy: bool = False,
    sizes: dict[str, int] | None = None,
) -> None:
    """Seed an index inventory that can establish or rule out foreign-key coverage."""
    from apps.collection.models import RelationSchemaSnapshot

    RelationSchemaSnapshot.objects.create(
        target=target,
        sampled_at=timezone.now(),
        database="app",
        schema="public",
        relation="orders",
        indexes=[
            ix if isinstance(ix, dict) else index_def(name, ix, legacy=legacy)
            for name, ix in indexes.items()
        ],
        foreign_keys_truncated=0,
        foreign_keys=[
            {
                "name": "orders_customer_fk",
                "columns": list(fk_cols),
                "ref_schema": "public",
                "ref_relation": "customers",
            }
        ]
        if fk_cols
        else [],
    )
    for name in indexes:
        size = (sizes or {}).get(name, 50 * 1024**2)
        seed_index(target, name=name, relation="orders", scans=0, size=size)


def test_sole_fk_covering_index_is_not_unused(target: Target) -> None:
    _seed_fk_table(target, indexes={"orders_customer_idx": ["customer_id", "created_at"]})

    assert run(target, "index.unused") == []


def test_one_of_two_fk_covering_indexes_is_still_unused(target: Target) -> None:
    _seed_fk_table(
        target,
        indexes={
            "orders_customer_idx": ["customer_id"],
            "orders_customer_created_idx": ["customer_id", "created_at"],
        },
    )

    found = {o.facts["index_name"]: o for o in run(target, "index.unused")}

    assert set(found) == {"orders_customer_idx", "orders_customer_created_idx"}
    assert "Keep at least one" in render_text(found["orders_customer_idx"].remediation)


def test_unrelated_unused_index_beside_an_fk_cover_is_still_reported(target: Target) -> None:
    _seed_fk_table(
        target,
        indexes={"orders_customer_idx": ["customer_id"], "orders_created_idx": ["created_at"]},
    )

    found = [o.facts["index_name"] for o in run(target, "index.unused")]

    assert found == ["orders_created_idx"]


def test_trailing_expression_key_is_a_sole_fk_cover(target: Target) -> None:
    _seed_fk_table(target, indexes={"orders_customer_email_idx": ["customer_id", ""]})

    assert run(target, "index.unused") == []


def test_include_column_is_not_an_fk_cover(target: Target) -> None:
    _seed_fk_table(
        target,
        fk_cols=("tenant_id", "customer_id"),
        indexes={
            "orders_tenant_idx": index_def(
                "orders_tenant_idx", ["tenant_id"], include=["customer_id"]
            )
        },
    )

    found = run(target, "index.unused")

    assert [o.facts["index_name"] for o in found] == ["orders_tenant_idx"]
    assert "Keep at least one" not in render_text(found[0].remediation)


def test_snapshot_without_key_columns_blocks_drops_on_an_fk_table(target: Target) -> None:
    _seed_fk_table(
        target,
        indexes={"orders_customer_idx": ["customer_id"], "orders_created_idx": ["created_at"]},
        legacy=True,
    )

    assert run(target, "index.unused") == []


def test_exclusion_constraint_index_is_not_unused(target: Target) -> None:
    _seed_fk_table(
        target,
        fk_cols=(),
        indexes={
            "orders_no_overlap": index_def(
                "orders_no_overlap", ["during"], method="gist", is_exclusion=True
            ),
            "orders_created_idx": ["created_at"],
        },
    )

    found = [o.facts["index_name"] for o in run(target, "index.unused")]

    assert found == ["orders_created_idx"]


def test_sole_fk_cover_does_not_crowd_out_an_eligible_index(target: Target) -> None:
    _seed_fk_table(
        target,
        indexes={"orders_customer_idx": ["customer_id"], "orders_created_idx": ["created_at"]},
        sizes={"orders_customer_idx": 500 * 1024**2, "orders_created_idx": 50 * 1024**2},
    )

    found = [o.facts["index_name"] for o in run(target, "index.unused")]

    assert found == ["orders_created_idx"]


@pytest.mark.parametrize("missing", ["schema", "candidate", "index", "fk", "fk_count"])
def test_unused_requires_complete_schema_for_the_candidate(target: Target, missing: str) -> None:
    """Exercise the unused-index rule with a truncated index inventory."""
    from apps.collection.models import RelationSchemaSnapshot

    seed_index(target, name="orders_parent_idx", relation="orders")
    if missing != "schema":
        RelationSchemaSnapshot.objects.create(
            target=target,
            sampled_at=timezone.now(),
            database="app",
            schema="public",
            relation="orders",
            indexes=[]
            if missing == "candidate"
            else [index_def("orders_parent_idx", ["parent_id"])],
            indexes_truncated=int(missing == "index"),
            foreign_keys_truncated=None if missing == "fk_count" else int(missing == "fk"),
        )
    assert run(target, "index.unused") == []


@pytest.mark.parametrize("child_state", ["idle", "used", "missing", "fk", "truncated"])
def test_native_partition_family_requires_complete_idle_leaves(
    target: Target, child_state: str
) -> None:
    """Leave a partition leaf without sufficient idle history before evaluating the family."""
    from tests.seeds import seed_index_size_state

    seed_index_size_state(
        target, database="app", relation="root", index_name="root_ix", size_bytes=0, is_valid=True
    )
    root, _ = seed_schema(target, relation="root", indexes=[index_def("root_ix", ["k"])])
    root.is_partitioned = True
    root.partitions = [{"schema": "public", "relation": "leaf"}]
    root.partitions_truncated = int(child_state == "truncated")
    root.save()
    if child_state != "missing":
        seed_index(
            target,
            name="leaf_ix",
            relation="leaf",
            scans=int(child_state == "used"),
            parent_schema="public",
            parent_relation="root",
            parent_index_name="root_ix",
        )
        leaf, _ = seed_schema(target, relation="leaf", indexes=[index_def("leaf_ix", ["k"])])
        if child_state == "fk":
            leaf.foreign_keys = [{"name": "leaf_fk", "columns": ["k"]}]
            leaf.save()
    findings = run(target, "index.unused")
    assert len(findings) == int(child_state == "idle")
    if findings:
        assert "DROP INDEX" not in render_text(findings[0].remediation)


def test_later_inventory_removes_dropped_index_from_long_lookback(target: Target) -> None:
    from django.utils import timezone

    from apps.ingest.models import CollectorRead

    seed_index(target, name="gone", scans=0)
    seed_schema(target, indexes=[index_def("gone", ["email"])])
    assert run(target, "index.unused")
    CollectorRead.objects.create(
        target=target, database="app", source="index_sizes", sampled_at=timezone.now()
    )
    assert run(target, "index.unused") == []
