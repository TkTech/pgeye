from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from tests.advisors.rules.helpers import run, seed_activity, seed_settings, setting

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_connection_saturation_fires_above_threshold(target: Target) -> None:
    seed_settings(target, [setting("max_connections", 100)])
    seed_activity(target, active=50, idle=35)

    found = run(target, "connections.saturation")

    assert len(found) == 1
    assert found[0].facts["usage_pct"] == 85.0


def test_connection_saturation_quiet_below_threshold(target: Target) -> None:
    seed_settings(target, [setting("max_connections", 100)])
    seed_activity(target, active=10, idle=10)

    assert run(target, "connections.saturation") == []


def test_saturation_needs_max_connections_to_be_known(target: Target) -> None:
    seed_activity(target, active=500)
    assert run(target, "connections.saturation") == []


def test_stale_activity_sample_is_ignored(target: Target) -> None:
    """Past the freshness horizon the sample is history, not current state."""
    seed_settings(target, [setting("max_connections", 100)])
    seed_activity(target, active=99, at=timezone.now() - dt.timedelta(hours=6))

    assert run(target, "connections.saturation") == []


def test_saturation_measures_against_available_not_raw_max(target: Target) -> None:
    seed_settings(
        target,
        [
            setting("max_connections", 100),
            setting("superuser_reserved_connections", 10),
        ],
    )
    seed_activity(
        target,
        at=timezone.now(),
        active=40,
        idle=32,
        wait_events=[{"wait_event_type": "Client", "wait_event": "ClientRead", "count": 0}],
    )

    found = run(target, "connections.saturation")

    assert len(found) == 1
    assert found[0].facts["available_slots"] == 90
    assert found[0].facts["usage_pct"] == 80.0
