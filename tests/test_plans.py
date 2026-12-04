from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from django.utils import timezone
from ninja.errors import HttpError

from apps.accounts.middleware import SessionRequest
from apps.billing.plans import DAY_MINUTES, Plan
from apps.collection.api._common import auto_bucket_seconds, clamp_minutes, resolve_window

if TYPE_CHECKING:
    from django.test import AsyncClient, Client

    from apps.accounts.models import Invitation, Organization, User
    from apps.advisors.models import Finding
    from apps.targets.models import Target

HEADERS = {"X-CSRFToken": "test-csrf-token"}


async def test_trial_org_capped_at_one_target(
    authed_client: AsyncClient, organization: Organization
) -> None:
    """A second target exceeds the one-server trial allowance."""
    from asgiref.sync import sync_to_async

    organization.plan_id = "trial"
    await sync_to_async(organization.save)(update_fields=["plan"])
    r = await authed_client.post(
        "/api/targets",
        data={"name": "first-db"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 201, r.content

    r = await authed_client.post(
        "/api/targets",
        data={"name": "second-db"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403
    assert "plan" in r.json()["detail"].lower()


async def test_team_org_not_capped(authed_client: AsyncClient, organization: Organization) -> None:
    """Create targets beyond the trial allowance on a Team organization."""
    from asgiref.sync import sync_to_async

    organization.plan_id = "team"
    await sync_to_async(organization.save)(update_fields=["plan"])

    for i in range(3):
        r = await authed_client.post(
            "/api/targets",
            data={"name": f"db-{i}"},
            content_type="application/json",
            headers=HEADERS,
        )
        assert r.status_code == 201, r.content


def _org_with_targets(n: int) -> tuple[Organization, list[Target]]:
    """Create targets with distinct activity times so plan reconciliation has a stable order."""
    from apps.accounts.models import Organization
    from apps.targets.models import Target, generate_ingest_token

    org = Organization.objects.create(
        name=f"Planned {uuid4().hex[:6]}",
        slug=f"planned-{uuid4().hex[:6]}",
        plan_id="team",
    )
    now = timezone.now()
    targets = []
    for i in range(n):
        _, digest = generate_ingest_token()
        targets.append(
            Target.objects.create(
                organization=org,
                name=f"t-{i}",
                ingest_token_hash=digest,
                last_seen_at=now - dt.timedelta(minutes=(n - i) * 10),
                status=Target.Status.ACTIVE,
            )
        )
    return org, targets


def test_downgrade_disables_all_but_most_recently_seen(transactional_db: None) -> None:
    """The one-server trial retains the target with the newest heartbeat."""
    from apps.billing.service import set_plan
    from apps.targets.models import Target

    org, targets = _org_with_targets(3)
    set_plan(org, "trial")

    refreshed = {t.name: Target.objects.get(pk=t.pk).status for t in targets}
    assert refreshed["t-2"] != Target.Status.DISABLED
    assert refreshed["t-1"] == Target.Status.DISABLED
    assert refreshed["t-0"] == Target.Status.DISABLED


def test_admin_downgrade_reconciles_targets_and_preserves_sso(
    admin_client: Client, admin_user: User
) -> None:
    """Change plans through the admin and check target availability and SSO configuration."""
    from allauth.socialaccount.models import SocialApp
    from django.urls import reverse

    from apps.accounts.models import OrganizationSSOConfig
    from apps.accounts.sso import apply_sso_config
    from apps.audit.models import AuditLogEntry
    from apps.targets.models import Target

    org, targets = _org_with_targets(2)
    org.plan_id = "custom"
    org.save(update_fields=["plan"])
    apply_sso_config(
        OrganizationSSOConfig.objects.create(organization=org, enabled=True, idp_entity_id="idp")
    )
    app = SocialApp.objects.get(provider="saml", client_id=org.slug)
    response = admin_client.post(
        reverse("admin:accounts_organization_change", args=[org.pk]),
        {
            "name": "Renamed",
            "slug": "renamed-organization",
            "plan": "trial",
            "created_by": admin_user.pk,
            "memberships-TOTAL_FORMS": "0",
            "memberships-INITIAL_FORMS": "0",
        },
    )
    assert response.status_code == 302
    org.refresh_from_db()
    assert (org.name, org.plan_id) == ("Renamed", "trial")
    targets[0].refresh_from_db()
    assert targets[0].status == Target.Status.DISABLED
    assert SocialApp.objects.get(pk=app.pk).client_id == org.slug == app.client_id
    assert (
        AuditLogEntry.objects.filter(
            organization=org, actor=admin_user, action="plan.changed"
        ).count()
        == 1
    )


def test_upgrade_reenables_disabled_targets(transactional_db: None) -> None:
    """Moving back to Team restores targets disabled by the trial limit."""
    from apps.billing.service import set_plan
    from apps.targets.models import Target

    org, targets = _org_with_targets(3)
    set_plan(org, "trial")
    set_plan(org, "team")

    statuses = [Target.objects.get(pk=t.pk).status for t in targets]
    assert all(s != Target.Status.DISABLED for s in statuses)


def test_set_plan_same_plan_is_noop(transactional_db: None) -> None:
    from apps.billing.service import set_plan
    from apps.targets.models import Target

    org, targets = _org_with_targets(2)
    set_plan(org, "team")
    statuses = [Target.objects.get(pk=t.pk).status for t in targets]
    assert all(s == Target.Status.ACTIVE for s in statuses)


def _fake_request(plan: str | None) -> SessionRequest:
    """Build a request scoped to the selected organization and plan."""
    request = SessionRequest()
    assert isinstance(request, SessionRequest)
    request.plan_limits = Plan.objects.get(pk=plan) if plan is not None else None
    return request


@pytest.mark.django_db
def test_clamp_minutes_trial_reads_35_days() -> None:
    """Trial users can request any window up to the full 35 days of history."""
    request = _fake_request("trial")
    assert clamp_minutes(request, 35 * DAY_MINUTES) == 35 * DAY_MINUTES
    assert clamp_minutes(request, DAY_MINUTES) == DAY_MINUTES
    assert clamp_minutes(request, 120) == 120


@pytest.mark.django_db
def test_clamp_minutes_team_reads_35_days() -> None:
    request = _fake_request("team")
    assert clamp_minutes(request, 35 * DAY_MINUTES) == 35 * DAY_MINUTES
    assert clamp_minutes(request, 90 * DAY_MINUTES) == 35 * DAY_MINUTES


@pytest.mark.django_db
def test_clamp_minutes_custom_plan_capped_by_retention() -> None:
    """A custom plan cannot extend a read beyond physical retention."""
    request = _fake_request("custom")
    assert clamp_minutes(request, 90 * DAY_MINUTES) == 35 * DAY_MINUTES


@pytest.mark.django_db
def test_clamp_minutes_without_plan_limits_falls_back_to_retention() -> None:
    request = _fake_request(None)
    assert clamp_minutes(request, 90 * DAY_MINUTES) == 35 * DAY_MINUTES


@pytest.mark.django_db
def test_clamp_minutes_floors_at_lo() -> None:
    """A zero-minute request uses the minimum window."""
    request = _fake_request("trial")
    assert clamp_minutes(request, 0) == 60


async def test_bootstrap_organizations_include_plan_and_limits(
    authed_client: AsyncClient, organization: Organization
) -> None:
    """Bootstrap exposes the trial rules the frontend uses to show monitoring and billing."""
    from asgiref.sync import sync_to_async

    organization.plan_id = "trial"
    await sync_to_async(organization.save)(update_fields=["plan"])
    r = await authed_client.get("/api/auth/bootstrap")
    assert r.status_code == 200
    (org,) = r.json()["organizations"]
    assert org["plan"] == "trial"
    assert org["limits"] == {
        "ingest_enabled": True,
        "plan": "trial",
        "max_targets": 1,
        "history_minutes": 35 * DAY_MINUTES,
        "max_users": None,
        "notifications": True,
        "saml_sso": True,
    }


async def _drop_to_inactive(organization: Organization) -> None:
    """Switch the organization to its inactive plan."""
    from asgiref.sync import sync_to_async

    organization.plan_id = "inactive"
    await sync_to_async(organization.save)(update_fields=["plan"])


async def test_inactive_org_cannot_invite(
    authed_client: AsyncClient, organization: Organization
) -> None:
    """An inactive plan has no seats available for a new invitation."""
    await _drop_to_inactive(organization)
    r = await authed_client.post(
        "/api/orgs/current/invitations",
        data={"email": "second@example.com", "role": "admin"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403
    assert "seats" in r.json()["detail"].lower()


async def test_invite_issued_on_team_cannot_be_accepted_on_inactive(
    client: AsyncClient, organization: Organization, user: User
) -> None:
    """Accepting an existing invitation still requires a seat on the current plan."""
    import datetime as dt

    from asgiref.sync import sync_to_async
    from django.utils import timezone

    from apps.accounts import emails
    from apps.accounts.models import Invitation

    def _mint() -> tuple[Invitation, str]:
        """Store the token digest and return the corresponding invitation secret."""
        inv = Invitation.objects.create(
            organization=organization,
            email="joiner@example.com",
            role="admin",
            invited_by=user,
            expires_at=timezone.now() + dt.timedelta(days=7),
        )
        token, token_hash = emails._make_token()
        inv.token_hash = token_hash
        inv.save(update_fields=["token_hash"])
        return inv, token

    _, token = await sync_to_async(_mint)()
    await _drop_to_inactive(organization)

    r = await client.post(
        "/api/invitations/accept",
        data={"token": token, "full_name": "Joiner", "password": "sup3r-secret-pw"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403
    assert "seats" in r.json()["detail"].lower()


async def test_inactive_org_cannot_manage_notification_channels(
    authed_client: AsyncClient, organization: Organization
) -> None:
    """An inactive organization cannot create a Slack channel."""
    await _drop_to_inactive(organization)
    r = await authed_client.post(
        "/api/notifications/channels",
        data={
            "backend": "slack",
            "name": "ops",
            "config": {"webhook_url": "https://hooks.slack.com/services/T0/B0/x"},
        },
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403
    assert "notification channels" in r.json()["detail"].lower()


async def test_dispatch_skips_orgs_without_notifications(
    organization: Organization, target: Target, user: User
) -> None:
    """A downgrade keeps the existing channel but stops delivery."""
    from asgiref.sync import sync_to_async

    from apps.advisors.models import Finding
    from apps.notifications.models import NotificationChannel
    from apps.notifications.service import dispatch_finding

    def _setup() -> Finding:
        """Create the organization state used to exercise the plan change."""
        NotificationChannel.objects.create(
            organization=organization,
            backend="slack",
            name="ops",
            config={"webhook_url": "https://hooks.slack.com/services/T0/B0/x"},
        )
        return Finding.objects.create(
            organization=organization,
            target=target,
            rule_key="query.slow",
            subject="db:1",
            level="alarm",
            status=Finding.Status.OPEN,
            title="t",
            summary="s",
        )

    finding = await sync_to_async(_setup)()

    await _drop_to_inactive(organization)
    assert await sync_to_async(dispatch_finding)(str(finding.id), "opened") == 0

    organization.plan_id = "team"
    await sync_to_async(organization.save)(update_fields=["plan"])
    assert await sync_to_async(dispatch_finding)(str(finding.id), "opened") > 0


async def test_inactive_org_can_configure_sso(
    authed_client: AsyncClient, organization: Organization
) -> None:
    """A lapse in monitoring leaves SSO available."""
    from apps.accounts.models import OrganizationDomain

    await _drop_to_inactive(organization)
    await OrganizationDomain.objects.acreate(
        organization=organization, domain="corp.example", verified_at=timezone.now()
    )
    r = await authed_client.put(
        "/api/orgs/current/sso",
        data={
            "enabled": True,
            "idp_entity_id": "idp",
            "idp_sso_url": "https://idp.example/sso",
            "idp_x509cert": "cert",
        },
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    assert r.json()["enabled"]


@pytest.mark.django_db
def test_resolve_window_is_live_and_plan_clamped_by_default() -> None:
    """The default window ends now and respects the plan history limit."""
    window = resolve_window(_fake_request("trial"), 35 * DAY_MINUTES)
    assert window.live
    assert window.minutes == 35 * DAY_MINUTES
    assert window.until - window.since == dt.timedelta(days=35)


@pytest.mark.django_db
def test_resolve_window_reads_a_past_range() -> None:
    """A historical query ends at the requested timestamp."""
    until = timezone.now() - dt.timedelta(hours=5)
    window = resolve_window(_fake_request("trial"), 120, until)
    assert not window.live
    assert (window.since, window.until) == (until - dt.timedelta(hours=2), until)
    assert window.minutes == 120


@pytest.mark.django_db
def test_resolve_window_treats_a_future_end_as_live() -> None:
    """A future end time resolves to a live query."""
    window = resolve_window(_fake_request("trial"), 60, timezone.now() + dt.timedelta(hours=1))
    assert window.live
    assert window.until <= timezone.now()


@pytest.mark.django_db
def test_resolve_window_trims_the_start_to_plan_history() -> None:
    """A range that crosses the retention boundary starts at the oldest allowed instant."""
    until = timezone.now() - dt.timedelta(days=35, hours=-1)
    window = resolve_window(_fake_request("trial"), 180, until)
    assert window.until == until
    assert window.minutes == 60


@pytest.mark.django_db
def test_resolve_window_rejects_a_range_outside_plan_history() -> None:
    """Reject a range that ends before the oldest allowed instant."""
    with pytest.raises(HttpError):
        resolve_window(_fake_request("trial"), 60, timezone.now() - dt.timedelta(days=36))


@pytest.mark.parametrize(
    ("tier", "minutes", "expected"),
    [
        ("activity", 15, 60),
        ("metrics", 60, 120),
        ("full", 60, 600),
        ("activity", DAY_MINUTES, 300),
        ("full", DAY_MINUTES, 600),
        ("metrics", 7 * DAY_MINUTES, 3600),
        ("metrics", 30 * DAY_MINUTES, 10_800),
    ],
)
def test_auto_bucket_seconds_targets_a_readable_series(
    tier: str, minutes: int, expected: int
) -> None:
    assert auto_bucket_seconds(tier, minutes) == expected
