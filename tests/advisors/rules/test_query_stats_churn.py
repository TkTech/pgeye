from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run, seed_settings, setting

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def seed_pgss_info(target: Target, *, dealloc: int, hours_ago: int = 0) -> None:
    """Record the statement statistics eviction counter at the selected time."""
    from apps.collection.models import StatementsInfoSample

    StatementsInfoSample.objects.create(
        target=target,
        sampled_at=timezone.now() - dt.timedelta(hours=hours_ago),
        dealloc=dealloc,
    )


def test_stats_churn_is_reported(target: Target) -> None:
    seed_pgss_info(target, dealloc=0, hours_ago=20)
    seed_pgss_info(target, dealloc=5_000)

    found = run(target, "query.stats_churn")

    assert len(found) == 1
    assert found[0].facts["deallocation_events"] == 5_000
    assert "pg_stat_statements.max" in render_text(found[0].remediation)


def test_stats_churn_never_suggests_a_lower_max(target: Target) -> None:
    seed_pgss_info(target, dealloc=0, hours_ago=20)
    seed_pgss_info(target, dealloc=5_000)
    seed_settings(target, [setting("pg_stat_statements.max", "20000")])

    text = render_text(run(target, "query.stats_churn")[0].remediation)

    assert "ALTER SYSTEM SET pg_stat_statements.max = 40000;" in text
    assert "10000" not in text


def test_stats_churn_without_settings_emits_no_number(target: Target) -> None:
    seed_pgss_info(target, dealloc=0, hours_ago=20)
    seed_pgss_info(target, dealloc=5_000)

    text = render_text(run(target, "query.stats_churn")[0].remediation)

    assert "SHOW pg_stat_statements.max;" in text
    assert "pg_stat_statements.max = <larger than Step 1>;" in text
    assert "10000" not in text


def test_low_eviction_rate_is_quiet(target: Target) -> None:
    seed_pgss_info(target, dealloc=0, hours_ago=20)
    seed_pgss_info(target, dealloc=200)

    assert run(target, "query.stats_churn") == []
