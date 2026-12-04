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


def test_long_transaction_alarms_on_old_idle_in_tx(target: Target) -> None:
    now = timezone.now()
    seed_backend(
        target,
        pid=101,
        at=now,
        state="idle in transaction",
        username="svc",
        xact_start=now - dt.timedelta(minutes=45),
    )

    found = run(target, "connections.long_transaction")

    assert len(found) == 1
    assert found[0].facts["pid"] == 101
    xact_age_seconds = found[0].facts["xact_age_seconds"]
    assert isinstance(xact_age_seconds, (int, float))
    assert xact_age_seconds >= 44 * 60
    advice = render_text(found[0].remediation)
    xact_start = found[0].facts["xact_start"]
    assert isinstance(xact_start, str)
    assert xact_start in advice
    assert "pg_terminate_backend" not in advice


def _seed_long_idle_tx(target: Target) -> None:
    """Model an idle backend whose transaction predates its current state."""
    now = timezone.now()
    seed_backend(
        target,
        pid=101,
        at=now,
        state="idle in transaction",
        username="svc",
        xact_start=now - dt.timedelta(minutes=45),
    )


def test_long_transaction_offers_timeout_only_when_disabled(target: Target) -> None:
    _seed_long_idle_tx(target)
    seed_settings(target, [setting("idle_in_transaction_session_timeout", "0", "ms")])

    text = render_text(run(target, "connections.long_transaction")[0].remediation)

    assert "ALTER SYSTEM SET idle_in_transaction_session_timeout = '5min';" in text


def test_long_transaction_never_loosens_an_existing_timeout(target: Target) -> None:
    _seed_long_idle_tx(target)
    seed_settings(target, [setting("idle_in_transaction_session_timeout", "30000", "ms")])

    text = render_text(run(target, "connections.long_transaction")[0].remediation)

    assert "ALTER SYSTEM" not in text
    assert "5min" not in text
    assert "already 30s" in text


def test_long_transaction_without_settings_emits_no_number(target: Target) -> None:
    _seed_long_idle_tx(target)

    text = render_text(run(target, "connections.long_transaction")[0].remediation)

    assert "SHOW idle_in_transaction_session_timeout;" in text
    assert "'<timeout>'" in text
    assert "5min" not in text


def test_long_transaction_ignores_recent_transactions(target: Target) -> None:
    now = timezone.now()
    seed_backend(
        target,
        pid=101,
        at=now,
        state="idle in transaction",
        username="svc",
        xact_start=now - dt.timedelta(minutes=5),
    )

    assert run(target, "connections.long_transaction") == []


def test_long_transaction_ignores_background_workers(target: Target) -> None:
    now = timezone.now()
    seed_backend(
        target,
        pid=101,
        at=now,
        state="idle in transaction",
        backend_type="autovacuum worker",
        username="svc",
        xact_start=now - dt.timedelta(minutes=90),
    )

    assert run(target, "connections.long_transaction") == []


def test_long_transaction_subject_is_the_transaction_not_the_pid(target: Target) -> None:
    now = timezone.now()
    seed_backend(
        target,
        pid=101,
        at=now,
        state="idle in transaction",
        username="svc",
        xact_start=now - dt.timedelta(minutes=45),
    )

    found = run(target, "connections.long_transaction")

    assert found[0].subject.startswith("pid:101@")


def test_long_transaction_reads_newest_sample_only(target: Target) -> None:
    now = timezone.now()
    earlier = now - dt.timedelta(seconds=20)
    seed_backend(
        target,
        pid=101,
        at=earlier,
        state="idle in transaction",
        username="svc",
        xact_start=earlier - dt.timedelta(minutes=45),
    )
    seed_backend(target, pid=101, at=now, state="idle", username="svc")

    assert run(target, "connections.long_transaction") == []
