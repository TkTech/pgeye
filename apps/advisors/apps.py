from importlib import import_module
from typing import override

from django.apps import AppConfig


class AdvisorsConfig(AppConfig):
    name = "apps.advisors"
    label = "advisors"
    default_auto_field = "django.db.models.BigAutoField"

    @override
    def ready(self) -> None:
        """Import the rule modules so their decorators populate the registry."""
        import_module("apps.advisors.rules")
