from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING, NotRequired, TypedDict, override

import pytest
from asgiref.sync import sync_to_async
from django.core import mail
from django.utils import timezone

from apps.advisors.levels import Level
from apps.advisors.models import Finding
from apps.advisors.remediation import sql
from apps.notifications import jobs as delivery_jobs
from apps.notifications.backends import REGISTRY
from apps.notifications.backends.base import Message, NotificationBackend
from apps.notifications.models import (
    DeliveryMode,
    NotificationChannel,
    NotificationDelivery,
    UserNotificationPreference,
)
from apps.notifications.service import backoff_delay, channel_matches, dispatch_finding

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pytest_django.fixtures import SettingsWrapper

    from apps.accounts.models import Organization, User
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def finding(target: Target) -> Finding:
    """Create an open finding that can trigger a notification delivery."""
    return Finding.objects.create(
        organization=target.organization,
        target=target,
        rule_key="replication.slot_retaining_wal",
        subject="dead_standby",
        level=Level.ALARM,
        status=Finding.Status.OPEN,
        title="Slot dead_standby is retaining WAL",
        summary="Nothing is consuming it.",
        facts={"slot_name": "dead_standby"},
        remediation=[sql("SELECT pg_drop_replication_slot('dead_standby');")],
        opened_at=timezone.now(),
    )


def channel_deliveries() -> int:
    return NotificationDelivery.objects.filter(channel__isnull=False).count()


def user_deliveries() -> int:
    return NotificationDelivery.objects.filter(user__isnull=False).count()


@pytest.fixture
def silent_members(organization: Organization) -> None:
    """Mute every member's email so channel-routing assertions stay isolated.

    Members default to a daily digest, so without this a channel test would be
    counting two recipients.
    """
    from apps.accounts.models import Membership

    for membership in Membership.objects.filter(organization=organization):
        UserNotificationPreference.objects.update_or_create(
            user=membership.user,
            organization=organization,
            rule_key="",
            defaults={"mode": DeliveryMode.OFF},
        )


class Failures(TypedDict):
    count: int
    error: NotRequired[Exception]


class FakeBackend(TypedDict):
    sent: list[Message]
    failures: Failures


@pytest.fixture
def fake_backend() -> Iterator[FakeBackend]:
    """A registered backend that records sends instead of making them."""
    from pydantic import BaseModel

    class Config(BaseModel):
        token: str = "t"

    sent: list[Message] = []
    failures: Failures = {"count": 0}

    class Fake(NotificationBackend[Config]):
        key = "fake"
        label = "Fake"
        config_model = Config

        @override
        async def send(self, config: Config, message: Message) -> None:
            """Fail the requested number of sends before recording a successful message."""
            if failures["count"] > 0:
                failures["count"] -= 1
                raise failures.get("error", RuntimeError("provider unavailable"))
            sent.append(message)

    REGISTRY["fake"] = Fake()
    yield {"sent": sent, "failures": failures}
    REGISTRY.pop("fake", None)


def make_channel(org: Organization, **overrides: object) -> NotificationChannel:
    """Create a channel for the test backend with routing overrides."""
    defaults = {
        "organization": org,
        "name": "ops",
        "backend": "fake",
        "config": {"token": "t"},
        "min_level": Level.ALARM,
    }
    return NotificationChannel.objects.create(**{**defaults, **overrides})


def test_channel_receives_a_matching_alarm(
    finding: Finding, organization: Organization, silent_members: None
) -> None:
    make_channel(organization)

    assert dispatch_finding(str(finding.id), "opened") == 1
    assert channel_deliveries() == 1


def test_channel_min_level_filters_lower_severities(
    finding: Finding, organization: Organization, silent_members: None
) -> None:
    channel = make_channel(organization, min_level=Level.ALARM)
    finding.level = Level.SUGGESTION
    finding.save(update_fields=["level"])

    assert channel_matches(channel, finding, "opened") is False
    assert dispatch_finding(str(finding.id), "opened") == 0


def test_channel_min_level_info_accepts_everything(
    finding: Finding, organization: Organization
) -> None:
    """Dispatch every severity to a channel whose minimum level is info."""
    channel = make_channel(organization, min_level=Level.INFO)
    for level in (Level.INFO, Level.SUGGESTION, Level.ALARM):
        finding.level = level
        assert channel_matches(channel, finding, "opened") is True


def test_disabled_channel_receives_nothing(
    finding: Finding, organization: Organization, silent_members: None
) -> None:
    make_channel(organization, enabled=False)
    assert dispatch_finding(str(finding.id), "opened") == 0


def test_rule_filter_scopes_a_channel(
    finding: Finding, organization: Organization, silent_members: None
) -> None:
    make_channel(organization, rule_keys=["index.unused"])
    assert dispatch_finding(str(finding.id), "opened") == 0

    NotificationChannel.objects.update(rule_keys=["replication.slot_retaining_wal"])
    assert dispatch_finding(str(finding.id), "opened") == 1
    assert channel_deliveries() == 1


def test_target_filter_scopes_a_channel(
    finding: Finding, organization: Organization, target: Target, silent_members: None
) -> None:
    make_channel(organization, target_ids=["00000000-0000-0000-0000-000000000000"])
    assert dispatch_finding(str(finding.id), "opened") == 0

    NotificationChannel.objects.update(target_ids=[str(target.id)])
    assert dispatch_finding(str(finding.id), "opened") == 1
    assert channel_deliveries() == 1


def test_notify_on_resolve_can_be_turned_off(finding: Finding, organization: Organization) -> None:
    channel = make_channel(organization, notify_on_resolve=False)

    assert channel_matches(channel, finding, "opened") is True
    assert channel_matches(channel, finding, "resolved") is False


def test_resolve_reaches_the_channel_after_de_escalation(
    finding: Finding, organization: Organization, silent_members: None
) -> None:
    channel = make_channel(organization, min_level=Level.ALARM)
    assert dispatch_finding(str(finding.id), "opened") == 1

    finding.level = Level.SUGGESTION
    finding.save(update_fields=["level"])
    dispatch_finding(str(finding.id), "resolved")

    assert NotificationDelivery.objects.filter(channel=channel, event="resolved").exists()


def test_ignored_finding_dispatches_nothing(finding: Finding, organization: Organization) -> None:
    """No recipient of any kind, channel or personal."""
    make_channel(organization, min_level=Level.INFO)
    finding.status = Finding.Status.IGNORED
    finding.save(update_fields=["status"])

    assert dispatch_finding(str(finding.id), "opened") == 0


def test_dispatch_is_idempotent(
    finding: Finding, organization: Organization, silent_members: None
) -> None:
    """A retried dispatch must not double-send."""
    make_channel(organization)

    assert dispatch_finding(str(finding.id), "opened") == 1
    assert dispatch_finding(str(finding.id), "opened") == 0
    assert NotificationDelivery.objects.count() == 1


def test_open_and_resolve_are_separate_deliveries(
    finding: Finding, organization: Organization, silent_members: None
) -> None:
    make_channel(organization)
    dispatch_finding(str(finding.id), "opened")
    dispatch_finding(str(finding.id), "resolved")

    assert NotificationDelivery.objects.count() == 2


def test_member_with_no_preference_gets_the_daily_default(
    finding: Finding, organization: Organization, user: User
) -> None:
    created = dispatch_finding(str(finding.id), "opened")

    assert created == 1
    delivery = NotificationDelivery.objects.get(user=user)
    assert delivery.mode == DeliveryMode.DAILY


def test_preference_off_silences_a_member(
    finding: Finding, organization: Organization, user: User
) -> None:
    UserNotificationPreference.objects.create(
        user=user, organization=organization, rule_key="", mode=DeliveryMode.OFF
    )
    assert dispatch_finding(str(finding.id), "opened") == 0


def test_per_rule_preference_overrides_the_default(
    finding: Finding, organization: Organization, user: User
) -> None:
    UserNotificationPreference.objects.create(
        user=user, organization=organization, rule_key="", mode=DeliveryMode.OFF
    )
    UserNotificationPreference.objects.create(
        user=user,
        organization=organization,
        rule_key="replication.slot_retaining_wal",
        mode=DeliveryMode.IMMEDIATE,
        min_level=Level.ALARM,
    )

    assert dispatch_finding(str(finding.id), "opened") == 1
    assert NotificationDelivery.objects.get(user=user).mode == DeliveryMode.IMMEDIATE


def test_preference_min_level_filters(
    finding: Finding, organization: Organization, user: User
) -> None:
    UserNotificationPreference.objects.create(
        user=user,
        organization=organization,
        rule_key="",
        mode=DeliveryMode.IMMEDIATE,
        min_level=Level.ALARM,
    )
    finding.level = Level.INFO
    finding.save(update_fields=["level"])

    assert dispatch_finding(str(finding.id), "opened") == 0


def test_digest_subscribers_do_not_get_resolution_mail(
    finding: Finding, organization: Organization, user: User
) -> None:
    """A resolution only makes sense to someone who heard it open."""
    UserNotificationPreference.objects.create(
        user=user, organization=organization, rule_key="", mode=DeliveryMode.DAILY
    )

    assert dispatch_finding(str(finding.id), "resolved") == 0


def test_immediate_subscribers_do_get_resolution_mail(
    finding: Finding, organization: Organization, user: User
) -> None:
    UserNotificationPreference.objects.create(
        user=user, organization=organization, rule_key="", mode=DeliveryMode.IMMEDIATE
    )
    dispatch_finding(str(finding.id), "opened")

    assert dispatch_finding(str(finding.id), "resolved") == 1


def test_only_members_of_the_org_are_notified(
    finding: Finding, organization: Organization, transactional_db: None
) -> None:
    from apps.accounts.models import User

    User.objects.create_user(email="outsider@example.com", password="x")

    dispatch_finding(str(finding.id), "opened")

    recipients = set(NotificationDelivery.objects.values_list("user__email", flat=True))
    assert "outsider@example.com" not in recipients


@pytest.mark.asyncio
async def test_successful_send_marks_sent(
    finding: Finding, organization: Organization, silent_members: None, fake_backend: FakeBackend
) -> None:
    await sync_to_async(make_channel)(organization)
    await sync_to_async(dispatch_finding)(str(finding.id), "opened")
    delivery = await NotificationDelivery.objects.filter(channel__isnull=False).afirst()
    assert delivery is not None

    await delivery_jobs.send_delivery(delivery_id=str(delivery.id))

    await delivery.arefresh_from_db()
    assert delivery.status == NotificationDelivery.Status.SENT
    assert delivery.sent_at is not None
    assert len(fake_backend["sent"]) == 1
    assert isinstance(fake_backend["sent"][0], Message)


@pytest.mark.asyncio
async def test_failed_send_schedules_a_retry(
    finding: Finding, organization: Organization, silent_members: None, fake_backend: FakeBackend
) -> None:
    """Fail a provider call and inspect the delivery's next eligible attempt."""
    fake_backend["failures"]["count"] = 1
    await sync_to_async(make_channel)(organization)
    await sync_to_async(dispatch_finding)(str(finding.id), "opened")
    delivery = await NotificationDelivery.objects.filter(channel__isnull=False).afirst()
    assert delivery is not None

    await delivery_jobs.send_delivery(delivery_id=str(delivery.id))

    await delivery.arefresh_from_db()
    assert delivery.status == NotificationDelivery.Status.FAILED
    assert delivery.attempts == 1
    assert "provider unavailable" in delivery.error
    assert delivery.next_attempt_at > timezone.now()

    channel = await NotificationChannel.objects.afirst()
    assert channel is not None
    assert "provider unavailable" in channel.last_error


@pytest.mark.asyncio
async def test_retry_succeeds_after_a_transient_failure(
    finding: Finding, organization: Organization, silent_members: None, fake_backend: FakeBackend
) -> None:
    """Retry a failed delivery after its backoff expires."""
    fake_backend["failures"]["count"] = 1
    await sync_to_async(make_channel)(organization)
    await sync_to_async(dispatch_finding)(str(finding.id), "opened")
    delivery = await NotificationDelivery.objects.filter(channel__isnull=False).afirst()
    assert delivery is not None

    await delivery_jobs.send_delivery(delivery_id=str(delivery.id))
    await NotificationDelivery.objects.filter(id=delivery.id).aupdate(
        next_attempt_at=timezone.now() - dt.timedelta(seconds=1)
    )
    await delivery_jobs.send_delivery(delivery_id=str(delivery.id))

    await delivery.arefresh_from_db()
    assert delivery.status == NotificationDelivery.Status.SENT
    assert delivery.attempts == 2


@pytest.mark.asyncio
async def test_send_is_skipped_while_backoff_is_pending(
    finding: Finding, organization: Organization, silent_members: None, fake_backend: FakeBackend
) -> None:
    fake_backend["failures"]["count"] = 1
    await sync_to_async(make_channel)(organization)
    await sync_to_async(dispatch_finding)(str(finding.id), "opened")
    delivery = await NotificationDelivery.objects.filter(channel__isnull=False).afirst()
    assert delivery is not None

    await delivery_jobs.send_delivery(delivery_id=str(delivery.id))
    await delivery_jobs.send_delivery(delivery_id=str(delivery.id))

    await delivery.arefresh_from_db()
    assert delivery.attempts == 1


@pytest.mark.asyncio
async def test_finding_ignored_before_delivery_is_dropped(
    finding: Finding, organization: Organization, silent_members: None, fake_backend: FakeBackend
) -> None:
    await sync_to_async(make_channel)(organization)
    await sync_to_async(dispatch_finding)(str(finding.id), "opened")
    await Finding.objects.filter(id=finding.id).aupdate(status=Finding.Status.IGNORED)
    delivery = await NotificationDelivery.objects.filter(channel__isnull=False).afirst()
    assert delivery is not None

    await delivery_jobs.send_delivery(delivery_id=str(delivery.id))

    await delivery.arefresh_from_db()
    assert delivery.status == NotificationDelivery.Status.DROPPED
    assert fake_backend["sent"] == []


def test_backoff_grows_and_is_capped() -> None:
    assert backoff_delay(1) == dt.timedelta(seconds=60)
    assert backoff_delay(2) == dt.timedelta(seconds=120)
    assert backoff_delay(3) == dt.timedelta(seconds=240)
    assert backoff_delay(20) == dt.timedelta(seconds=3600)


@pytest.mark.asyncio
async def test_exhausted_delivery_leaves_the_reconciler_queue(
    finding: Finding, organization: Organization, silent_members: None, fake_backend: FakeBackend
) -> None:
    """Reach the attempt limit before running the stranded-delivery sweep."""
    fake_backend["failures"]["count"] = 99
    await sync_to_async(make_channel)(organization)
    await sync_to_async(dispatch_finding)(str(finding.id), "opened")
    delivery = await NotificationDelivery.objects.filter(channel__isnull=False).afirst()
    assert delivery is not None

    for _ in range(delivery_jobs.MAX_ATTEMPTS):
        await NotificationDelivery.objects.filter(id=delivery.id).aupdate(
            next_attempt_at=timezone.now() - dt.timedelta(seconds=1)
        )
        await delivery_jobs.send_delivery(delivery_id=str(delivery.id))

    await delivery.arefresh_from_db()
    assert delivery.attempts == delivery_jobs.MAX_ATTEMPTS

    stranded = await sync_to_async(delivery_jobs._stranded_ids)()
    assert str(delivery.id) not in stranded


def test_reconciler_finds_a_stranded_pending_row(
    finding: Finding, organization: Organization, silent_members: None
) -> None:
    make_channel(organization)
    dispatch_finding(str(finding.id), "opened")
    delivery = NotificationDelivery.objects.get(channel__isnull=False)
    NotificationDelivery.objects.filter(id=delivery.id).update(
        mode=DeliveryMode.IMMEDIATE, created_at=timezone.now() - dt.timedelta(minutes=10)
    )

    assert str(delivery.id) in delivery_jobs._stranded_ids()


def test_reconciler_ignores_a_fresh_pending_row(
    finding: Finding, organization: Organization, silent_members: None
) -> None:
    """A row queued seconds ago is still in flight, not stranded."""
    make_channel(organization)
    dispatch_finding(str(finding.id), "opened")
    delivery = NotificationDelivery.objects.get(channel__isnull=False)

    assert str(delivery.id) not in delivery_jobs._stranded_ids()


def test_reconciler_resets_a_row_stuck_in_sending(
    finding: Finding, organization: Organization, silent_members: None
) -> None:
    """A worker that died mid-send leaves SENDING behind."""
    make_channel(organization)
    dispatch_finding(str(finding.id), "opened")
    delivery = NotificationDelivery.objects.get(channel__isnull=False)
    NotificationDelivery.objects.filter(id=delivery.id).update(
        status=NotificationDelivery.Status.SENDING,
        mode=DeliveryMode.IMMEDIATE,
        created_at=timezone.now() - dt.timedelta(minutes=10),
    )

    delivery_jobs._reset_for_retry([str(delivery.id)])

    delivery.refresh_from_db()
    assert delivery.status == NotificationDelivery.Status.PENDING


def test_reconciler_leaves_digest_rows_alone(
    finding: Finding, organization: Organization, user: User
) -> None:
    """Digest rows sit PENDING by design until their digest run."""
    dispatch_finding(str(finding.id), "opened")
    NotificationDelivery.objects.filter(user=user).update(
        created_at=timezone.now() - dt.timedelta(hours=6)
    )

    assert delivery_jobs._stranded_ids() == []


def test_reconciler_recovers_a_digest_stuck_in_sending(
    finding: Finding, organization: Organization, user: User
) -> None:
    """A crash between _build_digest and _finish_digest strands a digest row in
    SENDING; it must return to PENDING for the next digest run, not stay lost."""
    dispatch_finding(str(finding.id), "opened")
    NotificationDelivery.objects.filter(user=user).update(
        status=NotificationDelivery.Status.SENDING,
        mode=DeliveryMode.DAILY,
        created_at=timezone.now() - dt.timedelta(minutes=10),
    )

    assert delivery_jobs._reset_stranded_digests() >= 1

    for delivery in NotificationDelivery.objects.filter(user=user):
        assert delivery.status == NotificationDelivery.Status.PENDING


def test_reconciler_never_refans_a_failed_digest(
    finding: Finding, organization: Organization, user: User
) -> None:
    """A failed digest must not ride the single-send path as N immediate emails."""
    dispatch_finding(str(finding.id), "opened")
    NotificationDelivery.objects.filter(user=user).update(
        mode=DeliveryMode.DAILY,
        status=NotificationDelivery.Status.FAILED,
        next_attempt_at=timezone.now() - dt.timedelta(minutes=1),
    )

    assert delivery_jobs._stranded_ids() == []


def test_reconciler_leaves_an_actively_sending_row(
    finding: Finding, organization: Organization, silent_members: None
) -> None:
    """An old row within its send lease is in flight, not stranded."""
    make_channel(organization)
    dispatch_finding(str(finding.id), "opened")
    delivery = NotificationDelivery.objects.get(channel__isnull=False)
    NotificationDelivery.objects.filter(id=delivery.id).update(
        status=NotificationDelivery.Status.SENDING,
        mode=DeliveryMode.IMMEDIATE,
        created_at=timezone.now() - dt.timedelta(minutes=10),
        next_attempt_at=timezone.now() + dt.timedelta(seconds=60),
    )

    assert str(delivery.id) not in delivery_jobs._stranded_ids()


def test_reconciler_reclaims_a_sending_row_past_its_lease(
    finding: Finding, organization: Organization, silent_members: None
) -> None:
    """A worker that died mid-send lets the lease expire; the row is reclaimed."""
    make_channel(organization)
    dispatch_finding(str(finding.id), "opened")
    delivery = NotificationDelivery.objects.get(channel__isnull=False)
    NotificationDelivery.objects.filter(id=delivery.id).update(
        status=NotificationDelivery.Status.SENDING,
        mode=DeliveryMode.IMMEDIATE,
        next_attempt_at=timezone.now() - dt.timedelta(seconds=1),
    )

    assert str(delivery.id) in delivery_jobs._stranded_ids()


def test_digest_groups_separately_per_org(
    target: Target, organization: Organization, user: User
) -> None:
    """A user in two orgs gets one digest group per org, not a merged one."""
    from apps.accounts.models import Membership, Organization
    from apps.targets.models import Target, generate_ingest_token

    org2 = Organization.objects.create(name="Beta", slug="beta", created_by=user)
    Membership.objects.create(user=user, organization=org2, role=Membership.Role.OWNER)
    _, digest = generate_ingest_token()
    target2 = Target.objects.create(organization=org2, name="t2", ingest_token_hash=digest)

    def _finding(org: Organization, tgt: Target, subject: str) -> Finding:
        """Build a finding for the requested subject and severity."""
        return Finding.objects.create(
            organization=org,
            target=tgt,
            rule_key="index.unused",
            subject=subject,
            level=Level.SUGGESTION,
            status=Finding.Status.OPEN,
            title="Unused index",
            summary="No scans.",
            opened_at=timezone.now(),
        )

    for org, tgt, subject in ((organization, target, "a"), (org2, target2, "b")):
        f = _finding(org, tgt, subject)
        NotificationDelivery.objects.create(
            organization=f.organization,
            finding=f,
            event="opened",
            user=user,
            mode=DeliveryMode.DAILY,
            status=NotificationDelivery.Status.PENDING,
        )

    groups = delivery_jobs._collect_digest(DeliveryMode.DAILY)

    assert {org_id for _u, org_id, _ids in groups} == {str(organization.id), str(org2.id)}
    assert all(len(ids) == 1 for _u, _o, ids in groups)


def test_digest_drops_rows_for_an_org_that_downgraded_off_notifications(
    target: Target, organization: Organization, user: User
) -> None:
    """A downgrade stops digest deliveries still in the queue."""
    organization.plan_id = "inactive"
    organization.save(update_fields=["plan"])
    finding = Finding.objects.create(
        organization=organization,
        target=target,
        rule_key="index.unused",
        subject="idx",
        level=Level.SUGGESTION,
        status=Finding.Status.OPEN,
        title="Unused index",
        summary="No scans.",
        opened_at=timezone.now(),
    )
    delivery = NotificationDelivery.objects.create(
        organization=organization,
        finding=finding,
        event="opened",
        user=user,
        mode=DeliveryMode.DAILY,
        status=NotificationDelivery.Status.PENDING,
    )

    batch = delivery_jobs._build_digest(str(user.id), [str(delivery.id)])

    assert batch is None
    delivery.refresh_from_db()
    assert delivery.status == NotificationDelivery.Status.DROPPED


@pytest.mark.asyncio
@pytest.mark.parametrize("temporary_failure", [False, True])
async def test_daily_digest_groups_into_one_email(
    target: Target, organization: Organization, user: User, temporary_failure: bool
) -> None:
    """Collect several eligible findings for one recipient and count outbound emails."""

    def _seed() -> None:
        """Seed pending deliveries for the digest scenario."""
        for i in range(3):
            Finding.objects.create(
                organization=organization,
                target=target,
                rule_key="index.unused",
                subject=f"idx_{i}",
                level=Level.ALARM,
                status=Finding.Status.OPEN,
                title=f"Index idx_{i} has gone unused",
                summary="No scans in 14 days.",
                opened_at=timezone.now(),
            )
        UserNotificationPreference.objects.create(
            user=user,
            organization=organization,
            rule_key="",
            mode=DeliveryMode.DAILY,
            min_level=Level.INFO,
        )
        for f in Finding.objects.all():
            dispatch_finding(str(f.id), "opened")

    await sync_to_async(_seed)()
    assert await NotificationDelivery.objects.acount() == 3
    await Finding.objects.filter(subject="idx_0").aupdate(status=Finding.Status.RESOLVED)

    mail.outbox.clear()
    if temporary_failure:
        from unittest.mock import AsyncMock, patch

        with patch.object(REGISTRY["email"], "send_digest", AsyncMock(side_effect=OSError())):
            await delivery_jobs.send_daily_digests()
        assert await NotificationDelivery.objects.filter(status="failed").acount() == 3
    await delivery_jobs.send_daily_digests()
    await delivery_jobs.send_daily_digests()

    assert len(mail.outbox) == 1
    body = mail.outbox[0].body
    for i in range(3):
        assert f"idx_{i}" in body
    assert "RESOLVED: Index idx_0" in body
    assert "ALARM: Index idx_1" in body
    assert "3 updates, 2 alarms" in mail.outbox[0].subject

    sent = await NotificationDelivery.objects.filter(
        status=NotificationDelivery.Status.SENT
    ).acount()
    assert sent == 3


@pytest.mark.asyncio
async def test_digest_excludes_findings_ignored_since_dispatch(
    target: Target, organization: Organization, user: User
) -> None:
    """Ignore a finding after dispatch and before the digest claims its rows."""

    def _seed() -> None:
        """Seed delivery state for the digest eligibility check."""
        keep = Finding.objects.create(
            organization=organization,
            target=target,
            rule_key="index.unused",
            subject="idx_keep",
            level=Level.SUGGESTION,
            status=Finding.Status.OPEN,
            title="Index idx_keep has gone unused",
            opened_at=timezone.now(),
        )
        drop = Finding.objects.create(
            organization=organization,
            target=target,
            rule_key="index.unused",
            subject="idx_drop",
            level=Level.SUGGESTION,
            status=Finding.Status.OPEN,
            title="Index idx_drop has gone unused",
            opened_at=timezone.now(),
        )
        UserNotificationPreference.objects.create(
            user=user,
            organization=organization,
            rule_key="",
            mode=DeliveryMode.DAILY,
            min_level=Level.INFO,
        )
        dispatch_finding(str(keep.id), "opened")
        dispatch_finding(str(drop.id), "opened")
        Finding.objects.filter(id=drop.id).update(status=Finding.Status.IGNORED)

    await sync_to_async(_seed)()
    mail.outbox.clear()
    await delivery_jobs.send_daily_digests()

    assert len(mail.outbox) == 1
    assert "idx_keep" in mail.outbox[0].body
    assert "idx_drop" not in mail.outbox[0].body

    dropped = await NotificationDelivery.objects.filter(
        status=NotificationDelivery.Status.DROPPED
    ).acount()
    assert dropped == 1


@pytest.mark.asyncio
async def test_digest_does_not_pick_up_immediate_rows(
    finding: Finding, organization: Organization, user: User
) -> None:
    """Queue immediate and digest rows together before a digest sweep."""

    def _seed() -> None:
        """Create deliveries with the modes used by the dispatch check."""
        UserNotificationPreference.objects.create(
            user=user, organization=organization, rule_key="", mode=DeliveryMode.IMMEDIATE
        )
        dispatch_finding(str(finding.id), "opened")

    await sync_to_async(_seed)()
    mail.outbox.clear()
    await delivery_jobs.send_daily_digests()

    assert mail.outbox == []


@pytest.mark.asyncio
async def test_immediate_email_renders_a_single_finding(
    finding: Finding, organization: Organization, user: User
) -> None:
    """Render a single-finding message through the immediate email path."""

    def _seed() -> None:
        """Create the recipient and delivery state for the notification scenario."""
        UserNotificationPreference.objects.create(
            user=user, organization=organization, rule_key="", mode=DeliveryMode.IMMEDIATE
        )
        dispatch_finding(str(finding.id), "opened")

    await sync_to_async(_seed)()
    delivery = await NotificationDelivery.objects.filter(user__isnull=False).afirst()
    assert delivery is not None

    mail.outbox.clear()
    await delivery_jobs.send_delivery(delivery_id=str(delivery.id))

    assert len(mail.outbox) == 1
    message = mail.outbox[0]
    assert "dead_standby" in message.subject or "dead_standby" in message.body
    assert "pg_drop_replication_slot" in message.body
    from django.core.mail import EmailMultiAlternatives

    assert isinstance(message, EmailMultiAlternatives)
    assert message.alternatives and "text/html" in message.alternatives[0][1]


async def test_smtp_timeout_is_bounded_and_retried(
    finding: Finding, user: User, settings: SettingsWrapper, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulate an SMTP timeout and inspect the configured timeout and retry state."""
    import smtplib

    settings.EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    timeouts = []

    def unavailable(*args: object, timeout: int | None = None, **kwargs: object) -> None:
        """Simulate the sender failure under test."""
        timeouts.append(timeout)
        raise TimeoutError("SMTP timed out")

    monkeypatch.setattr(smtplib, "SMTP", unavailable)
    await UserNotificationPreference.objects.acreate(
        user=user, organization_id=finding.organization_id, rule_key="", mode=DeliveryMode.IMMEDIATE
    )
    delivery = await NotificationDelivery.objects.acreate(
        finding=finding,
        organization_id=finding.organization_id,
        user=user,
        event="opened",
        mode=DeliveryMode.IMMEDIATE,
    )
    await delivery_jobs.send_delivery(delivery_id=str(delivery.pk))
    await delivery.arefresh_from_db()
    assert len(timeouts) == 1
    assert timeouts[0] is not None and 0 < timeouts[0] < delivery_jobs.STRANDED_AFTER_SECONDS
    assert delivery.status == NotificationDelivery.Status.FAILED
    assert delivery.next_attempt_at > timezone.now()


@pytest.mark.parametrize("change", ["disable_channel", "downgrade"])
async def test_claim_rechecks_notification_eligibility(
    finding: Finding,
    organization: Organization,
    silent_members: None,
    fake_backend: FakeBackend,
    change: str,
) -> None:
    """Change routing conditions between dispatch and the delivery claim."""
    channel = await sync_to_async(make_channel)(organization)
    await sync_to_async(dispatch_finding)(str(finding.pk), "opened")
    delivery = await NotificationDelivery.objects.aget(channel=channel)
    if change == "disable_channel":
        channel.enabled = False
        await channel.asave(update_fields=["enabled"])
    else:
        organization.plan_id = "inactive"
        await organization.asave(update_fields=["plan"])

    await delivery_jobs.send_delivery(delivery_id=str(delivery.pk))
    await delivery.arefresh_from_db()
    assert not fake_backend["sent"]
    assert delivery.status == NotificationDelivery.Status.DROPPED
    assert delivery.attempts == 0


@pytest.mark.parametrize("mode", [DeliveryMode.IMMEDIATE, DeliveryMode.DAILY])
@pytest.mark.parametrize("change", ["leave", "opt_out"])
def test_queued_personal_delivery_rechecks_recipient(
    finding: Finding, organization: Organization, user: User, mode: DeliveryMode, change: str
) -> None:
    """Change recipient eligibility after queuing a personal notification."""
    from apps.accounts.models import Membership

    pref = UserNotificationPreference.objects.create(
        user=user, organization=organization, rule_key="", mode=mode
    )
    dispatch_finding(str(finding.pk), "opened")
    row = NotificationDelivery.objects.get(finding=finding, user=user)
    if change == "leave":
        Membership.objects.filter(user=user, organization=organization).delete()
    else:
        pref.mode = DeliveryMode.OFF
        pref.save(update_fields=["mode"])
    if mode == DeliveryMode.IMMEDIATE:
        assert delivery_jobs._claim(str(row.pk)) is None
    else:
        assert delivery_jobs._build_digest(str(user.pk), [str(row.pk)]) is None
    row.refresh_from_db()
    assert row.status == NotificationDelivery.Status.DROPPED


def test_late_worker_cannot_overwrite_newer_success(
    finding: Finding, organization: Organization, silent_members: None
) -> None:
    """Complete an older claim after a newer worker records success."""
    from apps.notifications.jobs import _claim, _mark_failed, _mark_sent, _reset_for_retry

    channel = make_channel(organization)
    dispatch_finding(str(finding.id), "opened")
    row = NotificationDelivery.objects.get(channel=channel)
    original = _claim(str(row.pk))
    NotificationDelivery.objects.filter(pk=row.pk).update(next_attempt_at=timezone.now())
    _reset_for_retry([str(row.pk)])
    retry = _claim(str(row.pk))
    assert retry is not None and original is not None
    _mark_sent(str(row.pk), str(channel.pk), retry["lease"])
    _mark_failed(str(row.pk), str(channel.pk), "late", original["attempts"], original["lease"])
    row.refresh_from_db()
    assert row.status == "sent"
    channel.refresh_from_db()
    assert channel.last_error == ""


def test_repeated_escalations_keep_their_own_messages(
    finding: Finding, organization: Organization, silent_members: None
) -> None:
    """Queue two escalations and compare the message stored for each event."""
    channel = make_channel(organization)
    for number in (1, 2):
        finding.title = f"Escalation {number}"
        finding.last_seen_at += dt.timedelta(minutes=5)
        finding.save()
        assert dispatch_finding(str(finding.id), "escalated") == 1
        assert dispatch_finding(str(finding.id), "escalated") == 0
    rows = NotificationDelivery.objects.filter(channel=channel).order_by("transition_at")
    assert [r.message["title"] for r in rows] == ["Escalation 1", "Escalation 2"]


def test_administrative_retirement_closes_only_previously_paged_incidents(
    finding: Finding, organization: Organization
) -> None:
    """Resolve administratively retired incidents that previously reached the paging channel."""
    from apps.advisors.engine import evaluate_target
    from apps.advisors.models import RuleSetting

    pager = make_channel(organization, backend="pagerduty")
    chat = make_channel(organization, name="chat", backend="slack")
    for channel in (pager, chat):
        NotificationDelivery.objects.create(
            organization=organization,
            channel=channel,
            finding=finding,
            event="opened",
            mode=DeliveryMode.IMMEDIATE,
            status="sent",
            message={"dedup_key": "key-sent-to-provider"},
        )
    RuleSetting.objects.create(
        organization=organization, target=finding.target, rule_key=finding.rule_key, enabled=False
    )
    evaluate_target(finding.target)
    finding.refresh_from_db()
    assert finding.status == "resolved"
    closed = NotificationDelivery.objects.get(finding=finding, event="resolved")
    assert closed.channel_id == pager.pk and closed.message["dedup_key"] == "key-sent-to-provider"
    assert "Monitoring" in closed.message["summary"]


@pytest.mark.asyncio
async def test_provider_throttling_preserves_immediate_delivery_budget(
    finding: Finding, organization: Organization, silent_members: None, fake_backend: FakeBackend
) -> None:
    """Return a provider retry deadline and inspect the remaining attempt budget."""
    from apps.notifications.backends.base import ProviderRateLimit

    fake_backend["failures"].update(count=6, error=ProviderRateLimit("180"))
    await sync_to_async(make_channel)(organization)
    await sync_to_async(dispatch_finding)(str(finding.pk), "opened")
    row = await NotificationDelivery.objects.aget(channel__isnull=False)
    for _ in range(6):
        now = timezone.now()
        await delivery_jobs.send_delivery(delivery_id=str(row.pk))
        await row.arefresh_from_db()
        assert row.attempts == 0 and row.next_attempt_at >= now + dt.timedelta(seconds=180)
        await NotificationDelivery.objects.filter(pk=row.pk).aupdate(next_attempt_at=now)
        await delivery_jobs.send_delivery(delivery_id=str(row.pk))
        await row.arefresh_from_db()
        assert row.attempts == 0 and row.next_attempt_at > now
        await NotificationChannel.objects.filter(pk=row.channel_id).aupdate(throttled_until=now)
        await NotificationDelivery.objects.filter(pk=row.pk).aupdate(next_attempt_at=now)
    await delivery_jobs.send_delivery(delivery_id=str(row.pk))
    await row.arefresh_from_db()
    assert row.status == NotificationDelivery.Status.SENT and row.attempts == 1
