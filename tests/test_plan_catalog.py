from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, Mock, patch

import pytest
from asgiref.sync import sync_to_async
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import Organization
from apps.billing import gateway
from apps.billing.models import Plan, UsageDay
from apps.billing.service import set_plan
from apps.collection.models import LockSnapshot
from apps.ingest.models import IngestBatch
from apps.targets.models import Target
from tests.test_ingest import _envelope

if TYPE_CHECKING:
    from django.test import AsyncClient, Client
    from django.test.client import _MonkeyPatchedASGIResponse as ClientResponse
    from pytest_django.fixtures import SettingsWrapper


def test_admin_creates_assigns_and_edits_a_private_plan(
    admin_client: Client, organization: Organization, target: Target, settings: SettingsWrapper
) -> None:
    """A grant takes effect before staff publish it on the pricing page."""
    settings.PGEYE_MARKETING_ENABLED = True
    plan_fields = {
        "slug": "community-partner",
        "name": "Community partner grant",
        "billing": Plan.Billing.COMPLIMENTARY,
        "max_targets": 2,
        "max_users": 7,
        "history_days": 10,
        "max_tables": 17000,
        "daily_wire_bytes": 123456,
        "notifications": "on",
        "ingest_enabled": "on",
    }
    response = admin_client.post(reverse("admin:billing_plan_add"), plan_fields)
    assert response.status_code == 302, (
        response.context["adminform"].errors if response.context else response.content
    )
    slug = plan_fields["slug"]
    price = admin_client.get(reverse("marketing:pricing"))
    assert price.status_code == 200 and b"Community partner grant" not in price.content
    change = admin_client.post(
        reverse("admin:accounts_organization_change", args=[organization.pk]),
        {
            "name": organization.name,
            "slug": organization.slug,
            "created_by": organization.created_by_id,
            "plan": slug,
            "memberships-TOTAL_FORMS": "0",
            "memberships-INITIAL_FORMS": "0",
        },
    )
    assert change.status_code == 302, change.context["adminform"].errors
    organization.refresh_from_db()
    rules = organization.limits
    assert (
        rules.slug,
        rules.max_targets,
        rules.max_users,
        rules.history_days,
        rules.max_tables,
    ) == (slug, 2, 7, 10, 17000)
    assert rules.billing == Plan.Billing.COMPLIMENTARY and not rules.self_serve_upgrade
    assert organization.plan_ends_at is None
    change = admin_client.post(
        reverse("admin:billing_plan_change", args=[slug]),
        {**plan_fields, "max_targets": 0, "public": "on"},
    )
    assert change.status_code == 302, change.context["adminform"].errors
    organization.refresh_from_db()
    target.refresh_from_db()
    assert organization.limits.max_targets == 0
    assert target.status == Target.Status.DISABLED
    assert b"Community partner grant" in admin_client.get(reverse("marketing:pricing")).content


async def test_expired_trial_preserves_history_and_conversion_resumes_same_agent(
    client: AsyncClient,
    authed_client: AsyncClient,
    organization: Organization,
    target: Target,
    ingest_token: str,
) -> None:
    """Payment restores access to old samples and lets the agent reuse its original token."""
    from apps.billing.models import Customer
    from apps.billing.service import sync_from_stripe

    now = timezone.now()
    await LockSnapshot.objects.acreate(target=target, sampled_at=now, entries=[{"pid": 472}])
    await Organization.objects.filter(pk=organization.pk).aupdate(
        plan_id="trial",
        plan_started_at=now - dt.timedelta(days=30),
    )
    headers = {"Authorization": f"Bearer {ingest_token}"}

    async def post() -> ClientResponse:
        """Send the same snapshot with the original agent token."""
        return await client.post(
            "/api/ingest/v1/snapshots",
            data=_envelope().SerializeToString(),
            content_type="application/x-protobuf",
            headers=headers,
        )

    assert (await post()).status_code == 403
    assert not await IngestBatch.objects.filter(target=target).aexists()
    summary = (await authed_client.get("/api/billing/summary")).json()
    assert (summary["plan"], summary["ingest_enabled"], summary["history_minutes"]) == (
        "inactive",
        False,
        35 * 1440,
    )
    protected_urls = [
        f"/api/targets/{target.pk}",
        f"/api/collection/{target.pk}/locks",
        "/api/advisors/findings",
        "/api/notifications/deliveries",
    ]
    for url in protected_urls:
        assert (await authed_client.get(url)).status_code == 403
    response = await authed_client.post(
        "/api/targets", data={"name": "extra"}, content_type="application/json"
    )
    assert response.status_code == 403
    await Customer.objects.acreate(organization=organization, stripe_customer_id="cus_trial")
    with patch.object(
        gateway,
        "list_customer_subscriptions",
        return_value=[{"id": "sub_trial", "status": "active"}],
    ):
        assert await sync_to_async(sync_from_stripe)(organization) == "team"
    with patch("config.chancy_app.get_chancy") as queue:
        queue.return_value.push = AsyncMock()
        assert (await post()).status_code == 200
    assert await IngestBatch.objects.filter(target=target).acount() == 1
    for url in protected_urls:
        assert (await authed_client.get(url)).status_code == 200
    history = (await authed_client.get(f"/api/collection/{target.pk}/locks")).json()
    assert history["snapshots"][0]["entries"][0]["pid"] == 472


def test_self_hosted_signup_has_no_deadline_or_billing(
    transactional_db: None, settings: SettingsWrapper
) -> None:
    """The signup default applies to new organizations. Stripe configuration is independent."""
    settings.PGEYE_DEFAULT_PLAN = "self_hosted"
    org = Organization.objects.create(
        name="Local", slug="local", plan_started_at=timezone.now() - dt.timedelta(days=90)
    )
    assert org.plan_id == "self_hosted"
    assert org.plan_ends_at is None and org.limits.ingest_enabled
    assert org.limits.max_targets is None and org.limits.notifications
    assert not gateway.is_configured()
    settings.PGEYE_DEFAULT_PLAN = "trial"
    new = Organization.objects.create(name="Hosted", slug="hosted")
    org.refresh_from_db()
    assert new.plan_id == "trial" and org.plan_id == "self_hosted"
    settings.STRIPE_SECRET_KEY = "test"
    settings.PGEYE_DEFAULT_PLAN = "self_hosted"
    assert gateway.is_configured()


def test_usage_flag_uses_assigned_limits_across_midnight(
    organization: Organization, target: Target
) -> None:
    """The daily row counts bytes since midnight. The limit covers the last 24 hours."""
    from apps.billing import jobs

    now = timezone.now().replace(hour=2, minute=0, second=0, microsecond=0)
    plan = Plan.objects.create(slug="grant", name="Grant", daily_wire_bytes=10, max_tables=10000)
    set_plan(organization, plan.pk)
    for i, hours in enumerate((1, 4, 26)):
        IngestBatch.objects.create(
            target=target,
            sequence=i,
            payload=b"x",
            payload_size=6,
            wire_size=6,
            received_at=now - dt.timedelta(hours=hours),
        )
    with (
        patch.object(jobs.timezone, "now", return_value=now),
        patch.object(jobs, "_notify_ops") as notify,
    ):
        jobs._rollup_sync()
    today = UsageDay.objects.get(target=target, day=now.date())
    assert today.wire_bytes == 6 and today.flagged_at is not None
    notify.assert_called_once_with(today, 12, over_wire=True, over_tables=False)


def test_stripe_refresh_preserves_manually_assigned_grant(
    organization: Organization, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old canceled subscription must not replace the current grant."""
    from apps.billing.models import Customer
    from apps.billing.service import sync_from_stripe

    plan = Plan.objects.create(slug="nonprofit", name="Nonprofit", max_targets=3)
    set_plan(organization, plan.pk)
    Customer.objects.create(organization=organization, stripe_customer_id="cus_old")
    monkeypatch.setattr(
        gateway,
        "list_customer_subscriptions",
        Mock(return_value=[{"id": "sub_old", "status": "canceled"}]),
    )
    assert sync_from_stripe(organization) == plan.pk


async def test_catalog_price_changes_apply_only_to_new_checkouts(
    organization: Organization,
    authed_client: AsyncClient,
    target: Target,
    settings: SettingsWrapper,
) -> None:
    """New checkouts use the new price. Existing subscriptions keep their agreed rate."""
    from apps.billing.models import Customer
    from apps.billing.service import upsert_subscription

    settings.PGEYE_MARKETING_ENABLED = True
    settings.STRIPE_SECRET_KEY = "testing"
    await Organization.objects.filter(pk=organization.pk).aupdate(plan_id="trial")
    await Customer.objects.acreate(organization=organization, stripe_customer_id="cus_test")
    team = Plan.objects.filter(pk="team")
    settings.STRIPE_PRICE_TEAM_MONTHLY = "price_legacy"
    with patch.object(gateway, "_client") as client:
        client.return_value.v1.prices.retrieve.return_value.product = "prod_team"
        sessions = client.return_value.v1.checkout.sessions
        sessions.create.return_value.url = "https://checkout.example/session"
        for price, product, display in [
            (Decimal("89.00"), "", "$89"),
            (Decimal("105.50"), "prod_team", "$105.50"),
        ]:
            await team.aupdate(monthly_price_usd=price, stripe_product_id=product)
            pricing = await authed_client.get(reverse("marketing:pricing"))
            assert f">{display}</span>".encode() in pricing.content
            summary = (await authed_client.get("/api/billing/summary")).json()
            assert summary["checkout_price_usd"] == str(price)
            assert summary["checkout_quantity"] == 1
            assert (await authed_client.post("/api/billing/checkout")).status_code == 200
            line = sessions.create.call_args.kwargs["params"]["line_items"][0]
            assert line == {
                "quantity": 1,
                "price_data": {
                    "unit_amount": int(price * 100),
                    "product": "prod_team",
                    "currency": "usd",
                    "recurring": {"interval": "month"},
                },
            }

        client.return_value.v1.prices.retrieve.assert_called_once_with("price_legacy")
        old_price: gateway.SubscriptionPrice = {
            "id": "price_original",
            "unit_amount": 8900,
            "currency": "usd",
            "recurring": {"interval": "month"},
        }
        sub: gateway.SubscriptionData = {
            "id": "sub_original",
            "status": "active",
            "items": {"data": [{"id": "si_original", "price": old_price, "quantity": 1}]},
        }
        await sync_to_async(upsert_subscription)(organization, sub)
        summary = (await authed_client.get("/api/billing/summary")).json()
        assert summary["subscription"]["monthly_price_usd"] == "89.00"
        assert not summary["can_upgrade"]

        client.return_value.v1.subscriptions.retrieve.return_value = sub
        gateway.set_subscription_quantity("sub_original", 3)
        client.return_value.v1.subscription_items.update.assert_called_once_with(
            "si_original", params={"quantity": 3, "proration_behavior": "always_invoice"}
        )


def test_grant_waits_for_open_checkout_and_unsettled_subscription(
    admin_client: Client, organization: Organization, settings: SettingsWrapper
) -> None:
    """Staff can assign the grant once Stripe confirms that no checkout or subscription is open."""
    from types import SimpleNamespace

    import stripe

    from apps.billing.models import Customer

    settings.STRIPE_SECRET_KEY = "test"
    Customer.objects.create(organization=organization, stripe_customer_id="cus_plan_change")
    grant = Plan.objects.create(slug="grant", name="Grant", billing=Plan.Billing.COMPLIMENTARY)
    fields = {
        "name": organization.name,
        "slug": organization.slug,
        "created_by": organization.created_by_id,
        "plan": grant.pk,
        "memberships-TOTAL_FORMS": "0",
        "memberships-INITIAL_FORMS": "0",
    }
    url = reverse("admin:accounts_organization_change", args=[organization.pk])
    with (
        patch.object(gateway, "_client") as stripe_client,
        patch.object(gateway, "list_customer_subscriptions") as subscriptions,
    ):
        sessions = stripe_client.return_value.v1.checkout.sessions.list
        sessions.return_value.auto_paging_iter.return_value = [SimpleNamespace(mode="subscription")]
        assert b"open Stripe checkout" in admin_client.post(url, fields).content
        subscriptions.assert_not_called()
        sessions.return_value.auto_paging_iter.return_value = ()
        for status in ("incomplete", "active", "past_due"):
            subscriptions.return_value = [{"status": status}]
            assert b"End the existing Stripe subscription" in admin_client.post(url, fields).content
        subscriptions.side_effect = stripe.APIConnectionError("timeout")
        assert b"Stripe could not verify billing" in admin_client.post(url, fields).content
        organization.refresh_from_db()
        assert organization.plan_id == "team"
        subscriptions.side_effect = None
        subscriptions.return_value = [{"status": "incomplete_expired"}]
        assert admin_client.post(url, fields).status_code == 302
    organization.refresh_from_db()
    assert organization.plan_id == grant.pk


async def test_checkout_rechecks_plan_and_keeps_customer_after_timeout(
    authed_client: AsyncClient, organization: Organization, settings: SettingsWrapper
) -> None:
    """A timeout keeps the customer link. A later grant blocks the stale checkout request."""
    import stripe

    from apps.billing import api
    from apps.billing.models import Customer

    settings.STRIPE_SECRET_KEY = "test"
    await Plan.objects.filter(pk="team").aupdate(stripe_product_id="prod_team")
    await Organization.objects.filter(pk=organization.pk).aupdate(plan_id="trial")
    stale = await Organization.objects.select_related("plan__expires_to").aget(pk=organization.pk)
    with patch.object(gateway, "_client") as client:
        stripe_api = client.return_value.v1
        stripe_api.customers.create.return_value.id = "cus_timeout"
        stripe_api.checkout.sessions.create.side_effect = stripe.APIConnectionError("timeout")
        assert (await authed_client.post("/api/billing/checkout")).status_code == 502
        assert await Customer.objects.filter(
            organization=organization, stripe_customer_id="cus_timeout"
        ).aexists()
        await Plan.objects.acreate(slug="grant", name="Grant", billing=Plan.Billing.COMPLIMENTARY)
        await Organization.objects.filter(pk=organization.pk).aupdate(plan_id="grant")
        with patch.object(api, "check_permission", AsyncMock(return_value=stale)):
            assert (await authed_client.post("/api/billing/checkout")).status_code == 400
        stripe_api.checkout.sessions.create.assert_called_once()
