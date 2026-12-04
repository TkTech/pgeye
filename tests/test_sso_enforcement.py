from __future__ import annotations

import re
import time
from datetime import timedelta
from importlib import import_module
from typing import TYPE_CHECKING
from unittest.mock import Mock
from uuid import uuid4

import pytest
from allauth.account.models import EmailAddress
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialLogin
from asgiref.sync import sync_to_async
from django.core import mail
from django.test import RequestFactory, override_settings
from django.utils import timezone

from apps.accounts import domains as domains_service
from apps.accounts import emails as email_helpers
from apps.accounts import enforcement
from apps.accounts.allauth import SocialAdapter
from apps.accounts.jobs import _recheck_sync
from apps.accounts.models import (
    Invitation,
    Membership,
    Organization,
    OrganizationDomain,
    OrganizationSSOConfig,
    User,
)
from apps.audit.models import AuditLogEntry

if TYPE_CHECKING:
    from django.test import AsyncClient
    from django.test.client import _MonkeyPatchedASGIResponse as ClientResponse

ALLAUTH = "/_allauth/browser/v1"
HEADERS = {"X-CSRFToken": "test-csrf-token"}
PASSWORD = "rolepass99"

IDP_FIELDS = {
    "idp_entity_id": "https://idp.example.com/metadata",
    "idp_sso_url": "https://idp.example.com/sso",
    "idp_x509cert": "MIIFakeCertBody",
}

ENFORCE_ON = {"enabled": True, **IDP_FIELDS, "require_sso": True}


def _csrf(client: AsyncClient) -> None:
    client.cookies["pgeye_csrf"] = "test-csrf-token"


def _org(slug_prefix: str = "enf") -> Organization:
    """Create an organization for the enforcement scenario."""
    suffix = uuid4().hex[:6]
    return Organization.objects.create(
        name=f"Org {suffix}", slug=f"{slug_prefix}-{suffix}", plan_id="team"
    )


def _claim(org: Organization, domain: str, *, verified: bool = False) -> OrganizationDomain:
    """Create an organization domain with the requested verification state."""
    return OrganizationDomain.objects.create(
        organization=org,
        domain=domain,
        verification_token=domains_service.new_token(),
        verified_at=timezone.now() if verified else None,
    )


def _make_user_sync(role: str, org: Organization, email: str | None = None) -> User:
    """Create the account and its membership with the requested role."""
    user = User.objects.create_user(
        email=email or f"{role}-{uuid4().hex[:6]}@x.com",
        password=PASSWORD,
    )
    EmailAddress.objects.create(user=user, email=user.email, primary=True, verified=True)
    Membership.objects.create(user=user, organization=org, role=role)
    return user


def _enforced_org(
    domain: str = "enforced.example.com",
) -> tuple[Organization, OrganizationDomain, OrganizationSSOConfig]:
    """Return an organization with a claimed domain and active enforcement."""
    org = _org()
    record = _claim(org, domain, verified=True)
    cfg = OrganizationSSOConfig.objects.create(
        organization=org,
        enabled=True,
        require_sso=True,
        **IDP_FIELDS,
    )
    return org, record, cfg


def _pending_invite(org: Organization, email: str, inviter: User | None = None) -> Invitation:
    """Issue a pending invitation for the enforcement test."""
    return Invitation.objects.create(
        organization=org,
        email=email,
        role=Membership.Role.MEMBER,
        token_hash=uuid4().hex,
        invited_by=inviter or _make_user_sync("admin", org),
        expires_at=timezone.now() + timedelta(days=7),
    )


async def _build_org() -> Organization:
    return await sync_to_async(_org)()


async def _make_user(role: str, org: Organization, email: str | None = None) -> User:
    return await sync_to_async(_make_user_sync)(role, org, email)


async def _client_for(user: User, org: Organization) -> AsyncClient:
    """Create an authenticated session for the selected organization."""
    from django.conf import settings as dj_settings
    from django.contrib.auth import (
        BACKEND_SESSION_KEY,
        HASH_SESSION_KEY,
        SESSION_KEY,
    )
    from django.test import AsyncClient

    engine = import_module(dj_settings.SESSION_ENGINE)
    session = engine.SessionStore()
    session[SESSION_KEY] = str(user.pk)
    session[HASH_SESSION_KEY] = user.get_session_auth_hash()
    session[BACKEND_SESSION_KEY] = "django.contrib.auth.backends.ModelBackend"
    session["active_org"] = org.slug
    await sync_to_async(session.save)()
    client = AsyncClient()
    client.cookies[dj_settings.SESSION_COOKIE_NAME] = session.session_key
    _csrf(client)
    return client


async def _put_sso(client: AsyncClient, data: dict[str, str | bool]) -> ClientResponse:
    return await client.put(
        "/api/orgs/current/sso",
        data=data,
        content_type="application/json",
        headers=HEADERS,
    )


def _anon_client() -> AsyncClient:
    from django.test import AsyncClient

    client = AsyncClient()
    _csrf(client)
    return client


async def _login(client: AsyncClient, email: str, password: str = PASSWORD) -> ClientResponse:
    return await client.post(
        f"{ALLAUTH}/auth/login",
        data={"email": email, "password": password},
        content_type="application/json",
        headers=HEADERS,
    )


async def test_require_sso_needs_enabled(transactional_db: None) -> None:
    org = await _build_org()
    owner = await _make_user("owner", org)
    client = await _client_for(owner, org)
    r = await _put_sso(client, {"enabled": False, "require_sso": True})
    assert r.status_code == 400
    assert r.json()["detail"] == "Single sign-on must be enabled to require it."


async def test_require_sso_owner_only(transactional_db: None) -> None:
    """Attempt enforcement changes from memberships with different authority."""
    org = await _build_org()
    await sync_to_async(_claim)(org, "corp.example.com", verified=True)
    await sync_to_async(OrganizationSSOConfig.objects.create)(
        organization=org, enabled=True, **IDP_FIELDS
    )
    admin = await _make_user("admin", org)
    client = await _client_for(admin, org)
    r = await _put_sso(client, ENFORCE_ON)
    assert r.status_code == 403
    assert "sso.manage" in r.json()["detail"].lower()
    cfg = await OrganizationSSOConfig.objects.aget(organization=org)
    assert cfg.require_sso is False


async def test_require_sso_owner_without_usable_password(transactional_db: None) -> None:
    """Enable enforcement as an owner whose password cannot provide recovery."""
    org = await _build_org()
    await sync_to_async(_claim)(org, "corp.example.com", verified=True)
    owner = await _make_user("owner", org)

    def _strip_password() -> None:
        """Remove password access before exercising owner recovery safeguards."""
        owner.set_unusable_password()
        owner.save()

    await sync_to_async(_strip_password)()
    client = await _client_for(owner, org)
    r = await _put_sso(client, ENFORCE_ON)
    assert r.status_code == 400
    assert "break-glass" in r.json()["detail"]


def _record_authentication(client: AsyncClient, method: str) -> None:
    """Store authentication evidence in the session used by the protected request."""
    from django.conf import settings as dj_settings

    session = import_module(dj_settings.SESSION_ENGINE).SessionStore(_session_key(client))
    session["account_authentication_methods"] = [{"method": method, "at": time.time()}]
    session.save()


@override_settings(ACCOUNT_REAUTHENTICATION_REQUIRED=True)
async def test_require_sso_needs_fresh_password_authentication(transactional_db: None) -> None:
    """Change enforcement with stale and fresh password authentication records."""
    org = await _build_org()
    await sync_to_async(_claim)(org, "corp.example.com", verified=True)
    owner = await _make_user("owner", org)
    client = await _client_for(owner, org)

    for method in (None, "mfa"):
        if method:
            await sync_to_async(_record_authentication)(client, method)
        r = await _put_sso(client, ENFORCE_ON)
        assert r.status_code == 401, method
        assert r.json()["detail"] == "reauthentication_required"
        cfg = await OrganizationSSOConfig.objects.filter(organization=org).afirst()
        assert cfg is None or cfg.require_sso is False

    await sync_to_async(_record_authentication)(client, "password")
    r = await _put_sso(client, ENFORCE_ON)
    assert r.status_code == 200, r.content
    assert r.json()["require_sso"] is True


async def test_enable_enforcement_revokes_pending_invitations(transactional_db: None) -> None:
    """Create pending invites before enabling mandatory SSO."""
    org = await _build_org()
    await sync_to_async(_claim)(org, "corp.example.com", verified=True)
    owner = await _make_user("owner", org)
    inv1 = await sync_to_async(_pending_invite)(org, "p1@corp.example.com", owner)
    inv2 = await sync_to_async(_pending_invite)(org, "p2@corp.example.com", owner)
    client = await _client_for(owner, org)

    r = await _put_sso(client, ENFORCE_ON)
    assert r.status_code == 200, r.content
    assert r.json()["require_sso"] is True
    assert r.json()["sso_paused"] is False
    assert r.json()["pending_invitations"] == 0

    await inv1.arefresh_from_db()
    await inv2.arefresh_from_db()
    assert inv1.revoked_at is not None
    assert inv2.revoked_at is not None
    entry = await AuditLogEntry.objects.aget(organization=org, action="sso.enforcement_enabled")
    assert entry.metadata["revoked_invitations"] == 2


async def test_disable_sso_blocked_while_enforced(transactional_db: None) -> None:
    org, _, _ = await sync_to_async(_enforced_org)()
    owner = await _make_user("owner", org)
    client = await _client_for(owner, org)
    r = await _put_sso(client, {"enabled": False, "require_sso": False})
    assert r.status_code == 400
    assert r.json()["detail"] == "Turn off the single sign-on requirement before disabling SSO."
    cfg = await OrganizationSSOConfig.objects.aget(organization=org)
    assert cfg.enabled is True
    assert cfg.require_sso is True


async def test_lift_requirement_then_disable(transactional_db: None) -> None:
    """Lift enforcement before disabling the organization's identity provider."""
    org, _, _ = await sync_to_async(_enforced_org)()
    owner = await _make_user("owner", org)
    client = await _client_for(owner, org)

    r = await _put_sso(client, {**ENFORCE_ON, "require_sso": False})
    assert r.status_code == 200, r.content
    assert r.json()["require_sso"] is False
    assert await AuditLogEntry.objects.filter(
        organization=org, action="sso.enforcement_disabled"
    ).aexists()

    r2 = await _put_sso(client, {"enabled": False, "require_sso": False})
    assert r2.status_code == 200, r2.content
    cfg = await OrganizationSSOConfig.objects.aget(organization=org)
    assert cfg.enabled is False


async def test_remove_verified_domain_blocked_while_enforced(transactional_db: None) -> None:
    """Attempt to remove a verified domain while its members must use SSO."""
    org, record, _ = await sync_to_async(_enforced_org)()
    pending = await sync_to_async(_claim)(org, "pending.example.com")
    owner = await _make_user("owner", org)
    client = await _client_for(owner, org)

    r = await client.delete(f"/api/orgs/current/domains/{record.id}", headers=HEADERS)
    assert r.status_code == 400
    assert "requirement" in r.json()["detail"]
    assert await OrganizationDomain.objects.filter(pk=record.pk).aexists()

    r2 = await client.delete(f"/api/orgs/current/domains/{pending.id}", headers=HEADERS)
    assert r2.status_code == 200
    assert not await OrganizationDomain.objects.filter(pk=pending.pk).aexists()


async def test_create_invitation_blocked_while_enforced(transactional_db: None) -> None:
    org, _, _ = await sync_to_async(_enforced_org)()
    owner = await _make_user("owner", org)
    client = await _client_for(owner, org)
    r = await client.post(
        "/api/orgs/current/invitations",
        data={"email": "new@enforced.example.com", "role": "member"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403
    assert "single sign-on" in r.json()["detail"]
    assert not await Invitation.objects.filter(organization=org).aexists()


async def test_accept_invitation_revoked_by_enforcement(transactional_db: None) -> None:
    """Redeem a pending invitation after enabling enforcement."""
    org = await _build_org()
    await sync_to_async(_claim)(org, "corp.example.com", verified=True)
    owner = await _make_user("owner", org)
    inv = await sync_to_async(_pending_invite)(org, "late@corp.example.com", owner)
    token = await sync_to_async(email_helpers.issue_invitation_token)(inv)

    client = await _client_for(owner, org)
    r = await _put_sso(client, ENFORCE_ON)
    assert r.status_code == 200, r.content

    anon = _anon_client()
    r2 = await anon.post(
        "/api/invitations/accept",
        data={"token": token, "password": "anonpass1234567"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r2.status_code == 404
    assert not await User.objects.filter(email="late@corp.example.com").aexists()


async def test_accept_invitation_race_guard(transactional_db: None) -> None:
    """Change the enforcement state between the initial invitation check and redemption."""
    org = await _build_org()
    inv = await sync_to_async(_pending_invite)(org, "racer@corp.example.com")
    token = await sync_to_async(email_helpers.issue_invitation_token)(inv)
    await sync_to_async(OrganizationSSOConfig.objects.create)(
        organization=org, enabled=True, require_sso=True
    )

    anon = _anon_client()
    r = await anon.post(
        "/api/invitations/accept",
        data={"token": token, "password": "anonpass1234567"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403
    assert "single sign-on" in r.json()["detail"]
    assert not await User.objects.filter(email="racer@corp.example.com").aexists()
    assert not await Membership.objects.filter(organization=org, user__email=inv.email).aexists()


async def test_password_login_blocked_for_enforced_member(transactional_db: None) -> None:
    org, _, _ = await sync_to_async(_enforced_org)()
    member = await _make_user("member", org, email=f"m-{uuid4().hex[:6]}@enforced.example.com")

    client = _anon_client()
    r = await _login(client, member.email)
    assert r.status_code == 400, r.content
    assert enforcement.SSO_REQUIRED_MESSAGE in r.content.decode()
    boot = await client.get("/api/auth/bootstrap")
    assert boot.json()["user"] is None


async def test_enforced_login_reply_reveals_nothing(transactional_db: None) -> None:
    """Wrong password, right password, unknown account and an owner's wrong
    password all read the same, so the reply is no oracle."""
    org, _, _ = await sync_to_async(_enforced_org)()
    member = await _make_user("member", org, email=f"m-{uuid4().hex[:6]}@enforced.example.com")
    owner = await _make_user("owner", org, email=f"o-{uuid4().hex[:6]}@enforced.example.com")

    replies = set()
    for email, password in (
        (member.email, PASSWORD),
        (member.email, "wrong-password"),
        ("nobody@enforced.example.com", "wrong-password"),
        (owner.email, "wrong-password"),
    ):
        r = await _login(_anon_client(), email, password)
        assert r.status_code == 400, (email, r.content)
        replies.add(r.content)
    assert len(replies) == 1
    assert enforcement.SSO_REQUIRED_MESSAGE in replies.pop().decode()


async def test_demoted_or_removed_owner_loses_password_sessions(transactional_db: None) -> None:
    """Change owner membership and then try the previously issued password session."""
    org, _, _ = await sync_to_async(_enforced_org)()
    boss = await _make_user("owner", org, email=f"boss-{uuid4().hex[:6]}@enforced.example.com")
    boss_client = await _client_for(boss, org)

    for action in ("demote", "remove"):
        peer = await _make_user(
            "owner", org, email=f"{action}-{uuid4().hex[:6]}@enforced.example.com"
        )
        peer_client = _anon_client()
        assert (await _login(peer_client, peer.email)).status_code == 200
        membership = await Membership.objects.aget(user=peer, organization=org)
        url = f"/api/orgs/current/members/{membership.pk}"
        if action == "demote":
            r = await boss_client.patch(
                url, data={"role": "member"}, content_type="application/json", headers=HEADERS
            )
        else:
            r = await boss_client.delete(url, headers=HEADERS)
        assert r.status_code == 200, r.content
        assert (await peer_client.get("/api/auth/bootstrap")).json()["user"] is None


async def test_verifying_a_domain_under_enforcement_ends_its_sessions(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify a new domain while users of that domain already have sessions."""
    org, _, _ = await sync_to_async(_enforced_org)()
    owner = await _make_user("owner", org)
    late = await sync_to_async(_claim)(org, "late.example.com", verified=False)
    staff = await _make_user("member", org, email=f"s-{uuid4().hex[:6]}@late.example.com")
    staff_client = _anon_client()
    assert (await _login(staff_client, staff.email)).status_code == 200

    monkeypatch.setattr(domains_service, "lookup_txt", Mock(return_value=[late.txt_record_value]))
    owner_client = await _client_for(owner, org)
    r = await owner_client.post(f"/api/orgs/current/domains/{late.pk}/verify", headers=HEADERS)
    assert r.status_code == 200, r.content
    assert r.json()["verified"] is True
    assert (await staff_client.get("/api/auth/bootstrap")).json()["user"] is None


async def test_downgrade_preserves_sso_discovery_and_password_enforcement(
    client: AsyncClient, transactional_db: None
) -> None:
    """Change plans while domain discovery and password restrictions are active."""
    from apps.accounts.sso import apply_sso_config
    from apps.billing.service import set_plan

    org, _, cfg = await sync_to_async(_enforced_org)()
    owner = await _make_user("owner", org, email="owner@enforced.example.com")
    member = await _make_user("member", org, email="member@enforced.example.com")
    await sync_to_async(apply_sso_config)(cfg)
    app = await SocialApp.objects.aget(client_id=org.slug)
    for plan in ("trial", "team"):
        await sync_to_async(set_plan)(org, plan)
        assert await SocialApp.objects.filter(pk=app.pk, client_id=org.slug).aexists()
        lookup = await client.get("/api/auth/sso-lookup", {"email": member.email})
        assert lookup.json() == {"sso": True, "required": True, "slug": org.slug}
        reply = await _login(_anon_client(), member.email)
        assert reply.status_code == 400
        assert enforcement.SSO_REQUIRED_MESSAGE in reply.content.decode()
        assert (await _login(_anon_client(), owner.email)).status_code == 200


async def test_password_login_allowed_for_owner(transactional_db: None) -> None:
    org, _, _ = await sync_to_async(_enforced_org)()
    owner = await _make_user("owner", org, email=f"o-{uuid4().hex[:6]}@enforced.example.com")

    client = _anon_client()
    r = await _login(client, owner.email)
    assert r.status_code == 200, r.content
    assert r.json()["meta"]["is_authenticated"] is True


async def test_password_login_allowed_for_external_domain_member(transactional_db: None) -> None:
    org, _, _ = await sync_to_async(_enforced_org)()
    contractor = await _make_user(
        "member", org, email=f"c-{uuid4().hex[:6]}@contractor.example.net"
    )

    client = _anon_client()
    r = await _login(client, contractor.email)
    assert r.status_code == 200, r.content
    assert r.json()["meta"]["is_authenticated"] is True


async def test_password_reset_sends_sso_notice_for_enforced_member(transactional_db: None) -> None:
    """Request a password reset for a user whose organization requires SSO."""
    org, _, _ = await sync_to_async(_enforced_org)()
    member = await _make_user("member", org, email=f"m-{uuid4().hex[:6]}@enforced.example.com")

    client = _anon_client()
    mail.outbox = []
    r = await client.post(
        f"{ALLAUTH}/auth/password/request",
        data={"email": member.email},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    assert len(mail.outbox) == 1
    message = mail.outbox[0]
    assert message.to == [member.email]
    assert "single sign-on" in message.subject.lower()
    assert re.search(r"[?&]key=", str(message.body)) is None
    assert "identity provider" in message.body


async def test_password_signup_blocked_for_enforced_domain(transactional_db: None) -> None:
    await sync_to_async(_enforced_org)()
    email = f"new-{uuid4().hex[:6]}@enforced.example.com"

    client = _anon_client()
    r = await client.post(
        f"{ALLAUTH}/auth/signup",
        data={"email": email, "password": "signuppass1234"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400, r.content
    assert enforcement.SSO_REQUIRED_MESSAGE in r.content.decode()
    assert not await User.objects.filter(email=email).aexists()


async def test_password_reset_normal_for_unenforced_user(transactional_db: None) -> None:
    await sync_to_async(_enforced_org)()
    email = f"free-{uuid4().hex[:6]}@independent.example"
    await sync_to_async(User.objects.create_user)(email=email, password=PASSWORD)

    client = _anon_client()
    mail.outbox = []
    r = await client.post(
        f"{ALLAUTH}/auth/password/request",
        data={"email": email},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    assert len(mail.outbox) == 1
    assert re.search(r"[?&]key=", str(mail.outbox[0].body)) is not None


def test_recheck_fails_closed_for_enforcing_org(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lose DNS proof while password access must remain restricted."""
    org, record, cfg = _enforced_org()
    owner = _make_user_sync("owner", org)
    monkeypatch.setattr(domains_service, "lookup_txt", Mock(return_value=[]))
    mail.outbox = []

    _recheck_sync()

    record.refresh_from_db()
    cfg.refresh_from_db()
    assert record.verified_at is not None
    assert record.check_failing_since is not None
    assert cfg.enabled is True
    assert cfg.require_sso is True
    assert AuditLogEntry.objects.filter(
        organization=org, action="sso.domain_check_failed", target_label=record.domain
    ).exists()
    assert not AuditLogEntry.objects.filter(organization=org, action="domain.unverified").exists()
    assert not AuditLogEntry.objects.filter(organization=org, action="sso.disabled").exists()
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [owner.email]
    assert record.domain in mail.outbox[0].subject

    _recheck_sync()
    assert len(mail.outbox) == 1
    assert (
        AuditLogEntry.objects.filter(organization=org, action="sso.domain_check_failed").count()
        == 1
    )
    record.refresh_from_db()
    assert record.verified_at is not None


def test_recheck_recovery_clears_pause(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Restore the DNS proof after a failed recheck."""
    org, record, _ = _enforced_org()
    _make_user_sync("owner", org)
    OrganizationDomain.objects.filter(pk=record.pk).update(check_failing_since=timezone.now())
    monkeypatch.setattr(domains_service, "lookup_txt", Mock(return_value=[record.txt_record_value]))
    mail.outbox = []

    _recheck_sync()

    record.refresh_from_db()
    assert record.verified_at is not None
    assert record.check_failing_since is None
    assert AuditLogEntry.objects.filter(
        organization=org, action="sso.domain_check_recovered", target_label=record.domain
    ).exists()
    assert mail.outbox == []


def test_recheck_still_downgrades_unenforced_org(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lose domain proof on an organization that permits password access."""
    org = _org()
    record = _claim(org, "loose.example.com", verified=True)
    cfg = OrganizationSSOConfig.objects.create(organization=org, enabled=True)
    monkeypatch.setattr(domains_service, "lookup_txt", Mock(return_value=[]))

    _recheck_sync()

    record.refresh_from_db()
    cfg.refresh_from_db()
    assert record.verified_at is None
    assert cfg.enabled is False
    entry = AuditLogEntry.objects.get(organization=org, action="sso.disabled")
    assert entry.metadata["reason"] == "verified domain lost"


def test_saml_login_rejected_while_domain_paused(transactional_db: None) -> None:
    org, record, _ = _enforced_org("paused.example.com")
    # Failing since well past the grace window: sign-ins are actually paused.
    OrganizationDomain.objects.filter(pk=record.pk).update(
        check_failing_since=timezone.now() - timedelta(hours=48)
    )
    SocialApp.objects.create(
        provider="saml",
        provider_id=f"saml_{org.slug}",
        client_id=org.slug,
        name=f"{org.name} SSO",
        settings={"organization_id": str(org.pk)},
    )
    sociallogin = SocialLogin(
        user=User(email="alice@paused.example.com"),
        email_addresses=[EmailAddress(email="alice@paused.example.com", primary=True)],
        account=SocialAccount(provider=f"saml_{org.slug}"),
    )
    with pytest.raises(ImmediateHttpResponse) as excinfo:
        SocialAdapter().pre_social_login(RequestFactory().get("/"), sociallogin)
    assert "error=sso_paused" in excinfo.value.response["Location"]


async def test_sso_lookup_reports_required(client: AsyncClient, transactional_db: None) -> None:
    org, _, _ = await sync_to_async(_enforced_org)("required-co.com")
    r = await client.get("/api/auth/sso-lookup?email=dana@required-co.com")
    assert r.status_code == 200
    assert r.json() == {"sso": True, "slug": org.slug, "required": True}


async def test_sso_lookup_not_required_when_optional(
    client: AsyncClient, transactional_db: None
) -> None:
    org = await _build_org()
    await sync_to_async(_claim)(org, "optional-co.com", verified=True)
    await sync_to_async(OrganizationSSOConfig.objects.create)(
        organization=org, enabled=True, **IDP_FIELDS
    )
    r = await client.get("/api/auth/sso-lookup?email=dana@optional-co.com")
    assert r.status_code == 200
    assert r.json() == {"sso": True, "slug": org.slug, "required": False}


def test_enforcing_org_for_email_ignores_unverified_domain(transactional_db: None) -> None:
    org = _org()
    _claim(org, "almost.example.com", verified=False)
    OrganizationSSOConfig.objects.create(organization=org, enabled=True, require_sso=True)
    assert enforcement.enforcing_org_for_email("who@almost.example.com") is None


def test_enforcing_org_for_email_requires_enabled_and_required(transactional_db: None) -> None:
    org = _org()
    _claim(org, "half.example.com", verified=True)
    cfg = OrganizationSSOConfig.objects.create(organization=org, enabled=True, require_sso=False)
    assert enforcement.enforcing_org_for_email("who@half.example.com") is None
    cfg.require_sso = True
    cfg.save()
    assert enforcement.enforcing_org_for_email("who@half.example.com") == org
    assert enforcement.enforcing_org_for_email("not-an-email") is None


def test_owner_exempt_member_not(transactional_db: None) -> None:
    org, _, _ = _enforced_org("exempt.example.com")
    owner = _make_user_sync("owner", org, email="boss@exempt.example.com")
    member = _make_user_sync("member", org, email="staff@exempt.example.com")

    assert enforcement.is_exempt(org, owner) is True
    assert enforcement.is_exempt(org, member) is False
    assert enforcement.is_exempt(org, None) is False
    assert enforcement.enforcing_org_for_user(owner) is None
    assert enforcement.enforcing_org_for_user(member) == org


async def _add_email(client: AsyncClient, email: str) -> ClientResponse:
    return await client.post(
        f"{ALLAUTH}/account/email",
        data={"email": email},
        content_type="application/json",
        headers=HEADERS,
    )


async def test_enforced_member_cannot_change_email(transactional_db: None) -> None:
    org, _, _ = await sync_to_async(_enforced_org)("lock.example.com")
    member = await _make_user("member", org, email="staff@lock.example.com")
    client = await _client_for(member, org)
    r = await _add_email(client, "staff@personal.example.com")
    assert r.status_code == 400
    assert enforcement.SSO_REQUIRED_MESSAGE in r.content.decode()
    count = await EmailAddress.objects.filter(user=member).acount()
    assert count == 1


async def test_owner_can_change_email_while_enforced(transactional_db: None) -> None:
    org, _, _ = await sync_to_async(_enforced_org)("lock2.example.com")
    owner = await _make_user("owner", org, email="boss@lock2.example.com")
    client = await _client_for(owner, org)
    r = await _add_email(client, "boss-new@lock2.example.com")
    assert r.status_code == 200


async def test_unenforced_member_can_change_email(transactional_db: None) -> None:
    org = await _build_org()
    await sync_to_async(_claim)(org, "open.example.com", verified=True)
    await sync_to_async(OrganizationSSOConfig.objects.create)(
        organization=org, enabled=True, require_sso=False, **IDP_FIELDS
    )
    member = await _make_user("member", org, email="staff@open.example.com")
    client = await _client_for(member, org)
    r = await _add_email(client, "staff-new@open.example.com")
    assert r.status_code == 200


async def test_cross_org_invite_blocked_for_enforced_email(transactional_db: None) -> None:
    """Invite an address managed by another organization's SSO policy."""
    await sync_to_async(_enforced_org)("managed.example.com")
    org_a = await _build_org()
    inv = await sync_to_async(_pending_invite)(org_a, "target@managed.example.com")
    token = await sync_to_async(email_helpers.issue_invitation_token)(inv)

    anon = _anon_client()
    r = await anon.post(
        "/api/invitations/accept",
        data={"token": token, "password": "anonpass1234567"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403
    assert "single sign-on" in r.json()["detail"]
    assert not await User.objects.filter(email="target@managed.example.com").aexists()
    assert not await Membership.objects.filter(organization=org_a, user__email=inv.email).aexists()


async def test_cross_org_invite_ok_for_unenforced_email(transactional_db: None) -> None:
    org_a = await _build_org()
    inv = await sync_to_async(_pending_invite)(org_a, "free@nowhere.example.com")
    token = await sync_to_async(email_helpers.issue_invitation_token)(inv)

    anon = _anon_client()
    r = await anon.post(
        "/api/invitations/accept",
        data={"token": token, "password": "anonpass1234567"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    assert await Membership.objects.filter(organization=org_a, user__email=inv.email).aexists()


def _session_key(client: AsyncClient) -> str:
    """Read the session key used to verify invalidation."""
    from django.conf import settings as dj_settings

    return client.cookies[dj_settings.SESSION_COOKIE_NAME].value


async def test_enabling_enforcement_flushes_member_sessions(transactional_db: None) -> None:
    """Enable the policy after a member has authenticated by password."""
    from django.contrib.sessions.models import Session

    org = await _build_org()
    await sync_to_async(_claim)(org, "flush.example.com", verified=True)
    await sync_to_async(OrganizationSSOConfig.objects.create)(
        organization=org, enabled=True, require_sso=False, **IDP_FIELDS
    )
    owner = await _make_user("owner", org, email="boss@flush.example.com")
    member = await _make_user("member", org, email="staff@flush.example.com")
    owner_client, member_client = _anon_client(), _anon_client()
    for client, user in ((owner_client, owner), (member_client, member)):
        assert (await _login(client, user.email)).status_code == 200
    await owner_client.get("/api/auth/bootstrap")
    member_key = _session_key(member_client)
    owner_key = _session_key(owner_client)

    r = await _put_sso(owner_client, ENFORCE_ON)
    assert r.status_code == 200, r.content

    assert not await Session.objects.filter(session_key=member_key).aexists()
    assert await Session.objects.filter(session_key=owner_key).aexists()

    entry = await AuditLogEntry.objects.filter(
        organization=org, action="sso.enforcement_enabled"
    ).afirst()
    assert entry is not None
    assert entry.metadata["flushed_sessions"] == 1


# --- M1: transient DNS failure vs confirmed-absent, and pause grace ----------


def _raise_lookup(domain: str) -> None:
    """Simulate a DNS lookup failure during domain verification."""
    raise domains_service.DomainLookupError("SERVFAIL")


def test_transient_lookup_failure_does_not_pause(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    org, record, _ = _enforced_org("transient.example.com")
    monkeypatch.setattr(domains_service, "lookup_txt", _raise_lookup)

    domains_service.check_verification(record)

    record.refresh_from_db()
    assert record.verified_at is not None
    assert record.check_failing_since is None
    assert not AuditLogEntry.objects.filter(
        organization=org, action="sso.domain_check_failed"
    ).exists()


def test_transient_lookup_failure_does_not_unverify_unenforced(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    org = _org()
    record = _claim(org, "loose2.example.com", verified=True)
    OrganizationSSOConfig.objects.create(organization=org, enabled=True)
    monkeypatch.setattr(domains_service, "lookup_txt", _raise_lookup)

    domains_service.check_verification(record)

    record.refresh_from_db()
    assert record.verified_at is not None


def test_confirmed_absent_marks_failing_but_grace_defers_pause(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    org, record, _ = _enforced_org("grace.example.com")
    monkeypatch.setattr(domains_service, "lookup_txt", Mock(return_value=[]))

    domains_service.check_verification(record)

    record.refresh_from_db()
    assert record.check_failing_since is not None
    # Within the grace window the domain is flagged but sign-ins still flow.
    assert domains_service.domain_check_paused(org, "user@grace.example.com") is False
    assert domains_service.org_has_paused_domain(org) is False


def test_pause_activates_after_grace(transactional_db: None) -> None:
    org, record, _ = _enforced_org("expired.example.com")
    OrganizationDomain.objects.filter(pk=record.pk).update(
        check_failing_since=timezone.now() - timedelta(hours=48)
    )
    assert domains_service.domain_check_paused(org, "user@expired.example.com") is True
    assert domains_service.org_has_paused_domain(org) is True


@pytest.mark.parametrize("field", list(IDP_FIELDS))
async def test_changing_provider_trust_requires_owner_to_link_again(
    transactional_db: None, field: str
) -> None:
    """Change the identity provider after the owner has linked a trusted identity."""
    org, _, _ = await sync_to_async(_enforced_org)()
    owner = await _make_user("owner", org, email="owner@enforced.example.com")
    identity = await SocialAccount.objects.acreate(
        provider=f"saml_{org.slug}", user=owner, uid="one"
    )
    await Membership.objects.filter(user=owner, organization=org).aupdate(
        owner_saml_account=identity
    )
    client = await _client_for(owner, org)
    current = await _put_sso(client, ENFORCE_ON)
    assert current.json()["owner_saml_uid"] == "one"
    changed = await _put_sso(client, {**ENFORCE_ON, field: IDP_FIELDS[field] + "2"})
    assert changed.status_code == 200, changed.content
    assert changed.json()["owner_saml_uid"] is None
    assert (
        await Membership.objects.aget(user=owner, organization=org)
    ).owner_saml_account_id is None
