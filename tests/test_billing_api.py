from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from asgiref.sync import sync_to_async
from django.test import override_settings

from apps.billing.gateway import SubscriptionData

if TYPE_CHECKING:
    from django.test import AsyncClient

    from apps.accounts.models import Organization
    from apps.targets.models import Target

HEADERS = {"X-CSRFToken": "test-csrf-token"}


async def test_summary_unconfigured_still_reports_plan(
    authed_client: AsyncClient, organization: Organization
) -> None:
    """Request billing with Stripe disabled and inspect the locally known plan."""
    organization.plan_id = "trial"
    await sync_to_async(organization.save)(update_fields=["plan"])
    r = await authed_client.get("/api/billing/summary")
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["configured"] is False
    assert body["plan"] == "trial"
    assert body["max_targets"] == 1
    assert body["history_minutes"] == 35 * 1440
    assert body["enabled_targets"] == 0
    assert body["subscription"] is None
    assert body["usage"] == []


async def test_summary_counts_enabled_targets(authed_client: AsyncClient, target: Target) -> None:
    r = await authed_client.get("/api/billing/summary")
    assert r.status_code == 200
    assert r.json()["enabled_targets"] == 1


async def test_checkout_unconfigured_returns_400(
    authed_client: AsyncClient, organization: Organization
) -> None:
    r = await authed_client.post("/api/billing/checkout", headers=HEADERS)
    assert r.status_code == 400
    assert "configured" in r.json()["detail"].lower()


async def test_portal_unconfigured_returns_400(
    authed_client: AsyncClient, organization: Organization
) -> None:
    r = await authed_client.post("/api/billing/portal", headers=HEADERS)
    assert r.status_code == 400
    assert "configured" in r.json()["detail"].lower()


async def test_webhook_unconfigured_returns_503(
    client: AsyncClient, transactional_db: None
) -> None:
    r = await client.post(
        "/webhooks/stripe",
        data={"type": "checkout.session.completed"},
        content_type="application/json",
    )
    assert r.status_code == 503


@override_settings(STRIPE_WEBHOOK_SECRET="whsec_test")
async def test_webhook_bad_signature_returns_400(
    client: AsyncClient, transactional_db: None
) -> None:
    r = await client.post(
        "/webhooks/stripe",
        data={"type": "checkout.session.completed"},
        content_type="application/json",
        headers={"Stripe-Signature": "t=123,v1=garbage"},
    )
    assert r.status_code == 400


@override_settings(STRIPE_WEBHOOK_SECRET="whsec_test")
async def test_webhook_missing_signature_returns_400(
    client: AsyncClient, transactional_db: None
) -> None:
    r = await client.post(
        "/webhooks/stripe",
        data={"type": "checkout.session.completed"},
        content_type="application/json",
    )
    assert r.status_code == 400


def test_webhook_does_not_mark_an_event_handled_when_handling_fails(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Retry the same event after an injected handler failure."""
    from apps.billing import webhooks
    from apps.billing.models import ProcessedStripeEvent

    def boom(event: webhooks.BillingEvent) -> None:
        raise RuntimeError("handler failed")

    monkeypatch.setattr(webhooks, "_handle", boom)
    event: webhooks.BillingEvent = {
        "id": "evt_fail",
        "type": "customer.subscription.updated",
        "data": {"object": {}},
    }
    with pytest.raises(RuntimeError):
        webhooks.process_event(event)

    # The ledger row rolled back with the handler, so Stripe's retry re-runs it.
    assert not ProcessedStripeEvent.objects.filter(event_id="evt_fail").exists()


def test_webhook_skips_a_replayed_event(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.billing import webhooks

    handled: list[str] = []

    def handle(event: webhooks.BillingEvent) -> None:
        handled.append(event["id"])

    monkeypatch.setattr(webhooks, "_handle", handle)
    event: webhooks.BillingEvent = {
        "id": "evt_replay",
        "type": "customer.subscription.updated",
        "data": {"object": {}},
    }
    webhooks.process_event(event)
    webhooks.process_event(event)

    assert handled == ["evt_replay"]


def test_upsert_subscription_replaces_a_stale_mirror(transactional_db: None) -> None:
    from apps.accounts.models import Organization
    from apps.billing.models import Subscription
    from apps.billing.service import upsert_subscription

    org = Organization.objects.create(name="Acme", slug="acme")
    Subscription.objects.create(
        stripe_subscription_id="sub_old", organization=org, status="canceled"
    )

    rec = upsert_subscription(org, {"id": "sub_new", "status": "active", "items": {"data": [{}]}})

    assert rec.stripe_subscription_id == "sub_new"
    assert rec.status == "active"
    assert Subscription.objects.filter(organization=org).count() == 1


def test_deleted_event_for_a_replaced_subscription_does_not_downgrade(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deliver an old subscription's deletion after its replacement becomes active."""
    from apps.accounts.models import Organization
    from apps.billing import webhooks
    from apps.billing.models import Customer, Subscription

    org = Organization.objects.create(name="Beta", slug="beta", plan_id="team")
    Customer.objects.create(organization=org, stripe_customer_id="cus_1")
    Subscription.objects.create(stripe_subscription_id="sub_new", organization=org, status="active")

    _stripe_subscriptions(monkeypatch, {"id": "sub_new", "status": "active"})
    webhooks.process_event(
        {
            "id": "evt_del",
            "type": "customer.subscription.deleted",
            "data": {"object": {"customer": "cus_1", "id": "sub_old"}},
        }
    )

    org.refresh_from_db()
    assert org.plan_id == "team"


def _stripe_subscriptions(
    monkeypatch: pytest.MonkeyPatch, *subscriptions: SubscriptionData
) -> None:
    """Replace the Stripe listing with a controlled set of subscription states."""
    from apps.billing import gateway

    def list_subscriptions(customer_id: str, *, include_ended: bool) -> list[SubscriptionData]:
        """Require the reconciler to request terminal subscriptions as well as active ones."""
        assert include_ended
        return list(subscriptions)

    monkeypatch.setattr(gateway, "list_customer_subscriptions", list_subscriptions)


def test_checkout_completed_with_incomplete_subscription_keeps_trial(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finish checkout with a subscription that has yet to reach a paid state."""
    from apps.accounts.models import Organization
    from apps.billing import webhooks
    from apps.billing.models import Customer, Subscription

    org = Organization.objects.create(name="Gamma", slug="gamma", plan_id="trial")
    Customer.objects.create(organization=org, stripe_customer_id="cus_g")
    _stripe_subscriptions(
        monkeypatch, {"id": "sub_x", "status": "incomplete", "items": {"data": [{}]}}
    )

    webhooks.process_event(
        {
            "id": "evt_co_inc",
            "type": "checkout.session.completed",
            "data": {"object": {"customer": "cus_g", "subscription": "sub_x"}},
        }
    )

    org.refresh_from_db()
    assert org.plan_id == "trial"
    assert Subscription.objects.get(organization=org).status == "incomplete"


def test_checkout_completed_with_active_subscription_grants_team(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A completed checkout grants Team when Stripe reports an active subscription."""
    from apps.accounts.models import Organization
    from apps.billing import webhooks
    from apps.billing.models import Customer

    org = Organization.objects.create(name="Eps", slug="eps", plan_id="trial")
    Customer.objects.create(organization=org, stripe_customer_id="cus_e")
    _stripe_subscriptions(monkeypatch, {"id": "sub_y", "status": "active", "items": {"data": [{}]}})

    webhooks.process_event(
        {
            "id": "evt_co_act",
            "type": "checkout.session.completed",
            "data": {"object": {"customer": "cus_e", "subscription": "sub_y"}},
        }
    )

    org.refresh_from_db()
    assert org.plan_id == "team"


def test_stale_update_after_cancel_does_not_resurrect_plan(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Replay an older update against a subscription already marked terminal."""
    from apps.accounts.models import Organization
    from apps.billing import webhooks
    from apps.billing.models import Customer, Subscription

    org = Organization.objects.create(name="Zeta", slug="zeta", plan_id="team")
    Customer.objects.create(organization=org, stripe_customer_id="cus_z")
    Subscription.objects.create(stripe_subscription_id="sub_1", organization=org, status="active")

    _stripe_subscriptions(monkeypatch, {"id": "sub_1", "status": "canceled"})
    webhooks.process_event(
        {
            "id": "evt_del2",
            "type": "customer.subscription.deleted",
            "data": {"object": {"customer": "cus_z", "id": "sub_1"}},
        }
    )
    org.refresh_from_db()
    assert org.plan_id == "inactive"

    webhooks.process_event(
        {
            "id": "evt_stale",
            "type": "customer.subscription.updated",
            "data": {
                "object": {
                    "customer": "cus_z",
                    "id": "sub_1",
                    "status": "active",
                    "items": {"data": [{}]},
                }
            },
        }
    )
    org.refresh_from_db()
    assert org.plan_id == "inactive"
    assert Subscription.objects.get(organization=org).status == "canceled"


async def test_checkout_refuses_when_a_live_subscription_exists(
    authed_client: AsyncClient, organization: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An organization with an active subscription must use the billing portal."""
    from apps.billing import gateway
    from apps.billing.models import Subscription

    monkeypatch.setattr(gateway, "is_configured", lambda: True)
    organization.plan_id = "trial"
    await sync_to_async(organization.save)(update_fields=["plan"])
    await sync_to_async(Subscription.objects.create)(
        stripe_subscription_id="sub_live", organization=organization, status="active"
    )

    r = await authed_client.post("/api/billing/checkout", headers=HEADERS)
    assert r.status_code == 400
    assert "active subscription" in r.json()["detail"].lower()


def test_delayed_update_uses_current_subscription_and_plan(
    organization: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A delayed event for the old subscription must preserve the active replacement."""
    from apps.billing import webhooks
    from apps.billing.models import Customer, Subscription

    Customer.objects.create(organization=organization, stripe_customer_id="cus_replaced")
    Subscription.objects.create(
        organization=organization, stripe_subscription_id="sub_new", status="active"
    )
    _stripe_subscriptions(
        monkeypatch, {"id": "sub_new", "status": "active"}, {"id": "sub_old", "status": "canceled"}
    )
    webhooks.process_event(
        {
            "id": "evt_old",
            "type": "customer.subscription.updated",
            "data": {"object": {"id": "sub_old", "customer": "cus_replaced", "status": "unpaid"}},
        }
    )
    organization.refresh_from_db()
    assert Subscription.objects.get(organization=organization).pk == "sub_new"
    assert organization.plan_id == "team"


def test_delete_before_create_mirrors_terminal_state(
    organization: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deliver the deletion first and then replay creation for the same subscription."""
    from apps.billing.models import Customer, Subscription
    from apps.billing.webhooks import process_event

    Customer.objects.create(organization=organization, stripe_customer_id="cus_ended")
    _stripe_subscriptions(monkeypatch, {"id": "sub_ended", "status": "canceled"})
    for kind, status in [("deleted", "canceled"), ("created", "active")]:
        process_event(
            {
                "id": f"evt_{kind}",
                "type": f"customer.subscription.{kind}",
                "data": {"object": {"customer": "cus_ended", "id": "sub_ended", "status": status}},
            }
        )
        organization.refresh_from_db()
        assert organization.plan_id == "inactive"
        assert Subscription.objects.get(organization=organization).status == "canceled"
