from __future__ import annotations

import runpy
from typing import TYPE_CHECKING
from unittest.mock import patch

from django.test import override_settings

from apps.accounts.checks import secret_key_is_persistent, secrets_key_is_set
from config import settings

if TYPE_CHECKING:
    from pathlib import Path
    from wsgiref.types import StartResponse

    from pytest import MonkeyPatch


@override_settings(DEBUG=False, _SECRET_KEY_IS_EPHEMERAL=True)
def test_ephemeral_secret_key_errors_in_production() -> None:
    errors = secret_key_is_persistent(None)
    assert len(errors) == 1
    assert errors[0].id == "pgeye.E001"


@override_settings(DEBUG=False, PGEYE_SECRETS_KEY="")
def test_missing_secrets_key_errors_in_production() -> None:
    errors = secrets_key_is_set(None)
    assert len(errors) == 1
    assert errors[0].id == "pgeye.E002"


@override_settings(DEBUG=False, PGEYE_SECRETS_KEY="a-passphrase")
def test_set_secrets_key_ok_in_production() -> None:
    assert secrets_key_is_set(None) == []


@override_settings(DEBUG=True, PGEYE_SECRETS_KEY="")
def test_missing_secrets_key_ok_in_debug() -> None:
    assert secrets_key_is_set(None) == []


@override_settings(DEBUG=True, _SECRET_KEY_IS_EPHEMERAL=True)
def test_ephemeral_secret_key_ok_in_debug() -> None:
    assert secret_key_is_persistent(None) == []


@override_settings(DEBUG=False, _SECRET_KEY_IS_EPHEMERAL=False)
def test_explicit_secret_key_ok_in_production() -> None:
    assert secret_key_is_persistent(None) == []


def test_sentry_disables_frame_locals_when_configured(monkeypatch: MonkeyPatch) -> None:
    monkeypatch.setenv("PGEYE_SENTRY_DSN", "https://public@example.test/1")
    with patch("sentry_sdk.init") as init:
        runpy.run_path(settings.__file__)
    init.assert_called_once()
    assert init.call_args.kwargs.get("include_local_variables", True) is False


def test_spa_entry_assets_revalidate_on_reload(tmp_path: Path) -> None:
    """Request stable SPA asset names through WhiteNoise and inspect their cache headers."""
    from whitenoise import WhiteNoise

    def app(environ: dict[str, object], start_response: StartResponse) -> None:
        """Serve a test WSGI response through WhiteNoise."""
        raise AssertionError("asset was not served")

    assets = tmp_path / "spa" / "assets"
    assets.mkdir(parents=True)
    server = WhiteNoise(app, add_headers_function=settings.WHITENOISE_ADD_HEADERS_FUNCTION)
    for name in ("index.js", "index.css", "chart-abcd.js"):
        (assets / name).write_text("test")
    server.add_files(tmp_path, prefix=settings.STATIC_URL)
    headers: dict[str, str] = {}

    def start_response(status: str, values: list[tuple[str, str]]) -> None:
        headers.update(values)

    for name in ("index.js", "index.css", "chart-abcd.js"):
        headers.clear()
        environ = {"PATH_INFO": f"{settings.STATIC_URL}spa/assets/{name}", "REQUEST_METHOD": "HEAD"}
        server(environ, start_response)
        cache_control = headers["Cache-Control"]
        if name.startswith("index."):
            assert cache_control == "no-cache"
        else:
            assert "max-age" in cache_control
