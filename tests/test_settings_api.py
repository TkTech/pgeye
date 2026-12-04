from __future__ import annotations

from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async
from django.utils import timezone

if TYPE_CHECKING:
    from django.test import AsyncClient

    from apps.collection.models import ServerSettingsSnapshot
    from apps.targets.models import Target


async def _seed_settings(
    target: Target, settings: list[dict[str, str | bool]]
) -> tuple[ServerSettingsSnapshot, bool]:
    from apps.collection.models import ServerSettingsSnapshot

    return await sync_to_async(ServerSettingsSnapshot.objects.update_or_create)(
        target=target,
        defaults={"sampled_at": timezone.now(), "settings": settings},
    )


async def test_settings_empty(authed_client: AsyncClient, target: Target) -> None:
    r = await authed_client.get(f"/api/collection/{target.id}/settings")
    assert r.status_code == 200
    body = r.json()
    assert body["items"] == []
    assert body["sampled_at"] is None


async def test_settings_returns_latest(authed_client: AsyncClient, target: Target) -> None:
    await _seed_settings(
        target,
        [
            {
                "name": "shared_buffers",
                "value": "128MB",
                "unit": "8kB",
                "boot_val": "128MB",
                "reset_val": "128MB",
                "source": "default",
                "short_desc": "Sets the number of shared memory buffers used by the server.",
                "category": "Resource Usage / Memory",
                "vartype": "integer",
            },
            {
                "name": "work_mem",
                "value": "64MB",
                "unit": "kB",
                "boot_val": "4MB",
                "reset_val": "64MB",
                "source": "configuration file",
                "short_desc": "Sets the maximum memory to be used for query workspaces.",
                "category": "Resource Usage / Memory",
                "vartype": "integer",
            },
        ],
    )
    r = await authed_client.get(f"/api/collection/{target.id}/settings")
    assert r.status_code == 200
    body = r.json()
    assert body["sampled_at"] is not None
    by_name = {s["name"]: s for s in body["items"]}
    assert "shared_buffers" in by_name
    assert "work_mem" in by_name


async def test_settings_overridden_flag(authed_client: AsyncClient, target: Target) -> None:
    """overridden is true iff source != 'default' AND value != boot_val."""
    await _seed_settings(
        target,
        [
            {
                "name": "max_connections",
                "value": "100",
                "boot_val": "100",
                "source": "default",
                "unit": "",
                "reset_val": "100",
                "short_desc": "",
                "category": "",
                "vartype": "integer",
            },
            {
                "name": "work_mem",
                "value": "64MB",
                "boot_val": "4MB",
                "source": "configuration file",
                "unit": "kB",
                "reset_val": "64MB",
                "short_desc": "",
                "category": "",
                "vartype": "integer",
            },
            {
                "name": "log_destination",
                "value": "stderr",
                "boot_val": "stderr",
                "source": "configuration file",
                "unit": "",
                "reset_val": "stderr",
                "short_desc": "",
                "category": "",
                "vartype": "string",
            },
            {
                "name": "edge_case",
                "value": "X",
                "boot_val": "Y",
                "source": "default",
                "unit": "",
                "reset_val": "X",
                "short_desc": "",
                "category": "",
                "vartype": "string",
            },
        ],
    )
    r = await authed_client.get(f"/api/collection/{target.id}/settings")
    assert r.status_code == 200
    by_name = {s["name"]: s for s in r.json()["items"]}
    assert by_name["max_connections"]["overridden"] is False
    assert by_name["work_mem"]["overridden"] is True
    assert by_name["log_destination"]["overridden"] is False
    assert by_name["edge_case"]["overridden"] is False


async def test_settings_ingest_upsert(target: Target) -> None:
    """Round-trip through _persist_envelope: settings get written once and
    later cycles replace (not append) the row."""
    from apps.collection.models import ServerSettingsSnapshot
    from apps.ingest.jobs import _persist_envelope
    from apps.ingest.proto import pgeye_pb2

    def envelope_with(settings_payload: list[dict[str, str]]) -> pgeye_pb2.IngestEnvelope:
        """Build a settings snapshot from the supplied configuration entries."""
        env = pgeye_pb2.IngestEnvelope()
        env.settings.sampled_at_unix_micros = int(timezone.now().timestamp() * 1_000_000)
        for s in settings_payload:
            entry = env.settings.settings.add()
            entry.name = s["name"]
            entry.value = s["value"]
            entry.boot_val = s["boot_val"]
            entry.source = s["source"]
        return env

    e1 = envelope_with(
        [
            {"name": "a", "value": "1", "boot_val": "1", "source": "default"},
            {"name": "b", "value": "2", "boot_val": "1", "source": "configuration file"},
        ]
    )
    await sync_to_async(_persist_envelope)(target.id, e1, timezone.now())
    row = await ServerSettingsSnapshot.objects.aget(target=target)
    assert len(row.settings) == 2

    e2 = envelope_with(
        [
            {"name": "c", "value": "3", "boot_val": "3", "source": "default"},
        ]
    )
    await sync_to_async(_persist_envelope)(target.id, e2, timezone.now())
    row = await ServerSettingsSnapshot.objects.aget(target=target)
    assert len(row.settings) == 1
    assert row.settings[0]["name"] == "c"
