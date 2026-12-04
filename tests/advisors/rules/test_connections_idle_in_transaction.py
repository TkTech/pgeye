from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run, seed_backend, seed_settings, setting

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def seed_idle(
    target: Target, count: int, seconds: int = 301, *, state: str = "idle in transaction"
) -> None:
    """Create separate idle-in-transaction backends at the selected age."""
    now = timezone.now()
    for pid in range(count):
        for at in [now - dt.timedelta(seconds=seconds), now]:
            seed_backend(
                target,
                pid=pid + 1,
                at=at,
                state=state,
                backend_start=now - dt.timedelta(days=1),
                xact_start=now - dt.timedelta(hours=2),
                state_change=now + dt.timedelta(hours=1) - dt.timedelta(seconds=seconds),
            )


def test_short_idle_periods_do_not_count_even_in_old_transactions(target: Target) -> None:
    seed_idle(target, 12, seconds=3)
    assert run(target, "connections.idle_in_transaction") == []


def test_aborted_transactions_still_hold_resources(target: Target) -> None:
    seed_idle(target, 5, state="idle in transaction (aborted)")
    assert run(target, "connections.idle_in_transaction")[0].facts["idle_in_transaction"] == 5


def test_idle_in_transaction_fires(target: Target) -> None:
    seed_idle(target, 12)

    found = run(target, "connections.idle_in_transaction")

    assert found[0].facts["idle_in_transaction"] == 12


def test_idle_in_transaction_offers_timeout_only_when_disabled(target: Target) -> None:
    seed_idle(target, 12)
    seed_settings(target, [setting("idle_in_transaction_session_timeout", "0", "ms")])

    text = render_text(run(target, "connections.idle_in_transaction")[0].remediation)

    assert "ALTER SYSTEM SET idle_in_transaction_session_timeout = '5min';" in text


def test_idle_in_transaction_never_loosens_an_existing_timeout(target: Target) -> None:
    seed_idle(target, 12)
    seed_settings(target, [setting("idle_in_transaction_session_timeout", "60000", "ms")])

    text = render_text(run(target, "connections.idle_in_transaction")[0].remediation)

    assert "ALTER SYSTEM" not in text
    assert "5min" not in text
    assert "already 1min" in text


@pytest.mark.parametrize("source", ["user", "database user", "session"])
def test_idle_in_transaction_session_scoped_timeout_is_unknown(target: Target, source: str) -> None:
    seed_idle(target, 12)
    seed_settings(
        target,
        [{**setting("idle_in_transaction_session_timeout", "0", "ms"), "source": source}],
    )

    text = render_text(run(target, "connections.idle_in_transaction")[0].remediation)

    assert 'ALTER ROLE "<role>" IN DATABASE "<database>"' in text
    assert "ALTER SYSTEM" not in text
    assert "SHOW idle_in_transaction_session_timeout;" in text
    assert "'<timeout>'" in text
    assert "5min" not in text
    assert "affected role and database" in text


def test_idle_in_transaction_without_settings_emits_no_number(target: Target) -> None:
    seed_idle(target, 12)

    text = render_text(run(target, "connections.idle_in_transaction")[0].remediation)

    assert 'ALTER ROLE "<role>" IN DATABASE "<database>"' in text
    assert "ALTER SYSTEM" not in text
    assert "SHOW idle_in_transaction_session_timeout;" in text
    assert "idle_in_transaction_session_timeout = '<timeout>';" in text
    assert "5min" not in text
