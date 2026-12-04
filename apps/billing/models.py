from __future__ import annotations

import uuid

from django.db import models
from django.utils import timezone

from apps.accounts.models import Organization
from apps.targets.models import Target

from .plans import Plan as Plan


class UsageDay(models.Model):
    """Durable per-(target, day) usage rollup.

    ``IngestBatch`` is the only per-request byte record and its hypertable
    self-expires after 3 days, so a cron job folds sums in here before the
    source chunks drop. Rows outlive their target (``db_constraint=False``,
    ``DO_NOTHING``) - usage history is billing evidence.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="usage_days"
    )
    target = models.ForeignKey(
        Target, on_delete=models.DO_NOTHING, db_constraint=False, related_name="usage_days"
    )
    day = models.DateField()

    wire_bytes = models.BigIntegerField(default=0)
    payload_bytes = models.BigIntegerField(default=0)
    relation_count = models.IntegerField(default=0)

    flagged_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["target", "day"], name="uniq_usage_target_day"),
        ]
        indexes = [
            models.Index(fields=["organization", "-day"], name="usage_org_day_idx"),
        ]

    def __str__(self) -> str:
        return f"usage target={self.target_id} {self.day}: {self.wire_bytes}B"


class Customer(models.Model):
    """Stripe customer handle for an org. Created lazily at first checkout."""

    organization = models.OneToOneField(
        Organization, on_delete=models.CASCADE, related_name="billing_customer"
    )
    stripe_customer_id = models.CharField(max_length=64, unique=True)
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"{self.organization.slug} -> {self.stripe_customer_id}"


class Subscription(models.Model):
    """Local mirror of the org's Stripe subscription.

    Only what the UI and plan logic need - Stripe stays the source of
    truth, webhooks converge this row.
    """

    stripe_subscription_id = models.CharField(max_length=64, primary_key=True)
    organization = models.OneToOneField(
        Organization, on_delete=models.CASCADE, related_name="billing_subscription"
    )
    status = models.CharField(max_length=32)
    price_id = models.CharField(max_length=64, blank=True)
    monthly_price_usd = models.DecimalField(
        max_digits=12, decimal_places=2, null=True, editable=False
    )
    quantity = models.IntegerField(default=1)
    current_period_end = models.DateTimeField(null=True, blank=True)
    cancel_at_period_end = models.BooleanField(default=False)
    updated_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return f"{self.organization.slug} {self.status} x{self.quantity}"


class ProcessedStripeEvent(models.Model):
    """Webhook idempotency ledger: one row per handled Stripe event id."""

    event_id = models.CharField(max_length=64, primary_key=True)
    created_at = models.DateTimeField(default=timezone.now)

    def __str__(self) -> str:
        return self.event_id


class PendingBillingCancellation(models.Model):
    """Stripe handles retained until cleanup succeeds after an org deletion."""

    organization_id = models.UUIDField(primary_key=True)
    customer_id = models.CharField(max_length=64, blank=True)
    subscription_id = models.CharField(max_length=64, blank=True)

    def __str__(self) -> str:
        return f"Stripe cancellation for deleted org {self.organization_id}"
