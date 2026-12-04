from __future__ import annotations

from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async
from django.test import override_settings

if TYPE_CHECKING:
    from django.test import AsyncClient

    from apps.accounts.models import Organization, User

ALLAUTH = "/_allauth/browser/v1"


async def _csrf(client: AsyncClient) -> dict[str, str]:
    """Seed a CSRF cookie and return the matching header.

    The test client doesn't enforce CSRF by default; tests that do care
    build an enforcing client and mint a real token via bootstrap.
    """
    token = "test-csrf-token"
    client.cookies["pgeye_csrf"] = token
    return {"X-CSRFToken": token}


async def test_signup_creates_user_org_membership(
    client: AsyncClient, transactional_db: None
) -> None:
    """Follow signup through creation of the initial organization and owner membership."""
    h = await _csrf(client)
    r = await client.post(
        f"{ALLAUTH}/auth/signup",
        data={
            "email": "new@x.com",
            "password": "supersecret99",
            "full_name": "New Person",
            "organization_name": "Newco",
        },
        content_type="application/json",
        headers=h,
    )
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["status"] == 200
    assert body["meta"]["is_authenticated"] is True
    assert body["data"]["user"]["email"] == "new@x.com"

    from apps.accounts.models import Membership, User

    user = await User.objects.aget(email="new@x.com")
    assert user.full_name == "New Person"
    membership = await Membership.objects.select_related("organization").aget(user=user)
    assert membership.role == Membership.Role.OWNER
    assert membership.organization.slug == "newco"
    assert membership.organization.plan_id == "trial"

    boot = await client.get("/api/auth/bootstrap")
    assert boot.status_code == 200
    data = boot.json()
    assert data["user"]["email"] == "new@x.com"
    assert data["active_organization"] == "newco"
    assert [o["slug"] for o in data["organizations"]] == ["newco"]
    assert data["organizations"][0]["role"] == "owner"
    assert data["organizations"][0]["plan"] == "trial"


async def test_signup_without_org_name_gets_default_org(
    client: AsyncClient, transactional_db: None
) -> None:
    h = await _csrf(client)
    r = await client.post(
        f"{ALLAUTH}/auth/signup",
        data={"email": "solo@x.com", "password": "supersecret99"},
        content_type="application/json",
        headers=h,
    )
    assert r.status_code == 200, r.content

    from apps.accounts.models import Membership

    membership = await Membership.objects.select_related("organization").aget(
        user__email="solo@x.com"
    )
    assert membership.organization.name == "My Organization"
    assert membership.role == Membership.Role.OWNER


@override_settings(PGEYE_SIGNUP_MODE="invite_only")
async def test_signup_forbidden_when_invite_only(
    client: AsyncClient, transactional_db: None
) -> None:
    h = await _csrf(client)
    r = await client.post(
        f"{ALLAUTH}/auth/signup",
        data={"email": "nope@x.com", "password": "supersecret99"},
        content_type="application/json",
        headers=h,
    )
    assert r.status_code == 403

    from apps.accounts.models import User

    assert not await User.objects.filter(email="nope@x.com").aexists()


@override_settings(PGEYE_SIGNUP_MODE="closed")
async def test_signup_forbidden_when_closed(client: AsyncClient, transactional_db: None) -> None:
    h = await _csrf(client)
    r = await client.post(
        f"{ALLAUTH}/auth/signup",
        data={"email": "nope@x.com", "password": "supersecret99"},
        content_type="application/json",
        headers=h,
    )
    assert r.status_code == 403


async def test_signup_rejects_short_password(client: AsyncClient, transactional_db: None) -> None:
    h = await _csrf(client)
    r = await client.post(
        f"{ALLAUTH}/auth/signup",
        data={"email": "weak@x.com", "password": "short"},
        content_type="application/json",
        headers=h,
    )
    assert r.status_code == 400
    errors = r.json()["errors"]
    assert any(e.get("param") == "password" for e in errors)

    from apps.accounts.models import User

    assert not await User.objects.filter(email="weak@x.com").aexists()


async def test_signup_duplicate_email_creates_nothing(client: AsyncClient, user: User) -> None:
    """allauth's enumeration prevention means a duplicate signup doesn't
    error loudly - but it must never authenticate the caller or mint a
    second account/org."""
    from apps.accounts.models import Organization, User

    orgs_before = await Organization.objects.acount()
    h = await _csrf(client)
    r = await client.post(
        f"{ALLAUTH}/auth/signup",
        data={"email": user.email, "password": "anothersecret99"},
        content_type="application/json",
        headers=h,
    )
    body = r.json()
    assert not body.get("meta", {}).get("is_authenticated")
    assert await User.objects.filter(email=user.email).acount() == 1
    assert await Organization.objects.acount() == orgs_before


async def test_login_then_bootstrap_shows_user(
    client: AsyncClient, user: User, organization: Organization
) -> None:
    """Reuse the login session for the SPA bootstrap request."""
    h = await _csrf(client)
    r = await client.post(
        f"{ALLAUTH}/auth/login",
        data={"email": user.email, "password": "testpass123"},
        content_type="application/json",
        headers=h,
    )
    assert r.status_code == 200, r.content
    body = r.json()
    assert body["meta"]["is_authenticated"] is True
    assert body["data"]["user"]["email"] == user.email

    boot = await client.get("/api/auth/bootstrap")
    data = boot.json()
    assert data["user"]["email"] == user.email
    assert data["user"]["email_verified"] is True
    assert data["active_organization"] == organization.slug


async def test_login_with_bad_password(client: AsyncClient, user: User) -> None:
    h = await _csrf(client)
    r = await client.post(
        f"{ALLAUTH}/auth/login",
        data={"email": user.email, "password": "wrong"},
        content_type="application/json",
        headers=h,
    )
    assert r.status_code == 400
    errors = r.json()["errors"]
    assert any(e.get("param") == "password" for e in errors)


async def test_logout_clears_session(authed_client: AsyncClient) -> None:
    r = await authed_client.delete(
        f"{ALLAUTH}/auth/session", headers={"X-CSRFToken": "test-csrf-token"}
    )
    assert r.status_code == 401
    assert r.json()["meta"]["is_authenticated"] is False
    follow = await authed_client.get("/api/auth/bootstrap")
    assert follow.json()["user"] is None


async def test_bootstrap_anonymous_shape(client: AsyncClient, transactional_db: None) -> None:
    r = await client.get("/api/auth/bootstrap")
    assert r.status_code == 200
    body = r.json()
    assert body["user"] is None
    assert body["organizations"] == []
    assert body["active_organization"] is None
    assert body["signup_mode"] == "open"


async def test_bootstrap_authenticated_shape(
    authed_client: AsyncClient, user: User, organization: Organization
) -> None:
    """Check the profile, active organization and memberships in one bootstrap response."""
    r = await authed_client.get("/api/auth/bootstrap")
    assert r.status_code == 200
    body = r.json()
    assert body["user"]["email"] == user.email
    assert body["user"]["email_verified"] is True
    assert body["active_organization"] == organization.slug
    (org,) = body["organizations"]
    assert org["slug"] == organization.slug
    assert org["role"] == "owner"
    assert org["plan"] == "team"
    assert org["limits"] == {
        "ingest_enabled": True,
        "plan": "team",
        "max_targets": None,
        "history_minutes": 35 * 1440,
        "max_users": None,
        "notifications": True,
        "saml_sso": True,
    }


async def test_bootstrap_reports_unverified_email(
    client: AsyncClient, transactional_db: None
) -> None:
    """A user with no verified EmailAddress bootstraps as email_verified
    False - the SPA's VerifyBanner keys off this."""
    from importlib import import_module

    from django.conf import settings as dj_settings
    from django.contrib.auth import (
        BACKEND_SESSION_KEY,
        HASH_SESSION_KEY,
        SESSION_KEY,
    )

    from apps.accounts.models import User

    user = await sync_to_async(User.objects.create_user)(
        email="unverified@x.com", password="pw1234567890"
    )
    engine = import_module(dj_settings.SESSION_ENGINE)
    session = engine.SessionStore()
    session[SESSION_KEY] = str(user.pk)
    session[HASH_SESSION_KEY] = user.get_session_auth_hash()
    session[BACKEND_SESSION_KEY] = "django.contrib.auth.backends.ModelBackend"
    await sync_to_async(session.save)()
    client.cookies[dj_settings.SESSION_COOKIE_NAME] = session.session_key

    r = await client.get("/api/auth/bootstrap")
    assert r.json()["user"]["email_verified"] is False


def _csrf_enforcing_client() -> AsyncClient:
    from django.test import AsyncClient

    return AsyncClient(enforce_csrf_checks=True)


async def test_login_without_csrf_token_is_rejected(user: User, transactional_db: None) -> None:
    client = _csrf_enforcing_client()
    r = await client.post(
        f"{ALLAUTH}/auth/login",
        data={"email": user.email, "password": "testpass123"},
        content_type="application/json",
    )
    assert r.status_code == 403


async def test_logout_without_csrf_token_is_rejected(
    user: User, organization: Organization
) -> None:
    """Forced-logout CSRF: a cross-origin DELETE shouldn't end the victim's
    session."""
    from importlib import import_module

    from django.conf import settings as dj_settings
    from django.contrib.auth import (
        BACKEND_SESSION_KEY,
        HASH_SESSION_KEY,
        SESSION_KEY,
    )

    engine = import_module(dj_settings.SESSION_ENGINE)
    session = engine.SessionStore()
    session[SESSION_KEY] = str(user.pk)
    session[HASH_SESSION_KEY] = user.get_session_auth_hash()
    session[BACKEND_SESSION_KEY] = "django.contrib.auth.backends.ModelBackend"
    session["active_org"] = organization.slug
    await sync_to_async(session.save)()

    client = _csrf_enforcing_client()
    client.cookies[dj_settings.SESSION_COOKIE_NAME] = session.session_key

    r = await client.delete(f"{ALLAUTH}/auth/session")
    assert r.status_code == 403
    follow = await client.get("/api/auth/bootstrap")
    assert follow.json()["user"] is not None


async def test_signup_without_csrf_token_is_rejected(transactional_db: None) -> None:
    client = _csrf_enforcing_client()
    r = await client.post(
        f"{ALLAUTH}/auth/signup",
        data={"email": "csrf@x.com", "password": "supersecret99"},
        content_type="application/json",
    )
    assert r.status_code == 403

    from apps.accounts.models import User

    assert not await User.objects.filter(email="csrf@x.com").aexists()


async def test_bootstrap_sets_csrf_cookie(transactional_db: None) -> None:
    """The SPA reads ``pgeye_csrf`` out of document.cookie and echoes it as
    X-CSRFToken on every state-changing POST - including /_allauth/*. The
    bootstrap GET is the chokepoint that mints it."""
    from django.test import AsyncClient

    client = AsyncClient()
    r = await client.get("/api/auth/bootstrap")
    assert r.status_code == 200
    assert "pgeye_csrf" in r.cookies, r.cookies
    assert r.cookies["pgeye_csrf"].value, "csrf cookie value should not be empty"


async def test_bootstrap_csrf_cookie_unlocks_allauth_login(
    user: User, transactional_db: None
) -> None:
    """End-to-end shape of the SPA's bootstrap → login flow under CSRF
    enforcement."""
    client = _csrf_enforcing_client()
    r = await client.get("/api/auth/bootstrap")
    assert r.status_code == 200
    token = r.cookies["pgeye_csrf"].value
    assert token

    r = await client.post(
        f"{ALLAUTH}/auth/login",
        data={"email": user.email, "password": "testpass123"},
        content_type="application/json",
        headers={"X-CSRFToken": token},
    )
    assert r.status_code == 200, r.content
    assert r.json()["meta"]["is_authenticated"] is True


async def test_switch_organization(authed_client: AsyncClient, user: User) -> None:
    """An owner of multiple orgs can switch which one is active."""
    from apps.accounts.models import Membership, Organization

    other = await sync_to_async(Organization.objects.create)(
        name="Other", slug="other", created_by=user
    )
    await sync_to_async(Membership.objects.create)(
        user=user, organization=other, role=Membership.Role.MEMBER
    )
    r = await authed_client.post(
        "/api/auth/organizations/switch",
        data={"slug": "other"},
        content_type="application/json",
        headers={"X-CSRFToken": "test-csrf-token"},
    )
    assert r.status_code == 200
    assert r.json()["active_organization"] == "other"


async def test_switch_to_nonmember_org_forbidden(authed_client: AsyncClient) -> None:
    from apps.accounts.models import Organization, User

    outsider = await sync_to_async(User.objects.create_user)(
        email="z@z.com", password="otherpass99"
    )
    await sync_to_async(Organization.objects.create)(
        name="Forbidden", slug="forbidden", created_by=outsider
    )
    r = await authed_client.post(
        "/api/auth/organizations/switch",
        data={"slug": "forbidden"},
        content_type="application/json",
        headers={"X-CSRFToken": "test-csrf-token"},
    )
    assert r.status_code == 403
