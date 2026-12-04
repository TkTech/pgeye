from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run, seed_backend

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_long_running_autovacuum_is_not_a_slow_query(target: Target) -> None:
    now = timezone.now()
    seed_backend(
        target,
        pid=42,
        at=now,
        state="active",
        backend_type="autovacuum worker",
        username="postgres",
        query_start=now - dt.timedelta(hours=3),
    )

    assert run(target, "connections.long_running_query") == []


def test_long_running_client_query_is_reported(target: Target) -> None:
    now = timezone.now()
    seed_backend(
        target,
        pid=43,
        at=now,
        state="active",
        username="app",
        application_name="web",
        query_start=now - dt.timedelta(hours=3),
    )

    found = run(target, "connections.long_running_query")

    assert len(found) == 1
    assert found[0].facts["pid"] == 43
    advice = render_text(found[0].remediation)
    query_start = found[0].facts["query_start"]
    assert isinstance(query_start, str)
    assert query_start in advice
    assert "pg_cancel_backend" not in advice and "pg_terminate_backend" not in advice
