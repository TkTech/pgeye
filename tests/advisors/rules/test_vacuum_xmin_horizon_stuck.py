from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from apps.collection.models import XminHorizonSample
from tests.advisors.rules.helpers import run

if TYPE_CHECKING:
    from apps.targets.models import Target


@pytest.mark.django_db
def test_prepared_transaction_outcome_is_left_to_coordinator(target: Target) -> None:
    XminHorizonSample.objects.create(
        target=target,
        sampled_at=timezone.now(),
        oldest_xmin_age=70_000_000,
        oldest_xmin_holder="pending",
        oldest_xmin_source="prepared_xact",
    )
    (observation,) = run(target, "vacuum.xmin_horizon_stuck")
    advice = render_text(observation.remediation)
    assert "pg_prepared_xacts" in advice and "coordinator" in advice
    assert "ROLLBACK PREPARED" not in advice
