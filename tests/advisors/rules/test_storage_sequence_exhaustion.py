from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def seed_sequence(
    target: Target, *, last: int, maximum: int = 2_147_483_647, name: str = "orders_id_seq"
) -> None:
    """Record sequence bounds, direction and position for the exhaustion rule."""
    from apps.collection.models import SequenceSnapshot

    SequenceSnapshot.objects.create(
        target=target,
        sampled_at=timezone.now(),
        database="app",
        schema="public",
        sequence=name,
        last_value=last,
        increment_by=1,
        start_value=1,
        min_value=1,
        position_known=True,
        max_value=maximum,
        owned_column_type="integer",
    )


def test_sequence_near_ceiling_is_reported(target: Target) -> None:
    seed_sequence(target, last=1_700_000_000)

    found = run(target, "storage.sequence_exhaustion")

    assert len(found) == 1
    assert found[0].level is None or found[0].level == "suggestion"
    pct_used = found[0].facts["pct_used"]
    assert isinstance(pct_used, (int, float))
    assert pct_used >= 75


def test_sequence_at_ninety_percent_alarms(target: Target) -> None:
    seed_sequence(target, last=2_000_000_000)

    found = run(target, "storage.sequence_exhaustion")

    assert found[0].level == "alarm"
    assert "bigint" in render_text(found[0].remediation)


def test_healthy_sequence_is_quiet(target: Target) -> None:
    seed_sequence(target, last=1_000_000)

    assert run(target, "storage.sequence_exhaustion") == []


def test_unused_or_unreadable_sequence_is_quiet(target: Target) -> None:
    seed_sequence(target, last=0)

    assert run(target, "storage.sequence_exhaustion") == []


def test_bigint_sequence_is_limited_by_owning_column(target: Target) -> None:
    seed_sequence(target, last=2_000_000_000, maximum=2**63 - 1)
    (finding,) = run(target, "storage.sequence_exhaustion")
    assert finding.level == "alarm"
    assert finding.facts["bound"] == 2**31 - 1
    assert "ALTER SEQUENCE" in render_text(finding.remediation)
