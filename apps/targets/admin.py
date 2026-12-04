from __future__ import annotations

from typing import TYPE_CHECKING, override

from django.contrib import admin

from .models import Target

if TYPE_CHECKING:
    from collections.abc import Sequence

    from django.db.models import QuerySet
    from django.http import HttpRequest


@admin.register(Target)
class TargetAdmin(admin.ModelAdmin[Target]):
    list_display = (
        "name",
        "organization",
        "status",
        "server_version",
        "hostname_hint",
        "last_seen_at",
        "created_at",
    )
    list_filter = ("status",)
    search_fields = (
        "name",
        "organization__name",
        "organization__slug",
        "hostname_hint",
        "server_version",
    )
    autocomplete_fields = ("organization", "created_by")
    readonly_fields = (
        "id",
        "ingest_token_hash",
        "agent_id",
        "agent_version",
        "server_version",
        "server_version_num",
        "server_info",
        "hostname_hint",
        "last_seen_at",
        "last_sequence",
        "created_at",
        "created_by",
    )
    fieldsets = (
        (None, {"fields": ("name", "organization", "status")}),
        (
            "Auth",
            {
                "fields": ("ingest_token_hash",),
                "description": "Token plaintext is shown once at creation; "
                "only the SHA-256 hash is stored here.",
            },
        ),
        (
            "Agent self-report",
            {
                "fields": (
                    "agent_id",
                    "agent_version",
                    "hostname_hint",
                    "server_version",
                    "server_version_num",
                    "server_info",
                    "last_seen_at",
                    "last_sequence",
                )
            },
        ),
        ("Metadata", {"fields": ("id", "created_at", "created_by")}),
    )

    @override
    def get_deleted_objects(
        self, objs: Sequence[Target] | QuerySet[Target], request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        """Preview target retirement with the permissions of the requesting administrator."""
        if not getattr(request.user, "is_superuser", False):
            return super().get_deleted_objects(objs, request)
        targets = list(objs)
        return [str(target) for target in targets], {"targets": len(targets)}, set(), []

    @override
    def delete_model(self, request: HttpRequest, obj: Target) -> None:
        obj.retire()

    @override
    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Target]) -> None:
        """Retire each target through its normal deletion path."""
        for target in queryset.iterator():
            target.retire()
