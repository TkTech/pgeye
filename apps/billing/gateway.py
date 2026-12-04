from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import TYPE_CHECKING, NotRequired, TypedDict

import stripe
from django.conf import settings

from apps.accounts.models import Organization

from .models import Customer, Plan

if TYPE_CHECKING:
    from stripe.params import SubscriptionListParams
    from stripe.params.billing_portal import SessionCreateParams

log = logging.getLogger("pgeye.billing")


class SubscriptionData(TypedDict):
    id: str
    status: str
    items: NotRequired[SubscriptionItems]
    cancel_at_period_end: NotRequired[bool]
    current_period_end: NotRequired[int | None]


class SubscriptionItems(TypedDict):
    data: list[SubscriptionItem]


class SubscriptionItem(TypedDict, total=False):
    id: str
    quantity: int
    current_period_end: int
    price: SubscriptionPrice


class SubscriptionPrice(TypedDict, total=False):
    id: str
    currency: str
    unit_amount: int | None
    recurring: RecurringPrice | None


class RecurringPrice(TypedDict):
    interval: str
    interval_count: NotRequired[int]


def is_configured() -> bool:
    return bool(settings.STRIPE_SECRET_KEY)


def _client() -> stripe.StripeClient:
    return stripe.StripeClient(settings.STRIPE_SECRET_KEY)


def ensure_customer(org: Organization, *, email: str) -> Customer:
    """Sync. Fetch-or-create the Stripe customer for an org."""
    existing = Customer.objects.filter(organization=org).first()
    if existing is not None:
        return existing
    # A stable idempotency key keyed on the org means a concurrent checkout (a
    # double-click, two tabs) can't create a second Stripe customer for the org
    # and orphan one - Stripe returns the same customer for the same key.
    created = _client().v1.customers.create(
        params={
            "email": email,
            "name": org.name,
            "metadata": {"pgeye_org_id": str(org.id), "pgeye_org_slug": org.slug},
        },
        options={"idempotency_key": f"pgeye-customer-{org.id}"},
    )
    # update_or_create (org is OneToOne) keeps the mirror to one row even if two
    # requests raced to here; both resolve to the same customer via the key.
    customer, _ = Customer.objects.update_or_create(
        organization=org, defaults={"stripe_customer_id": created.id}
    )
    return customer


def create_checkout_session(customer: Customer, *, plan: Plan, quantity: int) -> str:
    """Open a monthly subscription checkout at the plan's current price.

    The caller holds the organization lock until Stripe returns the session.

    :param quantity: Number of servers to bill.
    :returns: The checkout URL, or an empty string if Stripe returned no URL.
    """
    base = settings.PGEYE_PUBLIC_URL.rstrip("/")
    client = _client()
    product = plan.stripe_product_id
    if plan.monthly_price_usd is None:
        raise ValueError("A checkout plan requires a monthly price")
    if not product:
        price_product = client.v1.prices.retrieve(settings.STRIPE_PRICE_TEAM_MONTHLY).product
        product = price_product if isinstance(price_product, str) else price_product.id
    session = client.v1.checkout.sessions.create(
        params={
            "mode": "subscription",
            "customer": customer.stripe_customer_id,
            "line_items": [
                {
                    "price_data": {
                        "product": product,
                        "currency": "usd",
                        "unit_amount": int(plan.monthly_price_usd * 100),
                        "recurring": {"interval": "month"},
                    },
                    "quantity": max(1, quantity),
                }
            ],
            "success_url": f"{base}/app/org/billing?checkout=success",
            "cancel_url": f"{base}/app/org/billing?checkout=cancelled",
            "client_reference_id": str(customer.organization_id),
            "automatic_tax": {"enabled": settings.STRIPE_AUTOMATIC_TAX},
        }
    )
    return session.url or ""


def create_portal_session(
    org: Organization, *, cancel_subscription_id: str | None = None
) -> str | None:
    """Portal session URL. With ``cancel_subscription_id``, deep-link straight
    into the portal's cancel-auto-renewal flow instead of its home page."""
    customer = Customer.objects.filter(organization=org).first()
    if customer is None:
        return None
    base = settings.PGEYE_PUBLIC_URL.rstrip("/")
    params: SessionCreateParams = {
        "customer": customer.stripe_customer_id,
        "return_url": f"{base}/app/org/billing",
    }
    if cancel_subscription_id:
        params["flow_data"] = {
            "type": "subscription_cancel",
            "subscription_cancel": {"subscription": cancel_subscription_id},
            "after_completion": {
                "type": "redirect",
                "redirect": {"return_url": f"{base}/app/org/billing?billing=updated"},
            },
        }
    session = _client().v1.billing_portal.sessions.create(params=params)
    return session.url


def list_customer_subscriptions(
    customer_id: str, *, include_ended: bool = False
) -> list[SubscriptionData]:
    """List customer subscriptions, optionally including those that have ended."""
    import json

    params: SubscriptionListParams = {"customer": customer_id, "limit": 100}
    if include_ended:
        params["status"] = "all"
    subs = _client().v1.subscriptions.list(params=params)
    return [json.loads(str(s)) for s in subs.auto_paging_iter()]


def set_subscription_quantity(subscription_id: str, quantity: int) -> None:
    """Update the subscription item only when its quantity differs."""
    client = _client()
    sub = client.v1.subscriptions.retrieve(subscription_id)
    item = sub["items"]["data"][0]
    if item["quantity"] == quantity:
        return
    client.v1.subscription_items.update(
        item["id"],
        params={"quantity": max(1, quantity), "proration_behavior": "always_invoice"},
    )


def retrieve_subscription(subscription_id: str) -> stripe.Subscription:
    return _client().v1.subscriptions.retrieve(subscription_id)


def cancel_subscription_now(subscription_id: str) -> None:
    """Cancel immediately after organization deletion or a billing reset."""
    _client().v1.subscriptions.cancel(subscription_id)


def open_subscription_checkouts(customer_id: str) -> Iterator[stripe.checkout.Session]:
    """Yield open subscription sessions across all Stripe result pages."""
    sessions = _client().v1.checkout.sessions.list(
        params={"customer": customer_id, "status": "open"}
    )
    return (session for session in sessions.auto_paging_iter() if session.mode == "subscription")


def cancel_deleted_org_billing(customer_id: str, subscription_id: str) -> None:
    """Expire open checkouts, then cancel the deleted organization's subscriptions.

    :param subscription_id: Subscription to check when the customer ID is unavailable.
    """
    client = _client()
    if customer_id:
        for session in open_subscription_checkouts(customer_id):
            client.v1.checkout.sessions.expire(session.id)
        subs = client.v1.subscriptions.list(params={"customer": customer_id, "status": "all"})
        subscriptions = subs.auto_paging_iter()
    else:
        subscriptions = [client.v1.subscriptions.retrieve(subscription_id)]
    for sub in subscriptions:
        if sub.status not in {"canceled", "incomplete_expired"}:
            cancel_subscription_now(sub.id)
