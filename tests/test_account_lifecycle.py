from __future__ import annotations

import re
import time
from importlib import import_module
from typing import TYPE_CHECKING
from urllib.parse import unquote
from uuid import uuid4

from allauth.account.models import EmailAddress
from asgiref.sync import sync_to_async
from django.core import mail
from django.test import override_settings

from apps.accounts.models import Membership, Organization, User

if TYPE_CHECKING:
    from django.core.mail.message import EmailMessage
    from django.test import AsyncClient
    from django.test.client import _MonkeyPatchedASGIResponse as ClientResponse

ALLAUTH = "/_allauth/browser/v1"
HEADERS = {"X-CSRFToken": "test-csrf-token"}


def _csrf(client: AsyncClient) -> None:
    client.cookies["pgeye_csrf"] = "test-csrf-token"


def _extract_key(message: EmailMessage) -> str:
    """Pull the verification/reset key out of an emailed link, undoing the
    URL-encoding the browser would when the SPA reads the query param."""
    match = re.search(r"[?&]key=([^\s&\"']+)", str(message.body))
    assert match, f"no key found in email body:\n{message.body}"
    return unquote(match.group(1))


async def _login(client: AsyncClient, user: User, *, social_login_at: float | None = None) -> None:
    """Drop a session cookie for ``user`` on the client."""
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
    if social_login_at is not None:
        session["account_authentication_methods"] = [
            {"method": "socialaccount", "at": social_login_at, "provider": "saml"}
        ]
    await sync_to_async(session.save)()
    client.cookies[dj_settings.SESSION_COOKIE_NAME] = session.session_key
    _csrf(client)


async def _signup(
    client: AsyncClient, email: str, password: str = "verifypass99"
) -> ClientResponse:
    """Register through the public signup flow with a CSRF cookie."""
    _csrf(client)
    r = await client.post(
        f"{ALLAUTH}/auth/signup",
        data={"email": email, "password": password},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 401, r.content
    assert {"id": "verify_email", "is_pending": True} in r.json()["data"]["flows"]
    return r


async def test_signup_sends_verification_email(client: AsyncClient, transactional_db: None) -> None:
    mail.outbox = []
    await _signup(client, "verify@x.com")
    assert len(mail.outbox) == 1
    assert "confirm" in mail.outbox[0].subject.lower()
    assert mail.outbox[0].to == ["verify@x.com"]

    boot = await client.get("/api/auth/bootstrap")
    assert boot.json()["user"] is None
    denied = await client.post(
        "/api/targets", data={"name": "pending"}, content_type="application/json", headers=HEADERS
    )
    assert denied.status_code == 401


async def test_verify_email_marks_address_verified(
    client: AsyncClient, transactional_db: None
) -> None:
    mail.outbox = []
    email = f"u-{uuid4().hex[:6]}@x.com"
    await _signup(client, email)
    mail.outbox.clear()
    pending = await client.post(
        f"{ALLAUTH}/auth/login",
        data={"email": email, "password": "verifypass99"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert pending.status_code == 401
    assert {"id": "verify_email", "is_pending": True} in pending.json()["data"]["flows"]
    assert len(mail.outbox) == 1
    key = _extract_key(mail.outbox[0])

    r = await client.post(
        f"{ALLAUTH}/auth/email/verify",
        data={"key": key},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 401, r.content
    assert await EmailAddress.objects.filter(
        user__email=email, email=email, verified=True
    ).aexists()
    login = await client.post(
        f"{ALLAUTH}/auth/login",
        data={"email": email, "password": "verifypass99"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert login.status_code == 200, login.content
    boot = await client.get("/api/auth/bootstrap")
    assert boot.json()["user"]["email_verified"] is True
    assert boot.json()["organizations"][0]["role"] == "owner"
    created = await client.post(
        "/api/targets", data={"name": "verified"}, content_type="application/json", headers=HEADERS
    )
    assert created.status_code == 201


async def test_verify_email_invalid_key(client: AsyncClient, transactional_db: None) -> None:
    await _signup(client, f"u-{uuid4().hex[:6]}@x.com")
    r = await client.post(
        f"{ALLAUTH}/auth/email/verify",
        data={"key": "totally-bogus"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400


async def test_password_reset_flow(client: AsyncClient, transactional_db: None) -> None:
    """Redeem the emailed reset token and sign in with the replacement password."""
    _csrf(client)
    email = f"r-{uuid4().hex[:6]}@x.com"
    user = await sync_to_async(User.objects.create_user)(email=email, password="oldpw1234567")
    await EmailAddress.objects.acreate(user=user, email=email, primary=True, verified=True)

    mail.outbox = []
    r = await client.post(
        f"{ALLAUTH}/auth/password/request",
        data={"email": email},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    assert len(mail.outbox) == 1
    key = _extract_key(mail.outbox[0])

    r = await client.post(
        f"{ALLAUTH}/auth/password/reset",
        data={"key": key, "password": "brandnewpw1234"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 401, r.content
    user = await User.objects.aget(email=email)
    assert await sync_to_async(user.check_password)("brandnewpw1234")

    r = await client.post(
        f"{ALLAUTH}/auth/login",
        data={"email": email, "password": "brandnewpw1234"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    assert r.json()["meta"]["is_authenticated"] is True


async def test_password_reset_invalid_key(client: AsyncClient, transactional_db: None) -> None:
    _csrf(client)
    r = await client.post(
        f"{ALLAUTH}/auth/password/reset",
        data={"key": "bogus", "password": "brandnewpw1234"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400


async def test_password_reset_weak_password_keeps_old(
    client: AsyncClient, transactional_db: None
) -> None:
    """Attempt a weak replacement and then authenticate with the original password."""
    _csrf(client)
    email = f"r-{uuid4().hex[:6]}@x.com"
    await sync_to_async(User.objects.create_user)(email=email, password="oldpw1234567")

    mail.outbox = []
    await client.post(
        f"{ALLAUTH}/auth/password/request",
        data={"email": email},
        content_type="application/json",
        headers=HEADERS,
    )
    key = _extract_key(mail.outbox[0])

    r = await client.post(
        f"{ALLAUTH}/auth/password/reset",
        data={"key": key, "password": "short"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400
    user = await User.objects.aget(email=email)
    assert await sync_to_async(user.check_password)("oldpw1234567")


async def test_change_password_with_correct_current(
    client: AsyncClient, transactional_db: None
) -> None:
    user = await sync_to_async(User.objects.create_user)(
        email=f"cp-{uuid4().hex[:6]}@x.com", password="oldpw1234567"
    )
    await _login(client, user)
    r = await client.post(
        f"{ALLAUTH}/account/password/change",
        data={"current_password": "oldpw1234567", "new_password": "newerpw1234567"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    user = await User.objects.aget(pk=user.pk)
    assert await sync_to_async(user.check_password)("newerpw1234567")


async def test_password_change_notifies_the_account_holder(
    client: AsyncClient, transactional_db: None
) -> None:
    """Check the message delivered to the owner after a password change."""

    def _make_user() -> User:
        """Create the verified account whose password the test will change."""
        u = User.objects.create_user(email=f"cp-{uuid4().hex[:6]}@x.com", password="oldpw1234567")
        EmailAddress.objects.create(user=u, email=u.email, primary=True, verified=True)
        return u

    user = await sync_to_async(_make_user)()
    await _login(client, user)
    mail.outbox = []
    r = await client.post(
        f"{ALLAUTH}/account/password/change",
        data={"current_password": "oldpw1234567", "new_password": "newerpw1234567"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    assert [message.to for message in mail.outbox] == [[user.email]]
    assert "password has been changed" in mail.outbox[0].body.lower()


async def test_change_password_wrong_current(client: AsyncClient, transactional_db: None) -> None:
    user = await sync_to_async(User.objects.create_user)(
        email=f"cp-{uuid4().hex[:6]}@x.com", password="oldpw1234567"
    )
    await _login(client, user)
    r = await client.post(
        f"{ALLAUTH}/account/password/change",
        data={"current_password": "wrong", "new_password": "newerpw1234567"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400
    user = await User.objects.aget(pk=user.pk)
    assert await sync_to_async(user.check_password)("oldpw1234567")


async def test_email_change_swaps_after_verification(
    client: AsyncClient, transactional_db: None
) -> None:
    """ACCOUNT_CHANGE_EMAIL: adding a new address and verifying it replaces
    the old one - same swap-with-proof semantics the bespoke flow had."""

    def _make_user() -> User:
        """Create a verified account that can request an email change."""
        u = User.objects.create_user(email=f"ec-{uuid4().hex[:6]}@x.com", password="pw1234567890")
        EmailAddress.objects.create(user=u, email=u.email, primary=True, verified=True)
        return u

    user = await sync_to_async(_make_user)()
    old_email = user.email
    new_email = f"new-{uuid4().hex[:6]}@x.com"
    await _login(client, user)

    mail.outbox = []
    r = await client.post(
        f"{ALLAUTH}/account/email",
        data={"email": new_email},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == [new_email]
    user = await User.objects.aget(pk=user.pk)
    assert user.email == old_email

    key = _extract_key(mail.outbox[0])
    r = await client.post(
        f"{ALLAUTH}/auth/email/verify",
        data={"key": key},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content

    user = await User.objects.aget(pk=user.pk)
    assert user.email == new_email
    addresses = [a async for a in EmailAddress.objects.filter(user=user)]
    assert [(a.email, a.verified, a.primary) for a in addresses] == [(new_email, True, True)]


async def test_email_change_to_taken_address_never_swaps(
    client: AsyncClient, transactional_db: None
) -> None:
    """Enumeration prevention means adding a taken address 200s quietly,
    but verification refuses to complete - the swap can never happen."""
    user = await sync_to_async(User.objects.create_user)(
        email=f"ec-{uuid4().hex[:6]}@x.com", password="pw1234567890"
    )
    old_email = user.email
    taken_email = f"taken-{uuid4().hex[:6]}@x.com"

    def _make_taken() -> None:
        """Reserve the requested email on a separate verified account."""
        taken = User.objects.create_user(email=taken_email, password="pw1234567890")
        EmailAddress.objects.create(user=taken, email=taken.email, primary=True, verified=True)

    await sync_to_async(_make_taken)()
    await _login(client, user)
    mail.outbox = []
    r = await client.post(
        f"{ALLAUTH}/account/email",
        data={"email": taken_email},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200

    if mail.outbox:
        key = _extract_key(mail.outbox[0])
        r = await client.post(
            f"{ALLAUTH}/auth/email/verify",
            data={"key": key},
            content_type="application/json",
            headers=HEADERS,
        )
        assert r.status_code == 400

    user = await User.objects.aget(pk=user.pk)
    assert user.email == old_email


async def test_update_profile(client: AsyncClient, transactional_db: None) -> None:
    user = await sync_to_async(User.objects.create_user)(
        email=f"p-{uuid4().hex[:6]}@x.com", password="pw123pw123"
    )
    await _login(client, user)
    r = await client.post(
        "/api/auth/profile",
        data={"full_name": "Alice Doe", "locale": "en"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    assert r.json()["full_name"] == "Alice Doe"
    assert r.json()["locale"] == "en"


async def test_update_profile_rejects_unsupported_locale(
    client: AsyncClient, transactional_db: None
) -> None:
    user = await sync_to_async(User.objects.create_user)(
        email=f"p-{uuid4().hex[:6]}@x.com", password="pw123pw123"
    )
    await _login(client, user)
    r = await client.post(
        "/api/auth/profile",
        data={"locale": "fr"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400, r.content


async def test_delete_account_with_email_confirmation(
    client: AsyncClient, transactional_db: None
) -> None:
    user = await sync_to_async(User.objects.create_user)(
        email=f"del-{uuid4().hex[:6]}@x.com", password="pw1234567890"
    )
    await _login(client, user)
    r = await client.delete(
        "/api/auth/account",
        data={"confirm_email": user.email},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200
    assert not await User.objects.filter(pk=user.pk).aexists()


@override_settings(ACCOUNT_REAUTHENTICATION_REQUIRED=True)
async def test_delete_account_requires_recent_authentication(
    client: AsyncClient, transactional_db: None
) -> None:
    """Try deletion before and after refreshing the authentication record."""
    user = await sync_to_async(User.objects.create_user)(
        email=f"del-{uuid4().hex[:6]}@x.com", password="pw1234567890"
    )
    await _login(client, user)

    async def _delete() -> ClientResponse:
        return await client.delete(
            "/api/auth/account",
            data={"confirm_email": user.email},
            content_type="application/json",
            headers=HEADERS,
        )

    stale = await _delete()
    assert stale.status_code == 401
    assert stale.json()["detail"] == "reauthentication_required"
    assert await User.objects.filter(pk=user.pk).aexists()

    confirmed = await client.post(
        f"{ALLAUTH}/auth/reauthenticate",
        data={"password": "pw1234567890"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert confirmed.status_code == 200, confirmed.content
    assert (await _delete()).status_code == 200
    assert not await User.objects.filter(pk=user.pk).aexists()


async def test_delete_account_refused_if_only_owner_with_other_members(
    client: AsyncClient, transactional_db: None
) -> None:
    """Keep other members' organization intact when its only owner requests deletion."""
    owner = await sync_to_async(User.objects.create_user)(
        email=f"owner-{uuid4().hex[:6]}@x.com", password="pw1234567890"
    )
    member = await sync_to_async(User.objects.create_user)(
        email=f"member-{uuid4().hex[:6]}@x.com", password="pw1234567890"
    )
    org = await sync_to_async(Organization.objects.create)(
        name="Org", slug=f"org-{uuid4().hex[:6]}", created_by=owner
    )
    await sync_to_async(Membership.objects.create)(
        user=owner, organization=org, role=Membership.Role.OWNER
    )
    await sync_to_async(Membership.objects.create)(
        user=member, organization=org, role=Membership.Role.MEMBER
    )
    await _login(client, owner)
    r = await client.delete(
        "/api/auth/account",
        data={"confirm_email": owner.email},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400
    assert "only owner" in r.json()["detail"].lower()
    assert await User.objects.filter(pk=owner.pk).aexists()


async def test_delete_account_allowed_for_only_owner_alone(
    client: AsyncClient, transactional_db: None
) -> None:
    """Sole owner of an org with no other members can self-delete (the org goes away too)."""
    owner = await sync_to_async(User.objects.create_user)(
        email=f"owner-{uuid4().hex[:6]}@x.com", password="pw1234567890"
    )
    org = await sync_to_async(Organization.objects.create)(
        name="Solo", slug=f"solo-{uuid4().hex[:6]}", created_by=owner
    )
    await sync_to_async(Membership.objects.create)(
        user=owner, organization=org, role=Membership.Role.OWNER
    )
    await _login(client, owner)
    r = await client.delete(
        "/api/auth/account",
        data={"confirm_email": owner.email},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200
    assert not await User.objects.filter(pk=owner.pk).aexists()
    assert not await Organization.objects.filter(pk=org.pk).aexists()


@override_settings(ACCOUNT_REAUTHENTICATION_REQUIRED=True)
async def test_delete_account_sso_only_with_email_confirmation(
    client: AsyncClient, transactional_db: None
) -> None:
    """A passwordless account needs a fresh authentication and its matching email."""
    user = await sync_to_async(User.objects.create_user)(email=f"sso-{uuid4().hex[:6]}@x.com")

    def _strip() -> None:
        user.set_unusable_password()
        user.save()

    await sync_to_async(_strip)()
    for last_login in (None, time.time() - 3600):
        await _login(client, user, social_login_at=last_login)
        stale = await client.delete(
            "/api/auth/account",
            data={"confirm_email": user.email},
            content_type="application/json",
            headers=HEADERS,
        )
        assert stale.status_code == 401
        assert await User.objects.filter(pk=user.pk).aexists()

    await _login(client, user, social_login_at=time.time())
    r = await client.delete(
        "/api/auth/account",
        data={"confirm_email": user.email},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200
    assert not await User.objects.filter(pk=user.pk).aexists()


async def test_delete_account_sso_only_wrong_email(
    client: AsyncClient, transactional_db: None
) -> None:
    """Require an SSO-only user to confirm the email of the account being deleted."""
    user = await sync_to_async(User.objects.create_user)(email=f"sso-{uuid4().hex[:6]}@x.com")

    def _strip() -> None:
        user.set_unusable_password()
        user.save()

    await sync_to_async(_strip)()
    await _login(client, user)
    r = await client.delete(
        "/api/auth/account",
        data={"confirm_email": "not-my@email.com"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400
    assert await User.objects.filter(pk=user.pk).aexists()
