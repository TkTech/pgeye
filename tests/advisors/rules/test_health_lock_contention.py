from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.rules.base import REGISTRY
from tests.advisors.rules.helpers import run, seed_activity, seed_backend

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_idle_pool_on_clientread_is_not_lock_contention(target: Target) -> None:
    """The shipped bug: 67 idle pooled connections read as 67 lock waiters.

    backends_waiting counts *any* wait event. On a pooled application it is
    dominated by Client/ClientRead, which just means "waiting for the app to
    send the next query".
    """
    now = timezone.now()
    for i in range(6):
        at = now - dt.timedelta(seconds=i * 10)
        seed_activity(
            target,
            at=at,
            waiting=67,
            active=0,
            idle=67,
            wait_events=[{"wait_event_type": "Client", "wait_event": "ClientRead", "count": 67}],
        )
        for pid in range(100, 167):
            seed_backend(
                target,
                pid=pid,
                at=at,
                state="idle",
                application_name="web",
                wait_event_type="Client",
                wait_event="ClientRead",
            )  # ClientRead, no blockers

    assert run(target, "health.lock_contention") == []


def test_real_blocking_chain_is_reported(target: Target) -> None:
    """Use an observed waiter and blocker to distinguish contention from unrelated activity."""
    now = timezone.now()
    for i in range(6):
        at = now - dt.timedelta(seconds=i * 10)
        for pid in (101, 102, 103):
            seed_backend(
                target,
                pid=pid,
                at=at,
                blocking=[999],
                wait_event="transactionid",
                wait_event_type="Lock",
                state="active",
                application_name="web",
            )

    found = run(target, "health.lock_contention")

    assert len(found) == 1
    assert found[0].facts["peak_blocked"] == 3
    assert found[0].facts["blocking_pids"] == [999]
    assert "blocked on locks" in found[0].title
    assert "active backends" not in found[0].summary


def test_single_blocked_instant_is_not_sustained_contention(target: Target) -> None:
    """A momentary lock wait is normal; only a persistent one is a finding."""
    now = timezone.now()
    for pid in (101, 102, 103):
        seed_backend(
            target,
            pid=pid,
            at=now,
            blocking=[999],
            wait_event="transactionid",
            wait_event_type="Lock",
            state="active",
            application_name="web",
        )

    assert run(target, "health.lock_contention") == []


def test_lock_contention_never_reads_backends_waiting() -> None:
    """Guard the specific column that caused the incident."""
    import inspect

    source = inspect.getsource(REGISTRY["health.lock_contention"].evaluate)
    code = "\n".join(
        line.split("#", 1)[0] for line in source.splitlines() if not line.strip().startswith("#")
    )
    assert "backends_waiting" not in code
