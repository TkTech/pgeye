from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import struct
import time
from typing import TYPE_CHECKING, NotRequired, TypedDict

if TYPE_CHECKING:
    from django.test import AsyncClient
    from django.test.client import _MonkeyPatchedASGIResponse as ClientResponse

    from apps.accounts.models import User

ALLAUTH = "/_allauth/browser/v1"
HEADERS = {"X-CSRFToken": "test-csrf-token"}
PASSWORD = "testpass123"

TOTP_PERIOD = 30


def totp_code(secret: str, at: float | None = None) -> str:
    """RFC 6238: HMAC-SHA1 over the 30s time counter, 6 digits."""
    counter = int((time.time() if at is None else at) // TOTP_PERIOD)
    key = base64.b32decode(secret.encode("ascii"), casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{value % 10**6:06d}"


async def fresh_totp_code(secret: str) -> str:
    """allauth's default TOTP tolerance is 0 (current window only), so wait
    out a window edge rather than hand back a code about to expire."""
    remaining = TOTP_PERIOD - (time.time() % TOTP_PERIOD)
    if remaining < 2:
        await asyncio.sleep(remaining)
    return totp_code(secret)


async def reauthenticate(client: AsyncClient, password: str = PASSWORD) -> None:
    """Refresh the password authentication record for a protected MFA action."""
    r = await client.post(
        f"{ALLAUTH}/auth/reauthenticate",
        data={"password": password},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content


async def activate_totp(client: AsyncClient, password: str = PASSWORD) -> str:
    """Reauthenticate, fetch the provisioning secret, confirm with a
    computed code. Returns the secret."""
    await reauthenticate(client, password)
    r = await client.get(f"{ALLAUTH}/account/authenticators/totp")
    assert r.status_code == 404, r.content
    secret = r.json()["meta"]["secret"]
    assert secret
    r = await client.post(
        f"{ALLAUTH}/account/authenticators/totp",
        data={"code": await fresh_totp_code(secret)},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    return secret


async def _logout(client: AsyncClient) -> None:
    r = await client.delete(f"{ALLAUTH}/auth/session", headers=HEADERS)
    assert r.status_code == 401


async def _login(client: AsyncClient, email: str, password: str = PASSWORD) -> ClientResponse:
    return await client.post(
        f"{ALLAUTH}/auth/login",
        data={"email": email, "password": password},
        content_type="application/json",
        headers=HEADERS,
    )


class Flow(TypedDict):
    id: str
    is_pending: NotRequired[bool]


class FlowData(TypedDict):
    flows: list[Flow]


class FlowResponse(TypedDict):
    data: FlowData


def _flows_by_id(body: FlowResponse) -> dict[str, Flow]:
    return {flow["id"]: flow for flow in body["data"]["flows"]}


async def test_totp_activation_lists_totp_and_recovery_codes(authed_client: AsyncClient) -> None:
    await activate_totp(authed_client)

    r = await authed_client.get(f"{ALLAUTH}/account/authenticators")
    assert r.status_code == 200
    types = sorted(a["type"] for a in r.json()["data"])
    assert types == ["recovery_codes", "totp"]


async def test_totp_activation_requires_recent_reauthentication(authed_client: AsyncClient) -> None:
    """The crafted test session has no authentication record, so activation
    is gated behind the reauthenticate flow until a password is presented."""
    r = await authed_client.get(f"{ALLAUTH}/account/authenticators/totp")
    assert r.status_code == 404
    secret = r.json()["meta"]["secret"]

    r = await authed_client.post(
        f"{ALLAUTH}/account/authenticators/totp",
        data={"code": await fresh_totp_code(secret)},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 401
    assert "reauthenticate" in _flows_by_id(r.json())

    r = await authed_client.get(f"{ALLAUTH}/account/authenticators")
    assert r.json()["data"] == []


async def test_login_gated_until_totp_code(authed_client: AsyncClient, user: User) -> None:
    """Check access between password submission and a successful TOTP challenge."""
    secret = await activate_totp(authed_client)
    await _logout(authed_client)

    r = await _login(authed_client, user.email)
    assert r.status_code == 401, r.content
    body = r.json()
    assert body["meta"]["is_authenticated"] is False
    assert _flows_by_id(body)["mfa_authenticate"]["is_pending"] is True

    boot = await authed_client.get("/api/auth/bootstrap")
    assert boot.json()["user"] is None

    r = await authed_client.post(
        f"{ALLAUTH}/auth/2fa/authenticate",
        data={"code": await fresh_totp_code(secret)},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    assert r.json()["meta"]["is_authenticated"] is True

    boot = await authed_client.get("/api/auth/bootstrap")
    assert boot.json()["user"]["email"] == user.email


async def test_wrong_code_at_2fa_stage_stays_unauthenticated(
    authed_client: AsyncClient, user: User
) -> None:
    secret = await activate_totp(authed_client)
    await _logout(authed_client)

    r = await _login(authed_client, user.email)
    assert r.status_code == 401

    wrong = f"{(int(await fresh_totp_code(secret)) + 1) % 10**6:06d}"
    r = await authed_client.post(
        f"{ALLAUTH}/auth/2fa/authenticate",
        data={"code": wrong},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400, r.content

    boot = await authed_client.get("/api/auth/bootstrap")
    assert boot.json()["user"] is None


async def test_recovery_code_completes_login_and_is_burned(
    authed_client: AsyncClient, user: User
) -> None:
    """Attempt to reuse the same recovery code after completing login."""
    await activate_totp(authed_client)

    r = await authed_client.get(f"{ALLAUTH}/account/authenticators/recovery-codes")
    assert r.status_code == 200, r.content
    data = r.json()["data"]
    codes = data["unused_codes"]
    initial_unused = data["unused_code_count"]
    assert codes and initial_unused == len(codes)

    await _logout(authed_client)
    r = await _login(authed_client, user.email)
    assert r.status_code == 401

    r = await authed_client.post(
        f"{ALLAUTH}/auth/2fa/authenticate",
        data={"code": codes[0]},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    assert r.json()["meta"]["is_authenticated"] is True

    r = await authed_client.get(f"{ALLAUTH}/account/authenticators")
    rc = next(a for a in r.json()["data"] if a["type"] == "recovery_codes")
    assert rc["unused_code_count"] == initial_unused - 1


async def test_deactivate_totp_removes_login_gate(authed_client: AsyncClient, user: User) -> None:
    """Sign in again after removing the enrolled TOTP factor."""
    await activate_totp(authed_client)

    await reauthenticate(authed_client)
    r = await authed_client.delete(f"{ALLAUTH}/account/authenticators/totp", headers=HEADERS)
    assert r.status_code == 200, r.content

    r = await authed_client.get(f"{ALLAUTH}/account/authenticators")
    assert r.json()["data"] == []

    await _logout(authed_client)
    r = await _login(authed_client, user.email)
    assert r.status_code == 200, r.content
    assert r.json()["meta"]["is_authenticated"] is True
