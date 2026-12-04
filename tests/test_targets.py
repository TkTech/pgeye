from __future__ import annotations

from typing import TYPE_CHECKING

from apps.targets.models import TOKEN_PREFIX, Target, hash_token

if TYPE_CHECKING:
    from django.test import AsyncClient
    from django.test.client import _MonkeyPatchedASGIResponse as ClientResponse
    from pytest import MonkeyPatch

    from apps.accounts.models import Organization, User
    from apps.targets.models import Target

HEADERS = {"X-CSRFToken": "test-csrf-token"}


async def test_unauthenticated_listing_rejected(
    client: AsyncClient, transactional_db: None
) -> None:
    r = await client.get("/api/targets")
    assert r.status_code == 401


async def test_create_target_returns_one_time_token(authed_client: AsyncClient) -> None:
    authed_client.cookies["pgeye_csrf"] = "test-csrf-token"
    r = await authed_client.post(
        "/api/targets",
        data={"name": "prod-1", "hostname_hint": "db-1"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 201, r.content
    body = r.json()
    assert body["name"] == "prod-1"
    assert body["status"] == "pending"
    assert body["ingest_token"].startswith(TOKEN_PREFIX)

    target = await Target.objects.aget(id=body["id"])
    assert target.ingest_token_hash == hash_token(body["ingest_token"])


async def test_list_targets_scoped_to_active_org(
    authed_client: AsyncClient, target: Target
) -> None:
    """A target owned by a different org must not appear in the list."""
    from asgiref.sync import sync_to_async

    from apps.accounts.models import Membership, Organization, User
    from apps.targets.models import generate_ingest_token

    other_user = await sync_to_async(User.objects.create_user)(
        email="z@z.com", password="otherpass99"
    )
    other_org = await sync_to_async(Organization.objects.create)(
        name="Other", slug="other-org", created_by=other_user
    )
    await sync_to_async(Membership.objects.create)(
        user=other_user, organization=other_org, role=Membership.Role.OWNER
    )
    plaintext, digest = generate_ingest_token()
    await sync_to_async(Target.objects.create)(
        organization=other_org, name="other-target", ingest_token_hash=digest
    )

    r = await authed_client.get("/api/targets")
    assert r.status_code == 200
    names = [t["name"] for t in r.json()]
    assert "test-target" in names
    assert "other-target" not in names


async def test_unverified_session_cannot_issue_tokens(
    authed_client: AsyncClient, user: User, target: Target
) -> None:
    """Block token changes from an existing session with an unverified login address."""
    from allauth.account.models import EmailAddress

    await EmailAddress.objects.filter(user=user).aupdate(verified=False)
    await EmailAddress.objects.acreate(user=user, email="other@example.com", verified=True)
    authed_client.cookies["pgeye_csrf"] = "test-csrf-token"
    create = await authed_client.post(
        "/api/targets",
        data={"name": "unverified"},
        content_type="application/json",
        headers=HEADERS,
    )
    rotate = await authed_client.post(f"/api/targets/{target.pk}/rotate-token", headers=HEADERS)
    assert create.status_code == rotate.status_code == 403
    assert not await Target.objects.filter(name="unverified").aexists()
    old_hash = target.ingest_token_hash
    await target.arefresh_from_db()
    assert target.ingest_token_hash == old_hash


async def test_rotate_token_invalidates_old(authed_client: AsyncClient, target: Target) -> None:
    authed_client.cookies["pgeye_csrf"] = "test-csrf-token"
    old_hash = target.ingest_token_hash
    r = await authed_client.post(
        f"/api/targets/{target.id}/rotate-token",
        headers=HEADERS,
    )
    assert r.status_code == 200
    new_token = r.json()["ingest_token"]
    assert new_token.startswith(TOKEN_PREFIX)
    target = await Target.objects.aget(id=target.id)
    assert target.ingest_token_hash != old_hash
    assert target.ingest_token_hash == hash_token(new_token)


async def test_delete_target_404_when_not_owned(authed_client: AsyncClient) -> None:
    import uuid

    authed_client.cookies["pgeye_csrf"] = "test-csrf-token"
    r = await authed_client.delete(f"/api/targets/{uuid.uuid4()}", headers=HEADERS)
    assert r.status_code == 404


async def test_create_target_enforces_plan_server_cap(
    authed_client: AsyncClient, organization: Organization
) -> None:
    """After the first trial server, the API rejects another target."""
    from apps.accounts.models import Organization

    await Organization.objects.filter(pk=organization.pk).aupdate(plan_id="trial")
    authed_client.cookies["pgeye_csrf"] = "test-csrf-token"

    async def _create(name: str) -> ClientResponse:
        return await authed_client.post(
            "/api/targets",
            data={"name": name, "hostname_hint": "db"},
            content_type="application/json",
            headers=HEADERS,
        )

    assert (await _create("prod-1")).status_code == 201
    r2 = await _create("prod-2")
    assert r2.status_code == 403, r2.content
    assert "plan allows" in r2.json()["detail"].lower()
    assert await Target.objects.filter(organization=organization).acount() == 1


async def test_delete_revokes_immediately_and_purges_telemetry_in_batches(
    authed_client: AsyncClient, target: Target, ingest_token: str
) -> None:
    """Retire the target, try its token and purge dependent rows across batch boundaries."""
    import datetime as dt

    from asgiref.sync import sync_to_async
    from django.utils import timezone

    from apps.collection.models import ActivitySample
    from apps.ingest.models import IngestBatch

    for n in range(5):
        await ActivitySample.objects.acreate(
            target=target, sampled_at=timezone.now() - dt.timedelta(minutes=n)
        )
    await IngestBatch.objects.acreate(target=target, sequence=1, payload=b"", payload_size=0)
    authed_client.cookies["pgeye_csrf"] = "test-csrf-token"
    response = await authed_client.delete(f"/api/targets/{target.pk}", headers=HEADERS)
    assert response.status_code == 200
    assert not await Target.objects.filter(pk=target.pk).aexists()
    assert await ActivitySample.objects.filter(target_id=target.pk).acount() == 5
    from apps.ingest.jobs import _process_ingest_batch_sync
    from apps.ingest.views import _resolve_target
    from apps.targets.jobs import purge_target

    assert await _resolve_target(f"Bearer {ingest_token}") is None
    await sync_to_async(_process_ingest_batch_sync)(str(target.pk), 1, None)
    assert await IngestBatch.objects.filter(target_id=target.pk, status="pending").aexists()
    await sync_to_async(purge_target)(str(target.pk), batch_size=2)
    await sync_to_async(purge_target)(str(target.pk), batch_size=2)
    assert not await Target.all_objects.filter(pk=target.pk).aexists()
    assert not await ActivitySample.objects.filter(target_id=target.pk).aexists()
    assert not await IngestBatch.objects.filter(target_id=target.pk).aexists()


async def test_request_authenticated_before_retirement_cannot_stage(
    authed_client: AsyncClient, target: Target, ingest_token: str, monkeypatch: MonkeyPatch
) -> None:
    """Pause a valid upload after authentication while a separate request retires the target."""
    import asyncio

    from django.test import RequestFactory

    from apps.ingest import views
    from apps.ingest.models import IngestBatch
    from tests.test_ingest import _envelope

    authenticated, resume = asyncio.Event(), asyncio.Event()
    resolve = views._resolve_target

    async def pause_after_auth(header: str) -> Target | None:
        """Pause after token validation so retirement can occur before staging."""
        found = await resolve(header)
        authenticated.set()
        await resume.wait()
        return found

    monkeypatch.setattr(views, "_resolve_target", pause_after_auth)
    request = RequestFactory().post(
        "/api/ingest/v1/snapshots",
        data=_envelope().SerializeToString(),
        content_type="application/x-protobuf",
        headers={"Authorization": f"Bearer {ingest_token}"},
    )
    pending = asyncio.create_task(views.snapshots(request))
    await asyncio.wait_for(authenticated.wait(), timeout=5)
    try:
        authed_client.cookies["pgeye_csrf"] = "test-csrf-token"
        response = await authed_client.delete(f"/api/targets/{target.pk}", headers=HEADERS)
        assert response.status_code == 200
    finally:
        resume.set()
    assert (await pending).status_code == 401
    assert not await IngestBatch.objects.filter(target_id=target.pk).aexists()


def test_purge_preserves_other_targets_materialized_statement_hour(
    target: Target, organization: Organization
) -> None:
    """Refresh a shared materialization bucket after deleting only one target's data."""
    import datetime as dt

    from django.db import connection
    from django.utils import timezone

    from apps.targets.jobs import purge_target
    from apps.targets.models import generate_ingest_token
    from tests.seeds import seed_statement_delta

    other = Target.objects.create(
        organization=organization, name="other", ingest_token_hash=generate_ingest_token()[1]
    )
    hour = dt.datetime(2000, 1, 1, tzinfo=dt.UTC)
    for monitored in (target, other):
        seed_statement_delta(monitored, fingerprint=123, at=hour, calls=5)
    with connection.cursor() as cur:
        cur.execute(
            "CALL refresh_continuous_aggregate('statement_hourly', "
            "%s::timestamptz, %s::timestamptz)",
            [hour, hour + dt.timedelta(hours=1)],
        )
        cur.execute(
            "SELECT count(*) FROM statement_hourly WHERE bucket = %s AND target_id IN (%s, %s)",
            [hour, target.pk, other.pk],
        )
        assert cur.fetchone()[0] == 2
    Target.objects.filter(pk=target.pk).update(deleted_at=timezone.now())
    purge_target(str(target.pk))
    with connection.cursor() as cur:
        cur.execute(
            "SELECT target_id, calls FROM statement_hourly "
            "WHERE bucket = %s AND target_id IN (%s, %s)",
            [hour, target.pk, other.pk],
        )
        assert cur.fetchall() == [(other.pk, 5)]
