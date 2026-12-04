from __future__ import annotations

from typing import override

from django.contrib import admin
from django.http import HttpRequest

from .models import NotificationChannel, NotificationDelivery, UserNotificationPreference


@admin.register(NotificationChannel)
class NotificationChannelAdmin(admin.ModelAdmin[NotificationChannel]):
    list_display = ("name", "organization", "backend", "enabled", "min_level", "last_success_at")
    list_filter = ("backend", "enabled", "min_level")
    search_fields = ("name", "organization__slug")
    exclude = ("config",)
    readonly_fields = ("last_success_at", "last_error", "last_error_at", "created_at")


@admin.register(UserNotificationPreference)
class UserNotificationPreferenceAdmin(admin.ModelAdmin[UserNotificationPreference]):
    list_display = ("user", "organization", "rule_key", "mode", "min_level", "updated_at")
    list_filter = ("mode", "min_level")
    search_fields = ("user__email", "organization__slug", "rule_key")


@admin.register(NotificationDelivery)
class NotificationDeliveryAdmin(admin.ModelAdmin[NotificationDelivery]):
    list_display = ("created_at", "event", "status", "mode", "channel", "user", "attempts")
    list_filter = ("status", "mode", "event")
    search_fields = ("finding__title", "channel__name", "user__email")
    readonly_fields = tuple(f.name for f in NotificationDelivery._meta.fields)

    @override
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False
