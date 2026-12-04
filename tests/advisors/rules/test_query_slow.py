from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from tests.advisors.rules.helpers import run

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_slow_query_sums_per_user_series_without_merging(target: Target) -> None:
    """Attribute per-user statement costs to the fingerprint without mixing counter series."""
    from tests.seeds import seed_statement_delta

    now = timezone.now()

    def stmt(hours_ago: float, username: str, calls: int, exec_ms: int) -> None:
        """Store activity under the same query fingerprint for a selected user."""
        seed_statement_delta(
            target,
            fingerprint=7,
            database="app",
            username=username,
            at=now - dt.timedelta(hours=hours_ago),
            calls=calls,
            total_exec_time_ms=exec_ms,
        )

    stmt(1.0, "app_user", 200, 300_000)
    stmt(0.0, "admin", 10, 200)

    found = run(target, "query.slow")

    assert len(found) == 1
    assert found[0].facts["calls"] == 210
