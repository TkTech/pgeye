from __future__ import annotations

from typing import override

from django.contrib import admin
from django.http import HttpRequest

from .models import Finding, FindingIgnore, RuleRunState, RuleSetting


@admin.register(Finding)
class FindingAdmin(admin.ModelAdmin[Finding]):
    """Read-only: findings are written by the engine, never by hand."""

    list_display = ("rule_key", "level", "status", "target", "subject", "last_seen_at")
    list_filter = ("level", "status", "rule_key")
    search_fields = ("rule_key", "subject", "title", "target__name", "organization__slug")
    readonly_fields = tuple(f.name for f in Finding._meta.fields)

    @override
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    @override
    def has_change_permission(self, request: HttpRequest, obj: Finding | None = None) -> bool:
        return False


@admin.register(FindingIgnore)
class FindingIgnoreAdmin(admin.ModelAdmin[FindingIgnore]):
    list_display = ("rule_key", "subject", "target", "created_by", "created_at")
    list_filter = ("rule_key",)
    search_fields = ("rule_key", "subject", "target__name")


@admin.register(RuleSetting)
class RuleSettingAdmin(admin.ModelAdmin[RuleSetting]):
    list_display = ("rule_key", "organization", "target", "enabled", "level", "updated_at")
    list_filter = ("rule_key", "enabled")
    search_fields = ("rule_key", "organization__slug")


@admin.register(RuleRunState)
class RuleRunStateAdmin(admin.ModelAdmin[RuleRunState]):
    list_display = ("rule_key", "target", "last_run_at", "last_status", "last_duration_ms")
    list_filter = ("last_status", "rule_key")
    search_fields = ("rule_key", "target__name")
