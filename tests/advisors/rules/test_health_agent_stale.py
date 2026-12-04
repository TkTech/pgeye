from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_agent_stale_fires_after_threshold(target: Target) -> None:
    target.last_seen_at = timezone.now() - dt.timedelta(minutes=45)
    target.save(update_fields=["last_seen_at"])

    found = run(target, "health.agent_stale")

    assert len(found) == 1
    minutes_since = found[0].facts["minutes_since"]
    assert isinstance(minutes_since, (int, float))
    assert minutes_since > 40
    assert "where the agent runs" in render_text(found[0].remediation)


def test_agent_never_connected_is_not_an_outage(target: Target) -> None:
    target.last_seen_at = None
    target.save(update_fields=["last_seen_at"])

    assert run(target, "health.agent_stale") == []
