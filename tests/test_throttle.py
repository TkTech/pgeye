from __future__ import annotations

from typing import TYPE_CHECKING

from django.test import override_settings

if TYPE_CHECKING:
    from django.test import AsyncClient

LOCAL_CACHE = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "throttle-test",
    },
    "throttles": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "throttle-test-ninja",
    },
}

HEADERS = {"X-CSRFToken": "test-csrf-token"}


@override_settings(CACHES=LOCAL_CACHE)
async def test_invitation_preview_throttle_kicks_in(
    client: AsyncClient, transactional_db: None
) -> None:
    """Repeat invitation previews against the configured rate window."""
    from django.core.cache import caches

    caches["default"].clear()
    caches["throttles"].clear()

    for _ in range(30):
        r = await client.get("/api/invitations/preview?token=bogus")
        assert r.status_code == 404, r.content

    r = await client.get("/api/invitations/preview?token=bogus")
    assert r.status_code == 429


@override_settings(CACHES=LOCAL_CACHE)
async def test_invitation_accept_throttle_kicks_in(
    client: AsyncClient, transactional_db: None
) -> None:
    """Repeat invitation accept attempts against their configured rate window."""
    from django.core.cache import caches

    caches["default"].clear()
    caches["throttles"].clear()
    client.cookies["pgeye_csrf"] = "test-csrf-token"

    for _ in range(10):
        r = await client.post(
            "/api/invitations/accept",
            data={"token": "bogus", "password": "irrelevant99"},
            content_type="application/json",
            headers=HEADERS,
        )
        assert r.status_code == 404, r.content

    r = await client.post(
        "/api/invitations/accept",
        data={"token": "bogus", "password": "irrelevant99"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert r.status_code == 429
