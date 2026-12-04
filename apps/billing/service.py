from __future__ import annotations

import datetime as dt
from decimal import Decimal

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from apps.accounts.models import Organization, User
from apps.audit.logger import audit
from apps.targets.models import Target

from . import gateway
from .models import Subscription

# Statuses that keep (or grant) the paid plan. past_due rides along: Stripe's
# dunning is the grace window, and the deleted event is the real cliff.
PAID_STATUSES = {"active", "trialing", "past_due"}

# Terminal Stripe statuses: a subscription that reaches one never leaves it -
# a real re-subscribe arrives under a new id. So a same-id event moving the
# mirror out of a terminal status is a stale, out-of-order delivery.
TERMINAL_STATUSES = {"canceled", "incomplete_expired"}


def set_plan(org: Organization, plan: str, *, actor: User | None = None) -> None:
    """Start a new term and apply its target limit when the assigned plan changes.

    :param plan: Slug of the plan to assign.
    :param actor: User responsible for the change, if any.
    """
    previous = org.plan_id
    if previous == plan:
        return
    org.plan_id = plan
    org.plan_started_at = timezone.now()
    org.save(update_fields=["plan", "plan_started_at"])
    audit(org, actor, "plan.changed", previous_plan=previous, new_plan=plan)
    reconcile_targets(org, actor=actor)


def reconcile_targets(org: Organization, *, actor: User | None) -> None:
    """Keep the most recently seen targets active up to the plan limit.

    Disable all targets when the effective plan stops ingest. Log each status change.
    """
    limits = org.limits
    targets = Target.objects.filter(organization=org).order_by(
        F("last_seen_at").desc(nulls_last=True), "-created_at", "pk"
    )
    for index, target in enumerate(targets):
        should_disable = not limits.ingest_enabled or (
            limits.max_targets is not None and index >= limits.max_targets
        )
        if should_disable == (target.status == Target.Status.DISABLED):
            continue
        target.status = Target.Status.DISABLED if should_disable else Target.Status.PENDING
        target.save(update_fields=["status"])
        action = "target.disabled_by_plan" if should_disable else "target.enabled_by_plan"
        audit(org, actor, action, target=target, label=target.name)


def upsert_subscription(org: Organization, sub: gateway.SubscriptionData) -> Subscription:
    """Update the local subscription from Stripe.

    Ignore late updates that would reopen a terminal subscription with the same ID.

    :param sub: Stripe subscription as a decoded JSON object.
    """
    existing = Subscription.objects.filter(stripe_subscription_id=sub["id"]).first()
    incoming = sub.get("status", "")
    if (
        existing is not None
        and existing.status in TERMINAL_STATUSES
        and incoming not in TERMINAL_STATUSES
    ):
        return existing
    Subscription.objects.filter(organization=org).exclude(stripe_subscription_id=sub["id"]).delete()
    items = sub.get("items", {"data": []})["data"]
    item: gateway.SubscriptionItem = items[0] if items else {}
    period_end = sub.get("current_period_end") or item.get("current_period_end")
    price: gateway.SubscriptionPrice = item.get("price", {})
    recurring = price.get("recurring")
    unit_amount = price.get("unit_amount")
    monthly_usd = (
        Decimal(unit_amount) / 100
        if unit_amount is not None
        and price.get("currency") == "usd"
        and recurring is not None
        and recurring["interval"] == "month"
        and recurring.get("interval_count", 1) == 1
        else None
    )
    record, _ = Subscription.objects.update_or_create(
        stripe_subscription_id=sub["id"],
        defaults={
            "organization": org,
            "status": sub.get("status", ""),
            "price_id": price.get("id", ""),
            "monthly_price_usd": monthly_usd,
            "quantity": item.get("quantity") or 1,
            "current_period_end": (
                dt.datetime.fromtimestamp(period_end, tz=dt.UTC) if period_end else None
            ),
            "cancel_at_period_end": bool(sub.get("cancel_at_period_end")),
            "updated_at": timezone.now(),
        },
    )
    return record


@transaction.atomic
def sync_from_stripe(org: Organization) -> str:
    """Refresh the subscription and apply the access rules for its current Stripe status.

    Webhooks and returns from the billing portal or checkout use this same update.

    :returns: Slug of the organization's assigned plan.
    """
    from .models import Customer

    org = Organization.objects.select_for_update().get(pk=org.pk)
    customer = Customer.objects.filter(organization=org).first()
    if customer is None:
        return org.plan_id
    subs = gateway.list_customer_subscriptions(customer.stripe_customer_id, include_ended=True)
    live = [s for s in subs if s.get("status") in PAID_STATUSES]
    current = [s for s in subs if s.get("status") not in TERMINAL_STATUSES]
    chosen = next(iter(live or current or subs), None)
    if chosen is None:
        Subscription.objects.filter(organization=org).delete()
        if org.plan.per_server_billing:
            set_plan(org, "inactive")
        return org.plan_id
    record = upsert_subscription(org, chosen)
    if record.status in PAID_STATUSES and org.limits.self_serve_upgrade:
        set_plan(org, "team")
    elif record.status not in PAID_STATUSES and org.plan.per_server_billing:
        set_plan(org, "inactive")
    return org.plan_id
