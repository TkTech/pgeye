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


def test_checkpoint_advice_respects_current_wal_budget(target: Target) -> None:
    """Compare checkpoint advice with the target's existing WAL budget."""

    from apps.collection.models import BgwriterSample

    key = "config.checkpoint_pressure"
    now = timezone.now()
    BgwriterSample.objects.create(target=target, sampled_at=now - dt.timedelta(minutes=5))
    BgwriterSample.objects.create(target=target, sampled_at=now, checkpoints_req=10)
    seed_settings(target, [setting("max_wal_size", 16384, unit="MB")])
    (obs,) = run(target, key)
    advice = render_text(obs.remediation)
    assert "16.0 GB" in advice
    assert "ALTER SYSTEM" not in advice
