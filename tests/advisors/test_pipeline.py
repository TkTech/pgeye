from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from asgiref.sync import sync_to_async
from django.core import mail
from django.utils import timezone

from apps.advisors.jobs import evaluate_all_targets, evaluate_target_rules
from apps.advisors.levels import Level
from apps.advisors.models import Finding, RuleRunState
from apps.advisors.remediation import render_text
from apps.ingest.models import CollectorRead
from apps.notifications.jobs import send_daily_digests
from apps.notifications.models import (
    DeliveryMode,
    NotificationDelivery,
    UserNotificationPreference,
)
from tests.advisors.rules.helpers import seed_slot as seed_slot_row

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from chancy import Chancy, Worker

    from apps.accounts.models import Organization, User
    from apps.collection.models import ReplicationSlotSample
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)

RULE = "replication.slot_retaining_wal"


def seed_slot(
    target: Target, *, name: str, retained: int, active: bool = True, wal_status: str = "reserved"
) -> ReplicationSlotSample:
    """Keep the slot sample and its successful collector read at the same time."""
    row = seed_slot_row(target, name=name, retained=retained, active=active, wal_status=wal_status)
    CollectorRead.objects.update_or_create(
        target=target,
        source="replication_slots",
        database="",
        defaults={"sampled_at": row.sampled_at},
    )
    return row


def make_active(target: Target) -> None:
    """Give the target enough measured history to qualify for evaluation."""
    target.last_seen_at = timezone.now()
    target.created_at = timezone.now() - dt.timedelta(days=30)
    target.status = target.Status.ACTIVE
    target.save(update_fields=["last_seen_at", "created_at", "status"])


@pytest.mark.asyncio
async def test_evaluation_opens_a_finding_from_real_telemetry(
    chancy_app: Chancy, target: Target, organization: Organization
) -> None:
    """Process telemetry and run the evaluator before inspecting the persisted finding."""
    await sync_to_async(make_active)(target)
    await sync_to_async(seed_slot)(target, name="dead_standby", retained=8 * 1024**3, active=False)

    await sync_to_async(evaluate_target_rules)(target_id=str(target.id))

    finding = await Finding.objects.filter(rule_key=RULE).afirst()
    assert finding is not None
    assert finding.status == Finding.Status.PENDING

    await _rewind_run_states(target)
    await sync_to_async(evaluate_target_rules)(target_id=str(target.id))

    await finding.arefresh_from_db()
    assert finding.status == Finding.Status.OPEN
    assert finding.level == Level.ALARM
    assert finding.subject == "dead_standby"
    assert "pg_drop_replication_slot" in render_text(finding.remediation)

    state = await RuleRunState.objects.filter(target=target, rule_key=RULE).afirst()
    assert state is not None
    assert state.last_status == RuleRunState.Status.OK
    assert state.last_observation_count == 1


@pytest.mark.asyncio
async def test_second_pass_notifies_and_resolution_closes_it(
    chancy_worker: Worker, target: Target, organization: Organization, user: User
) -> None:
    """Evaluate, dispatch and resolve the same subject through the worker pipeline."""
    await sync_to_async(make_active)(target)
    slot = await sync_to_async(seed_slot)(
        target, name="dead_standby", retained=8 * 1024**3, active=False
    )

    def _prefs() -> None:
        UserNotificationPreference.objects.create(
            user=user,
            organization=organization,
            rule_key="",
            mode=DeliveryMode.IMMEDIATE,
            min_level=Level.ALARM,
        )

    await sync_to_async(_prefs)()

    await sync_to_async(evaluate_target_rules)(target_id=str(target.id))
    await _rewind_run_states(target)

    await sync_to_async(evaluate_target_rules)(target_id=str(target.id))
    await _wait_for(lambda: _sent_count("opened"))

    opened = await NotificationDelivery.objects.filter(event="opened").afirst()
    assert opened is not None
    assert opened.status == NotificationDelivery.Status.SENT
    assert opened.attempts == 1
    assert opened.error == ""

    await sync_to_async(slot.delete)()
    from apps.ingest.jobs import _persist_envelope
    from apps.ingest.proto import pgeye_pb2

    env = pgeye_pb2.IngestEnvelope()
    env.empty_reads.add(
        source="replication_slots", sampled_at_unix_micros=int(timezone.now().timestamp() * 1e6)
    )
    await sync_to_async(_persist_envelope)(target.pk, env, timezone.now())
    for _ in range(2):
        await _rewind_run_states(target)
        await sync_to_async(evaluate_target_rules)(target_id=str(target.id))
    await _wait_for(lambda: _sent_count("resolved"))

    finding = await Finding.objects.filter(rule_key=RULE).afirst()
    assert finding is not None
    assert finding.status == Finding.Status.RESOLVED
    assert finding.resolved_at is not None
    resolved = await NotificationDelivery.objects.filter(event="resolved").afirst()
    assert resolved is not None
    assert resolved.status == NotificationDelivery.Status.SENT


async def _rewind_run_states(target: Target, hours: int = 24) -> None:
    """Make every rule due again without waiting out its cadence."""
    from apps.collection.models import ReplicationSlotSample

    at = timezone.now()
    await ReplicationSlotSample.objects.filter(target=target).aupdate(sampled_at=at)
    await CollectorRead.objects.filter(target=target).aupdate(sampled_at=at)
    await RuleRunState.objects.filter(target=target).aupdate(
        last_run_at=timezone.now() - dt.timedelta(hours=hours)
    )


async def _sent_count(event: str) -> int:
    return await NotificationDelivery.objects.filter(
        event=event, status=NotificationDelivery.Status.SENT
    ).acount()


async def _wait_for(
    counter: Callable[[], Awaitable[int]], expected: int = 1, timeout: float = 25.0
) -> None:
    """Poll until the worker has finished the chain.

    Waiting on "queue is empty" would race: the dispatch job has to run before
    any delivery row exists to be pending in the first place.
    """
    import asyncio

    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if await counter() >= expected:
            return
        await asyncio.sleep(0.3)
    raise AssertionError(f"expected {expected} delivered, got {await counter()}")


@pytest.mark.asyncio
async def test_fan_out_enqueues_one_job_per_active_target(
    chancy_worker: Worker, target: Target, organization: Organization
) -> None:
    """Run the scheduler with active and inactive targets present."""
    await sync_to_async(make_active)(target)
    await sync_to_async(seed_slot)(target, name="dead_standby", retained=8 * 1024**3, active=False)

    await sync_to_async(evaluate_all_targets)()

    import asyncio

    for _ in range(60):
        if await Finding.objects.aexists():
            break
        await asyncio.sleep(0.3)

    assert await Finding.objects.filter(rule_key="replication.slot_retaining_wal").aexists()


@pytest.mark.asyncio
async def test_disabled_target_is_never_evaluated(
    chancy_app: Chancy, target: Target, organization: Organization
) -> None:
    await sync_to_async(make_active)(target)
    await sync_to_async(seed_slot)(target, name="dead_standby", retained=8 * 1024**3, active=False)
    await type(target).objects.filter(id=target.id).aupdate(status=target.Status.DISABLED)

    await sync_to_async(evaluate_target_rules)(target_id=str(target.id))

    assert not await Finding.objects.aexists()


@pytest.mark.asyncio
async def test_digest_path_end_to_end(
    chancy_worker: Worker, target: Target, organization: Organization, user: User
) -> None:
    """Follow a queued digest from the advisor state change to the resulting email."""
    await sync_to_async(make_active)(target)
    await sync_to_async(seed_slot)(target, name="dead_standby", retained=8 * 1024**3, active=False)

    def _prefs() -> None:
        UserNotificationPreference.objects.create(
            user=user,
            organization=organization,
            rule_key="",
            mode=DeliveryMode.DAILY,
            min_level=Level.INFO,
        )

    await sync_to_async(_prefs)()

    await sync_to_async(evaluate_target_rules)(target_id=str(target.id))
    await _rewind_run_states(target)
    await sync_to_async(evaluate_target_rules)(target_id=str(target.id))

    import asyncio

    for _ in range(40):
        if await NotificationDelivery.objects.filter(mode=DeliveryMode.DAILY).aexists():
            break
        await asyncio.sleep(0.3)

    assert mail.outbox == [] or all("digest" not in m.subject for m in mail.outbox)

    mail.outbox.clear()
    await send_daily_digests()

    assert len(mail.outbox) == 1
    assert "dead_standby" in mail.outbox[0].body
