from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from tests.advisors.rules.helpers import ctx_for

if TYPE_CHECKING:
    from datetime import datetime

    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_replay_lag_can_alarm_on_durable_wal(target: Target) -> None:
    from apps.collection.models import ReplicationSample

    ReplicationSample.objects.create(
        target=target,
        sampled_at=timezone.now(),
        pid=10,
        application_name="standby",
        state="streaming",
        flush_lag_bytes=0,
        replay_lag_bytes=512 * 1024**2,
    )
    rule, ctx = ctx_for(target, "replication.lag")
    (obs,) = rule.evaluate(ctx)
    assert obs.facts["replay_lag_bytes"] == 512 * 1024**2
    assert "would lose" not in rule.description
    assert "flush" in rule.description.lower()


def test_sender_identity_distinguishes_shared_address_and_follows_slots(target: Target) -> None:
    """Compare sender identities when replicas share an address or reconnect with a slot."""
    import datetime as dt

    from apps.collection.models import ReplicationSample

    at = timezone.now() - dt.timedelta(seconds=1)

    def senders(at: datetime, pids: list[int]) -> set[str]:
        """Create senders with overlapping addresses and different slot identities."""
        for pid, slot in zip(pids, ["east", "", ""], strict=True):
            ReplicationSample.objects.create(
                target=target,
                sampled_at=at,
                pid=pid,
                slot_name=slot,
                application_name="standby",
                client_addr="10.0.0.1",
                state="streaming",
                replay_lag_bytes=512 * 1024**2,
            )
        rule, ctx = ctx_for(target, "replication.lag")
        return {o.subject for o in rule.evaluate(ctx)}

    first = senders(at, [10, 20, 30])
    second = senders(at + dt.timedelta(seconds=1), [11, 21, 31])
    assert len(first) == len(second) == 3
    assert len(first & second) == 1
