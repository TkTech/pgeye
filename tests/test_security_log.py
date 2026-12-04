from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import uuid4

from asgiref.sync import sync_to_async

from apps.accounts.models import User
from apps.audit.logger import audit, audit_user
from apps.audit.models import AuditLogEntry

from .test_mfa import ALLAUTH, HEADERS, PASSWORD, activate_totp

if TYPE_CHECKING:
    from django.test import AsyncClient
    from django.test.client import _MonkeyPatchedASGIResponse as ClientResponse

    from apps.accounts.models import Organization


def _csrf(client: AsyncClient) -> None:
    client.cookies["pgeye_csrf"] = "test-csrf-token"


async def _login(client: AsyncClient, email: str, password: str = PASSWORD) -> ClientResponse:
    """Sign in through allauth so its authentication signals reach the security log."""
    _csrf(client)
    return await client.post(
        f"{ALLAUTH}/auth/login",
        data={"email": email, "password": password},
        content_type="application/json",
        headers=HEADERS,
    )


async def test_successful_login_writes_auth_login(client: AsyncClient, user: User) -> None:
    r = await _login(client, user.email)
    assert r.status_code == 200, r.content

    r = await client.get("/api/audit/me")
    assert r.status_code == 200
    logins = [e for e in r.json()["items"] if e["action"] == "auth.login"]
    assert len(logins) == 1
    assert logins[0]["metadata"] == {"method": "password"}
    assert logins[0]["actor_email"] == user.email


async def test_failed_login_existing_email_is_logged(client: AsyncClient, user: User) -> None:
    r = await _login(client, user.email, password="wrong-password")
    assert r.status_code == 400

    entry = await AuditLogEntry.objects.aget(user=user, action="auth.login_failed")
    assert entry.organization_id is None
    assert await AuditLogEntry.objects.filter(user=user, action="auth.login_failed").acount() == 1


async def test_failed_login_unknown_email_writes_nothing(
    client: AsyncClient, transactional_db: None
) -> None:
    r = await _login(client, "ghost@nowhere.test", password="wrong-password")
    assert r.status_code == 400
    assert await AuditLogEntry.objects.acount() == 0


async def test_password_change_writes_auth_password_changed(
    authed_client: AsyncClient, user: User
) -> None:
    r = await authed_client.post(
        f"{ALLAUTH}/account/password/change",
        data={"current_password": PASSWORD, "new_password": "brand-new-pw-123"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content

    r = await authed_client.get("/api/audit/me")
    actions = [e["action"] for e in r.json()["items"]]
    assert "auth.password_changed" in actions


async def test_mfa_activation_writes_mfa_added_entries(
    authed_client: AsyncClient, user: User
) -> None:
    """Enroll a second factor and inspect the personal audit trail."""
    await activate_totp(authed_client)

    def _types() -> list[str]:
        """Return the security event types visible to this user."""
        return sorted(
            e.metadata["authenticator_type"]
            for e in AuditLogEntry.objects.filter(user=user, action="auth.mfa_added")
        )

    assert await sync_to_async(_types)() == ["recovery_codes", "totp"]


async def test_audit_me_requires_auth(client: AsyncClient, transactional_db: None) -> None:
    r = await client.get("/api/audit/me")
    assert r.status_code == 401


async def test_audit_me_scoped_to_requesting_user(authed_client: AsyncClient, user: User) -> None:
    """Read personal audit events while another user's entries exist."""
    other = await sync_to_async(User.objects.create_user)(
        email=f"other-{uuid4().hex[:6]}@x.com", password="otherpass9999"
    )

    def _seed() -> None:
        """Seed personal audit entries for the isolation check."""
        audit_user(user, "auth.login", method="password")
        audit_user(other, "auth.login", method="password")
        audit_user(other, "auth.password_changed")

    await sync_to_async(_seed)()

    r = await authed_client.get("/api/audit/me")
    items = r.json()["items"]
    assert [e["action"] for e in items] == ["auth.login"]
    assert all(e["actor_email"] == user.email for e in items)


async def test_org_feed_unaffected_by_user_scoped_entries(
    authed_client: AsyncClient, user: User, organization: Organization
) -> None:
    """Mix personal and organization events before requesting the organization feed."""

    def _seed() -> None:
        """Create organization and personal entries in the same audit table."""
        audit_user(user, "auth.login", method="password")
        audit(organization, user, "member.invited", label="someone@x.com")

    await sync_to_async(_seed)()

    r = await authed_client.get("/api/audit")
    assert r.status_code == 200, r.content
    assert [e["action"] for e in r.json()["items"]] == ["member.invited"]
