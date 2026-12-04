from __future__ import annotations

import datetime as dt
import logging
from datetime import datetime
from typing import Literal

import stripe
from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import transaction
from django.db.models import Sum
from django.http import HttpRequest
from django.utils import timezone
from ninja import Router, Schema
from ninja.errors import HttpError

from apps.accounts.middleware import SessionRequest, require_user
from apps.accounts.models import Organization
from apps.accounts.permissions import Permission, check_permission
from apps.audit.logger import audit
from apps.billing.plans import Plan
from apps.targets.models import Target

from . import gateway
from .models import Customer, Subscription, UsageDay
from .service import PAID_STATUSES, sync_from_stripe

log = logging.getLogger("pgeye.billing")

router = Router()


class SubscriptionOut(Schema):
    status: str
    quantity: int
    current_period_end: datetime | None
    cancel_at_period_end: bool
    monthly_price_usd: str | None


class UsageOut(Schema):
    day: dt.date
    wire_bytes: int
    relation_count: int


class BillingSummaryOut(Schema):
    configured: bool
    plan: str
    plan_name: str
    plan_ends_at: datetime | None
    ingest_enabled: bool
    max_targets: int | None
    history_minutes: int | None
    max_tables: int | None
    daily_wire_bytes: int | None
    enabled_targets: int
    billed_per_server: bool
    can_upgrade: bool
    checkout_price_usd: str | None
    checkout_quantity: int
    subscription: SubscriptionOut | None
    usage: list[UsageOut]


class UrlOut(Schema):
    url: str


class RefreshOut(Schema):
    plan: str


def _checkout_offer(org: Organization) -> tuple[Plan, int]:
    """Count the servers a Team subscription would cover, including those it would reactivate.

    :returns: The Team plan and its billable server count, with a minimum of one.
    """
    team = Plan.objects.get(pk="team")
    quantity = Target.objects.filter(organization=org).count()
    if team.max_targets is not None:
        quantity = min(quantity, team.max_targets)
    return team, max(1, quantity)


def _available_for_checkout(plan: Plan) -> bool:
    """Check whether the plan supports monitoring and has a price and a Stripe product."""
    return bool(
        plan.per_server_billing
        and plan.ingest_enabled
        and plan.max_targets != 0
        and plan.monthly_price_usd
        and (plan.stripe_product_id or settings.STRIPE_PRICE_TEAM_MONTHLY)
    )


@router.get("/summary", response=BillingSummaryOut, operation_id="billing_summary")
async def billing_summary(request: HttpRequest) -> BillingSummaryOut:
    """Return plan limits, subscription state and recent usage for the active organization."""
    org = await check_permission(request, Permission.TELEMETRY_VIEW)

    def _load() -> tuple[Plan, int, Subscription | None, list[UsageOut]]:
        """Read the subscription, enabled targets and recent usage for the billing summary."""
        limits = org.limits
        enabled = (
            Target.objects.filter(organization=org).exclude(status=Target.Status.DISABLED).count()
        )
        sub = Subscription.objects.filter(organization=org).first()
        window_start = timezone.now().date() - dt.timedelta(days=7)
        usage_rows = (
            UsageDay.objects.filter(organization=org, day__gte=window_start)
            .values("day")
            .annotate(wire=Sum("wire_bytes"), relations=Sum("relation_count"))
            .order_by("day")
        )
        return (
            limits,
            enabled,
            sub,
            [
                UsageOut(
                    day=row["day"],
                    wire_bytes=row["wire"] or 0,
                    relation_count=row["relations"] or 0,
                )
                for row in usage_rows
            ],
        )

    limits, enabled, sub, usage_rows = await sync_to_async(_load)()
    configured = gateway.is_configured()
    offer = (
        await sync_to_async(_checkout_offer)(org)
        if limits.self_serve_upgrade and configured
        else None
    )
    can_upgrade = bool(offer and _available_for_checkout(offer[0]))
    sub_live = sub is not None and sub.status in PAID_STATUSES
    return BillingSummaryOut(
        configured=configured,
        plan=limits.slug,
        plan_name=limits.name,
        plan_ends_at=org.plan_ends_at,
        ingest_enabled=limits.ingest_enabled,
        max_targets=limits.max_targets,
        history_minutes=limits.history_minutes,
        max_tables=limits.max_tables,
        daily_wire_bytes=limits.daily_wire_bytes,
        enabled_targets=0 if not limits.ingest_enabled else enabled,
        billed_per_server=limits.per_server_billing and sub_live,
        can_upgrade=can_upgrade and not sub_live,
        checkout_price_usd=str(offer[0].monthly_price_usd) if offer and can_upgrade else None,
        checkout_quantity=offer[1] if offer and can_upgrade else 0,
        subscription=(
            SubscriptionOut(
                status=sub.status,
                quantity=sub.quantity,
                current_period_end=sub.current_period_end,
                cancel_at_period_end=sub.cancel_at_period_end,
                monthly_price_usd=str(sub.monthly_price_usd)
                if sub.monthly_price_usd is not None
                else None,
            )
            if sub
            else None
        ),
        usage=usage_rows,
    )


@router.post("/checkout", response=UrlOut, operation_id="billing_checkout")
async def billing_checkout(request: SessionRequest) -> UrlOut:
    """Open a Team checkout for an eligible organization."""
    org = await check_permission(request, Permission.BILLING_MANAGE)
    if not gateway.is_configured():
        raise HttpError(400, "Billing isn't configured in this environment.")
    user = await require_user(request)

    def checkout_org() -> Organization:
        """Lock the organization so staff cannot change its plan during checkout.

        :raises HttpError: If the plan no longer allows checkout or a paid subscription exists.
        """
        locked = Organization.objects.select_for_update().get(pk=org.pk)
        if not locked.limits.self_serve_upgrade:
            raise HttpError(
                400, "Your plan doesn't use self-serve checkout. Contact us to change it."
            )
        if Subscription.objects.filter(organization=locked, status__in=PAID_STATUSES).exists():
            raise HttpError(
                400, "You already have an active subscription. Manage it from the billing portal."
            )
        return locked

    def _create() -> str:
        """Save the Stripe customer before checkout so a timeout leaves the account linked.

        Hold the organization lock from the eligibility check until Stripe returns the session.
        """
        customer = Customer.objects.filter(organization=org).first()
        if customer is None:
            with transaction.atomic():
                customer = gateway.ensure_customer(checkout_org(), email=user.email)
        with transaction.atomic():
            locked = checkout_org()
            team, quantity = _checkout_offer(locked)
            if not _available_for_checkout(team):
                raise HttpError(400, "The hosted subscription is unavailable for checkout.")
            url = gateway.create_checkout_session(customer, plan=team, quantity=quantity)
            audit(locked, user, "billing.checkout_started")
            return url

    try:
        url = await sync_to_async(_create)()
    except stripe.StripeError:
        log.exception("Stripe checkout failed for org %s", org.slug)
        raise HttpError(
            502, "The payment provider rejected the request. Try again shortly."
        ) from None
    if not url:
        raise HttpError(502, "Could not start checkout. Try again shortly.")
    return UrlOut(url=url)


@router.post("/portal", response=UrlOut, operation_id="billing_portal")
async def billing_portal(
    request: HttpRequest, intent: Literal["manage", "cancel"] = "manage"
) -> UrlOut:
    """Portal session. intent="cancel" deep-links into the portal's
    stop-auto-renewal flow; the subscription stays active until the period
    ends. Stripe owns the confirmation UX; we never cancel or refund
    through this endpoint."""
    org = await check_permission(request, Permission.BILLING_MANAGE)
    if not gateway.is_configured():
        raise HttpError(400, "Billing isn't configured in this environment.")

    def _create() -> str | None:
        """Select the subscription for the requested portal action."""
        cancel_id = None
        if intent == "cancel":
            sub = Subscription.objects.filter(organization=org).first()
            if sub is None:
                raise HttpError(400, "No subscription to cancel.")
            cancel_id = sub.stripe_subscription_id
        return gateway.create_portal_session(org, cancel_subscription_id=cancel_id)

    try:
        url = await sync_to_async(_create)()
    except stripe.StripeError:
        log.exception("Stripe portal failed for org %s", org.slug)
        raise HttpError(
            502, "The payment provider rejected the request. Try again shortly."
        ) from None
    if url is None:
        raise HttpError(400, "No billing account yet. Start a checkout first.")
    return UrlOut(url=url)


@router.post("/refresh", response=RefreshOut, operation_id="billing_refresh")
async def billing_refresh(request: HttpRequest) -> RefreshOut:
    """Converge plan + subscription mirror from Stripe.

    Called by the Billing tab when returning from Checkout or the portal;
    webhooks are the primary path, this self-heals missed ones (and makes
    the flow work in local dev, where Stripe can't deliver webhooks).
    """
    org = await check_permission(request, Permission.BILLING_MANAGE)
    if not gateway.is_configured():
        raise HttpError(400, "Billing isn't configured in this environment.")
    try:
        plan = await sync_to_async(sync_from_stripe)(org)
    except stripe.StripeError:
        log.exception("Stripe refresh failed for org %s", org.slug)
        raise HttpError(
            502, "The payment provider rejected the request. Try again shortly."
        ) from None
    return RefreshOut(plan=plan)
