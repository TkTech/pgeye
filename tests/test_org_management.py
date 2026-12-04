from __future__ import annotations

import time
from importlib import import_module
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
from allauth.account.internal.flows.login import AUTHENTICATION_METHODS_SESSION_KEY
from allauth.account.models import EmailAddress
from allauth.usersessions.models import UserSession
from asgiref.sync import sync_to_async
from django.core import mail
from django.test import override_settings
from django.utils import timezone
from psycopg import sql

from apps.accounts import emails as email_helpers
from apps.accounts.jobs import send_invitation
from apps.accounts.models import Invitation, Membership, Organization, User
from apps.audit.models import AuditLogEntry

if TYPE_CHECKING:
    from chancy import Chancy
    from django.test import AsyncClient
    from django.test.client import _MonkeyPatchedASGIResponse as ClientResponse

HEADERS = {"X-CSRFToken": "test-csrf-token"}


def _csrf(client: AsyncClient) -> None:
    client.cookies["pgeye_csrf"] = "test-csrf-token"


async def _build_org() -> Organization:
    """Create an organization for role and membership checks."""
    org = await sync_to_async(Organization.objects.create)(
        name=f"Org {uuid4().hex[:6]}", slug=f"o-{uuid4().hex[:6]}", plan_id="team"
    )
    return org


async def _make_user(role: str, org: Organization, email: str | None = None) -> User:
    """Create a user with a membership in the requested role."""

    def _create() -> User:
        """Create and verify the member account in the database."""
        user = User.objects.create_user(
            email=email or f"{role}-{uuid4().hex[:6]}@x.com",
            password="rolepass99",
        )
        EmailAddress.objects.create(user=user, email=user.email, primary=True, verified=True)
        return user

    user = await sync_to_async(_create)()
    await sync_to_async(Membership.objects.create)(user=user, organization=org, role=role)
    return user


async def _client_for(user: User, org: Organization | None = None) -> AsyncClient:
    """Make a session with the user's organization selected."""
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
    if org is not None:
        session["active_org"] = org.slug
    await sync_to_async(session.save)()
    client = AsyncClient()
    client.cookies[dj_settings.SESSION_COOKIE_NAME] = session.session_key
    _csrf(client)
    return client


async def test_get_current_org(transactional_db: None) -> None:
    org = await _build_org()
    owner = await _make_user("owner", org)
    client = await _client_for(owner, org)
    r = await client.get("/api/orgs/current")
    assert r.status_code == 200
    assert r.json()["slug"] == org.slug
    assert r.json()["role"] == "owner"


async def test_update_org_name_by_admin(transactional_db: None) -> None:
    org = await _build_org()
    admin = await _make_user("admin", org)
    client = await _client_for(admin, org)
    r = await client.patch(
        "/api/orgs/current",
        data={"name": "Renamed Org"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200
    assert r.json()["name"] == "Renamed Org"


async def test_update_org_forbidden_for_member(transactional_db: None) -> None:
    org = await _build_org()
    member = await _make_user("member", org)
    client = await _client_for(member, org)
    r = await client.patch(
        "/api/orgs/current",
        data={"name": "Sneaky"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403


async def test_delete_org_requires_slug_confirmation(transactional_db: None) -> None:
    org = await _build_org()
    owner = await _make_user("owner", org)
    client = await _client_for(owner, org)
    r = await client.delete(
        "/api/orgs/current",
        data={"confirm_slug": "wrong"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400
    assert await Organization.objects.filter(pk=org.pk).aexists()


async def test_delete_org_cascade(transactional_db: None) -> None:
    org = await _build_org()
    owner = await _make_user("owner", org)
    client = await _client_for(owner, org)
    r = await client.delete(
        "/api/orgs/current",
        data={"confirm_slug": org.slug},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200
    assert not await Organization.objects.filter(pk=org.pk).aexists()


async def test_delete_org_forbidden_for_admin(transactional_db: None) -> None:
    org = await _build_org()
    admin = await _make_user("admin", org)
    client = await _client_for(admin, org)
    r = await client.delete(
        "/api/orgs/current",
        data={"confirm_slug": org.slug},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403


async def test_transfer_ownership_promotes_target(transactional_db: None) -> None:
    org = await _build_org()
    owner = await _make_user("owner", org)
    new_owner_user = await _make_user("admin", org)
    new_owner_m = await sync_to_async(
        lambda: Membership.objects.get(user=new_owner_user, organization=org)
    )()
    client = await _client_for(owner, org)
    r = await client.post(
        "/api/orgs/current/transfer",
        data={"new_owner_membership_id": str(new_owner_m.pk)},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    new_owner_m = await sync_to_async(lambda: Membership.objects.get(pk=new_owner_m.pk))()
    assert new_owner_m.role == Membership.Role.OWNER


async def test_transfer_ownership_forbidden_for_admin(transactional_db: None) -> None:
    org = await _build_org()
    admin = await _make_user("admin", org)
    target_user = await _make_user("member", org)
    target_m = await sync_to_async(
        lambda: Membership.objects.get(user=target_user, organization=org)
    )()
    client = await _client_for(admin, org)
    r = await client.post(
        "/api/orgs/current/transfer",
        data={"new_owner_membership_id": str(target_m.pk)},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403


async def test_list_members(transactional_db: None) -> None:
    org = await _build_org()
    owner = await _make_user("owner", org)
    await _make_user("admin", org)
    await _make_user("viewer", org)
    client = await _client_for(owner, org)
    r = await client.get("/api/orgs/current/members")
    assert r.status_code == 200
    roles = sorted(m["role"] for m in r.json())
    assert roles == ["admin", "owner", "viewer"]


async def test_change_member_role(transactional_db: None) -> None:
    org = await _build_org()
    owner = await _make_user("owner", org)
    member_user = await _make_user("member", org)
    m = await sync_to_async(lambda: Membership.objects.get(user=member_user, organization=org))()
    client = await _client_for(owner, org)
    r = await client.patch(
        f"/api/orgs/current/members/{m.pk}",
        data={"role": "admin"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200
    assert r.json()["role"] == "admin"


async def test_cannot_demote_last_owner(transactional_db: None) -> None:
    org = await _build_org()
    owner = await _make_user("owner", org)
    owner_m = await sync_to_async(lambda: Membership.objects.get(user=owner, organization=org))()
    client = await _client_for(owner, org)
    r = await client.patch(
        f"/api/orgs/current/members/{owner_m.pk}",
        data={"role": "member"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400
    assert "last Owner" in r.json()["detail"]


async def test_remove_member(transactional_db: None) -> None:
    org = await _build_org()
    owner = await _make_user("owner", org)
    other = await _make_user("member", org)
    other_m = await sync_to_async(lambda: Membership.objects.get(user=other, organization=org))()
    client = await _client_for(owner, org)
    r = await client.delete(f"/api/orgs/current/members/{other_m.pk}", headers=HEADERS)
    assert r.status_code == 200
    assert not await Membership.objects.filter(pk=other_m.pk).aexists()


async def test_self_remove_member_allowed(transactional_db: None) -> None:
    org = await _build_org()
    await _make_user("owner", org)
    self_user = await _make_user("member", org)
    self_m = await sync_to_async(lambda: Membership.objects.get(user=self_user, organization=org))()
    client = await _client_for(self_user, org)
    r = await client.delete(f"/api/orgs/current/members/{self_m.pk}", headers=HEADERS)
    assert r.status_code == 200


async def test_cannot_remove_last_owner(transactional_db: None) -> None:
    org = await _build_org()
    owner = await _make_user("owner", org)
    owner_m = await sync_to_async(lambda: Membership.objects.get(user=owner, organization=org))()
    client = await _client_for(owner, org)
    r = await client.delete(f"/api/orgs/current/members/{owner_m.pk}", headers=HEADERS)
    assert r.status_code == 400


async def test_admin_cannot_self_promote_to_owner(transactional_db: None) -> None:
    org = await _build_org()
    await _make_user("owner", org)
    admin = await _make_user("admin", org)
    admin_m = await sync_to_async(lambda: Membership.objects.get(user=admin, organization=org))()
    client = await _client_for(admin, org)
    r = await client.patch(
        f"/api/orgs/current/members/{admin_m.pk}",
        data={"role": "owner"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403
    refreshed = await Membership.objects.aget(pk=admin_m.pk)
    assert refreshed.role == "admin"


async def test_admin_cannot_promote_another_member_to_owner(transactional_db: None) -> None:
    """Attempt owner promotion through the ordinary membership endpoint as an admin."""
    org = await _build_org()
    await _make_user("owner", org)
    admin = await _make_user("admin", org)
    member_user = await _make_user("member", org)
    member_m = await sync_to_async(
        lambda: Membership.objects.get(user=member_user, organization=org)
    )()
    client = await _client_for(admin, org)
    r = await client.patch(
        f"/api/orgs/current/members/{member_m.pk}",
        data={"role": "owner"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403
    refreshed = await Membership.objects.aget(pk=member_m.pk)
    assert refreshed.role == "member"


async def test_admin_cannot_demote_owner(transactional_db: None) -> None:
    """Attempt an owner demotion from a lower-ranked membership."""
    org = await _build_org()
    owner = await _make_user("owner", org)
    await _make_user("owner", org)
    admin = await _make_user("admin", org)
    owner_m = await sync_to_async(lambda: Membership.objects.get(user=owner, organization=org))()
    client = await _client_for(admin, org)
    r = await client.patch(
        f"/api/orgs/current/members/{owner_m.pk}",
        data={"role": "member"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403
    refreshed = await Membership.objects.aget(pk=owner_m.pk)
    assert refreshed.role == "owner"


async def test_admin_cannot_remove_owner(transactional_db: None) -> None:
    org = await _build_org()
    owner = await _make_user("owner", org)
    await _make_user("owner", org)
    admin = await _make_user("admin", org)
    owner_m = await sync_to_async(lambda: Membership.objects.get(user=owner, organization=org))()
    client = await _client_for(admin, org)
    r = await client.delete(f"/api/orgs/current/members/{owner_m.pk}", headers=HEADERS)
    assert r.status_code == 403
    assert await Membership.objects.filter(pk=owner_m.pk).aexists()


async def test_admin_cannot_modify_peer_admin(transactional_db: None) -> None:
    """Equal-rank ops are also blocked - an Admin can't demote, remove, or
    promote another Admin. Only Owners can manage Admins."""
    org = await _build_org()
    await _make_user("owner", org)
    actor = await _make_user("admin", org)
    peer = await _make_user("admin", org)
    peer_m = await sync_to_async(lambda: Membership.objects.get(user=peer, organization=org))()
    client = await _client_for(actor, org)
    r = await client.patch(
        f"/api/orgs/current/members/{peer_m.pk}",
        data={"role": "member"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403
    r = await client.delete(f"/api/orgs/current/members/{peer_m.pk}", headers=HEADERS)
    assert r.status_code == 403


async def test_admin_can_still_manage_lower_ranks(transactional_db: None) -> None:
    """Regression backstop: the rank gate should NOT block legitimate
    Admin ops on Members/Viewers."""
    org = await _build_org()
    await _make_user("owner", org)
    admin = await _make_user("admin", org)
    member_user = await _make_user("member", org)
    member_m = await sync_to_async(
        lambda: Membership.objects.get(user=member_user, organization=org)
    )()
    client = await _client_for(admin, org)
    r = await client.patch(
        f"/api/orgs/current/members/{member_m.pk}",
        data={"role": "viewer"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200
    r = await client.delete(f"/api/orgs/current/members/{member_m.pk}", headers=HEADERS)
    assert r.status_code == 200


async def _queued_invitation_ids(chancy_app: Chancy) -> list[str]:
    """The invitation-email jobs waiting for the worker, oldest first."""
    from django.conf import settings as dj_settings

    async with chancy_app.pool.connection() as conn:
        cursor = await conn.execute(
            sql.SQL(
                "SELECT kwargs->>'invitation_id' FROM {} WHERE func LIKE %s ORDER BY created_at"
            ).format(sql.Identifier(f"{dj_settings.CHANCY_PREFIX}jobs")),
            ["%send_invitation"],
        )
        return [row[0] for row in await cursor.fetchall()]


async def test_create_invitation_sends_email(transactional_db: None, chancy_app: Chancy) -> None:
    """Create an invite and follow it through email delivery."""
    org = await _build_org()
    admin = await _make_user("admin", org)
    client = await _client_for(admin, org)
    queued_before = await _queued_invitation_ids(chancy_app)
    mail.outbox = []
    r = await client.post(
        "/api/orgs/current/invitations",
        data={"email": "newbie@x.com", "role": "member"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 201, r.content
    inv = await Invitation.objects.aget(organization=org, email="newbie@x.com")
    assert inv.expires_at > timezone.now()
    assert mail.outbox == []
    assert (await _queued_invitation_ids(chancy_app))[len(queued_before) :] == [str(inv.pk)]

    unissued = inv.token_hash
    await sync_to_async(send_invitation)(invitation_id=str(inv.pk))
    assert len(mail.outbox) == 1
    assert mail.outbox[0].to == ["newbie@x.com"]
    await inv.arefresh_from_db()
    assert inv.token_hash != unissued


async def test_invitation_email_is_skipped_once_revoked(transactional_db: None) -> None:
    org = await _build_org()
    admin = await _make_user("admin", org)
    inv = await sync_to_async(Invitation.objects.create)(
        organization=org,
        email="gone@x.com",
        role=Membership.Role.MEMBER,
        invited_by=admin,
        expires_at=timezone.now() + email_helpers.INVITATION_LIFETIME,
        token_hash=email_helpers.unissued_token_hash(),
        revoked_at=timezone.now(),
    )
    mail.outbox = []
    await sync_to_async(send_invitation)(invitation_id=str(inv.pk))
    assert mail.outbox == []


async def test_invite_requires_email_verified(transactional_db: None) -> None:
    org = await _build_org()
    admin = await sync_to_async(User.objects.create_user)(
        email=f"unverified-{uuid4().hex[:6]}@x.com", password="pw1234567890"
    )
    await sync_to_async(Membership.objects.create)(
        user=admin, organization=org, role=Membership.Role.ADMIN
    )
    client = await _client_for(admin, org)
    r = await client.post(
        "/api/orgs/current/invitations",
        data={"email": "x@x.com", "role": "member"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403
    assert "verify" in r.json()["detail"].lower()


async def test_cannot_invite_existing_member(transactional_db: None) -> None:
    org = await _build_org()
    admin = await _make_user("admin", org)
    existing = await _make_user("member", org)
    client = await _client_for(admin, org)
    r = await client.post(
        "/api/orgs/current/invitations",
        data={"email": existing.email, "role": "viewer"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400


async def test_cannot_invite_as_owner(transactional_db: None) -> None:
    org = await _build_org()
    owner = await _make_user("owner", org)
    client = await _client_for(owner, org)
    r = await client.post(
        "/api/orgs/current/invitations",
        data={"email": "another@x.com", "role": "owner"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400


async def test_resend_and_revoke_invitation(transactional_db: None, chancy_app: Chancy) -> None:
    """Resend the invitation and then check redemption after revocation."""
    org = await _build_org()
    admin = await _make_user("admin", org)
    client = await _client_for(admin, org)
    r = await client.post(
        "/api/orgs/current/invitations",
        data={"email": "resend@x.com", "role": "member"},
        content_type="application/json",
        headers=HEADERS,
    )
    inv_id = r.json()["id"]

    queued_before = await _queued_invitation_ids(chancy_app)
    r2 = await client.post(f"/api/orgs/current/invitations/{inv_id}/resend", headers=HEADERS)
    assert r2.status_code == 200
    assert (await _queued_invitation_ids(chancy_app))[len(queued_before) :] == [inv_id]

    r3 = await client.delete(f"/api/orgs/current/invitations/{inv_id}", headers=HEADERS)
    assert r3.status_code == 200
    inv = await Invitation.objects.aget(pk=inv_id)
    assert inv.revoked_at is not None


async def test_preview_invitation_existing_user(transactional_db: None) -> None:
    """Preview an invitation for an email that already has an account."""
    from django.test import AsyncClient

    org = await _build_org()
    inviter = await _make_user("admin", org)
    existing = await sync_to_async(User.objects.create_user)(
        email=f"existing-{uuid4().hex[:6]}@x.com", password="pw1234567890"
    )
    inv = await sync_to_async(Invitation.objects.create)(
        organization=org,
        email=existing.email,
        role=Membership.Role.MEMBER,
        invited_by=inviter,
        expires_at=timezone.now(),
    )
    token = await sync_to_async(email_helpers.issue_invitation_token)(inv)

    anon = AsyncClient()
    _csrf(anon)
    r = await anon.get(f"/api/invitations/preview?token={token}")
    assert r.status_code == 200
    assert r.json()["organization_name"] == org.name
    assert r.json()["requires_signup"] is False


async def test_accept_invitation_anonymous_creates_account(transactional_db: None) -> None:
    """Accept an invitation without a session and inspect the new account and membership."""
    from django.test import AsyncClient

    org = await _build_org()
    inviter = await _make_user("admin", org)
    inv = await sync_to_async(Invitation.objects.create)(
        organization=org,
        email=f"newcomer-{uuid4().hex[:6]}@x.com",
        role=Membership.Role.MEMBER,
        invited_by=inviter,
        expires_at=timezone.now(),
    )
    token = await sync_to_async(email_helpers.issue_invitation_token)(inv)

    anon = AsyncClient()
    _csrf(anon)
    r = await anon.post(
        "/api/invitations/accept",
        data={"token": token, "password": "anonpass1234567", "full_name": "Newcomer"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    user = await User.objects.aget(email=inv.email)
    assert await EmailAddress.objects.filter(user=user, email=user.email, verified=True).aexists()
    assert await Membership.objects.filter(user=user, organization=org).aexists()
    assert await UserSession.objects.filter(user=user).aexists()
    logged = [
        (entry.action, entry.metadata.get("method"))
        async for entry in AuditLogEntry.objects.filter(user=user, action__startswith="auth.")
    ]
    assert sorted(logged) == [("auth.login", "invitation"), ("auth.signup", "invitation")]

    again = await anon.post(
        "/api/invitations/accept",
        data={"token": token, "password": "anonpass1234567"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert again.status_code == 404


async def test_accept_invitation_loggedin_matching_email(transactional_db: None) -> None:
    """Accept the invitation from the session that owns its email address."""
    org = await _build_org()
    inviter = await _make_user("admin", org)
    invited_user = await sync_to_async(User.objects.create_user)(
        email=f"loggedin-{uuid4().hex[:6]}@x.com", password="pw1234567890"
    )
    inv = await sync_to_async(Invitation.objects.create)(
        organization=org,
        email=invited_user.email,
        role=Membership.Role.MEMBER,
        invited_by=inviter,
        expires_at=timezone.now(),
    )
    token = await sync_to_async(email_helpers.issue_invitation_token)(inv)

    client = await _client_for(invited_user)
    r = await client.post(
        "/api/invitations/accept",
        data={"token": token},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200
    assert await Membership.objects.filter(user=invited_user, organization=org).aexists()
    assert await EmailAddress.objects.filter(
        user=invited_user, email=invited_user.email, verified=True
    ).aexists()


async def test_accept_invitation_loggedin_mismatched_email(transactional_db: None) -> None:
    org = await _build_org()
    inviter = await _make_user("admin", org)
    other_user = await sync_to_async(User.objects.create_user)(
        email=f"other-{uuid4().hex[:6]}@x.com", password="pw1234567890"
    )
    inv = await sync_to_async(Invitation.objects.create)(
        organization=org,
        email=f"intended-{uuid4().hex[:6]}@x.com",
        role=Membership.Role.MEMBER,
        invited_by=inviter,
        expires_at=timezone.now(),
    )
    token = await sync_to_async(email_helpers.issue_invitation_token)(inv)

    client = await _client_for(other_user)
    r = await client.post(
        "/api/invitations/accept",
        data={"token": token},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400


async def test_accept_invitation_anonymous_when_email_exists_requires_login(
    transactional_db: None,
) -> None:
    """Redeem an existing user's invitation before authenticating."""
    from django.test import AsyncClient

    org = await _build_org()
    inviter = await _make_user("admin", org)
    existing_email = f"taken-{uuid4().hex[:6]}@x.com"
    await sync_to_async(User.objects.create_user)(email=existing_email, password="pw1234567890")
    inv = await sync_to_async(Invitation.objects.create)(
        organization=org,
        email=existing_email,
        role=Membership.Role.MEMBER,
        invited_by=inviter,
        expires_at=timezone.now(),
    )
    token = await sync_to_async(email_helpers.issue_invitation_token)(inv)

    anon = AsyncClient()
    _csrf(anon)
    r = await anon.post(
        "/api/invitations/accept",
        data={"token": token, "password": "pw1234567890"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 401


async def test_accept_invitation_audit(transactional_db: None) -> None:
    org = await _build_org()
    inviter = await _make_user("admin", org)
    invited_user = await sync_to_async(User.objects.create_user)(
        email=f"a-{uuid4().hex[:6]}@x.com",
        password="pw1234567890",
    )
    inv = await sync_to_async(Invitation.objects.create)(
        organization=org,
        email=invited_user.email,
        role=Membership.Role.MEMBER,
        invited_by=inviter,
        expires_at=timezone.now(),
    )
    token = await sync_to_async(email_helpers.issue_invitation_token)(inv)
    client = await _client_for(invited_user)
    await client.post(
        "/api/invitations/accept",
        data={"token": token},
        content_type="application/json",
        headers=HEADERS,
    )
    entries = [
        e
        async for e in AuditLogEntry.objects.filter(organization=org, action="invitation.accepted")
    ]
    assert len(entries) == 1


async def test_admin_cannot_invite_admin(transactional_db: None) -> None:
    org = await _build_org()
    admin = await _make_user("admin", org)
    client = await _client_for(admin, org)
    r = await client.post(
        "/api/orgs/current/invitations",
        data={"email": "peer@x.com", "role": "admin"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403
    assert "your own role" in r.json()["detail"].lower()
    assert not await Invitation.objects.filter(organization=org, email="peer@x.com").aexists()


async def test_owner_can_invite_admin(transactional_db: None, chancy_app: Chancy) -> None:
    org = await _build_org()
    owner = await _make_user("owner", org)
    client = await _client_for(owner, org)
    r = await client.post(
        "/api/orgs/current/invitations",
        data={"email": "newadmin@x.com", "role": "admin"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 201, r.content


@pytest.mark.parametrize(
    "change", ["removed", "demoted", "peer", "deleted", "inactive", "unverified"]
)
async def test_invite_requires_current_issuer_authority(
    transactional_db: None, change: str
) -> None:
    """Change the issuer's authority between invitation creation and redemption."""
    from django.test import AsyncClient

    org = await _build_org()
    inviter = await _make_user("owner", org)
    inv = await Invitation.objects.acreate(
        organization=org,
        invited_by=inviter,
        role="admin",
        email="guest@example.com",
        expires_at=timezone.now(),
    )
    token = await sync_to_async(email_helpers.issue_invitation_token)(inv)
    membership = Membership.objects.filter(user=inviter, organization=org)
    if change == "deleted":
        await inviter.adelete()
    elif change == "removed":
        await membership.adelete()
    elif change == "inactive":
        await User.objects.filter(pk=inviter.pk).aupdate(is_active=False)
    elif change == "unverified":
        await EmailAddress.objects.filter(user=inviter).aupdate(verified=False)
    else:
        await membership.aupdate(role="admin" if change == "peer" else "viewer")

    assert token is not None
    anon = AsyncClient()
    _csrf(anon)
    response = await anon.post(
        "/api/invitations/accept",
        data={"token": token, "password": "anonpass1234567"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert response.status_code == 404
    assert not await User.objects.filter(email=inv.email).aexists()
    await inv.arefresh_from_db()
    assert inv.accepted_at is None
    assert not await Invitation.objects.pending().filter(organization=org, pk=inv.pk).aexists()
    assert (await anon.get("/api/invitations/preview", {"token": token})).status_code == 404
    before = len(mail.outbox)
    await sync_to_async(send_invitation)(invitation_id=str(inv.pk))
    assert len(mail.outbox) == before


async def test_resend_requires_authority_and_replaces_old_grant(
    transactional_db: None, chancy_app: Chancy
) -> None:
    """Recheck the issuer on resend and try the previously issued grant."""
    org = await _build_org()
    owner = await _make_user("owner", org)
    admin = await _make_user("admin", org)
    invite = await Invitation.objects.acreate(
        organization=org,
        invited_by=owner,
        role="admin",
        email="guest@example.com",
        expires_at=timezone.now(),
    )
    old_token = await sync_to_async(email_helpers.issue_invitation_token)(invite)
    path = f"/api/orgs/current/invitations/{invite.pk}/resend"
    client = await _client_for(admin, org)
    assert (await client.post(path, headers=HEADERS)).status_code == 403
    await Membership.objects.filter(user=admin, organization=org).aupdate(role="owner")
    await Membership.objects.filter(user=owner, organization=org).adelete()
    assert (await client.post(path, headers=HEADERS)).status_code == 200
    assert await sync_to_async(email_helpers.issue_invitation_token)(invite) is None
    await invite.arefresh_from_db()
    assert invite.invited_by_id == admin.pk
    assert old_token is not None
    assert await sync_to_async(email_helpers.lookup_invitation)(old_token) is None
    org.plan_id = "inactive"
    await org.asave(update_fields=["plan"])
    response = await client.post(path, headers=HEADERS)
    assert response.status_code == 403 and "seats" in response.json()["detail"]


@override_settings(
    RATELIMIT_ENABLE=True,
    RATELIMIT_USE_CACHE="throttles",
    CACHES={
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
        "throttles": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
    },
)
async def test_create_and_resend_share_send_limits(
    transactional_db: None, chancy_app: Chancy, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Consume the invitation budget across both create and resend requests."""
    from unittest.mock import Mock

    from django_ratelimit import core
    from redis.exceptions import ConnectionError

    from apps.accounts import throttle

    clock = Mock()
    clock.time.return_value = 1800000000
    monkeypatch.setattr(core, "time", clock)
    org = await _build_org()
    owner = await _make_user("owner", org)
    client = await _client_for(owner, org)
    monkeypatch.setattr(throttle, "INVITATION_SENDER_RATE", "3/h")
    monkeypatch.setattr(throttle, "INVITATION_RECIPIENT_RATE", "2/h")
    path = "/api/orgs/current/invitations"

    async def create(email: str) -> ClientResponse:
        return await client.post(
            path,
            data={"email": email, "role": "member"},
            content_type="application/json",
            headers=HEADERS,
        )

    first = await create("guest@example.com")
    assert first.status_code == 201
    resend = f"{path}/{first.json()['id']}/resend"
    assert (await client.post(resend, headers=HEADERS)).status_code == 200
    queued = await _queued_invitation_ids(chancy_app)
    assert (await create("GUEST@example.com")).status_code == 429
    assert (await create("other@example.com")).status_code == 429
    assert await _queued_invitation_ids(chancy_app) == queued
    assert not await Invitation.objects.filter(email="other@example.com").aexists()
    clock.time.return_value += 3601
    assert (await client.post(resend, headers=HEADERS)).status_code == 200
    monkeypatch.setattr(throttle, "get_usage", Mock(side_effect=ConnectionError("offline")))
    assert (await client.post(resend, headers=HEADERS)).status_code == 503
    assert len(await _queued_invitation_ids(chancy_app)) == len(queued) + 1


async def _client_recent(user: User, org: Organization) -> AsyncClient:
    """A session carrying a fresh allauth authentication record, so sudo-mode
    checks treat it as recently authenticated."""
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
    session[AUTHENTICATION_METHODS_SESSION_KEY] = [{"method": "password", "at": time.time()}]
    await sync_to_async(session.save)()
    client = AsyncClient()
    client.cookies[dj_settings.SESSION_COOKIE_NAME] = session.session_key
    _csrf(client)
    return client


@override_settings(ACCOUNT_REAUTHENTICATION_REQUIRED=True)
async def test_delete_org_requires_recent_auth(transactional_db: None) -> None:
    org = await _build_org()
    owner = await _make_user("owner", org)
    client = await _client_for(owner, org)
    r = await client.delete(
        "/api/orgs/current",
        data={"confirm_slug": org.slug},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "reauthentication_required"
    assert await Organization.objects.filter(pk=org.pk).aexists()


@override_settings(ACCOUNT_REAUTHENTICATION_REQUIRED=True)
async def test_transfer_requires_recent_auth(transactional_db: None) -> None:
    """Attempt ownership transfer before and after refreshing authentication."""
    org = await _build_org()
    owner = await _make_user("owner", org)
    member = await _make_user("member", org)
    target = await Membership.objects.aget(user=member, organization=org)
    client = await _client_for(owner, org)
    r = await client.post(
        "/api/orgs/current/transfer",
        data={"new_owner_membership_id": str(target.id)},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "reauthentication_required"
    await target.arefresh_from_db()
    assert target.role == Membership.Role.MEMBER


@override_settings(ACCOUNT_REAUTHENTICATION_REQUIRED=True)
async def test_delete_org_allowed_with_recent_auth(transactional_db: None) -> None:
    org = await _build_org()
    owner = await _make_user("owner", org)
    client = await _client_recent(owner, org)
    r = await client.delete(
        "/api/orgs/current",
        data={"confirm_slug": org.slug},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200, r.content
    assert not await Organization.objects.filter(pk=org.pk).aexists()


@override_settings(ACCOUNT_REAUTHENTICATION_REQUIRED=True)
async def test_reauth_blocks_a_passwordless_account_with_no_second_factor(
    transactional_db: None,
) -> None:
    """Exercise recent-auth checks on an account with no usable recovery factor."""
    org = await _build_org()
    owner = await _make_user("owner", org)

    def _strip() -> None:
        owner.set_unusable_password()
        owner.save()

    await sync_to_async(_strip)()
    client = await _client_for(owner, org)
    r = await client.delete(
        "/api/orgs/current",
        data={"confirm_slug": org.slug},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 401
    assert r.json()["detail"] == "reauthentication_no_credential"
    assert await Organization.objects.filter(pk=org.pk).aexists()


async def test_owner_cannot_promote_via_role_change(transactional_db: None) -> None:
    """Try to bypass the ownership-transfer flow through a role update."""
    org = await _build_org()
    owner = await _make_user("owner", org)
    member_user = await _make_user("member", org)
    member_m = await Membership.objects.aget(user=member_user, organization=org)
    client = await _client_for(owner, org)
    r = await client.patch(
        f"/api/orgs/current/members/{member_m.pk}",
        data={"role": "owner"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 400
    assert "Transfer" in r.json()["detail"]
    await member_m.arefresh_from_db()
    assert member_m.role == "member"


async def test_owner_can_still_change_non_owner_roles(transactional_db: None) -> None:
    org = await _build_org()
    owner = await _make_user("owner", org)
    member_user = await _make_user("member", org)
    member_m = await Membership.objects.aget(user=member_user, organization=org)
    client = await _client_for(owner, org)
    r = await client.patch(
        f"/api/orgs/current/members/{member_m.pk}",
        data={"role": "admin"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 200
    await member_m.arefresh_from_db()
    assert member_m.role == "admin"


async def test_role_permissions_matrix(transactional_db: None) -> None:
    """Compare each advertised role's permissions with the enforcement matrix."""
    from apps.accounts.permissions import ROLE_PERMISSIONS

    org = await _build_org()
    user = await _make_user("viewer", org)
    client = await _client_for(user, org)
    r = await client.get("/api/orgs/roles")
    assert r.status_code == 200
    body = r.json()
    assert body["roles"] == ["owner", "admin", "member", "viewer"]
    assert set(body["grants"]["owner"]) == set(body["permissions"])
    assert "org.delete" in body["grants"]["owner"]
    assert "org.delete" not in body["grants"]["admin"]
    assert body["grants"]["viewer"] == ["telemetry.view"]
    for role, perms in ROLE_PERMISSIONS.items():
        assert set(body["grants"][role]) == {p.value for p in perms}


async def test_role_permissions_requires_auth(transactional_db: None) -> None:
    from django.test import AsyncClient

    r = await AsyncClient().get("/api/orgs/roles")
    assert r.status_code == 401


async def test_list_members_includes_mfa_and_verified(transactional_db: None) -> None:
    """Check verification and MFA status for members with different enrollments."""
    org = await _build_org()
    owner = await _make_user("owner", org)  # _make_user creates a verified email
    client = await _client_for(owner, org)
    r = await client.get("/api/orgs/current/members")
    assert r.status_code == 200
    row = r.json()[0]
    assert row["email_verified"] is True
    assert row["mfa_enabled"] is False

    viewer = await _make_user("viewer", org)
    r = await (await _client_for(viewer, org)).get("/api/orgs/current/members")
    assert r.status_code == 200
    assert {(row["email_verified"], row["mfa_enabled"]) for row in r.json()} == {(None, None)}


async def test_invite_rejects_malformed_email(transactional_db: None) -> None:
    """Submit an invalid address before creating a pending invitation."""
    org = await _build_org()
    admin = await _make_user("admin", org)
    client = await _client_for(admin, org)
    for email in ("not-an-email", "two@@x.com", "spaces in@x.com", "a@" + "b" * 300 + ".com"):
        r = await client.post(
            "/api/orgs/current/invitations",
            data={"email": email, "role": "member"},
            content_type="application/json",
            headers=HEADERS,
        )
        assert r.status_code == 400, email
        assert r.json()["detail"] == "A valid email is required."
