from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run, seed_schema

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_autovacuum_disabled_on_table_is_reported(target: Target) -> None:
    seed_schema(target, relation="events", autovacuum_enabled=False)

    found = run(target, "vacuum.autovacuum_disabled")

    assert [o.facts["relation"] for o in found] == ["events"]


def test_autovacuum_disabled_ignores_a_dropped_table(target: Target) -> None:
    seed_schema(target, relation="gone", autovacuum_enabled=False, live=False)
    seed_schema(target, relation="events", autovacuum_enabled=False)

    found = run(target, "vacuum.autovacuum_disabled")

    assert [o.facts["relation"] for o in found] == ["events"]


def test_autovacuum_disabled_does_not_claim_freezing_stops(target: Target) -> None:
    """Anti-wraparound vacuum runs regardless of autovacuum_enabled."""
    seed_schema(target, relation="events", autovacuum_enabled=False)

    found = run(target, "vacuum.autovacuum_disabled")

    assert len(found) == 1
    fix = render_text(found[0].remediation)
    assert "not be vacuumed or frozen" not in f"{found[0].summary} {fix}"
    assert "Anti-wraparound vacuum still runs" in fix
