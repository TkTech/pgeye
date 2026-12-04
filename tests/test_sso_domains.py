from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING
from unittest.mock import Mock
from uuid import uuid4

import pytest
from allauth.account.models import EmailAddress
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.models import SocialAccount, SocialApp, SocialLogin
from asgiref.sync import sync_to_async
from django.test import RequestFactory, override_settings
from django.utils import timezone

from apps.accounts import domains as domains_service
from apps.accounts.allauth import SocialAdapter, create_default_organization
from apps.accounts.jobs import _recheck_sync
from apps.accounts.models import (
    Membership,
    Organization,
    OrganizationDomain,
    OrganizationSSOConfig,
    User,
)
from apps.audit.models import AuditLogEntry

if TYPE_CHECKING:
    from allauth.socialaccount.forms import SignupForm
    from django.http import HttpRequest
    from django.test import AsyncClient
    from django.test.client import _MonkeyPatchedASGIResponse as ClientResponse

HEADERS = {"X-CSRFToken": "test-csrf-token"}

IDP_FIELDS = {
    "idp_entity_id": "https://idp.example.com/metadata",
    "idp_sso_url": "https://idp.example.com/sso",
    "idp_x509cert": "MIIFakeCertBody",
}


def _csrf(client: AsyncClient) -> None:
    client.cookies["pgeye_csrf"] = "test-csrf-token"


def _org(slug_prefix: str = "sso") -> Organization:
    """Create an organization for a domain claim."""
    suffix = uuid4().hex[:6]
    return Organization.objects.create(
        name=f"Org {suffix}", slug=f"{slug_prefix}-{suffix}", plan_id="team"
    )


def _claim(org: Organization, domain: str, *, verified: bool = False) -> OrganizationDomain:
    """Attach a domain claim with the supplied verification state."""
    return OrganizationDomain.objects.create(
        organization=org,
        domain=domain,
        verification_token=domains_service.new_token(),
        verified_at=timezone.now() if verified else None,
    )


async def _build_org() -> Organization:
    return await sync_to_async(_org)()


async def _make_user(role: str, org: Organization) -> User:
    """Create a user and the membership used by the SSO scenario."""

    def _create() -> User:
        """Persist the SSO test account and membership."""
        user = User.objects.create_user(
            email=f"{role}-{uuid4().hex[:6]}@x.com",
            password="rolepass99",
        )
        EmailAddress.objects.create(user=user, email=user.email, primary=True, verified=True)
        return user

    user = await sync_to_async(_create)()
    await sync_to_async(Membership.objects.create)(user=user, organization=org, role=role)
    return user


async def _client_for(user: User, org: Organization) -> AsyncClient:
    """Bind an authenticated session to the organization."""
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


async def _owner_client() -> tuple[Organization, AsyncClient]:
    """Create a signed-in organization owner and return its client."""
    org = await _build_org()
    owner = await _make_user("owner", org)
    client = await _client_for(owner, org)
    return org, client


async def _add_domain(client: AsyncClient, domain: str) -> ClientResponse:
    return await client.post(
        "/api/orgs/current/domains",
        data={"domain": domain},
        content_type="application/json",
        headers=HEADERS,
    )


async def test_add_domain_returns_txt_record(transactional_db: None) -> None:
    org, client = await _owner_client()
    r = await _add_domain(client, "corp.example.com")
    assert r.status_code == 201, r.content
    body = r.json()
    assert body["domain"] == "corp.example.com"
    assert body["verified"] is False
    assert body["txt_record_host"] == "corp.example.com"
    assert body["txt_record_value"].startswith("pgeye-verification=")
    assert await AuditLogEntry.objects.filter(
        organization=org, action="domain.added", target_label="corp.example.com"
    ).aexists()


async def test_add_domain_normalizes_input(transactional_db: None) -> None:
    _, client = await _owner_client()
    r = await _add_domain(client, "HTTPS://Corp.Example.COM/some/path")
    assert r.status_code == 201, r.content
    assert r.json()["domain"] == "corp.example.com"


async def test_add_domain_duplicate_rejected(transactional_db: None) -> None:
    _, client = await _owner_client()
    r = await _add_domain(client, "corp.example.com")
    assert r.status_code == 201
    r2 = await _add_domain(client, "corp.example.com")
    assert r2.status_code == 400
    assert "already" in r2.json()["detail"].lower()


async def test_add_domain_blocked_shared_provider(transactional_db: None) -> None:
    _, client = await _owner_client()
    r = await _add_domain(client, "gmail.com")
    assert r.status_code == 400


async def test_add_domain_garbage_rejected(transactional_db: None) -> None:
    _, client = await _owner_client()
    r = await _add_domain(client, "not a domain!!")
    assert r.status_code == 400


async def test_verify_domain_success(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Return the expected DNS proof and reload the verified domain record."""
    org, client = await _owner_client()
    r = await _add_domain(client, "corp.example.com")
    body = r.json()
    monkeypatch.setattr(
        domains_service,
        "lookup_txt",
        Mock(return_value=["v=spf1 -all", body["txt_record_value"]]),
    )
    r2 = await client.post(f"/api/orgs/current/domains/{body['id']}/verify", headers=HEADERS)
    assert r2.status_code == 200, r2.content
    assert r2.json()["verified"] is True
    assert r2.json()["last_checked_at"] is not None
    record = await OrganizationDomain.objects.aget(pk=body["id"])
    assert record.verified_at is not None
    assert await AuditLogEntry.objects.filter(
        organization=org, action="domain.verified", target_label="corp.example.com"
    ).aexists()


async def test_verify_domain_wrong_txt_stays_pending(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Publish a different TXT value and inspect the pending claim."""
    org, client = await _owner_client()
    r = await _add_domain(client, "corp.example.com")
    body = r.json()
    monkeypatch.setattr(
        domains_service, "lookup_txt", Mock(return_value=["pgeye-verification=wrong-token"])
    )
    r2 = await client.post(f"/api/orgs/current/domains/{body['id']}/verify", headers=HEADERS)
    assert r2.status_code == 200
    assert r2.json()["verified"] is False
    record = await OrganizationDomain.objects.aget(pk=body["id"])
    assert record.verified_at is None
    assert record.last_checked_at is not None
    assert not await AuditLogEntry.objects.filter(
        organization=org, action="domain.verified"
    ).aexists()


async def test_remove_domain(transactional_db: None) -> None:
    org, client = await _owner_client()
    r = await _add_domain(client, "corp.example.com")
    domain_id = r.json()["id"]
    r2 = await client.delete(f"/api/orgs/current/domains/{domain_id}", headers=HEADERS)
    assert r2.status_code == 200
    assert not await OrganizationDomain.objects.filter(pk=domain_id).aexists()
    assert await AuditLogEntry.objects.filter(
        organization=org, action="domain.removed", target_label="corp.example.com"
    ).aexists()


async def test_list_domains(transactional_db: None) -> None:
    _, client = await _owner_client()
    await _add_domain(client, "a.example.com")
    await _add_domain(client, "b.example.com")
    r = await client.get("/api/orgs/current/domains")
    assert r.status_code == 200
    assert [d["domain"] for d in r.json()] == ["a.example.com", "b.example.com"]


async def test_verify_conflict_keeps_second_claim_pending(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify the same domain for two organizations and check which claim receives ownership."""
    org_a = await _build_org()
    await sync_to_async(_claim)(org_a, "shared.example.com", verified=True)

    org_b, client_b = await _owner_client()
    r = await _add_domain(client_b, "shared.example.com")
    assert r.status_code == 201, r.content  # claiming is allowed...
    body = r.json()

    monkeypatch.setattr(
        domains_service, "lookup_txt", Mock(return_value=[body["txt_record_value"]])
    )
    r2 = await client_b.post(f"/api/orgs/current/domains/{body['id']}/verify", headers=HEADERS)
    assert r2.status_code == 200
    assert r2.json()["verified"] is False  # ...but verification is not

    record_b = await OrganizationDomain.objects.aget(pk=body["id"])
    assert record_b.verified_at is None
    record_a = await OrganizationDomain.objects.aget(
        organization=org_a, domain="shared.example.com"
    )
    assert record_a.verified_at is not None
    assert not await AuditLogEntry.objects.filter(
        organization=org_b, action="domain.verified"
    ).aexists()


async def test_enable_sso_requires_verified_domain(transactional_db: None) -> None:
    _, client = await _owner_client()
    r = await client.put(
        "/api/orgs/current/sso",
        data={"enabled": True, **IDP_FIELDS},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400
    assert "domain" in r.json()["detail"].lower()
    assert not await OrganizationSSOConfig.objects.filter(enabled=True).aexists()


async def test_sso_url_must_be_https_and_fit_the_column(transactional_db: None) -> None:
    """Validate the identity-provider URL's scheme and storage length."""
    org, client = await _owner_client()
    await sync_to_async(_claim)(org, "corp.example.com", verified=True)
    for sso_url in (
        "http://idp.example.com/sso",
        "javascript:alert(1)",
        "//idp.example.com/sso",
        "https://idp.example.com/" + "a" * 500,
    ):
        r = await client.put(
            "/api/orgs/current/sso",
            data={"enabled": True, **IDP_FIELDS, "idp_sso_url": sso_url},
            content_type="application/json",
            headers=HEADERS,
        )
        assert r.status_code == 400, sso_url
    assert not await OrganizationSSOConfig.objects.filter(enabled=True).aexists()


async def test_enable_sso_with_verified_domain(transactional_db: None) -> None:
    """Enable the provider after the domain proof becomes valid."""
    org, client = await _owner_client()
    await sync_to_async(_claim)(org, "corp.example.com", verified=True)
    r = await client.put(
        "/api/orgs/current/sso",
        data={
            "enabled": True,
            **IDP_FIELDS,
            "auto_join": False,
            "default_role": "viewer",
        },
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["enabled"] is True
    assert body["has_verified_domain"] is True
    assert body["login_url"].endswith(f"/login?saml={org.slug}")
    assert body["auto_join"] is False
    assert body["default_role"] == "viewer"
    assert await SocialApp.objects.filter(
        provider="saml", client_id=org.slug, provider_id=f"saml_{org.slug}"
    ).aexists()
    assert await AuditLogEntry.objects.filter(organization=org, action="sso.enabled").aexists()


async def test_sso_default_role_owner_rejected(transactional_db: None) -> None:
    _, client = await _owner_client()
    r = await client.put(
        "/api/orgs/current/sso",
        data={"enabled": False, "default_role": "owner"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400
    assert "role" in r.json()["detail"].lower()


async def test_remove_last_verified_domain_disables_sso(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Remove the only verified domain from an organization with SSO enabled."""
    org, client = await _owner_client()
    r = await _add_domain(client, "corp.example.com")
    body = r.json()
    monkeypatch.setattr(
        domains_service, "lookup_txt", Mock(return_value=[body["txt_record_value"]])
    )
    r2 = await client.post(f"/api/orgs/current/domains/{body['id']}/verify", headers=HEADERS)
    assert r2.json()["verified"] is True

    r3 = await client.put(
        "/api/orgs/current/sso",
        data={"enabled": True, **IDP_FIELDS},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r3.status_code == 200, r3.content

    r4 = await client.delete(f"/api/orgs/current/domains/{body['id']}", headers=HEADERS)
    assert r4.status_code == 200

    cfg = await OrganizationSSOConfig.objects.aget(organization=org)
    assert cfg.enabled is False
    assert not await SocialApp.objects.filter(provider="saml", client_id=org.slug).aexists()
    entry = await AuditLogEntry.objects.aget(organization=org, action="sso.disabled")
    assert entry.metadata["reason"] == "last verified domain removed"


def _saml_app(org: Organization) -> SocialApp:
    return SocialApp.objects.create(
        provider="saml",
        provider_id=f"saml_{org.slug}",
        client_id=org.slug,
        name=f"{org.name} SSO",
        settings={"organization_id": str(org.pk)},
    )


def _saml_login(org: Organization, email: str) -> SocialLogin:
    """Build a SAML login for the selected provider and identity."""
    return SocialLogin(
        user=User(email=email),
        email_addresses=[EmailAddress(email=email, primary=True)],
        account=SocialAccount(provider=f"saml_{org.slug}"),
    )


def test_pre_social_login_allows_verified_domain_email(transactional_db: None) -> None:
    org = _org()
    _claim(org, "corp.example.com", verified=True)
    OrganizationSSOConfig.objects.create(organization=org, enabled=True)
    _saml_app(org)
    sociallogin = _saml_login(org, "alice@corp.example.com")
    assert SocialAdapter().pre_social_login(RequestFactory().get("/"), sociallogin) is None


def test_pre_social_login_rejects_unverified_claim(transactional_db: None) -> None:
    org = _org()
    _claim(org, "corp.example.com", verified=False)
    OrganizationSSOConfig.objects.create(organization=org, enabled=True)
    _saml_app(org)
    sociallogin = _saml_login(org, "alice@corp.example.com")
    with pytest.raises(ImmediateHttpResponse) as excinfo:
        SocialAdapter().pre_social_login(RequestFactory().get("/"), sociallogin)
    assert "error=sso_domain" in excinfo.value.response["Location"]


def test_pre_social_login_rejects_foreign_domain(transactional_db: None) -> None:
    org = _org()
    _claim(org, "corp.example.com", verified=True)
    OrganizationSSOConfig.objects.create(organization=org, enabled=True)
    _saml_app(org)
    sociallogin = _saml_login(org, "mallory@evil.example.net")
    with pytest.raises(ImmediateHttpResponse) as excinfo:
        SocialAdapter().pre_social_login(RequestFactory().get("/"), sociallogin)
    assert "error=sso_domain" in excinfo.value.response["Location"]


def test_pre_social_login_ignores_non_saml(transactional_db: None) -> None:
    sociallogin = SocialLogin(
        user=User(email="anyone@anywhere.example"),
        account=SocialAccount(provider="google"),
    )
    assert SocialAdapter().pre_social_login(RequestFactory().get("/"), sociallogin) is None


def test_deleting_org_retires_its_saml_provider(transactional_db: None) -> None:
    org = _org()
    app = _saml_app(org)
    login = _saml_login(org, "member@example.com")
    user = User.objects.create_user(email="member@example.com")
    identity = SocialAccount.objects.create(user=user, provider=app.provider_id, uid="member")
    org.delete()
    assert not SocialApp.objects.filter(pk=app.pk).exists()
    assert not SocialAccount.objects.filter(pk=identity.pk).exists()
    with pytest.raises(ImmediateHttpResponse):
        SocialAdapter().pre_social_login(RequestFactory().get("/"), login)


def test_reused_slug_does_not_bind_stale_saml_app(transactional_db: None) -> None:
    org = _org()
    app = _saml_app(org)
    app.settings["organization_id"] = str(uuid4())
    app.save()
    with pytest.raises(ImmediateHttpResponse):
        SocialAdapter().is_open_for_signup(
            RequestFactory().get("/"), _saml_login(org, "member@example.com")
        )


@override_settings(PGEYE_SIGNUP_MODE="closed")
def test_saml_signup_open_despite_closed_mode(transactional_db: None) -> None:
    org = _org()
    _saml_app(org)
    OrganizationSSOConfig.objects.create(organization=org, enabled=True, auto_join=True)
    sociallogin = _saml_login(org, "alice@corp.example.com")
    assert SocialAdapter().is_open_for_signup(RequestFactory().get("/"), sociallogin) is True

    OrganizationSSOConfig.objects.filter(organization=org).update(auto_join=False)
    assert SocialAdapter().is_open_for_signup(RequestFactory().get("/"), sociallogin) is False


def _session_request() -> HttpRequest:
    """Attach a real session to the test request."""
    from django.conf import settings as dj_settings

    request = RequestFactory().get("/")
    engine = import_module(dj_settings.SESSION_ENGINE)
    request.session = engine.SessionStore()
    return request


def _saml_org_with_config(**cfg_overrides: object) -> tuple[Organization, OrganizationSSOConfig]:
    """Create the SAML organization and its configuration together."""
    org = _org()
    _claim(org, "corp.example.com", verified=True)
    _saml_app(org)
    cfg_kwargs: dict[str, object] = {"enabled": True, "auto_join": True, "default_role": "member"}
    cfg_kwargs.update(cfg_overrides)
    cfg = OrganizationSSOConfig.objects.create(organization=org, **cfg_kwargs)
    return org, cfg


def test_jit_signup_joins_saml_org(transactional_db: None) -> None:
    """Complete SAML signup and inspect the organization chosen for the new membership."""
    org, _ = _saml_org_with_config(default_role="viewer")
    user = User.objects.create_user(email="jit@corp.example.com")
    request = _session_request()

    create_default_organization(request, user, sociallogin=_saml_login(org, user.email))

    membership = Membership.objects.get(user=user)
    assert membership.organization == org
    assert membership.role == "viewer"
    assert Organization.objects.count() == 1
    assert request.session["active_org"] == org.slug
    assert (
        AuditLogEntry.objects.filter(
            organization=org, action="member.joined_via_sso", target_label=user.email
        ).count()
        == 1
    )


def test_jit_signup_without_auto_join_creates_nothing(transactional_db: None) -> None:
    org, _ = _saml_org_with_config(auto_join=False)
    user = User.objects.create_user(email="nojit@corp.example.com")
    request = _session_request()

    create_default_organization(request, user, sociallogin=_saml_login(org, user.email))

    assert not Membership.objects.filter(user=user).exists()
    assert Organization.objects.count() == 1  # no personal org either
    assert "active_org" not in request.session


def test_non_saml_signup_still_creates_personal_org(transactional_db: None) -> None:
    user = User.objects.create_user(email="solo@independent.example")
    request = _session_request()

    create_default_organization(request, user, sociallogin=None)

    membership = Membership.objects.get(user=user)
    assert membership.role == Membership.Role.OWNER
    org = membership.organization
    assert org.created_by == user
    assert request.session["active_org"] == org.slug


def test_recheck_unverifies_lost_domain_and_disables_sso(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lose a previously valid domain proof and run the scheduled recheck."""
    org = _org()
    record = _claim(org, "corp.example.com", verified=True)
    cfg = OrganizationSSOConfig.objects.create(organization=org, enabled=True)
    monkeypatch.setattr(domains_service, "lookup_txt", Mock(return_value=[]))

    _recheck_sync()

    record.refresh_from_db()
    assert record.verified_at is None
    assert record.last_checked_at is not None
    cfg.refresh_from_db()
    assert cfg.enabled is False
    assert AuditLogEntry.objects.filter(
        organization=org, action="domain.unverified", target_label="corp.example.com"
    ).exists()
    entry = AuditLogEntry.objects.get(organization=org, action="sso.disabled")
    assert entry.metadata["reason"] == "verified domain lost"


def test_recheck_keeps_sso_while_another_domain_survives(
    transactional_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recheck an organization with a second domain that still verifies."""
    org = _org()
    lost = _claim(org, "lost.example.com", verified=True)
    kept = _claim(org, "kept.example.com", verified=True)
    cfg = OrganizationSSOConfig.objects.create(organization=org, enabled=True)

    def lookup_txt(domain: str) -> list[str]:
        return [kept.txt_record_value] if domain == kept.domain else []

    monkeypatch.setattr(
        domains_service,
        "lookup_txt",
        lookup_txt,
    )

    _recheck_sync()

    lost.refresh_from_db()
    kept.refresh_from_db()
    assert lost.verified_at is None
    assert kept.verified_at is not None
    cfg.refresh_from_db()
    assert cfg.enabled is True
    assert not AuditLogEntry.objects.filter(organization=org, action="sso.disabled").exists()


def _enabled_cfg(org: Organization) -> OrganizationSSOConfig:
    """Create an enabled SSO configuration for the domain recheck."""
    cfg, _ = OrganizationSSOConfig.objects.get_or_create(organization=org)
    cfg.enabled = True
    cfg.idp_entity_id = IDP_FIELDS["idp_entity_id"]
    cfg.idp_sso_url = IDP_FIELDS["idp_sso_url"]
    cfg.idp_x509cert = IDP_FIELDS["idp_x509cert"]
    cfg.save()
    return cfg


async def test_sso_lookup_verified_enabled_domain(
    client: AsyncClient, transactional_db: None
) -> None:
    org = await _build_org()
    await sync_to_async(_claim)(org, "lookupco.com", verified=True)
    await sync_to_async(_enabled_cfg)(org)
    r = await client.get("/api/auth/sso-lookup?email=dana@lookupco.com")
    assert r.status_code == 200
    assert r.json() == {"sso": True, "slug": org.slug, "required": False}


async def test_sso_lookup_negative_cases(client: AsyncClient, transactional_db: None) -> None:
    """Exercise discovery for email addresses without a usable verified provider."""
    org = await _build_org()
    await sync_to_async(_claim)(org, "pending-co.com")
    await sync_to_async(_claim)(org, "quiet-co.com", verified=True)

    for email in (
        "x@unknown-co.com",
        "x@pending-co.com",
        "x@quiet-co.com",
        "not-an-email",
        "",
    ):
        r = await client.get(f"/api/auth/sso-lookup?email={email}")
        assert r.status_code == 200, email
        assert r.json() == {"sso": False, "slug": None, "required": False}, email


def test_apply_sso_config_requires_signed_assertions(transactional_db: None) -> None:
    from apps.accounts.sso import apply_sso_config

    org = _org()
    cfg = OrganizationSSOConfig.objects.create(organization=org, enabled=True, **IDP_FIELDS)
    apply_sso_config(cfg)

    app = SocialApp.objects.get(provider="saml", client_id=org.slug)
    assert app.settings["advanced"]["want_assertion_signed"] is True


def test_saml_signup_form_requires_current_domain_and_asserted_email(
    transactional_db: None,
) -> None:
    """Change the domain or asserted email before the SAML signup form validates."""
    from allauth.socialaccount.forms import SignupForm

    org = _org()
    app = _saml_app(org)
    OrganizationSSOConfig.objects.create(organization=org, enabled=True)
    claim = _claim(org, "corp.example.com", verified=True)
    login = _saml_login(org, "alice@corp.example.com")
    login.provider = app.get_provider(RequestFactory().get("/"))

    def form(email: str) -> SignupForm:
        return SignupForm(data={"email": email}, sociallogin=login)

    assert form("alice@corp.example.com").is_valid()
    assert not form("another@corp.example.com").is_valid()
    claim.delete()
    assert not form("alice@corp.example.com").is_valid()


def test_provider_connect_requires_verified_primary(transactional_db: None) -> None:
    """Try to connect the provider before the account's primary email is verified."""
    user = User.objects.create_user(email="member@example.test")
    address = EmailAddress.objects.create(user=user, email=user.email, primary=True)
    request = RequestFactory().get("/")
    request.user = user
    login = SocialLogin(user=User(email=user.email), account=SocialAccount(provider="google"))
    login.state["process"] = "connect"
    with pytest.raises(ImmediateHttpResponse) as blocked:
        SocialAdapter().pre_social_login(request, login)
    assert blocked.value.response.status_code == 403
    address.verified = True
    address.save()
    SocialAdapter().pre_social_login(request, login)


@pytest.mark.parametrize("role", [Membership.Role.MEMBER, Membership.Role.OWNER])
def test_saml_email_match_preserves_owner_guard(transactional_db: None, role: str) -> None:
    """Match a SAML email to an owner without an explicit identity binding."""
    from apps.accounts.sso import apply_sso_config

    org, cfg = _saml_org_with_config()
    apply_sso_config(cfg)
    app = SocialApp.objects.get(client_id=org.slug)
    email = "person@corp.example.com"
    user = User.objects.create_user(email=email)
    Membership.objects.create(user=user, organization=org, role=role)
    EmailAddress.objects.create(user=user, email=email, primary=True, verified=True)
    login = _saml_login(org, email)
    login.provider = app.get_provider(RequestFactory().get("/"))
    login.provider.cleanup_email_addresses(email, login.email_addresses)
    login.lookup()
    assert login.is_existing
    if role == Membership.Role.OWNER:
        with pytest.raises(ImmediateHttpResponse) as blocked:
            SocialAdapter().pre_social_login(RequestFactory().get("/"), login)
        assert "sso_owner" in blocked.value.response["Location"]
    else:
        SocialAdapter().pre_social_login(RequestFactory().get("/"), login)


def test_inactive_saml_existing_members_can_sign_in_without_provisioning_extra_seats(
    transactional_db: None,
) -> None:
    """Test returning members and new provisioning after hosted monitoring ends."""
    org, _ = _saml_org_with_config()
    org.plan_id = "inactive"
    org.save(update_fields=["plan"])
    member = User.objects.create_user(email="member@corp.example.com")
    Membership.objects.create(user=member, organization=org, role=Membership.Role.MEMBER)
    newcomer = User.objects.create_user(email="new@corp.example.com")
    login = _saml_login(org, newcomer.email)
    assert not SocialAdapter().is_open_for_signup(RequestFactory().get("/"), login)
    create_default_organization(_session_request(), newcomer, sociallogin=login)
    assert not Membership.objects.filter(user=newcomer).exists()

    request = _session_request()
    login = _saml_login(org, member.email)
    login.user = member
    SocialAdapter().pre_social_login(request, login)
    create_default_organization(request, member, sociallogin=login)
    assert request.session["active_org"] == org.slug


def test_saml_signup_rolls_back_if_last_seat_fills(transactional_db: None) -> None:
    """Fill the final seat before SAML signup commits."""
    from allauth.core import context

    org, _ = _saml_org_with_config()
    org.plan_id = "trial"
    org.save(update_fields=["plan"])
    request = _session_request()
    login = _saml_login(org, "new@corp.example.com")
    assert SocialAdapter().is_open_for_signup(request, login)
    Membership.objects.create(
        organization=org,
        user=User.objects.create_user(email="owner@corp.example.com"),
        role="owner",
    )
    Organization.objects.filter(pk=org.pk).update(plan_id="inactive")
    with context.request_context(request), pytest.raises(ImmediateHttpResponse) as blocked:
        SocialAdapter().save_user(request, login)
    assert "sso_seats" in blocked.value.response["Location"]
    assert not User.objects.filter(email="new@corp.example.com").exists()
    assert not SocialAccount.objects.filter(provider=f"saml_{org.slug}").exists()
