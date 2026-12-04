from __future__ import annotations

import re
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from allauth.account.authentication import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from asgiref.sync import sync_to_async
from django.contrib import admin
from django.test import AsyncClient
from django.urls import reverse

from apps.accounts.admin_site import MFA_MAX_AGE

from .test_mfa import ALLAUTH, HEADERS, PASSWORD, _login, _logout, activate_totp, fresh_totp_code

if TYPE_CHECKING:
    from chancy import Chancy
    from django.test import Client

    from apps.accounts.models import User

ENROLL = "/app/profile?admin=2fa"


def _shift_authentication_records(client: AsyncClient, seconds: float) -> None:
    """Move session authentication timestamps without changing which factors were used."""
    session = client.session
    session[AUTHENTICATION_METHODS_SESSION_KEY] = [
        {**record, "at": record["at"] + seconds}
        for record in session[AUTHENTICATION_METHODS_SESSION_KEY]
    ]
    session.save()


async def test_admin_requires_mfa(authed_client: AsyncClient, user: User) -> None:
    """Exercise the admin gate with and without recent second-factor evidence."""
    user.is_staff = True
    await user.asave(update_fields=["is_staff"])
    await _logout(authed_client)
    login = reverse("admin:login")
    destination = reverse("admin:password_change")
    response = await authed_client.post(
        login, {"username": user.email, "password": PASSWORD, "next": destination}
    )
    assert urlsplit(response["Location"]).path == "/app/admin-login"
    assert (await authed_client.get(destination)).status_code == 302

    assert (await _login(authed_client, user.email)).status_code == 200
    assert (await authed_client.get(destination)).status_code == 302
    assert (await authed_client.get(login, {"next": destination}))["Location"] == ENROLL

    secret = await activate_totp(authed_client)
    challenge = await authed_client.get(destination, follow=True)
    last_url = urlsplit(challenge.redirect_chain[-1][0])
    assert last_url.path == "/app/admin-login"
    assert parse_qs(last_url.query) == {"next": [destination], "step": ["reauthenticate"]}
    codes = await authed_client.get(f"{ALLAUTH}/account/authenticators/recovery-codes")
    verified = await authed_client.post(
        f"{ALLAUTH}/auth/2fa/reauthenticate",
        {"code": codes.json()["data"]["unused_codes"][0]},
        content_type="application/json",
        headers=HEADERS,
    )
    assert verified.status_code == 200
    assert (await authed_client.get(destination)).status_code == 200
    assert (await authed_client.get(login, {"next": destination}))["Location"] == destination
    assert (await authed_client.get(login, {"next": "/admin/?q=test"}))[
        "Location"
    ] == "/admin/?q=test"
    for unsafe in ("//example.net/", "/admin/%2e%2e/login", login):
        assert (await authed_client.get(login, {"next": unsafe}))["Location"] == reverse(
            "admin:index"
        )

    await _logout(authed_client)
    assert (await _login(authed_client, user.email)).status_code == 401
    assert (await authed_client.get(destination)).status_code == 302
    resume = await authed_client.get(login, {"next": destination})
    assert "step" not in parse_qs(urlsplit(resume["Location"]).query)
    pending = await authed_client.get(f"{ALLAUTH}/auth/session")
    assert pending.status_code == 401
    assert any(
        flow["id"] == "mfa_authenticate" and flow.get("is_pending")
        for flow in pending.json()["data"]["flows"]
    )
    result = await authed_client.post(
        f"{ALLAUTH}/auth/2fa/authenticate",
        {"code": await fresh_totp_code(secret)},
        content_type="application/json",
        headers=HEADERS,
    )
    assert result.status_code == 200
    assert (await authed_client.get(destination)).status_code == 200

    await sync_to_async(_shift_authentication_records)(authed_client, -MFA_MAX_AGE - 1)
    assert (await authed_client.get(destination)).status_code == 302
    stale = await authed_client.get(login, {"next": destination})
    assert parse_qs(urlsplit(stale["Location"]).query)["step"] == ["reauthenticate"]
    await sync_to_async(_shift_authentication_records)(authed_client, MFA_MAX_AGE + 1)
    assert (await authed_client.get(destination)).status_code == 200

    await Authenticator.objects.filter(user=user).adelete()
    assert (await authed_client.get(destination)).status_code == 302
    assert (await authed_client.get(login, {"next": destination}))["Location"] == ENROLL


async def test_totp_enrollment_ends_other_sessions(authed_client: AsyncClient, user: User) -> None:
    """Enroll TOTP in one session and check access from a pre-existing session."""
    await _logout(authed_client)
    assert (await _login(authed_client, user.email)).status_code == 200
    other = AsyncClient()
    assert (await _login(other, user.email)).status_code == 200
    bystander = AsyncClient()
    stranger = await sync_to_async(type(user).objects.create_user)(
        email="stranger@x.com", password=PASSWORD
    )
    await EmailAddress.objects.acreate(
        user=stranger, email=stranger.email, primary=True, verified=True
    )
    assert (await _login(bystander, stranger.email)).status_code == 200

    await activate_totp(authed_client)

    session = f"{ALLAUTH}/auth/session"
    assert (await authed_client.get(session)).status_code == 200
    assert (await other.get(session)).status_code == 401
    assert (await bystander.get(session)).status_code == 200


INLINE_SCRIPT = re.compile(r"<script(?![^>]*\bsrc=)(?![^>]*application/json)[^>]*>", re.I)
INLINE_HANDLER = re.compile(r"<[^>]*\son[a-z]+\s*=", re.I)


def test_admin_pages_work_without_inline_scripts(
    admin_client: Client, admin_user: User, chancy_app: Chancy
) -> None:
    """The admin's policy has no 'unsafe-inline' for scripts, so no page it
    serves may depend on one."""
    urls = [
        reverse("admin:index"),
        reverse("admin:password_change"),
        reverse("admin:accounts_user_change", args=[admin_user.pk]),
    ]
    for model in admin.site._registry:
        name = f"admin:{model._meta.app_label}_{model._meta.model_name}"
        urls += [reverse(f"{name}_changelist"), reverse(f"{name}_add")]
    for url in urls:
        response = admin_client.get(url)
        if response.status_code == 403:  # read-only models have no add page
            continue
        assert response.status_code == 200, url
        script_src = response["Content-Security-Policy"].split("script-src")[1].split(";")[0]
        assert script_src.strip() == "'self'", url
        html = response.content.decode()
        assert not INLINE_SCRIPT.search(html), url
        assert not INLINE_HANDLER.search(html), url


async def test_admin_login_rejects_nonstaff(authed_client: AsyncClient) -> None:
    assert (await authed_client.get(reverse("admin:login"))).status_code == 403
