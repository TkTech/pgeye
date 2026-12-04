from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from chancy import Chancy
    from django.test import AsyncClient

    from apps.accounts.models import User


async def test_healthz(client: AsyncClient) -> None:
    r = await client.get("/healthz")
    assert r.status_code == 200
    assert r.content == b"ok"


async def test_healthz_ignores_the_host_header(client: AsyncClient) -> None:
    r = await client.get("/healthz", headers={"host": "0a1b2c3d4e5f"})
    assert r.status_code == 200
    assert r.content == b"ok"


async def test_other_paths_still_validate_the_host_header(client: AsyncClient) -> None:
    r = await client.get("/api/auth/bootstrap", headers={"host": "0a1b2c3d4e5f"})
    assert r.status_code == 400


async def test_bootstrap_anonymous(client: AsyncClient, transactional_db: None) -> None:
    r = await client.get("/api/auth/bootstrap")
    assert r.status_code == 200
    body = r.json()
    assert body["signup_mode"] in {"open", "invite_only", "closed"}
    assert body["user"] is None


async def test_bootstrap_anonymous_with_existing_user(client: AsyncClient, user: User) -> None:
    """Anonymous bootstrap shouldn't reveal whether the system has users."""
    r = await client.get("/api/auth/bootstrap")
    body = r.json()
    assert body["user"] is None  # anonymous request, even though a user exists
    assert body["organizations"] == []


async def test_authed_client_sees_self(authed_client: AsyncClient, user: User) -> None:
    r = await authed_client.get("/api/auth/bootstrap")
    body = r.json()
    assert body["user"]["email"] == user.email
    assert body["active_organization"] == "acme"


async def test_chancy_app_alive(chancy_app: Chancy) -> None:
    """The session-scoped Chancy app should be usable."""
    assert chancy_app is not None
    async with chancy_app.pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT 1")
            assert await cur.fetchone() == (1,)
