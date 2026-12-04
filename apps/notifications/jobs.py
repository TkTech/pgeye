from __future__ import annotations

import datetime as dt
import logging
from typing import TYPE_CHECKING, TypedDict

from asgiref.sync import sync_to_async
from chancy import job
from django.db import connection, transaction
from django.db.models import F, Q, Value
from django.db.models.functions import Greatest
from django.utils import timezone

from apps.accounts.models import Membership
from apps.advisors.levels import at_least
from apps.advisors.models import Finding
from apps.advisors.rendering import to_message
from apps.notifications.backends import REGISTRY

from .backends import get_backend
from .backends.base import Message, ProviderRateLimit
from .models import (
    DeliveryMode,
    NotificationChannel,
    NotificationDelivery,
    UserNotificationPreference,
)
from .secrets import decrypt_config
from .service import DEFAULT_MIN_LEVEL, DEFAULT_MODE, backoff_delay, resolve_user_preference

if TYPE_CHECKING:
    from uuid import UUID

log = logging.getLogger("pgeye.notifications")

MAX_ATTEMPTS = 5
STRANDED_AFTER_SECONDS = 120
RECONCILE_BATCH = 500


@job(queue="notifications")
async def dispatch_finding_notifications(finding_id: str, event: str) -> None:
    """Enqueue immediate sends for a finding transition.

    The engine has already selected recipients in its transaction.
    """
    await _enqueue_immediate(finding_id, event)


async def _enqueue_immediate(finding_id: str, event: str) -> None:
    """Queue pending immediate deliveries for this finding event."""
    ids = await sync_to_async(_immediate_delivery_ids)(finding_id, event)
    if not ids:
        return
    from config.chancy_app import get_chancy

    chancy = get_chancy()
    for delivery_id in ids:
        try:
            await chancy.push(send_delivery.job.with_kwargs(delivery_id=delivery_id))
        except Exception:
            log.exception("Failed to enqueue delivery %s", delivery_id)


def _immediate_delivery_ids(finding_id: str, event: str) -> list[str]:
    return [
        str(pk)
        for pk in NotificationDelivery.objects.filter(
            finding_id=finding_id,
            event=event,
            mode=DeliveryMode.IMMEDIATE,
            status=NotificationDelivery.Status.PENDING,
        ).values_list("id", flat=True)
    ]


def _personal_modes(
    user_id: UUID | str, org_id: UUID
) -> dict[str, UserNotificationPreference] | None:
    """Read rule preferences only while the user belongs to the organization."""
    if not Membership.objects.filter(user_id=user_id, organization_id=org_id).exists():
        return None
    return {
        p.rule_key: p
        for p in UserNotificationPreference.objects.filter(user_id=user_id, organization_id=org_id)
    }


def _personal_eligible(
    delivery: NotificationDelivery, preferences: dict[str, UserNotificationPreference] | None
) -> bool:
    """Recheck personal delivery mode and severity at send time."""
    if preferences is None:
        return False
    pref = resolve_user_preference(preferences, delivery.finding.rule_key)
    if delivery.mode != (pref.mode if pref else DEFAULT_MODE):
        return False
    level = delivery.message.get("level", delivery.finding.level)
    return delivery.event == "resolved" or at_least(
        level, pref.min_level if pref else DEFAULT_MIN_LEVEL
    )


class DeliveryClaim(TypedDict):
    id: str
    backend: str
    config: dict[str, object]
    message: Message
    channel_id: str | None
    attempts: int
    lease: dt.datetime


def _claim(delivery_id: str) -> DeliveryClaim | None:
    """Lock one pending delivery and check whether the recipient still qualifies.

    :returns: Sender inputs, or None if this worker should skip the delivery.
    """
    with transaction.atomic():
        delivery = (
            NotificationDelivery.objects.select_for_update(skip_locked=True, of=("self",))
            .select_related(
                "channel",
                "user",
                "finding",
                "finding__target",
                "finding__organization__plan__expires_to",
            )
            .filter(
                id=delivery_id,
                mode=DeliveryMode.IMMEDIATE,
                attempts__lt=MAX_ATTEMPTS,
                finding__target__deleted_at__isnull=True,
                status__in=(
                    NotificationDelivery.Status.PENDING,
                    NotificationDelivery.Status.FAILED,
                ),
            )
            .first()
        )
        if delivery is None:
            return None
        if delivery.next_attempt_at > timezone.now():
            return None

        finding = delivery.finding
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                [f"notify:{finding.pk}:{delivery.channel_id}:{delivery.user_id}"],
            )
        earlier = NotificationDelivery.objects.filter(
            finding=finding,
            channel_id=delivery.channel_id,
            user_id=delivery.user_id,
            mode=DeliveryMode.IMMEDIATE,
            created_at__lt=delivery.created_at,
        )
        if earlier.filter(status=NotificationDelivery.Status.SENDING).exists():
            return None
        if (
            delivery.event != "resolved"
            and earlier.filter(
                status__in=[
                    NotificationDelivery.Status.PENDING,
                    NotificationDelivery.Status.FAILED,
                ],
                attempts__lt=MAX_ATTEMPTS,
            ).exists()
        ):
            return None
        reason = ""
        if finding.status == Finding.Status.IGNORED:
            reason = "Finding was ignored before delivery."
        elif not finding.organization.limits.notifications:
            reason = "Notifications are disabled on the current plan."
        elif delivery.channel is not None and not delivery.channel.enabled:
            reason = "Channel was disabled before delivery."
        elif delivery.user_id and not _personal_eligible(
            delivery, _personal_modes(delivery.user_id, delivery.organization_id)
        ):
            reason = "Personal notification subscription ended or changed."
        elif delivery.event != "resolved" and finding.status == Finding.Status.RESOLVED:
            reason = "Finding resolved before delivery."
        if reason:
            delivery.status = NotificationDelivery.Status.DROPPED
            delivery.error = reason
            delivery.save(update_fields=["status", "error"])
            return None

        if (
            delivery.channel
            and delivery.channel.throttled_until
            and delivery.channel.throttled_until > timezone.now()
        ):
            delivery.next_attempt_at = delivery.channel.throttled_until
            delivery.save(update_fields=["next_attempt_at"])
            return None

        delivery.status = NotificationDelivery.Status.SENDING
        delivery.attempts += 1
        delivery.next_attempt_at = timezone.now() + dt.timedelta(seconds=STRANDED_AFTER_SECONDS)
        delivery.save(update_fields=["status", "attempts", "next_attempt_at"])

        if delivery.channel is not None:
            backend_key = delivery.channel.backend
            config_raw = decrypt_config(delivery.channel.config)
        else:
            assert delivery.user is not None
            backend_key = "email"
            config_raw = {
                "recipient": delivery.user.email,
                "display_name": delivery.user.full_name or "",
            }

        return {
            "id": str(delivery.id),
            "backend": backend_key,
            "config": config_raw,
            "message": Message(**delivery.message)
            if delivery.message
            else to_message(finding, delivery.event),
            "channel_id": str(delivery.channel_id) if delivery.channel_id else None,
            "attempts": delivery.attempts,
            "lease": delivery.next_attempt_at,
        }


def _mark_sent(delivery_id: str, channel_id: str | None, lease: dt.datetime) -> None:
    """Record success only while the worker owns the delivery lease."""
    now = timezone.now()
    updated = NotificationDelivery.objects.filter(
        id=delivery_id, status=NotificationDelivery.Status.SENDING, next_attempt_at=lease
    ).update(status=NotificationDelivery.Status.SENT, sent_at=now, error="")
    if updated and channel_id:
        NotificationChannel.objects.filter(id=channel_id).update(
            last_success_at=now, last_error="", last_error_at=None
        )


def _defer_rate_limited(
    delivery_id: str, channel_id: str | None, error: ProviderRateLimit, lease: dt.datetime
) -> None:
    """Defer the leased delivery and apply the provider's channel backoff."""
    now = timezone.now()
    with transaction.atomic():
        delivery = NotificationDelivery.objects.filter(
            id=delivery_id, status=NotificationDelivery.Status.SENDING, next_attempt_at=lease
        )
        changed = delivery.update(
            status=NotificationDelivery.Status.FAILED,
            attempts=F("attempts") - 1,
            next_attempt_at=now + error.delay,
            error=str(error),
        )
        if changed and channel_id:
            NotificationChannel.objects.filter(id=channel_id).update(
                throttled_until=Greatest("throttled_until", Value(now + error.delay)),
                last_error=str(error),
                last_error_at=now,
            )


def _mark_failed(
    delivery_id: str,
    channel_id: str | None,
    error: str,
    attempts: int,
    lease: dt.datetime,
) -> None:
    """Retry or exhaust a failed delivery according to its attempt count and lease."""
    now = timezone.now()
    exhausted = attempts >= MAX_ATTEMPTS
    updated = NotificationDelivery.objects.filter(
        id=delivery_id, status=NotificationDelivery.Status.SENDING, next_attempt_at=lease
    ).update(
        status=NotificationDelivery.Status.FAILED,
        error=error[:2000],
        next_attempt_at=now + backoff_delay(attempts),
    )
    if updated and channel_id:
        NotificationChannel.objects.filter(id=channel_id).update(
            last_error=error[:2000], last_error_at=now
        )
    if exhausted and updated:
        log.error("Delivery %s exhausted after %d attempts: %s", delivery_id, attempts, error)


@job(queue="notifications")
async def send_delivery(delivery_id: str) -> None:
    """Send one outbox row."""
    claimed = await sync_to_async(_claim)(delivery_id)
    if claimed is None:
        return

    backend = get_backend(claimed["backend"])
    if backend is None:
        await sync_to_async(_mark_failed)(
            claimed["id"],
            claimed["channel_id"],
            f"Unknown backend {claimed['backend']}",
            claimed["attempts"],
            claimed["lease"],
        )
        return

    try:
        await backend.deliver(claimed["config"], claimed["message"])
    except ProviderRateLimit as exc:
        await sync_to_async(_defer_rate_limited)(
            claimed["id"], claimed["channel_id"], exc, claimed["lease"]
        )
        return
    except Exception as exc:
        log.warning("Delivery %s failed: %s", claimed["id"], exc)
        await sync_to_async(_mark_failed)(
            claimed["id"], claimed["channel_id"], str(exc), claimed["attempts"], claimed["lease"]
        )
        return

    await sync_to_async(_mark_sent)(claimed["id"], claimed["channel_id"], claimed["lease"])


def _stranded_ids() -> list[str]:
    """Find immediate deliveries whose retry time or lease deadline has passed."""
    now = timezone.now()
    cutoff = now - dt.timedelta(seconds=STRANDED_AFTER_SECONDS)

    return [
        str(pk)
        for pk in NotificationDelivery.objects.filter(
            Q(
                status=NotificationDelivery.Status.PENDING,
                mode=DeliveryMode.IMMEDIATE,
                created_at__lt=cutoff,
            )
            | Q(
                status=NotificationDelivery.Status.SENDING,
                mode=DeliveryMode.IMMEDIATE,
                next_attempt_at__lt=now,
            )
            # A failed immediate row due for another attempt. Digest rows never
            # go through this single-send path, so they are excluded - otherwise
            # a failed digest is re-fanned as N individual emails.
            | Q(
                status=NotificationDelivery.Status.FAILED,
                mode=DeliveryMode.IMMEDIATE,
                attempts__lt=MAX_ATTEMPTS,
                next_attempt_at__lte=now,
            )
        )
        .order_by("created_at")
        .values_list("id", flat=True)[:RECONCILE_BATCH]
    ]


def _reset_for_retry(delivery_ids: list[str]) -> None:
    """Release expired claims and close deliveries that exhausted their attempts."""
    expired = NotificationDelivery.objects.filter(
        id__in=delivery_ids,
        status=NotificationDelivery.Status.SENDING,
        next_attempt_at__lte=timezone.now(),
    )
    expired.filter(attempts__gte=MAX_ATTEMPTS).update(
        status=NotificationDelivery.Status.FAILED, error="Final delivery attempt expired."
    )
    expired.filter(attempts__lt=MAX_ATTEMPTS).update(
        status=NotificationDelivery.Status.PENDING, next_attempt_at=timezone.now()
    )


def _reset_stranded_digests() -> int:
    """Digest rows stuck in SENDING (worker died between _build_digest and
    _finish_digest) go back to PENDING for the next digest run to re-collect.
    _stranded_ids only re-enqueues IMMEDIATE rows, so it never recovers these."""
    return NotificationDelivery.objects.filter(
        mode__in=(DeliveryMode.DAILY, DeliveryMode.WEEKLY),
        status=NotificationDelivery.Status.SENDING,
        next_attempt_at__lte=timezone.now(),
    ).update(status=NotificationDelivery.Status.PENDING)


@job(queue="notifications")
async def reconcile_stranded_deliveries() -> None:
    """Re-enqueue deliveries that were never sent or are due for another try."""
    recovered = await sync_to_async(_reset_stranded_digests)()
    if recovered:
        log.info("Reset %d stranded digest deliveries to pending", recovered)
    ids = await sync_to_async(_stranded_ids)()
    if not ids:
        return
    await sync_to_async(_reset_for_retry)(ids)
    log.info("Re-enqueuing %d stranded notification deliveries", len(ids))

    from config.chancy_app import get_chancy

    chancy = get_chancy()
    for delivery_id in ids:
        try:
            await chancy.push(send_delivery.job.with_kwargs(delivery_id=delivery_id))
        except Exception:
            log.exception("Failed to re-enqueue delivery %s", delivery_id)


def _digest_ready() -> Q:
    return Q(status=NotificationDelivery.Status.PENDING) | Q(
        status=NotificationDelivery.Status.FAILED, attempts__lt=MAX_ATTEMPTS
    )


def _collect_digest(mode: str) -> list[tuple[str, str, list[str]]]:
    """Group pending digest deliveries by (user, org).

    A user in several orgs gets one digest per org: grouping by user alone would
    merge their orgs' findings into one email mislabelled with the first org.
    """
    rows = (
        NotificationDelivery.objects.filter(
            _digest_ready(),
            mode=mode,
            user__isnull=False,
        )
        .order_by("user_id", "organization_id", "created_at")
        .values_list("user_id", "organization_id", "id")
    )
    grouped: dict[tuple[str, str], list[str]] = {}
    for user_id, org_id, delivery_id in rows:
        grouped.setdefault((str(user_id), str(org_id)), []).append(str(delivery_id))
    return [(user_id, org_id, ids) for (user_id, org_id), ids in grouped.items()]


class DigestClaim(TypedDict):
    recipient: str
    display_name: str
    messages: list[Message]
    delivery_ids: list[str]
    lease: dt.datetime


def _build_digest(user_id: str, delivery_ids: list[str]) -> DigestClaim | None:
    """Claim eligible deliveries together before rendering the recipient's digest."""
    with transaction.atomic():
        deliveries = list(
            NotificationDelivery.objects.select_for_update(skip_locked=True, of=("self",))
            .select_related(
                "finding", "finding__target", "finding__organization__plan__expires_to", "user"
            )
            .filter(
                _digest_ready(),
                user_id=user_id,
                id__in=delivery_ids,
                finding__target__deleted_at__isnull=True,
            )
        )
        if not deliveries:
            return None
        preferences = _personal_modes(user_id, deliveries[0].organization_id)
        messages = []
        included = []
        for delivery in deliveries:
            finding = delivery.finding
            plan_off = not finding.organization.limits.notifications
            if (
                finding.status == Finding.Status.IGNORED
                or plan_off
                or not _personal_eligible(delivery, preferences)
            ):
                delivery.status = NotificationDelivery.Status.DROPPED
                delivery.save(update_fields=["status"])
                continue
            event = "resolved" if finding.status == Finding.Status.RESOLVED else delivery.event
            messages.append(to_message(finding, event))
            included.append(str(delivery.id))
        if not messages:
            return None
        lease = timezone.now() + dt.timedelta(seconds=STRANDED_AFTER_SECONDS)
        NotificationDelivery.objects.filter(id__in=included).update(
            status=NotificationDelivery.Status.SENDING, next_attempt_at=lease
        )
        user = deliveries[0].user
        assert user is not None
        return {
            "recipient": user.email,
            "display_name": user.full_name or "",
            "messages": messages,
            "delivery_ids": included,
            "lease": lease,
        }


def _finish_digest(delivery_ids: list[str], lease: dt.datetime, error: str | None = None) -> None:
    """Apply the digest result only to deliveries that still hold the lease."""
    claimed = NotificationDelivery.objects.filter(
        id__in=delivery_ids, status=NotificationDelivery.Status.SENDING, next_attempt_at=lease
    )
    if error is not None:
        claimed.update(
            status=NotificationDelivery.Status.FAILED,
            attempts=F("attempts") + 1,
            error=error[:2000],
        )
    else:
        claimed.update(
            status=NotificationDelivery.Status.SENT,
            attempts=F("attempts") + 1,
            sent_at=timezone.now(),
            error="",
        )


async def _run_digest(mode: str) -> None:
    """Send due digests grouped by recipient and organization."""
    groups = await sync_to_async(_collect_digest)(mode)
    if not groups:
        return
    backend = REGISTRY["email"]
    for user_id, org_id, delivery_ids in groups:
        batch = await sync_to_async(_build_digest)(user_id, delivery_ids)
        if batch is None:
            continue
        try:
            await backend.deliver_digest(
                {"recipient": batch["recipient"], "display_name": batch["display_name"]},
                batch["messages"],
            )
        except Exception as exc:
            log.warning("Digest for user %s (org %s) failed: %s", user_id, org_id, exc)
            await sync_to_async(_finish_digest)(batch["delivery_ids"], batch["lease"], str(exc))
            continue
        await sync_to_async(_finish_digest)(batch["delivery_ids"], batch["lease"])


@job(queue="notifications")
async def send_daily_digests() -> None:
    await _run_digest(DeliveryMode.DAILY)


@job(queue="notifications")
async def send_weekly_digests() -> None:
    await _run_digest(DeliveryMode.WEEKLY)
