from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from asgiref.sync import sync_to_async
from django.test import override_settings

from apps.notifications.models import NotificationChannel, UserNotificationPreference
from apps.notifications.secrets import (
    REDACTED,
    decrypt_config,
    encrypt_config,
    redact,
)

if TYPE_CHECKING:
    from django.test import AsyncClient
    from django.test.client import _MonkeyPatchedASGIResponse as ClientResponse

    from apps.accounts.models import Organization, User

pytestmark = pytest.mark.django_db(transaction=True)


HEADERS = {"X-Pgeye-Org": "acme"}
SLACK_URL = "https://hooks.slack.com/services/T000/B000/secrettoken"


async def create_channel(client: AsyncClient, **overrides: object) -> ClientResponse:
    """Create a channel through the HTTP endpoint with the supplied routing settings."""
    payload: dict[str, object] = {
        "name": "ops-alerts",
        "backend": "slack",
        "config": {"webhook_url": SLACK_URL},
        "min_level": "alarm",
    }
    payload.update(overrides)
    return await client.post(
        "/api/notifications/channels",
        data=payload,
        content_type="application/json",
        headers=HEADERS,
    )


async def test_backend_catalog_drives_the_form(
    authed_client: AsyncClient, organization: Organization
) -> None:
    """Use the registered backends' configuration schemas to check the form contract."""
    resp = await authed_client.get("/api/notifications/backends", headers=HEADERS)

    assert resp.status_code == 200
    backends = {b["key"]: b for b in resp.json()}
    assert set(backends) == {"slack", "discord", "pagerduty"}

    slack = backends["slack"]
    props = slack["config_schema"]["properties"]
    assert props["webhook_url"]["title"] == "Incoming webhook URL"
    assert props["webhook_url"]["secret"] is True
    assert props["webhook_url"]["placeholder"].startswith("https://hooks.slack.com")
    assert slack["secret_fields"] == ["webhook_url"]

    region = backends["pagerduty"]["config_schema"]["properties"]["region"]
    assert set(region.get("enum", [])) == {"us", "eu"} or "$ref" in str(region)


async def test_create_channel(authed_client: AsyncClient, organization: Organization) -> None:
    resp = await create_channel(authed_client)

    assert resp.status_code == 201
    body = resp.json()
    assert body["name"] == "ops-alerts"
    assert body["backend_label"] == "Slack"
    assert body["config"]["webhook_url"] == REDACTED
    assert await NotificationChannel.objects.acount() == 1


async def test_created_channel_stores_the_secret_encrypted(
    authed_client: AsyncClient, organization: Organization
) -> None:
    with override_settings(PGEYE_SECRETS_KEY="unit-test-key"):
        await create_channel(authed_client)
        channel = await NotificationChannel.objects.afirst()

        assert channel is not None
        assert "secrettoken" not in str(channel.config)
        assert channel is not None
        assert decrypt_config(channel.config)["webhook_url"] == SLACK_URL


async def test_create_rejects_an_off_allowlist_url(
    authed_client: AsyncClient, organization: Organization
) -> None:
    resp = await create_channel(
        authed_client, config={"webhook_url": "https://hooks.slack.com.evil.com/x"}
    )

    assert resp.status_code == 400
    assert "host must be one of" in resp.json()["detail"]
    assert not await NotificationChannel.objects.aexists()


async def test_create_rejects_a_plaintext_url(
    authed_client: AsyncClient, organization: Organization
) -> None:
    resp = await create_channel(
        authed_client, config={"webhook_url": "http://hooks.slack.com/services/x"}
    )
    assert resp.status_code == 400


async def test_create_rejects_an_unknown_backend(
    authed_client: AsyncClient, organization: Organization
) -> None:
    resp = await create_channel(authed_client, backend="carrier-pigeon")
    assert resp.status_code == 400


async def test_email_cannot_be_created_as_an_org_channel(
    authed_client: AsyncClient, organization: Organization
) -> None:
    """Email is addressed per person; it is not a shared destination."""
    resp = await create_channel(
        authed_client, backend="email", config={"recipient": "ops@example.com"}
    )
    assert resp.status_code == 400


async def test_create_rejects_a_duplicate_name(
    authed_client: AsyncClient, organization: Organization
) -> None:
    await create_channel(authed_client)
    resp = await create_channel(authed_client)
    assert resp.status_code == 409


async def test_create_rejects_an_unknown_rule_filter(
    authed_client: AsyncClient, organization: Organization
) -> None:
    resp = await create_channel(authed_client, rule_keys=["nope.not.a.rule"])
    assert resp.status_code == 400


async def test_create_rejects_a_foreign_target_filter(
    authed_client: AsyncClient, organization: Organization
) -> None:
    resp = await create_channel(authed_client, target_ids=["00000000-0000-0000-0000-000000000000"])
    assert resp.status_code == 400


async def test_update_preserves_the_secret_when_the_marker_comes_back(
    authed_client: AsyncClient, organization: Organization
) -> None:
    """Renaming a channel must not blank its webhook URL."""
    with override_settings(PGEYE_SECRETS_KEY="unit-test-key"):
        created = await create_channel(authed_client)
        channel_id = created.json()["id"]

        resp = await authed_client.put(
            f"/api/notifications/channels/{channel_id}",
            data={"name": "renamed", "config": {"webhook_url": REDACTED}},
            content_type="application/json",
            headers=HEADERS,
        )

        assert resp.status_code == 200
        assert resp.json()["name"] == "renamed"
        channel = await NotificationChannel.objects.afirst()
        assert channel is not None
        assert decrypt_config(channel.config)["webhook_url"] == SLACK_URL


async def test_update_can_replace_the_secret(
    authed_client: AsyncClient, organization: Organization
) -> None:
    new_url = "https://hooks.slack.com/services/T111/B111/newtoken"
    with override_settings(PGEYE_SECRETS_KEY="unit-test-key"):
        created = await create_channel(authed_client)

        await authed_client.put(
            f"/api/notifications/channels/{created.json()['id']}",
            data={"config": {"webhook_url": new_url}},
            content_type="application/json",
            headers=HEADERS,
        )

        channel = await NotificationChannel.objects.afirst()
        assert channel is not None
        assert decrypt_config(channel.config)["webhook_url"] == new_url


async def test_update_rejects_an_off_allowlist_url(
    authed_client: AsyncClient, organization: Organization
) -> None:
    created = await create_channel(authed_client)

    resp = await authed_client.put(
        f"/api/notifications/channels/{created.json()['id']}",
        data={"config": {"webhook_url": "https://evil.com/x"}},
        content_type="application/json",
        headers=HEADERS,
    )
    assert resp.status_code == 400


async def test_delete_channel(authed_client: AsyncClient, organization: Organization) -> None:
    created = await create_channel(authed_client)

    resp = await authed_client.delete(
        f"/api/notifications/channels/{created.json()['id']}", headers=HEADERS
    )

    assert resp.status_code == 200
    assert not await NotificationChannel.objects.aexists()


async def test_channel_audit_entries_never_contain_the_secret(
    authed_client: AsyncClient, organization: Organization
) -> None:
    """Inspect audit entries after writing a channel with a secret."""
    from apps.audit.models import AuditLogEntry

    await create_channel(authed_client)

    entries = [e async for e in AuditLogEntry.objects.filter(action__startswith="notification.")]
    assert entries
    for entry in entries:
        assert "secrettoken" not in str(entry.metadata)


async def test_channels_are_scoped_to_the_organization(
    authed_client: AsyncClient, organization: Organization, transactional_db: None
) -> None:
    """Try to read and modify channels across an organization boundary."""

    def _foreign() -> NotificationChannel:
        """Create a channel in another organization to exercise access checks."""
        from apps.accounts.models import Organization, User

        other_user = User.objects.create_user(email="bob@other.test", password="x")
        other_org = Organization.objects.create(name="Other", slug="other", created_by=other_user)
        return NotificationChannel.objects.create(
            organization=other_org, name="theirs", backend="slack", config={}
        )

    foreign = await sync_to_async(_foreign)()

    resp = await authed_client.get("/api/notifications/channels", headers=HEADERS)
    assert resp.json() == []

    resp = await authed_client.delete(f"/api/notifications/channels/{foreign.id}", headers=HEADERS)
    assert resp.status_code == 404


async def test_default_preference_is_reported_as_inherited(
    authed_client: AsyncClient, organization: Organization
) -> None:
    resp = await authed_client.get("/api/notifications/preferences", headers=HEADERS)

    assert resp.status_code == 200
    default = resp.json()[0]
    assert default["rule_key"] == ""
    assert default["mode"] == "daily"
    assert default["inherited"] is True


async def test_set_and_reset_a_per_rule_preference(
    authed_client: AsyncClient, organization: Organization, user: User
) -> None:
    resp = await authed_client.put(
        "/api/notifications/preferences",
        data={"rule_key": "index.unused", "mode": "off", "min_level": "info"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert resp.status_code == 200
    assert await UserNotificationPreference.objects.filter(rule_key="index.unused").aexists()

    listed = (await authed_client.get("/api/notifications/preferences", headers=HEADERS)).json()
    assert {p["rule_key"] for p in listed} == {"", "index.unused"}

    resp = await authed_client.delete(
        "/api/notifications/preferences/index.unused", headers=HEADERS
    )
    assert resp.status_code == 200
    assert not await UserNotificationPreference.objects.filter(rule_key="index.unused").aexists()


async def test_preference_rejects_unknown_mode_and_rule(
    authed_client: AsyncClient, organization: Organization
) -> None:
    resp = await authed_client.put(
        "/api/notifications/preferences",
        data={"rule_key": "", "mode": "telepathy"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert resp.status_code == 400

    resp = await authed_client.put(
        "/api/notifications/preferences",
        data={"rule_key": "not.a.rule", "mode": "off"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert resp.status_code == 404


async def test_preferences_are_per_user(
    authed_client: AsyncClient, organization: Organization, user: User, transactional_db: None
) -> None:
    """One member's choice must not become another's."""

    def _second_member() -> User:
        """Add a member with a different role in the same organization."""
        from apps.accounts.models import Membership, User

        other = User.objects.create_user(email="carol@example.com", password="x")
        Membership.objects.create(
            user=other, organization=organization, role=Membership.Role.MEMBER
        )
        return other

    other = await sync_to_async(_second_member)()

    await authed_client.put(
        "/api/notifications/preferences",
        data={"rule_key": "", "mode": "off"},
        content_type="application/json",
        headers=HEADERS,
    )

    assert await UserNotificationPreference.objects.filter(user=user).acount() == 1
    assert await UserNotificationPreference.objects.filter(user=other).acount() == 0


@pytest.mark.parametrize(
    ("role", "can_manage"),
    [("owner", True), ("admin", True), ("member", False), ("viewer", False)],
)
async def test_channel_management_requires_alert_manage(
    client: AsyncClient, user: User, organization: Organization, role: str, can_manage: bool
) -> None:
    """Exercise channel management as members with different grants."""
    from importlib import import_module

    from django.conf import settings as dj_settings
    from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY

    from apps.accounts.models import Membership

    await Membership.objects.filter(user=user, organization=organization).aupdate(role=role)

    engine = import_module(dj_settings.SESSION_ENGINE)
    session = engine.SessionStore()
    session[SESSION_KEY] = str(user.pk)
    session[HASH_SESSION_KEY] = await sync_to_async(user.get_session_auth_hash)()
    session[BACKEND_SESSION_KEY] = "django.contrib.auth.backends.ModelBackend"
    session["active_org"] = organization.slug
    await sync_to_async(session.save)()
    client.cookies[dj_settings.SESSION_COOKIE_NAME] = session.session_key

    resp = await create_channel(client)

    if can_manage:
        assert resp.status_code == 201
    else:
        assert resp.status_code == 403
        resp = await client.get("/api/notifications/preferences", headers=HEADERS)
        assert resp.status_code == 200


def test_encrypt_decrypt_round_trip() -> None:
    with override_settings(PGEYE_SECRETS_KEY="a-key"):
        config = {"webhook_url": SLACK_URL, "mention": "@here"}
        stored = encrypt_config(config)

        assert "secrettoken" not in str(stored)
        assert decrypt_config(stored) == config


def test_plaintext_rows_stay_readable_after_a_key_is_introduced() -> None:
    """Enabling encryption must not orphan channels created before it."""
    with override_settings(PGEYE_SECRETS_KEY=""):
        stored = encrypt_config({"webhook_url": SLACK_URL})
        assert stored["webhook_url"] == SLACK_URL

    with override_settings(PGEYE_SECRETS_KEY="a-key"):
        assert decrypt_config(stored)["webhook_url"] == SLACK_URL


def test_a_changed_key_fails_closed() -> None:
    with override_settings(PGEYE_SECRETS_KEY="original"):
        stored = encrypt_config({"webhook_url": SLACK_URL})

    with override_settings(PGEYE_SECRETS_KEY="rotated"):
        assert decrypt_config(stored) == {}


def test_redact_only_touches_secret_fields() -> None:
    out = redact({"webhook_url": SLACK_URL, "mention": "@here"}, {"webhook_url"})

    assert out["webhook_url"] == REDACTED
    assert out["mention"] == "@here"


def test_redact_leaves_empty_values_alone() -> None:
    out = redact({"webhook_url": ""}, {"webhook_url"})
    assert out["webhook_url"] == ""
