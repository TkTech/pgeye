from __future__ import annotations

from typing import override

from django.contrib import admin
from django.http import HttpRequest

from .models import IngestBatch


@admin.register(IngestBatch)
class IngestBatchAdmin(admin.ModelAdmin[IngestBatch]):
    """Read-only - batches are created by the ingest endpoint and consumed by
    the worker. Manual edits would desync the (target, agent_id, sequence)
    dedupe key. Delete is allowed for cleanup of stuck rows."""

    list_display = (
        "received_at",
        "target",
        "agent_id",
        "sequence",
        "status",
        "payload_size",
        "processed_at",
    )
    list_filter = ("status",)
    search_fields = ("target__name", "agent_id")
    autocomplete_fields = ("target",)
    readonly_fields = (
        "id",
        "target",
        "agent_id",
        "sequence",
        "payload",
        "payload_size",
        "received_at",
        "processed_at",
        "status",
        "error",
    )
    date_hierarchy = "received_at"

    @override
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    @override
    def has_change_permission(self, request: HttpRequest, obj: IngestBatch | None = None) -> bool:
        return False
