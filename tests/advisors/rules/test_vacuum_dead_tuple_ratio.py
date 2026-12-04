from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run, seed_settings, setting

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def _seed_dead(
    target: Target,
    *,
    schema: bool = False,
    table_scale: float | None = None,
    table_threshold: int | None = None,
) -> None:
    """``schema`` seeds a snapshot row; a None override there means none is set."""
    from apps.collection.models import RelationSchemaSnapshot
    from tests.seeds import seed_table_state

    seed_table_state(
        target,
        database="app",
        relation="events",
        n_live_tup=400_000,
        n_dead_tup=200_000,
    )
    if schema or table_scale is not None or table_threshold is not None:
        RelationSchemaSnapshot.objects.create(
            target=target,
            sampled_at=timezone.now(),
            database="app",
            schema="public",
            relation="events",
            autovacuum_vacuum_scale_factor=table_scale,
            autovacuum_vacuum_threshold=table_threshold,
        )


def _advice(target: Target) -> str:
    """Require a single finding and return its proposed remediation."""
    found = run(target, "vacuum.dead_tuple_ratio")
    assert len(found) == 1
    return render_text(found[0].remediation)


def test_dead_tuple_ratio(target: Target) -> None:
    _seed_dead(target)

    found = run(target, "vacuum.dead_tuple_ratio")

    assert len(found) == 1
    assert found[0].facts["dead_pct"] == pytest.approx(33.3, abs=0.1)


def _globals(target: Target, scale: str = "0.2", threshold: str = "50", source: str = "") -> None:
    """Supply cluster defaults for the relation's effective vacuum settings."""
    seed_settings(
        target,
        [
            {**setting("autovacuum_vacuum_scale_factor", scale), "source": source},
            {**setting("autovacuum_vacuum_threshold", threshold), "source": source},
        ],
    )


def test_dead_tuple_ratio_tightens_a_default_table(target: Target) -> None:
    _seed_dead(target, schema=True)
    _globals(target)

    text = _advice(target)

    assert "autovacuum_vacuum_scale_factor = 0.02" in text
    assert "autovacuum_vacuum_threshold" not in text


def test_dead_tuple_ratio_lowers_a_large_threshold(target: Target) -> None:
    _seed_dead(target, table_scale=0.1, table_threshold=50_000)

    text = _advice(target)

    assert "autovacuum_vacuum_scale_factor = 0.02" in text
    assert "autovacuum_vacuum_threshold = 1000" in text


def test_dead_tuple_ratio_lowers_only_the_threshold(target: Target) -> None:
    _seed_dead(target, table_scale=0.01, table_threshold=1_000_000)

    text = _advice(target)

    assert "autovacuum_vacuum_threshold = 1000" in text
    assert "autovacuum_vacuum_scale_factor =" not in text
    assert "already tuned aggressively" not in text


def test_dead_tuple_ratio_lowers_only_a_large_global_threshold(target: Target) -> None:
    _seed_dead(target, table_scale=0.01)
    _globals(target, threshold="1000000")

    text = _advice(target)

    assert "autovacuum_vacuum_threshold = 1000" in text
    assert "autovacuum_vacuum_scale_factor =" not in text


def test_dead_tuple_ratio_never_loosens_an_aggressive_table(target: Target) -> None:
    _seed_dead(target, table_scale=0.01, table_threshold=500)

    text = _advice(target)

    assert "ALTER TABLE" not in text
    assert "0.02" not in text
    assert "already tuned aggressively" in text
    assert "pg_replication_slots" in text


def test_dead_tuple_ratio_never_loosens_an_explicit_zero(target: Target) -> None:
    _seed_dead(target, table_scale=0.0, table_threshold=0)
    _globals(target)

    text = _advice(target)

    assert "ALTER TABLE" not in text
    assert "0.02" not in text
    assert "already tuned aggressively for this table (scale factor 0, threshold 0)" in text


def test_dead_tuple_ratio_explicit_zero_scale_lowers_only_the_threshold(target: Target) -> None:
    _seed_dead(target, table_scale=0.0)
    _globals(target, threshold="5000")

    text = _advice(target)

    assert "autovacuum_vacuum_threshold = 1000" in text
    assert "autovacuum_vacuum_scale_factor =" not in text


def test_dead_tuple_ratio_null_override_uses_the_global(target: Target) -> None:
    _seed_dead(target, schema=True)
    _globals(target, scale="0.01", threshold="500")

    text = _advice(target)

    assert "already tuned aggressively for this table (scale factor 0.01, threshold 500)" in text


def test_dead_tuple_ratio_without_settings_emits_no_number(target: Target) -> None:
    _seed_dead(target)

    text = _advice(target)

    assert "SHOW autovacuum_vacuum_scale_factor;" in text
    assert "autovacuum_vacuum_scale_factor = <smaller than Step 1>" in text
    assert "0.02" not in text


def test_dead_tuple_ratio_unset_override_and_no_global_emits_no_number(target: Target) -> None:
    _seed_dead(target, schema=True)

    text = _advice(target)

    assert "<smaller than Step 1>" in text
    assert "0.02" not in text


def test_dead_tuple_ratio_session_scoped_global_emits_no_number(target: Target) -> None:
    _seed_dead(target, schema=True)
    _globals(target, source="database")

    text = _advice(target)

    assert "<smaller than Step 1>" in text
    assert "0.02" not in text
    assert "affected role and database" in text


def test_legacy_ambiguous_zero_waits_for_a_fresh_snapshot(target: Target) -> None:
    """Evaluate a legacy zero whose meaning a fresh relation snapshot must establish."""
    from apps.collection.models import RelationSchemaSnapshot
    from apps.ingest.jobs import _upsert_relation_schemas
    from apps.ingest.proto import pgeye_pb2

    _seed_dead(target, schema=True)
    _globals(target)
    RelationSchemaSnapshot.objects.filter(target=target).update(autovacuum_overrides_known=False)
    assert "autovacuum_vacuum_scale_factor = 0.02" not in _advice(target)

    schema = pgeye_pb2.RelationSchemaSnapshot(database="app", schema="public", relation="events")
    _upsert_relation_schemas(target.id, [schema], timezone.now())
    assert "autovacuum_vacuum_scale_factor = 0.02" in _advice(target)
