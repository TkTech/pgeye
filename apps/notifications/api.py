"""Notification API: backend catalog, org channels, personal preferences."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Router, Schema, Status
from ninja.errors import HttpError
from pydantic import BaseModel, Field

from apps.accounts.middleware import SessionRequest, require_user
from apps.accounts.models import Organization
from apps.accounts.permissions import Permission, check_monitoring_permission, check_permission
from apps.advisors.levels import Level
from apps.advisors.rules.base import all_rules
from apps.api.schemas import OkOut
from apps.audit.logger import audit
from apps.notifications.backends.base import RegisteredBackend
from apps.targets.models import Target

from .backends import get_backend, org_backends
from .backends.base import ChannelConfigError
from .models import (
    DeliveryMode,
    NotificationChannel,
    NotificationDelivery,
    UserNotificationPreference,
)
from .secrets import REDACTED, decrypt_config, encrypt_config, redact
from .service import DEFAULT_MIN_LEVEL, DEFAULT_MODE

router = Router()


class BackendOut(Schema):
    key: str
    label: str
    description: str
    config_schema: dict[str, object]
    secret_fields: list[str]


class ChannelOut(Schema):
    id: UUID
    name: str
    backend: str
    backend_label: str
    config: dict[str, object]
    enabled: bool
    min_level: str
    rule_keys: list[str]
    target_ids: list[str]
    notify_on_resolve: bool
    created_at: datetime
    last_success_at: datetime | None
    last_error: str
    last_error_at: datetime | None


class ChannelIn(Schema):
    name: str = Field(max_length=100)
    backend: str
    config: dict[str, object]
    enabled: bool = True
    min_level: str = Level.ALARM
    rule_keys: list[str] = Field(default_factory=list)
    target_ids: list[str] = Field(default_factory=list)
    notify_on_resolve: bool = True


class ChannelUpdateIn(Schema):
    name: str | None = Field(default=None, max_length=100)
    config: dict[str, object] | None = None
    enabled: bool | None = None
    min_level: str | None = None
    rule_keys: list[str] | None = None
    target_ids: list[str] | None = None
    notify_on_resolve: bool | None = None


class PreferenceOut(Schema):
    rule_key: str
    mode: str
    min_level: str
    inherited: bool = False


class PreferenceIn(Schema):
    rule_key: str = ""
    mode: str
    min_level: str = Level.ALARM


class TestResultOut(Schema):
    ok: bool
    detail: str = ""


@router.get("/backends", response=list[BackendOut], operation_id="list_notification_backends")
async def list_notification_backends(request: HttpRequest) -> list[BackendOut]:
    """Backend catalog with JSON Schemas the UI renders as forms."""
    await check_permission(request, Permission.TELEMETRY_VIEW)
    return [
        BackendOut(
            key=backend.key,
            label=backend.label,
            description=backend.description,
            config_schema=backend.config_schema(),
            secret_fields=sorted(backend.secret_fields()),
        )
        for backend in org_backends()
    ]


NOTIFICATIONS_GATED_MESSAGE = "Your plan does not include notification channels."


def _require_notifications(org: Organization) -> None:
    """Reject channel changes on plans without notifications."""
    if not org.limits.notifications:
        raise HttpError(403, NOTIFICATIONS_GATED_MESSAGE)


def _serialize_channel(channel: NotificationChannel) -> ChannelOut:
    """Expose channel settings with credential fields masked."""
    backend = get_backend(channel.backend)
    config = decrypt_config(channel.config)
    secrets = backend.secret_fields() if backend else set()
    return ChannelOut(
        id=channel.id,
        name=channel.name,
        backend=channel.backend,
        backend_label=backend.label if backend else channel.backend,
        config=redact(config, secrets),
        enabled=channel.enabled,
        min_level=channel.min_level,
        rule_keys=channel.rule_keys or [],
        target_ids=channel.target_ids or [],
        notify_on_resolve=channel.notify_on_resolve,
        created_at=channel.created_at,
        last_success_at=channel.last_success_at,
        last_error=channel.last_error,
        last_error_at=channel.last_error_at,
    )


def _validate_routing(org: Organization, payload: ChannelIn | ChannelUpdateIn) -> None:
    """Validate severity, rule keys and target ownership before storing routing criteria."""
    if payload.min_level is not None and payload.min_level not in Level.values:
        raise HttpError(400, f"Unknown level: {payload.min_level}")
    if payload.rule_keys:
        known = {r.key for r in all_rules()}
        unknown = set(payload.rule_keys) - known
        if unknown:
            raise HttpError(400, f"Unknown rules: {', '.join(sorted(unknown))}")
    if payload.target_ids:
        owned = set(
            str(pk)
            for pk in Target.objects.filter(
                organization=org, id__in=payload.target_ids
            ).values_list("id", flat=True)
        )
        missing = set(payload.target_ids) - owned
        if missing:
            raise HttpError(400, "One or more targets do not belong to this organization.")


def _merge_config(
    backend: RegisteredBackend, submitted: dict[str, object], existing: dict[str, object]
) -> dict[str, object]:
    """Keep stored secrets when the form submits the redaction marker back.

    The UI shows the marker rather than the credential, so editing a channel's
    name must not blank its webhook URL.
    """
    merged = dict(submitted)
    for field in backend.secret_fields():
        if merged.get(field) in (REDACTED, "", None) and existing.get(field):
            merged[field] = existing[field]
    return merged


@router.get("/channels", response=list[ChannelOut], operation_id="list_notification_channels")
async def list_notification_channels(request: HttpRequest) -> list[ChannelOut]:
    """List redacted notification channels for the active organization."""
    org = await check_permission(request, Permission.ALERT_MANAGE)

    def _fetch() -> list[ChannelOut]:
        """Serialize each channel with its secret fields masked."""
        return [
            _serialize_channel(c)
            for c in NotificationChannel.objects.filter(organization=org).order_by("name")
        ]

    return await sync_to_async(_fetch)()


@router.post("/channels", response={201: ChannelOut}, operation_id="create_notification_channel")
async def create_notification_channel(
    request: SessionRequest, payload: ChannelIn
) -> Status[ChannelOut]:
    """Validate the destination and routing criteria before storing channel credentials."""
    org = await check_permission(request, Permission.ALERT_MANAGE)
    _require_notifications(org)
    actor = await require_user(request)

    backend = get_backend(payload.backend)
    if backend is None or backend.key == "email":
        raise HttpError(400, f"Unknown channel type: {payload.backend}")

    def _create() -> ChannelOut:
        """Check destination and channel-name constraints before recording the new channel."""
        _validate_routing(org, payload)
        try:
            config = backend.parse_config(payload.config)
        except Exception as exc:
            raise HttpError(400, f"Invalid configuration: {exc}") from exc
        _assert_urls_allowed(backend, config)

        if NotificationChannel.objects.filter(organization=org, name=payload.name).exists():
            raise HttpError(409, "A channel with that name already exists.")

        channel = NotificationChannel.objects.create(
            organization=org,
            name=payload.name,
            backend=payload.backend,
            config=encrypt_config(config.model_dump(mode="json")),
            enabled=payload.enabled,
            min_level=payload.min_level,
            rule_keys=payload.rule_keys,
            target_ids=payload.target_ids,
            notify_on_resolve=payload.notify_on_resolve,
            created_by=actor if getattr(actor, "is_authenticated", False) else None,
        )
        audit(
            org,
            actor,
            "notification.channel_created",
            target=channel,
            label=channel.name,
            backend=channel.backend,
            min_level=channel.min_level,
        )
        return _serialize_channel(channel)

    return Status(201, await sync_to_async(_create)())


def _assert_urls_allowed(backend: RegisteredBackend, config: BaseModel) -> None:
    """Run the host allowlist at write time, not just at send time.

    A rejected URL should fail the form submission with a clear message rather
    than being accepted and then failing silently in a worker an hour later.
    """
    from .backends.base import validate_url

    if not backend.allowed_hosts:
        return
    for name in backend.config_model.model_fields:
        value = getattr(config, name, None)
        if isinstance(value, str) and value.startswith("http"):
            try:
                validate_url(value, backend.allowed_hosts)
            except ChannelConfigError as exc:
                raise HttpError(400, str(exc)) from exc


@router.put(
    "/channels/{channel_id}", response=ChannelOut, operation_id="update_notification_channel"
)
async def update_notification_channel(
    request: SessionRequest, channel_id: UUID, payload: ChannelUpdateIn
) -> ChannelOut:
    """Apply routing changes and merge credentials with the existing channel."""
    org = await check_permission(request, Permission.ALERT_MANAGE)
    _require_notifications(org)
    actor = await require_user(request)

    def _update() -> ChannelOut:
        """Load the organization's channel before validating and saving its new settings."""
        channel = NotificationChannel.objects.filter(id=channel_id, organization=org).first()
        if channel is None:
            raise HttpError(404, "Channel not found.")
        backend = get_backend(channel.backend)
        if backend is None:
            raise HttpError(400, "This channel uses a backend that is no longer available.")
        _validate_routing(org, payload)

        fields = []
        if payload.config is not None:
            existing = decrypt_config(channel.config)
            try:
                config = backend.parse_config(_merge_config(backend, payload.config, existing))
            except Exception as exc:
                raise HttpError(400, f"Invalid configuration: {exc}") from exc
            _assert_urls_allowed(backend, config)
            channel.config = encrypt_config(config.model_dump(mode="json"))
            fields.append("config")
        for name in (
            "name",
            "enabled",
            "min_level",
            "rule_keys",
            "target_ids",
            "notify_on_resolve",
        ):
            value = getattr(payload, name)
            if value is not None:
                setattr(channel, name, value)
                fields.append(name)
        if fields:
            channel.save(update_fields=fields)
            audit(
                org,
                actor,
                "notification.channel_updated",
                target=channel,
                label=channel.name,
                backend=channel.backend,
                changed=[f for f in fields if f != "config"],
            )
        return _serialize_channel(channel)

    return await sync_to_async(_update)()


@router.delete("/channels/{channel_id}", response=OkOut, operation_id="delete_notification_channel")
async def delete_notification_channel(request: SessionRequest, channel_id: UUID) -> OkOut:
    """Remove a channel from the caller's organization and record the deletion."""
    org = await check_permission(request, Permission.ALERT_MANAGE)
    actor = await require_user(request)

    def _delete() -> OkOut:
        """Delete the scoped record and return the result to the caller."""
        channel = NotificationChannel.objects.filter(id=channel_id, organization=org).first()
        if channel is None:
            raise HttpError(404, "Channel not found.")
        name, backend_key = channel.name, channel.backend
        channel.delete()
        audit(
            org,
            actor,
            "notification.channel_deleted",
            label=name,
            backend=backend_key,
        )
        return OkOut(
            ok=True,
        )

    return await sync_to_async(_delete)()


@router.post(
    "/channels/{channel_id}/test", response=TestResultOut, operation_id="test_notification_channel"
)
async def test_notification_channel(request: SessionRequest, channel_id: UUID) -> TestResultOut:
    """Send a test message so an admin can confirm the wiring before relying on it."""
    org = await check_permission(request, Permission.ALERT_MANAGE)
    _require_notifications(org)
    actor = await require_user(request)

    def _load() -> tuple[str, dict[str, object], str]:
        """Read the channel configuration needed for a test delivery."""
        channel = NotificationChannel.objects.filter(id=channel_id, organization=org).first()
        if channel is None:
            raise HttpError(404, "Channel not found.")
        return channel.backend, decrypt_config(channel.config), channel.name

    backend_key, raw_config, name = await sync_to_async(_load)()
    backend = get_backend(backend_key)
    if backend is None:
        raise HttpError(400, "This channel uses a backend that is no longer available.")

    try:
        await backend.verify_config(raw_config)
    except Exception as exc:
        await sync_to_async(_record_test)(channel_id, str(exc))
        return TestResultOut(
            ok=False,
            detail=str(exc)[:500],
        )

    await sync_to_async(_record_test)(channel_id, "")
    await sync_to_async(audit)(
        org, actor, "notification.channel_tested", label=name, backend=backend_key
    )
    return TestResultOut(
        ok=True,
        detail="Test message sent.",
    )


def _record_test(channel_id: UUID, error: str) -> None:
    """Record the channel's last test result and timestamp."""
    from django.utils import timezone

    if error:
        NotificationChannel.objects.filter(id=channel_id).update(
            last_error=error[:2000], last_error_at=timezone.now()
        )
    else:
        NotificationChannel.objects.filter(id=channel_id).update(
            last_success_at=timezone.now(), last_error="", last_error_at=None
        )


@router.get(
    "/preferences", response=list[PreferenceOut], operation_id="list_notification_preferences"
)
async def list_notification_preferences(request: SessionRequest) -> list[PreferenceOut]:
    """Return the user's default delivery policy and rule-specific overrides."""
    org = await check_permission(request, Permission.TELEMETRY_VIEW)
    user = await require_user(request)

    def _fetch() -> list[PreferenceOut]:
        """Combine the default notification mode with the user's rule-specific overrides."""
        rows = list(UserNotificationPreference.objects.filter(user=user, organization=org))
        by_key = {r.rule_key: r for r in rows}
        default = by_key.get("")
        out = [
            PreferenceOut(
                rule_key="",
                mode=default.mode if default else DEFAULT_MODE,
                min_level=default.min_level if default else DEFAULT_MIN_LEVEL,
                inherited=default is None,
            )
        ]
        for rule in all_rules():
            override = by_key.get(rule.key)
            if override is None:
                continue
            out.append(
                PreferenceOut(
                    rule_key=rule.key,
                    mode=override.mode,
                    min_level=override.min_level,
                    inherited=False,
                )
            )
        return out

    return await sync_to_async(_fetch)()


@router.put("/preferences", response=PreferenceOut, operation_id="update_notification_preference")
async def update_notification_preference(
    request: SessionRequest, payload: PreferenceIn
) -> PreferenceOut:
    """Set an organization-specific notification preference for the signed-in user."""
    org = await check_permission(request, Permission.TELEMETRY_VIEW)
    user = await require_user(request)

    if payload.mode not in DeliveryMode.values:
        raise HttpError(400, f"Unknown mode: {payload.mode}")
    if payload.min_level not in Level.values:
        raise HttpError(400, f"Unknown level: {payload.min_level}")
    if payload.rule_key and payload.rule_key not in {r.key for r in all_rules()}:
        raise HttpError(404, "Unknown rule.")

    def _save() -> PreferenceOut:
        """Persist the user's delivery mode and severity threshold for the selected rule."""
        pref, _ = UserNotificationPreference.objects.update_or_create(
            user=user,
            organization=org,
            rule_key=payload.rule_key,
            defaults={"mode": payload.mode, "min_level": payload.min_level},
        )
        return PreferenceOut(
            rule_key=pref.rule_key,
            mode=pref.mode,
            min_level=pref.min_level,
            inherited=False,
        )

    return await sync_to_async(_save)()


@router.delete(
    "/preferences/{rule_key}", response=OkOut, operation_id="reset_notification_preference"
)
async def reset_notification_preference(request: SessionRequest, rule_key: str) -> OkOut:
    """Drop a per-rule override so it inherits the member's default again."""
    org = await check_permission(request, Permission.TELEMETRY_VIEW)
    user = await require_user(request)

    def _delete() -> OkOut:
        """Delete the scoped record and return the result to the caller."""
        UserNotificationPreference.objects.filter(
            user=user, organization=org, rule_key=rule_key
        ).delete()
        return OkOut(
            ok=True,
        )

    return await sync_to_async(_delete)()


class DeliveryOut(Schema):
    id: UUID
    finding_title: str
    event: str
    recipient: str
    mode: str
    status: str
    attempts: int
    error: str
    created_at: datetime
    sent_at: datetime | None


@router.get("/deliveries", response=list[DeliveryOut], operation_id="list_notification_deliveries")
async def list_notification_deliveries(request: HttpRequest, limit: int = 100) -> list[DeliveryOut]:
    """List recent notification attempts with their recipients and delivery status."""
    org = await check_monitoring_permission(request, Permission.ALERT_MANAGE)

    def _fetch() -> list[DeliveryOut]:
        """Load delivery history with the related finding, channel and recipient."""
        rows = (
            NotificationDelivery.objects.select_related("finding", "channel", "user")
            .filter(organization=org, finding__target__deleted_at__isnull=True)
            .order_by("-created_at")[: min(max(limit, 1), 500)]
        )
        return [
            DeliveryOut(
                id=d.id,
                finding_title=d.finding.title,
                event=d.event,
                recipient=d.channel.name if d.channel else (d.user.email if d.user else ""),
                mode=d.mode,
                status=d.status,
                attempts=d.attempts,
                error=d.error,
                created_at=d.created_at,
                sent_at=d.sent_at,
            )
            for d in rows
        ]

    return await sync_to_async(_fetch)()
