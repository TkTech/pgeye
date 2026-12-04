from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from tests.advisors.rules.helpers import run, seed_db_sample

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_deadlocks_measure_the_delta_not_the_total(target: Target) -> None:
    now = timezone.now()
    seed_db_sample(target, at=now - dt.timedelta(minutes=50), deadlocks=500)
    seed_db_sample(target, at=now - dt.timedelta(minutes=5), deadlocks=512)

    found = run(target, "health.deadlocks")

    assert len(found) == 1
    assert found[0].facts["deadlocks"] == 12


def test_flat_deadlock_counter_produces_nothing(target: Target) -> None:
    now = timezone.now()
    seed_db_sample(target, at=now - dt.timedelta(minutes=50), deadlocks=500)
    seed_db_sample(target, at=now - dt.timedelta(minutes=5), deadlocks=500)

    assert run(target, "health.deadlocks") == []


def test_stats_reset_does_not_fabricate_deadlocks(target: Target) -> None:
    """MAX-MIN over a reset reports the pre-reset peak as if it just happened.

    Counter goes 5000 -> 5002 -> (reset) -> 0 -> 1. The real answer is 3
    deadlocks. MAX-MIN would say 5002 and page someone.
    """
    now = timezone.now()
    first_reset = now - dt.timedelta(days=30)
    second_reset = now - dt.timedelta(minutes=20)

    seed_db_sample(
        target, at=now - dt.timedelta(minutes=50), stats_reset=first_reset, deadlocks=5000
    )
    seed_db_sample(
        target, at=now - dt.timedelta(minutes=40), stats_reset=first_reset, deadlocks=5002
    )
    seed_db_sample(target, at=now - dt.timedelta(minutes=15), stats_reset=second_reset, deadlocks=0)
    seed_db_sample(target, at=now - dt.timedelta(minutes=5), stats_reset=second_reset, deadlocks=1)

    found = run(target, "health.deadlocks", per_hour=0.5, window_minutes=60)

    assert len(found) == 1
    assert found[0].facts["deadlocks"] == 3
