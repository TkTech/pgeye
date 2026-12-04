"""Server configuration snapshots: pg_settings and installed extensions."""

from __future__ import annotations

import datetime as dt
from uuid import UUID

from asgiref.sync import sync_to_async
from django.http import HttpRequest

from ..models import ServerSetting
from ._common import resolve_target, router
from .schemas import ExtensionEntry, ExtensionsOut, SettingRow, SettingsOut


def _server_settings(target_id: str) -> tuple[dt.datetime | None, list[ServerSetting]]:
    """Read the setting values and their configuration sources."""
    from ..models import ServerSettingsSnapshot

    try:
        row = ServerSettingsSnapshot.objects.get(target_id=target_id)
    except ServerSettingsSnapshot.DoesNotExist:
        return None, []
    return row.sampled_at, list(row.settings or [])


def _is_overridden(s: ServerSetting) -> bool:
    """Treat a setting as overridden when it has a nondefault source and differs from its
    built-in value. Either condition alone can flag an unchanged setting.
    """
    if s.get("source") == "default":
        return False
    return (s.get("value") or "") != (s.get("boot_val") or "")


@router.get(
    "/{target_id}/settings",
    response=SettingsOut,
    operation_id="server_settings",
)
async def server_settings(request: HttpRequest, target_id: UUID) -> SettingsOut:
    """Return all PostgreSQL settings in the target's latest snapshot."""
    target = await resolve_target(request, target_id)
    sampled_at, items = await sync_to_async(_server_settings)(str(target.id))
    return SettingsOut(
        sampled_at=sampled_at,
        items=[
            SettingRow(
                name=s.get("name", ""),
                value=s.get("value", ""),
                unit=s.get("unit", ""),
                boot_val=s.get("boot_val", ""),
                reset_val=s.get("reset_val", ""),
                source=s.get("source", ""),
                short_desc=s.get("short_desc", ""),
                category=s.get("category", ""),
                vartype=s.get("vartype", ""),
                overridden=_is_overridden(s),
            )
            for s in items
        ],
    )


def _server_extensions(
    target_id: str,
) -> tuple[dt.datetime | None, list[dict[str, str]]]:
    """Read the latest extension inventory per database."""
    from ..models import ServerExtensionsSnapshot

    try:
        row = ServerExtensionsSnapshot.objects.get(target_id=target_id)
    except ServerExtensionsSnapshot.DoesNotExist:
        return None, []
    return row.sampled_at, list(row.extensions or [])


@router.get(
    "/{target_id}/extensions",
    response=ExtensionsOut,
    operation_id="server_extensions",
)
async def server_extensions(request: HttpRequest, target_id: UUID) -> ExtensionsOut:
    """Return installed extensions and their versions."""
    target = await resolve_target(request, target_id)
    sampled_at, items = await sync_to_async(_server_extensions)(str(target.id))
    return ExtensionsOut(
        sampled_at=sampled_at,
        items=[
            ExtensionEntry(
                database=e.get("database", ""),
                name=e.get("name", ""),
                schema_name=e.get("schema", ""),
                version=e.get("version", ""),
                description=e.get("description", ""),
            )
            for e in items
        ],
    )
