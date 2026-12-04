from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import (
    _seed_dead_series,
    run,
    seed_settings,
    seed_vacuum_run,
    setting,
)

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_vacuum_cost_advice_uses_the_observed_budget(target: Target) -> None:
    """Compare remediation with the sampled vacuum cost settings."""
    seed_settings(target, [setting("autovacuum_vacuum_cost_limit", 4000)])
    _seed_dead_series(target, 100_000, 1_200_000)
    seed_vacuum_run(target, hours=6)
    for key in ("vacuum.not_keeping_up", "vacuum.stuck_run"):
        (obs,) = run(target, key)
        advice = render_text(obs.remediation)
        assert "4000" in advice
        assert "ALTER SYSTEM" not in advice
