from __future__ import annotations

import json
import logging
from typing import TypedDict

import stripe
from asgiref.sync import sync_to_async
from django.conf import settings
from django.db import IntegrityError, transaction
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from apps.accounts.models import Organization
from apps.audit.logger import audit

from .models import Customer, ProcessedStripeEvent, Subscription
from .service import sync_from_stripe

log = logging.getLogger("pgeye.billing")

_HANDLED = {
    "checkout.session.completed",
    "customer.subscription.created",
    "customer.subscription.updated",
    "customer.subscription.deleted",
    "invoice.payment_failed",
}


def _org_for_customer(customer_id: str) -> Organization | None:
    """Resolve a Stripe customer ID to its local organization."""
    row = (
        Customer.objects.select_related("organization")
        .filter(stripe_customer_id=customer_id)
        .first()
    )
    return row.organization if row else None


class EventData(TypedDict):
    object: dict[str, object]


class BillingEvent(TypedDict):
    id: str
    type: str
    data: EventData


def _handle(event: BillingEvent) -> None:
    """Apply supported subscription events for customers linked to an organization."""
    kind = event["type"]
    obj = event["data"]["object"]

    customer_id = obj.get("customer")
    org = _org_for_customer(customer_id) if isinstance(customer_id, str) else None
    if org is None:
        return
    if kind == "invoice.payment_failed":
        audit(org, None, "billing.payment_failed")
        return

    checkout = kind == "checkout.session.completed"
    subscription_id = obj.get("subscription" if checkout else "id")
    if not isinstance(subscription_id, str) or not subscription_id:
        return
    sync_from_stripe(org)
    record = Subscription.objects.filter(organization=org, pk=subscription_id).first()
    if record is None:
        return
    if checkout:
        audit(org, None, "billing.subscription_started")
    elif kind == "customer.subscription.deleted":
        audit(org, None, "billing.subscription_ended")
    else:
        audit(org, None, "billing.subscription_updated", status=record.status)


def process_event(event: BillingEvent) -> None:
    """Record the event and handle it in one transaction, so a handler failure
    rolls back the ledger row and Stripe's retry re-runs it instead of skipping."""
    if ProcessedStripeEvent.objects.filter(event_id=event["id"]).exists():
        return
    try:
        with transaction.atomic():
            ProcessedStripeEvent.objects.create(event_id=event["id"])
            _handle(event)
    except IntegrityError:
        if not ProcessedStripeEvent.objects.filter(event_id=event["id"]).exists():
            raise


@csrf_exempt
@require_http_methods(["POST"])
async def stripe_webhook(request: HttpRequest) -> HttpResponse:
    """Verify the signature before applying an event to local billing state."""
    if not settings.STRIPE_WEBHOOK_SECRET:
        return JsonResponse({"detail": "Billing is not configured."}, status=503)
    try:
        event = stripe.Webhook.construct_event(
            request.body,
            request.headers.get("Stripe-Signature", ""),
            settings.STRIPE_WEBHOOK_SECRET,
        )
    except (ValueError, stripe.SignatureVerificationError):
        return JsonResponse({"detail": "Invalid signature."}, status=400)
    # construct_event returns StripeObject wrappers; downstream handling
    # wants plain dicts (and .get), so round-trip through JSON once.
    event = json.loads(str(event))

    if event["type"] not in _HANDLED:
        return JsonResponse({"received": True})

    await sync_to_async(process_event)(event)
    return JsonResponse({"received": True})
