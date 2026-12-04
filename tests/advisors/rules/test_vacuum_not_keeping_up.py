from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from tests.advisors.rules.helpers import _seed_dead_series, run, seed_dead

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_dead_tuples_climb_is_reported(target: Target) -> None:
    _seed_dead_series(target, 100_000, 1_200_000)

    found = run(target, "vacuum.not_keeping_up")

    assert len(found) == 1
    growth_factor = found[0].facts["growth_factor"]
    assert isinstance(growth_factor, (int, float))
    assert growth_factor >= 1.5
    assert "no vacuum activity" in found[0].summary.lower()


def test_dead_tuples_flat_is_quiet(target: Target) -> None:
    _seed_dead_series(target, 1_000_000, 1_050_000)

    assert run(target, "vacuum.not_keeping_up") == []


def test_dead_tuples_small_absolute_is_quiet(target: Target) -> None:
    _seed_dead_series(target, 1_000, 30_000)

    assert run(target, "vacuum.not_keeping_up") == []


def test_dead_tuples_notes_vacuum_activity(target: Target) -> None:
    from apps.collection.models import VacuumProgressSample

    _seed_dead_series(target, 100_000, 1_200_000)
    VacuumProgressSample.objects.create(
        target=target,
        sampled_at=timezone.now() - dt.timedelta(hours=2),
        pid=4242,
        backend_start=timezone.now() - dt.timedelta(hours=3),
        database="app",
        schema="public",
        relation="orders",
        phase="scanning heap",
    )

    found = run(target, "vacuum.not_keeping_up")

    assert found[0].facts["vacuum_runs_seen"] == 1
    assert "Vacuum activity was observed" in found[0].summary


def test_dead_tuples_needs_enough_bins(target: Target) -> None:
    """Vary the number of measured buckets within the same lookback period."""
    for minutes in (60, 30):
        seed_dead(target, minutes_ago=minutes, dead=2_000_000)

    assert run(target, "vacuum.not_keeping_up") == []
