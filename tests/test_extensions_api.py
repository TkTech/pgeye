from __future__ import annotations

from typing import TYPE_CHECKING

from asgiref.sync import sync_to_async
from django.utils import timezone

if TYPE_CHECKING:
    from django.test import AsyncClient

    from apps.collection.models import ServerExtensionsSnapshot
    from apps.targets.models import Target


async def _seed_extensions(
    target: Target, extensions: list[dict[str, str]]
) -> tuple[ServerExtensionsSnapshot, bool]:
    from apps.collection.models import ServerExtensionsSnapshot

    return await sync_to_async(ServerExtensionsSnapshot.objects.update_or_create)(
        target=target,
        defaults={"sampled_at": timezone.now(), "extensions": extensions},
    )


async def test_extensions_empty(authed_client: AsyncClient, target: Target) -> None:
    r = await authed_client.get(f"/api/collection/{target.id}/extensions")
    assert r.status_code == 200
    body = r.json()
    assert body["items"] == []
    assert body["sampled_at"] is None


async def test_extensions_returns_latest(authed_client: AsyncClient, target: Target) -> None:
    await _seed_extensions(
        target,
        [
            {
                "database": "postgres",
                "name": "pg_stat_statements",
                "schema": "public",
                "version": "1.11",
                "description": ("track planning and execution statistics of all SQL statements"),
            },
            {
                "database": "app",
                "name": "pgcrypto",
                "schema": "public",
                "version": "1.3",
                "description": "cryptographic functions",
            },
        ],
    )
    r = await authed_client.get(f"/api/collection/{target.id}/extensions")
    assert r.status_code == 200
    body = r.json()
    by_key = {(e["database"], e["name"]): e for e in body["items"]}
    assert ("postgres", "pg_stat_statements") in by_key
    assert by_key[("postgres", "pg_stat_statements")]["version"] == "1.11"
    assert by_key[("app", "pgcrypto")]["schema_name"] == "public"


async def test_extensions_ingest_upsert(target: Target) -> None:
    """Extensions snapshot must replace (not append) on each ingest, and
    must NOT clobber the previous snapshot when an envelope happens to
    arrive with no extensions (e.g. only the lightweight cycle ran)."""
    from apps.collection.models import ServerExtensionsSnapshot
    from apps.ingest.jobs import _persist_envelope
    from apps.ingest.proto import pgeye_pb2

    def envelope_with(exts: list[dict[str, str]]) -> pgeye_pb2.IngestEnvelope:
        """Build an envelope with the supplied database extension inventory."""
        env = pgeye_pb2.IngestEnvelope()
        for e in exts:
            row = env.extensions.add()
            row.database = e["database"]
            row.name = e["name"]
            row.schema = e["schema"]
            row.version = e["version"]
            row.description = e.get("description", "")
        return env

    e1 = envelope_with(
        [
            {"database": "postgres", "name": "pgcrypto", "schema": "public", "version": "1.3"},
            {
                "database": "postgres",
                "name": "pg_stat_statements",
                "schema": "public",
                "version": "1.11",
            },
        ]
    )
    await sync_to_async(_persist_envelope)(target.id, e1, timezone.now())
    row = await ServerExtensionsSnapshot.objects.aget(target=target)
    assert len(row.extensions) == 2

    # Non-size cycle: envelope without extensions → snapshot must persist
    # unchanged (we'd lose all extension info otherwise).
    e2 = envelope_with([])
    await sync_to_async(_persist_envelope)(target.id, e2, timezone.now())
    row = await ServerExtensionsSnapshot.objects.aget(target=target)
    assert len(row.extensions) == 2  # unchanged

    e3 = envelope_with(
        [
            {"database": "app", "name": "vector", "schema": "public", "version": "0.7.0"},
        ]
    )
    await sync_to_async(_persist_envelope)(target.id, e3, timezone.now())
    row = await ServerExtensionsSnapshot.objects.aget(target=target)
    assert len(row.extensions) == 1
    assert row.extensions[0]["name"] == "vector"
