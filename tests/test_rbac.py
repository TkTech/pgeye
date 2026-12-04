from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING
from uuid import uuid4

import pytest
import pytest_asyncio
from allauth.account.models import EmailAddress
from asgiref.sync import sync_to_async

if TYPE_CHECKING:
    from django.test import AsyncClient

    from apps.targets.models import Target

HEADERS = {"X-CSRFToken": "test-csrf-token"}


def _csrf(client: AsyncClient) -> None:
    client.cookies["pgeye_csrf"] = "test-csrf-token"


async def _client_for_role(role: str, target: Target) -> AsyncClient:
    """Build an AsyncClient logged in as a user with ``role`` membership in
    the same org as ``target``. Returns the client."""
    from django.conf import settings as dj_settings
    from django.contrib.auth import (
        BACKEND_SESSION_KEY,
        HASH_SESSION_KEY,
        SESSION_KEY,
    )
    from django.test import AsyncClient

    from apps.accounts.models import Membership, User

    user = await sync_to_async(User.objects.create_user)(
        email=f"{role}-{uuid4().hex[:6]}@example.com", password="rolepass99"
    )
    await EmailAddress.objects.acreate(user=user, email=user.email, primary=True, verified=True)
    await sync_to_async(Membership.objects.create)(
        user=user, organization=target.organization, role=role
    )

    engine = import_module(dj_settings.SESSION_ENGINE)
    session = engine.SessionStore()
    session[SESSION_KEY] = str(user.pk)
    session[HASH_SESSION_KEY] = user.get_session_auth_hash()
    session[BACKEND_SESSION_KEY] = "django.contrib.auth.backends.ModelBackend"
    session["active_org"] = target.organization.slug
    await sync_to_async(session.save)()

    client = AsyncClient()
    client.cookies[dj_settings.SESSION_COOKIE_NAME] = session.session_key
    _csrf(client)
    return client


@pytest_asyncio.fixture
async def anon_client(transactional_db: None) -> AsyncClient:
    """Create an anonymous client with CSRF handling for the permission checks."""
    from django.test import AsyncClient

    c = AsyncClient()
    _csrf(c)
    return c


@pytest.mark.parametrize("role", ["owner", "admin", "member", "viewer"])
async def test_list_targets_allowed_for_all_roles(role: str, target: Target) -> None:
    client = await _client_for_role(role, target)
    r = await client.get("/api/targets")
    assert r.status_code == 200
    assert any(t["name"] == target.name for t in r.json())


async def test_list_targets_unauth_rejected(anon_client: AsyncClient) -> None:
    r = await anon_client.get("/api/targets")
    assert r.status_code == 401


@pytest.mark.parametrize("role", ["owner", "admin", "member", "viewer"])
async def test_get_target_allowed_for_all_roles(role: str, target: Target) -> None:
    client = await _client_for_role(role, target)
    r = await client.get(f"/api/targets/{target.id}")
    assert r.status_code == 200


@pytest.mark.parametrize("role", ["owner", "admin", "member"])
async def test_create_target_allowed(role: str, target: Target) -> None:
    """A role with target creation permission can register another server on Team."""
    from apps.accounts.models import Organization

    await Organization.objects.filter(pk=target.organization_id).aupdate(plan_id="team")
    client = await _client_for_role(role, target)
    r = await client.post(
        "/api/targets",
        data={"name": f"new-{uuid4().hex[:6]}"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 201, r.content


async def test_create_target_forbidden_for_viewer(target: Target) -> None:
    client = await _client_for_role("viewer", target)
    r = await client.post(
        "/api/targets",
        data={"name": "should-fail"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 403


async def test_create_target_unauth_rejected(anon_client: AsyncClient) -> None:
    r = await anon_client.post(
        "/api/targets",
        data={"name": "noauth"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 401


@pytest.mark.parametrize("role", ["owner", "admin", "member"])
async def test_rotate_token_allowed(role: str, target: Target) -> None:
    client = await _client_for_role(role, target)
    r = await client.post(f"/api/targets/{target.id}/rotate-token", headers=HEADERS)
    assert r.status_code == 200, r.content


async def test_rotate_token_forbidden_for_viewer(target: Target) -> None:
    client = await _client_for_role("viewer", target)
    r = await client.post(f"/api/targets/{target.id}/rotate-token", headers=HEADERS)
    assert r.status_code == 403


@pytest.mark.parametrize("role", ["owner", "admin", "member"])
async def test_delete_target_allowed(role: str, target: Target) -> None:
    client = await _client_for_role(role, target)
    r = await client.delete(f"/api/targets/{target.id}", headers=HEADERS)
    assert r.status_code == 200


async def test_delete_target_forbidden_for_viewer(target: Target) -> None:
    client = await _client_for_role("viewer", target)
    r = await client.delete(f"/api/targets/{target.id}", headers=HEADERS)
    assert r.status_code == 403


async def test_owner_of_other_org_cannot_see_target(target: Target) -> None:
    """An Owner of a *different* org has no relationship to this target."""
    from apps.accounts.models import Membership, Organization, User
    from apps.targets.models import Target, generate_ingest_token

    other_user = await sync_to_async(User.objects.create_user)(
        email=f"other-{uuid4().hex[:6]}@example.com", password="otherpass99"
    )
    other_org = await sync_to_async(Organization.objects.create)(
        name="Other", slug=f"other-{uuid4().hex[:6]}", created_by=other_user
    )
    await sync_to_async(Membership.objects.create)(
        user=other_user, organization=other_org, role=Membership.Role.OWNER
    )
    _, digest = generate_ingest_token()
    other_target = await sync_to_async(Target.objects.create)(
        organization=other_org,
        name=f"other-target-{uuid4().hex[:6]}",
        ingest_token_hash=digest,
    )

    from django.conf import settings as dj_settings
    from django.contrib.auth import (
        BACKEND_SESSION_KEY,
        HASH_SESSION_KEY,
        SESSION_KEY,
    )
    from django.test import AsyncClient

    engine = import_module(dj_settings.SESSION_ENGINE)
    session = engine.SessionStore()
    session[SESSION_KEY] = str(other_user.pk)
    session[HASH_SESSION_KEY] = other_user.get_session_auth_hash()
    session[BACKEND_SESSION_KEY] = "django.contrib.auth.backends.ModelBackend"
    session["active_org"] = other_org.slug
    await sync_to_async(session.save)()
    client = AsyncClient()
    client.cookies[dj_settings.SESSION_COOKIE_NAME] = session.session_key
    _csrf(client)

    r = await client.get(f"/api/targets/{target.id}")
    assert r.status_code == 404

    r2 = await client.get(f"/api/targets/{other_target.id}")
    assert r2.status_code == 200


async def test_target_delete_produces_audit_entry(target: Target) -> None:
    from apps.audit.models import AuditLogEntry

    client = await _client_for_role("owner", target)
    r = await client.delete(f"/api/targets/{target.id}", headers=HEADERS)
    assert r.status_code == 200

    entries = [
        e
        async for e in AuditLogEntry.objects.filter(
            organization=target.organization, action="target.deleted"
        )
    ]
    assert len(entries) == 1
    assert entries[0].target_label == target.name
    assert entries[0].target_id == str(target.id)


async def test_target_create_produces_audit_entry(target: Target) -> None:
    """Creating a target records the actor and target in the audit log."""
    from apps.accounts.models import Organization
    from apps.audit.models import AuditLogEntry

    await Organization.objects.filter(pk=target.organization_id).aupdate(plan_id="team")
    client = await _client_for_role("owner", target)
    r = await client.post(
        "/api/targets",
        data={"name": "audited-create"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 201

    entries = [
        e
        async for e in AuditLogEntry.objects.filter(
            organization=target.organization, action="target.created"
        )
    ]
    assert len(entries) == 1
    assert entries[0].target_label == "audited-create"


async def test_token_rotate_produces_audit_entry(target: Target) -> None:
    from apps.audit.models import AuditLogEntry

    client = await _client_for_role("owner", target)
    r = await client.post(f"/api/targets/{target.id}/rotate-token", headers=HEADERS)
    assert r.status_code == 200

    entries = [
        e
        async for e in AuditLogEntry.objects.filter(
            organization=target.organization, action="target.token_rotated"
        )
    ]
    assert len(entries) == 1
    assert entries[0].target_id == str(target.id)
