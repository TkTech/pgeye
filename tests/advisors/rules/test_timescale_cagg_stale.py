from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from apps.advisors.rules.base import REGISTRY
from tests.advisors.rules.helpers import run

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_cagg_refresh_snippet_quotes_a_hostile_view_name(target: Target) -> None:
    """The refresh_continuous_aggregate snippet is copy-pasted into psql, so a
    crafted view name must be a quoted identifier, not raw interpolation."""
    from apps.collection.models import ContinuousAggregateSnapshot

    ContinuousAggregateSnapshot.objects.create(
        target=target,
        sampled_at=timezone.now(),
        database="app",
        view_schema="public",
        view_name="x', NULL, NULL); DROP TABLE users; --",
        refresh_lag_micros=48 * 3600 * 1_000_000,
    )

    found = run(target, "timescale.cagg_stale")

    assert len(found) == 1
    text = render_text(found[0].remediation)
    assert "'\"public\".\"x'', NULL, NULL); DROP TABLE users; --\"'" in text


def test_cagg_stale_is_disabled_while_the_agent_reports_zero() -> None:
    """refresh_lag_micros is hardcoded to 0 in caggs.rs, so the rule is dead.

    Shipping it enabled would advertise coverage that does not exist.
    """
    assert REGISTRY["timescale.cagg_stale"].enabled_by_default is False
