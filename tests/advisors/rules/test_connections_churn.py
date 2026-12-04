from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run, seed_db_sample

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def seed_sessions(target: Target, *, sessions: int, abandoned: int = 0, hours: int = 3) -> None:
    """Use two cumulative database samples to establish the session creation rate."""
    now = timezone.now()
    for sampled_at, s, a in [
        (now - dt.timedelta(hours=hours - 0.1), 0, 0),
        (now, sessions, abandoned),
    ]:
        seed_db_sample(target, at=sampled_at, sessions=s, sessions_abandoned=a)


def test_connection_churn_is_reported(target: Target) -> None:
    seed_sessions(target, sessions=30_000, abandoned=1_200)

    found = run(target, "connections.churn")

    assert len(found) == 1
    per_hour = found[0].facts["per_hour"]
    assert isinstance(per_hour, (int, float))
    assert per_hour >= 9_000
    assert found[0].facts["abandoned"] == 1_200
    assert "PgBouncer" in render_text(found[0].remediation)


def test_modest_connection_rate_is_quiet(target: Target) -> None:
    seed_sessions(target, sessions=600)

    assert run(target, "connections.churn") == []


def test_pre_pg14_zero_counters_are_quiet(target: Target) -> None:
    seed_sessions(target, sessions=0)

    assert run(target, "connections.churn") == []
