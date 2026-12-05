"""Publish the latest PostgreSQL settings and the differences since the last scan."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING, Literal

from apps.collection.models import Annotation, ServerSetting, ServerSettingsSnapshot

if TYPE_CHECKING:
    from uuid import UUID

    from .proto import pgeye_pb2


def _setting_value(
    setting: ServerSetting | None, field: Literal["value", "reset_val"]
) -> str | None:
    """Format the agent-reported value and unit, preserving empty values and absent settings."""
    if setting is None:
        return None
    value = setting.get("value", "") if field == "value" else setting.get("reset_val", "")
    unit = setting.get("unit", "")
    return f"{value} {unit}" if value and unit else value


def setting_changes(
    previous: list[ServerSetting], current: list[ServerSetting]
) -> list[dict[str, object]]:
    """Compare effective settings and restart flags by name across two complete snapshots."""
    before = {row["name"]: row for row in previous}
    after = {row["name"]: row for row in current}
    changes = []
    for name in sorted(before.keys() | after.keys()):
        old, new = before.get(name), after.get(name)
        if old == new:
            continue
        fields: dict[str, object] = {}
        values = [_setting_value(old, "value"), _setting_value(new, "value")]
        if values[0] != values[1]:
            fields["value"] = values
        if old is not None and new is not None:
            reset = [_setting_value(old, "reset_val"), _setting_value(new, "reset_val")]
            if reset != values and reset[0] != reset[1]:
                fields["reset"] = reset
        if new is not None and new.get("pending_restart", False) != bool(
            old and old.get("pending_restart")
        ):
            fields["pending_restart"] = new.get("pending_restart", False)
        if fields:
            changes.append({"name": name, **fields})
    return changes


def store_settings(
    target_id: str | UUID,
    sample: pgeye_pb2.SettingsSnapshot,
    sampled_at: dt.datetime,
) -> int:
    """Store the latest settings and publish one annotation for changes observed together."""
    previous = ServerSettingsSnapshot.objects.filter(target_id=target_id).first()
    if previous is not None and previous.sampled_at >= sampled_at:
        return 0
    payload: list[ServerSetting] = [
        {
            "name": s.name,
            "value": s.value,
            "unit": s.unit,
            "boot_val": s.boot_val,
            "reset_val": s.reset_val,
            "source": s.source,
            "short_desc": s.short_desc,
            "category": s.category,
            "vartype": s.vartype,
            "max_val": s.max_val,
            "min_val": s.min_val,
            "pending_restart": s.pending_restart,
        }
        for s in sample.settings
    ]
    if previous is None:
        ServerSettingsSnapshot.objects.create(
            target_id=target_id, sampled_at=sampled_at, settings=payload
        )
    else:
        changes = setting_changes(previous.settings, payload)
        if changes:
            Annotation.objects.create(
                target_id=target_id,
                at=sampled_at,
                end=sampled_at,
                kind="settings_changed",
                key="settings",
                scopes=["server-settings"],
                payload={"changes": changes},
            )
        previous.settings = payload
        previous.sampled_at = sampled_at
        previous.save(update_fields=["settings", "sampled_at"])
    return len(payload)
