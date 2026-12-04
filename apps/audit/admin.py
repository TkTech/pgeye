from __future__ import annotations

from typing import override

from django.contrib import admin
from django.http import HttpRequest

from .models import AuditLogEntry


@admin.register(AuditLogEntry)
class AuditLogEntryAdmin(admin.ModelAdmin[AuditLogEntry]):
    """Append-only - admin can read but never mutate."""

    list_display = ("created_at", "organization", "actor", "action", "target_type", "target_label")
    list_filter = ("action", "target_type")
    search_fields = (
        "action",
        "target_label",
        "actor__email",
        "organization__name",
        "organization__slug",
    )
    autocomplete_fields = ("organization", "actor")
    readonly_fields = (
        "id",
        "organization",
        "actor",
        "action",
        "target_type",
        "target_id",
        "target_label",
        "metadata",
        "created_at",
    )
    date_hierarchy = "created_at"

    @override
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    @override
    def has_change_permission(self, request: HttpRequest, obj: AuditLogEntry | None = None) -> bool:
        return False

    @override
    def has_delete_permission(self, request: HttpRequest, obj: AuditLogEntry | None = None) -> bool:
        return False
