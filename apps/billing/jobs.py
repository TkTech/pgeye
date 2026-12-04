from __future__ import annotations

import datetime as dt
import logging
from typing import TYPE_CHECKING

from chancy import job
from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from apps.billing.models import PendingBillingCancellation, Plan, UsageDay
from apps.collection.models import TableStateSample
from apps.ingest.models import IngestBatch
from apps.targets.models import Target

if TYPE_CHECKING:
    from uuid import UUID

    from apps.accounts.models import Organization

log = logging.getLogger("pgeye.billing")


def _rollup_sync() -> None:
    """Update daily usage for metered targets and check the last 24 hours of uploads."""
    metered_targets = Target.objects.filter(
        Q(organization__plan__billing=Plan.Billing.STRIPE)
        | Q(organization__plan__daily_wire_bytes__isnull=False)
        | Q(organization__plan__max_tables__isnull=False)
    )
    if not metered_targets.exists():
        return
    now = timezone.now()
    today = now.date()
    wire_24h = {}
    for day in (today - dt.timedelta(days=1), today):
        start = dt.datetime.combine(day, dt.time.min, tzinfo=dt.UTC)
        end = start + dt.timedelta(days=1)
        sums = (
            IngestBatch.objects.filter(
                target__in=metered_targets, received_at__gte=start, received_at__lt=end
            )
            .values("target_id")
            .annotate(
                wire=Sum("wire_size"),
                payload=Sum("payload_size"),
                recent_wire=Sum(
                    "wire_size",
                    filter=Q(received_at__gte=now - dt.timedelta(days=1), received_at__lt=now),
                ),
            )
        )
        by_target = {row["target_id"]: row for row in sums}
        if not by_target:
            continue

        targets = Target.objects.select_related("organization__plan__expires_to").filter(
            id__in=by_target.keys()
        )
        for target in targets:
            row = by_target[target.id]
            wire_24h[target.id] = wire_24h.get(target.id, 0) + (row["recent_wire"] or 0)
            # Schema snapshots retain dropped relations. Daily state samples identify live ones.
            relation_count = (
                TableStateSample.objects.filter(
                    target=target, sampled_at__gte=start, sampled_at__lt=end
                )
                .values("identity_id")
                .distinct()
                .count()
            )
            UsageDay.objects.update_or_create(
                target=target,
                day=day,
                defaults={
                    "organization": target.organization,
                    "wire_bytes": row["wire"] or 0,
                    "payload_bytes": row["payload"] or 0,
                    "relation_count": relation_count,
                    "updated_at": timezone.now(),
                },
            )

    _flag_fair_use(today, wire_24h)


def _flag_fair_use(today: dt.date, wire_24h: dict[UUID, int]) -> None:
    """Flag each target at most once per calendar day.

    :param wire_24h: Compressed bytes received per target in the preceding 24 hours.
    """
    over = UsageDay.objects.select_related("organization__plan__expires_to", "target").filter(
        day=today, flagged_at__isnull=True
    )
    for usage in over:
        limits = usage.organization.limits
        if limits.daily_wire_bytes is None and limits.max_tables is None:
            continue
        recent_wire = wire_24h.get(usage.target_id, 0)
        over_wire = limits.daily_wire_bytes is not None and recent_wire > limits.daily_wire_bytes
        over_tables = limits.max_tables is not None and usage.relation_count > limits.max_tables
        if not (over_wire or over_tables):
            continue
        usage.flagged_at = timezone.now()
        usage.save(update_fields=["flagged_at"])
        _notify_ops(usage, recent_wire, over_wire=over_wire, over_tables=over_tables)


def _notify_ops(usage: UsageDay, recent_wire: int, *, over_wire: bool, over_tables: bool) -> None:
    """Report the exceeded thresholds to the configured operations address."""
    ops_email = settings.PGEYE_OPS_EMAIL
    if not ops_email:
        log.info(
            "Fair-use flag (no ops email configured): org=%s target=%s wire=%s relations=%s",
            usage.organization.slug,
            usage.target_id,
            recent_wire,
            usage.relation_count,
        )
        return
    reasons = []
    if over_wire:
        reasons.append(
            f"wire bytes in 24 hours {recent_wire:,} > "
            f"{usage.organization.limits.daily_wire_bytes:,}"
        )
    if over_tables:
        reasons.append(
            f"relations {usage.relation_count:,} > {usage.organization.limits.max_tables:,}"
        )
    send_mail(
        subject=f"[pgeye] Fair-use flag: {usage.organization.slug}",
        message=(
            f"Organization: {usage.organization.name} ({usage.organization.slug})\n"
            f"Plan: {usage.organization.plan}\n"
            f"Target: {usage.target_id}\n"
            f"Day: {usage.day}\n"
            f"Over: {'; '.join(reasons)}\n\n"
            "Per policy this is a conversation, not a cutoff."
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[ops_email],
        fail_silently=True,
    )


@job(queue="default")
def rollup_usage() -> None:
    _rollup_sync()


def _converge_quantity(org: Organization) -> None:
    """Push the org's enabled-target count to Stripe if it drifted, mirror
    it locally, and audit the change."""
    from apps.audit.logger import audit

    from . import gateway
    from .models import Subscription
    from .service import PAID_STATUSES

    sub = Subscription.objects.filter(organization=org).first()
    if sub is None or sub.status not in PAID_STATUSES:
        return
    enabled = Target.objects.filter(organization=org).exclude(status=Target.Status.DISABLED).count()
    wanted = max(1, enabled)
    if wanted == sub.quantity:
        return
    gateway.set_subscription_quantity(sub.stripe_subscription_id, wanted)
    previous = sub.quantity
    Subscription.objects.filter(pk=sub.pk).update(quantity=wanted, updated_at=timezone.now())
    audit(
        org,
        None,
        "billing.quantity_changed",
        previous_quantity=previous,
        new_quantity=wanted,
    )


def _sync_quantity_sync(organization_id: str) -> None:
    """Update the Stripe quantity for one organization that pays per server."""
    from apps.accounts.models import Organization

    from . import gateway

    if not gateway.is_configured():
        return
    org = Organization.objects.filter(id=organization_id).first()
    if org is None or not org.limits.per_server_billing:
        return
    _converge_quantity(org)


@job(queue="priority")
def sync_subscription_quantity(organization_id: str) -> None:
    """Converge the Stripe subscription quantity to the enabled target
    count. Fired after target create/delete; prorations are Stripe's."""
    _sync_quantity_sync(organization_id)


def _reconcile_quantities_sync() -> None:
    """Update Stripe quantities for all organizations that pay per server.

    If an update fails, finish the other organizations and raise the last error.
    """
    from apps.accounts.models import Organization

    from . import gateway

    if not gateway.is_configured():
        return
    last_failure = None
    for org in Organization.objects.filter(plan__billing=Plan.Billing.STRIPE).iterator():
        try:
            _converge_quantity(org)
        except Exception as exc:
            log.exception("Subscription quantity reconciliation failed for org=%s", org.pk)
            last_failure = exc
    if last_failure is not None:
        raise last_failure


@job(queue="default")
def reconcile_subscription_quantities() -> None:
    """Cron backstop for the per-change sync: a missed enqueue or a worker
    outage self-heals within one cycle instead of drifting until the next
    target change."""
    _reconcile_quantities_sync()


@job(queue="default")
def cancel_deleted_org_subscriptions() -> None:
    """Retry pending cancellations and retain failed work for a later run."""
    from . import gateway

    if not gateway.is_configured():
        return
    last_failure = None
    for org_id in PendingBillingCancellation.objects.values_list("pk", flat=True).iterator():
        try:
            with transaction.atomic():
                row = (
                    PendingBillingCancellation.objects.select_for_update(skip_locked=True)
                    .filter(pk=org_id)
                    .first()
                )
                if row is not None:
                    gateway.cancel_deleted_org_billing(row.customer_id, row.subscription_id)
                    row.delete()
        except Exception as exc:
            log.exception("Stripe cancellation failed for deleted org=%s", org_id)
            last_failure = exc
    if last_failure is not None:
        raise last_failure
