from importlib import import_module
from typing import override

from django.apps import AppConfig


class NotificationsConfig(AppConfig):
    name = "apps.notifications"
    label = "notifications"
    default_auto_field = "django.db.models.BigAutoField"

    @override
    def ready(self) -> None:
        """Import the backend implementations so their registrations are available at startup."""
        import_module("apps.notifications.backends")
