from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from tests.advisors.rules.helpers import run, seed_db_sample

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_cache_hit_ratio_below_threshold(target: Target) -> None:
    now = timezone.now()
    seed_db_sample(target, at=now - dt.timedelta(hours=2), blks_hit=0, blks_read=0)
    seed_db_sample(target, at=now, blks_hit=800_000, blks_read=200_000)

    found = run(target, "health.cache_hit_ratio")

    assert len(found) == 1
    assert found[0].facts["hit_ratio_pct"] == 80.0


def test_idle_database_is_below_the_block_floor(target: Target) -> None:
    now = timezone.now()
    seed_db_sample(target, at=now - dt.timedelta(hours=2), blks_hit=0, blks_read=0)
    seed_db_sample(target, at=now, blks_hit=50, blks_read=50)

    assert run(target, "health.cache_hit_ratio") == []


def test_stats_reset_does_not_fabricate_a_cache_miss_storm(target: Target) -> None:
    now = timezone.now()
    old, new = now - dt.timedelta(days=30), now - dt.timedelta(minutes=30)

    seed_db_sample(
        target,
        at=now - dt.timedelta(minutes=120),
        stats_reset=old,
        blks_hit=900_000,
        blks_read=100_000,
    )
    seed_db_sample(
        target,
        at=now - dt.timedelta(minutes=100),
        stats_reset=old,
        blks_hit=950_000,
        blks_read=101_000,
    )
    seed_db_sample(
        target, at=now - dt.timedelta(minutes=20), stats_reset=new, blks_hit=10, blks_read=5
    )
    seed_db_sample(
        target, at=now - dt.timedelta(minutes=5), stats_reset=new, blks_hit=20, blks_read=10
    )

    found = run(target, "health.cache_hit_ratio", min_blocks=1000, window_minutes=180)

    assert found == []
