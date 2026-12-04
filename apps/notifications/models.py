from __future__ import annotations

import uuid
from typing import TYPE_CHECKING
from uuid import UUID

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.advisors.levels import Level


class DeliveryMode(models.TextChoices):
    OFF = "off", "Off"
    IMMEDIATE = "immediate", "Immediately"
    DAILY = "daily", "Daily digest"
    WEEKLY = "weekly", "Weekly digest"


class NotificationChannel(models.Model):
    """An org-level destination. Managed by owners and admins only."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "accounts.Organization", on_delete=models.CASCADE, related_name="notification_channels"
    )
    name = models.CharField(max_length=100)
    backend = models.CharField(max_length=32)
    config = models.JSONField(default=dict, blank=True)
    enabled = models.BooleanField(default=True)

    min_level = models.CharField(max_length=16, choices=Level.choices, default=Level.ALARM)
    rule_keys = models.JSONField(default=list, blank=True)
    target_ids = models.JSONField(default=list, blank=True)
    notify_on_resolve = models.BooleanField(default=True)

    created_at = models.DateTimeField(default=timezone.now)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="notification_channels_created",
    )
    throttled_until = models.DateTimeField(null=True, blank=True)
    last_success_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)
    last_error_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name"], name="uniq_channel_name_per_org"
            )
        ]

    def __str__(self) -> str:
        return f"{self.name} ({self.backend})"


class UserNotificationPreference(models.Model):
    """One member's email choice, either org-wide or for a single rule.

    ``rule_key`` empty is the org-wide default; a row with a rule set overrides
    it for that rule only. This is the same inherit-then-override shape as
    :class:`apps.advisors.models.RuleSetting`, so the two read alike.
    """

    if TYPE_CHECKING:
        user_id: UUID

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notification_preferences"
    )
    organization = models.ForeignKey(
        "accounts.Organization", on_delete=models.CASCADE, related_name="notification_preferences"
    )
    rule_key = models.CharField(max_length=64, blank=True)

    mode = models.CharField(max_length=16, choices=DeliveryMode.choices, default=DeliveryMode.DAILY)
    min_level = models.CharField(max_length=16, choices=Level.choices, default=Level.ALARM)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "organization"],
                condition=Q(rule_key=""),
                name="uniq_user_org_default_pref",
            ),
            models.UniqueConstraint(
                fields=["user", "organization", "rule_key"],
                condition=~Q(rule_key=""),
                name="uniq_user_org_rule_pref",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user_id}/{self.rule_key or 'default'} -> {self.mode}"


class NotificationDelivery(models.Model):
    """One outbox row: a finding event bound for one recipient.

    Reliability follows the ingest reconciler pattern rather than a retrying
    job queue - the row is the source of truth, a cron re-enqueues anything
    stranded, and attempts are capped so a permanently broken channel stops
    consuming worker time.
    """

    if TYPE_CHECKING:
        finding_id: UUID
        organization_id: UUID
        user_id: UUID | None

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SENDING = "sending", "Sending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"
        DROPPED = "dropped", "Dropped"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "accounts.Organization", on_delete=models.CASCADE, related_name="notification_deliveries"
    )
    finding = models.ForeignKey(
        "advisors.Finding", on_delete=models.CASCADE, related_name="deliveries"
    )
    event = models.CharField(max_length=16)  # opened | resolved

    transition_at = models.DateTimeField(default=timezone.now)
    message = models.JSONField(default=dict)

    channel = models.ForeignKey(
        NotificationChannel,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="deliveries",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="notification_deliveries",
    )

    mode = models.CharField(max_length=16, choices=DeliveryMode.choices)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveIntegerField(default=0)
    next_attempt_at = models.DateTimeField(default=timezone.now)
    error = models.TextField(blank=True)

    created_at = models.DateTimeField(default=timezone.now)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(channel__isnull=False, user__isnull=True)
                | Q(channel__isnull=True, user__isnull=False),
                name="delivery_has_exactly_one_recipient",
            ),
            models.UniqueConstraint(
                fields=["finding", "event", "transition_at", "channel"],
                condition=Q(channel__isnull=False),
                name="uniq_delivery_per_channel",
            ),
            models.UniqueConstraint(
                fields=["finding", "event", "transition_at", "user"],
                condition=Q(user__isnull=False),
                name="uniq_delivery_per_user",
            ),
        ]
        indexes = [
            models.Index(fields=["status", "next_attempt_at"]),
            models.Index(fields=["user", "mode", "status"]),
            models.Index(fields=["organization", "created_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.event} {self.finding_id} -> {self.channel_id or self.user_id}"
