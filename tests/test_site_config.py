from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from pydantic import ValidationError

from config.settings import Settings

if TYPE_CHECKING:
    from pathlib import Path

    from django.test import AsyncClient
    from pytest_django.fixtures import SettingsWrapper


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("enabled", [False, True])
async def test_hosted_pages_and_signup_notice(
    client: AsyncClient, settings: SettingsWrapper, enabled: bool
) -> None:
    """Signup advertises hosted terms only when the matching pages are available."""
    settings.PGEYE_MARKETING_ENABLED = enabled
    root = await client.get("/")
    if enabled:
        assert root.status_code == 200
    else:
        assert root.status_code == 302
        assert root["Location"] == "/app/"
    for path in ("/pricing/", "/terms/", "/privacy/"):
        assert (await client.get(path)).status_code == (200 if enabled else 404)
    bootstrap = await client.get("/api/auth/bootstrap")
    assert bootstrap.json()["marketing_enabled"] is enabled
    assert (await client.get("/app/signup")).status_code == 200


@pytest.mark.parametrize("dsn", ["", "https://abc123@sentry.example:8443/prefix/42"])
async def test_browser_sentry_destination(
    client: AsyncClient, settings: SettingsWrapper, dsn: str
) -> None:
    """The SPA and its connection policy use the configured browser DSN."""
    settings.PGEYE_FRONTEND_SENTRY_DSN = dsn
    settings.PGEYE_UMAMI_SITE_ID = ""
    response = await client.get("/app/")
    html = response.content.decode()
    assert ('name="sentry-dsn"' in html) == bool(dsn)
    directives = response["Content-Security-Policy"].split("; ")
    if dsn:
        assert f'content="{dsn}"' in html
        assert "connect-src 'self' https://sentry.example:8443" in directives
    else:
        assert "connect-src 'self'" in directives


async def test_public_lab_omits_telemetry(client: AsyncClient, settings: SettingsWrapper) -> None:
    settings.PGEYE_FRONTEND_SENTRY_DSN = "https://public@sentry.example/1"
    settings.PGEYE_UMAMI_SITE_ID = "enabled"
    response = await client.get("/app/query-lab")
    assert response.status_code == 200
    html = response.content.decode()
    assert "sentry-dsn" not in html and "umami" not in html
    assert "connect-src 'self'" in response["Content-Security-Policy"].split("; ")
    assert response["Referrer-Policy"] == "no-referrer"


async def test_planner_worker_retains_policy_on_revalidation(
    client: AsyncClient, settings: SettingsWrapper, tmp_path: Path
) -> None:
    settings.STATIC_ROOT = tmp_path
    worker = tmp_path / "spa/pgwhatif/worker.mjs"
    worker.parent.mkdir(parents=True)
    worker.write_text("export {};")
    url = "/static/spa/pgwhatif/worker.mjs"
    fresh = await client.head(url)
    assert fresh.status_code == 200
    policy = fresh["Content-Security-Policy"]
    assert "'wasm-unsafe-eval'" in policy
    cached = await client.head(url, headers={"If-None-Match": fresh["ETag"]})
    assert cached.status_code == 304
    assert cached["Content-Security-Policy"] == policy


def test_hosted_features_are_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    """A default installation opens the app and keeps browser error reporting off."""
    monkeypatch.delenv("PGEYE_MARKETING_ENABLED", raising=False)
    monkeypatch.delenv("PGEYE_FRONTEND_SENTRY_DSN", raising=False)
    config = Settings()
    assert config.MARKETING_ENABLED is False
    assert config.FRONTEND_SENTRY_DSN == ""


def test_browser_sentry_rejects_private_key() -> None:
    """A DSN containing a secret must never reach the SPA."""
    with pytest.raises(ValidationError, match="public Sentry DSN"):
        Settings.model_validate({"FRONTEND_SENTRY_DSN": "https://public:secret@sentry.example/42"})
