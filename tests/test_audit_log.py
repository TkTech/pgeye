from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING
from uuid import uuid4

from asgiref.sync import sync_to_async

from apps.accounts.models import Membership, Organization, User
from apps.audit.models import AuditLogEntry

if TYPE_CHECKING:
    from django.test import AsyncClient

    from apps.targets.models import Target

HEADERS = {"X-CSRFToken": "test-csrf-token"}


def _csrf(client: AsyncClient) -> None:
    client.cookies["pgeye_csrf"] = "test-csrf-token"


async def _make_user(role: str, org: Organization) -> User:
    """Attach the test user to the organization with the requested role."""
    user = await sync_to_async(User.objects.create_user)(
        email=f"{role}-{uuid4().hex[:6]}@x.com",
        password="rolepass99",
    )
    await sync_to_async(Membership.objects.create)(user=user, organization=org, role=role)
    return user


async def _client_for(user: User, org: Organization | None = None) -> AsyncClient:
    """Create a session with the selected organization active."""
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


async def test_audit_endpoint_returns_entries(transactional_db: None) -> None:
    """Read the seeded audit entries through the organization's authenticated endpoint."""
    org = await sync_to_async(Organization.objects.create)(
        name="Audited", slug=f"audited-{uuid4().hex[:6]}"
    )
    owner = await _make_user("owner", org)

    def _seed() -> None:
        """Seed several audit actions for a single organization."""
        for i in range(3):
            AuditLogEntry.objects.create(
                organization=org,
                actor=owner,
                action="seed.event",
                target_label=f"event-{i}",
            )

    await sync_to_async(_seed)()

    client = await _client_for(owner, org)
    r = await client.get("/api/audit")
    assert r.status_code == 200, r.content
    body = r.json()
    assert len(body["items"]) == 3
    labels = [e["target_label"] for e in body["items"]]
    assert labels == ["event-2", "event-1", "event-0"]
    assert body["next_cursor"] is None


async def test_audit_endpoint_paginates(transactional_db: None) -> None:
    """Follow the continuation cursor and check that the pages cover distinct entries."""
    org = await sync_to_async(Organization.objects.create)(
        name="Big", slug=f"big-{uuid4().hex[:6]}"
    )
    owner = await _make_user("owner", org)

    def _seed() -> None:
        """Create enough entries to exercise more than one page."""
        for i in range(7):
            AuditLogEntry.objects.create(
                organization=org,
                actor=owner,
                action="seed.event",
                target_label=f"event-{i}",
            )

    await sync_to_async(_seed)()

    client = await _client_for(owner, org)
    r = await client.get("/api/audit?limit=3")
    body = r.json()
    assert len(body["items"]) == 3
    assert body["next_cursor"]

    r2 = await client.get(f"/api/audit?limit=3&cursor={body['next_cursor']}")
    body2 = r2.json()
    assert len(body2["items"]) == 3
    assert body2["items"][0]["target_label"] != body["items"][-1]["target_label"]


async def test_audit_endpoint_isolated_per_org(transactional_db: None) -> None:
    """Read the feed as members of two organizations with separate audit histories."""
    org_a = await sync_to_async(Organization.objects.create)(name="A", slug=f"a-{uuid4().hex[:6]}")
    org_b = await sync_to_async(Organization.objects.create)(name="B", slug=f"b-{uuid4().hex[:6]}")
    owner = await _make_user("owner", org_a)
    await sync_to_async(Membership.objects.create)(
        user=owner, organization=org_b, role=Membership.Role.OWNER
    )

    def _seed() -> None:
        """Give both organizations entries so cross-organization leakage is visible."""
        AuditLogEntry.objects.create(
            organization=org_a, actor=owner, action="a.only", target_label="a"
        )
        AuditLogEntry.objects.create(
            organization=org_b, actor=owner, action="b.only", target_label="b"
        )

    await sync_to_async(_seed)()

    client = await _client_for(owner, org_a)
    r = await client.get("/api/audit")
    actions = [e["action"] for e in r.json()["items"]]
    assert "a.only" in actions
    assert "b.only" not in actions


async def test_audit_endpoint_gated_on_audit_view_permission(transactional_db: None) -> None:
    """Member doesn't have AUDIT_VIEW. They get 403."""
    org = await sync_to_async(Organization.objects.create)(name="C", slug=f"c-{uuid4().hex[:6]}")
    member = await _make_user("member", org)
    client = await _client_for(member, org)
    r = await client.get("/api/audit")
    assert r.status_code == 403


async def test_target_lifecycle_produces_three_audit_entries(target: Target) -> None:
    """Target creation, token rotation and deletion each record one audit event."""
    from apps.targets.models import Target, generate_ingest_token

    org = target.organization
    await Organization.objects.filter(pk=org.pk).aupdate(plan_id="team")
    user = await User.objects.aget(memberships__organization=org)

    client = await _client_for(user, org)

    r1 = await client.post(
        "/api/targets",
        data={"name": "audit-create"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r1.status_code == 201
    r2 = await client.post(f"/api/targets/{target.id}/rotate-token", headers=HEADERS)
    assert r2.status_code == 200
    r3 = await client.delete(f"/api/targets/{target.id}", headers=HEADERS)
    assert r3.status_code == 200

    r = await client.get("/api/audit")
    actions = sorted(e["action"] for e in r.json()["items"])
    assert "target.created" in actions
    assert "target.token_rotated" in actions
    assert "target.deleted" in actions

    _ = generate_ingest_token, Target
