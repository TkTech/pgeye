from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from tests.advisors.rules.helpers import run

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize("success_later", [True, False])
def test_archiver_reports_the_last_observed_outcome(target: Target, success_later: bool) -> None:
    """Vary the order of archive failures and subsequent successes."""
    from apps.collection.models import ArchiverSample

    now = timezone.now()
    first = now - dt.timedelta(minutes=3)
    ArchiverSample.objects.create(target=target, sampled_at=first)
    ArchiverSample.objects.create(
        target=target,
        sampled_at=now,
        archived_count=1,
        failed_count=1,
        last_failed_time=first if success_later else now,
        last_archived_time=now if success_later else first,
    )
    (obs,) = run(target, "replication.archiver_failing")
    assert obs.facts["failures"] == 1
    assert "is failing" not in obs.title
    expected = "later archive succeeded" if success_later else "latest recorded attempt failed"
    assert expected in obs.summary.lower()
