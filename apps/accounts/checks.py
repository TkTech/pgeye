"""Startup safety checks that Django has no built-in setting for."""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.conf import settings
from django.core.checks import Error, register

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.apps import AppConfig


@register()
def secret_key_is_persistent(
    app_configs: Iterable[AppConfig] | None, **kwargs: object
) -> list[Error]:
    """A production boot with an unset PGEYE_SECRET_KEY silently generates an
    ephemeral key, so every restart invalidates all sessions and CSRF tokens.
    Fail closed instead."""
    if not settings.DEBUG and getattr(settings, "_SECRET_KEY_IS_EPHEMERAL", False):
        return [
            Error(
                "PGEYE_SECRET_KEY is not set. A generated key is a dev-only "
                "convenience; production must set it explicitly.",
                id="pgeye.E001",
            )
        ]
    return []


@register()
def secrets_key_is_set(app_configs: Iterable[AppConfig] | None, **kwargs: object) -> list[Error]:
    """Without PGEYE_SECRETS_KEY, notification channel credentials (Slack/webhook
    URLs, PagerDuty routing keys) are stored in plaintext. Fail closed in prod."""
    if not settings.DEBUG and not getattr(settings, "PGEYE_SECRETS_KEY", ""):
        return [
            Error(
                "PGEYE_SECRETS_KEY is not set. Notification channel credentials "
                "would be stored in plaintext; production must set it explicitly.",
                id="pgeye.E002",
            )
        ]
    return []
