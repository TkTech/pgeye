from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from apps.advisors.rules.indexes import CatalogIndex
from tests.advisors.rules.helpers import run, seed_index, seed_schema
from tests.seeds import seed_table_state

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def index_def(
    name: str, columns: list[str], *, method: str = "btree", definition: str = "", **flags: bool
) -> CatalogIndex:
    return {
        "index_name": name,
        "definition": definition or f"CREATE INDEX {name} ON public.users USING btree (...)",
        "columns": columns,
        "key_columns": columns,
        "method": method,
        "is_unique": flags.get("is_unique", False),
        "is_primary": flags.get("is_primary", False),
        "is_valid": flags.get("is_valid", True),
    }


def test_redundant_index_is_detected(target: Target) -> None:
    """Compare candidate definitions on the same relation and inspect the reported pair."""
    seed_schema(
        target,
        indexes=[
            index_def("idx_a", ["tenant_id"]),
            index_def("idx_ab", ["tenant_id", "created_at"]),
        ],
    )
    seed_index(target, name="idx_a", size=50 * 1024**2)

    assert run(target, "index.redundant") == []
    seed_index(target, name="idx_ab", size=60 * 1024**2)
    found = run(target, "index.redundant")

    assert len(found) == 1
    assert found[0].facts["index_name"] == "idx_a"
    assert found[0].facts["covered_by"] == "idx_ab"
    assert "DROP INDEX" not in render_text(found[0].remediation)
    assert "redundant" not in found[0].title.lower()


def test_redundant_index_ignores_an_invalid_covering(target: Target) -> None:
    """An invalid index answers nothing, so it can't justify dropping another."""
    seed_schema(
        target,
        indexes=[
            index_def("idx_a", ["tenant_id"]),
            index_def("idx_ab", ["tenant_id", "created_at"], is_valid=False),
        ],
    )
    seed_index(target, name="idx_a", size=50 * 1024**2)

    seed_index(target, name="idx_ab", size=60 * 1024**2)
    assert run(target, "index.redundant") == []


def test_redundant_index_ignores_an_expression_covering(target: Target) -> None:
    """A leading expression key collapses the reported columns; not a real prefix."""
    seed_schema(
        target,
        indexes=[
            index_def("idx_tenant", ["tenant_id"]),
            index_def(
                "idx_expr",
                ["tenant_id", "created_at"],
                definition="CREATE INDEX idx_expr ON public.users "
                "USING btree (lower(email), tenant_id, created_at)",
            ),
        ],
    )
    seed_index(target, name="idx_tenant", size=50 * 1024**2)

    seed_index(target, name="idx_expr", size=60 * 1024**2)
    assert run(target, "index.redundant") == []


def test_non_prefix_overlap_is_not_redundant(target: Target) -> None:
    seed_schema(
        target,
        indexes=[
            index_def("idx_a", ["created_at"]),
            index_def("idx_ab", ["tenant_id", "created_at"]),
        ],
    )
    seed_index(target, name="idx_a", size=50 * 1024**2)

    seed_index(target, name="idx_ab", size=60 * 1024**2)
    assert run(target, "index.redundant") == []


def test_unique_index_is_never_redundant(target: Target) -> None:
    """Dropping it would drop the constraint even though a wider index exists."""
    seed_schema(
        target,
        indexes=[
            index_def("uq_a", ["tenant_id"], is_unique=True),
            index_def("idx_ab", ["tenant_id", "created_at"]),
        ],
    )
    seed_index(target, name="uq_a", size=50 * 1024**2, is_unique=True)

    seed_index(target, name="idx_ab", size=60 * 1024**2)
    assert run(target, "index.redundant") == []


def test_partial_index_is_never_redundant(target: Target) -> None:
    seed_schema(
        target,
        indexes=[
            index_def(
                "idx_a",
                ["tenant_id"],
                definition="CREATE INDEX idx_a ON public.users USING btree (tenant_id) "
                "WHERE deleted_at IS NULL",
            ),
            index_def("idx_ab", ["tenant_id", "created_at"]),
        ],
    )
    seed_index(target, name="idx_a", size=50 * 1024**2)

    seed_index(target, name="idx_ab", size=60 * 1024**2)
    assert run(target, "index.redundant") == []


def test_different_access_method_is_not_redundant(target: Target) -> None:
    seed_schema(
        target,
        indexes=[
            index_def("idx_gin", ["payload"], method="gin"),
            index_def("idx_btree", ["payload", "id"], method="btree"),
        ],
    )
    seed_index(target, name="idx_gin", size=50 * 1024**2)

    seed_index(target, name="idx_btree", size=60 * 1024**2)
    assert run(target, "index.redundant") == []


def test_redundant_index_skips_timescale_chunk_indexes(target: Target) -> None:
    from apps.collection.models import RelationSchemaSnapshot

    seed_table_state(
        target, database="app", schema="_timescaledb_internal", relation="_hyper_1_1_chunk"
    )
    RelationSchemaSnapshot.objects.create(
        target=target,
        database="app",
        schema="_timescaledb_internal",
        relation="_hyper_1_1_chunk",
        sampled_at=timezone.now(),
        indexes=[
            index_def("chunk_idx_a", ["tenant_id"]),
            index_def("chunk_idx_ab", ["tenant_id", "created_at"]),
        ],
    )

    assert run(target, "index.redundant") == []
