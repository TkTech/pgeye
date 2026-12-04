from __future__ import annotations

from importlib import import_module
from typing import override

from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = "apps.accounts"
    label = "accounts"
    default_auto_field = "django.db.models.BigAutoField"

    @override
    def ready(self) -> None:
        """Load authentication signals and startup checks when Django initializes the app."""
        import_module("apps.accounts.allauth")
        import_module("apps.accounts.checks")
        import_module("apps.accounts.security")
