from __future__ import annotations

from typing import override

from django.contrib import admin
from django.db.models import Model
from django.http import HttpRequest

from .models import (
    ActivitySample,
    ArchiverSample,
    BackendActivitySample,
    BgwriterSample,
    ContinuousAggregateSnapshot,
    DatabaseSample,
    DatabaseSizeSnapshot,
    HypertableSnapshot,
    LockSnapshot,
    RelationSchemaSnapshot,
    ReplicationSample,
    ReplicationSlotSample,
    ServerExtensionsSnapshot,
    ServerSettingsSnapshot,
    StatementTableRef,
    StatementText,
    TimescaleJobStat,
    VacuumProgressSample,
    XminHorizonSample,
)


class TelemetryAdmin[M: Model](admin.ModelAdmin[M]):
    """Base for read-only telemetry. has_change_permission=False makes the
    detail view render as text instead of form inputs."""

    autocomplete_fields = ("target",)

    @override
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    @override
    def has_change_permission(self, request: HttpRequest, obj: M | None = None) -> bool:
        return False


@admin.register(StatementText)
class StatementTextAdmin(TelemetryAdmin[StatementText]):
    list_display = ("target", "fingerprint", "first_seen_at")
    search_fields = ("query_text",)
    date_hierarchy = "first_seen_at"


@admin.register(StatementTableRef)
class StatementTableRefAdmin(TelemetryAdmin[StatementTableRef]):
    list_display = ("target", "fingerprint", "schema_name", "relation", "is_write")
    list_filter = ("target", "is_write")
    search_fields = ("schema_name", "relation")


@admin.register(ActivitySample)
class ActivitySampleAdmin(TelemetryAdmin[ActivitySample]):
    list_display = (
        "target",
        "backends_active",
        "backends_idle",
        "backends_idle_in_transaction",
        "backends_waiting",
        "sampled_at",
    )
    list_filter = ("target",)
    date_hierarchy = "sampled_at"


@admin.register(BackendActivitySample)
class BackendActivitySampleAdmin(TelemetryAdmin[BackendActivitySample]):
    list_display = (
        "target",
        "pid",
        "database",
        "state",
        "wait_event_type",
        "wait_event",
        "sampled_at",
    )
    list_filter = ("target", "state", "wait_event_type")
    search_fields = ("database", "username", "application_name", "backend_type", "client_addr")
    date_hierarchy = "sampled_at"


@admin.register(LockSnapshot)
class LockSnapshotAdmin(TelemetryAdmin[LockSnapshot]):
    list_display = ("target", "sampled_at", "entries_truncated")
    list_filter = ("target",)
    date_hierarchy = "sampled_at"


@admin.register(DatabaseSample)
class DatabaseSampleAdmin(TelemetryAdmin[DatabaseSample]):
    list_display = (
        "target",
        "database",
        "numbackends",
        "xact_commit",
        "xact_rollback",
        "blks_read",
        "deadlocks",
        "stats_reset",
        "sampled_at",
    )
    list_filter = ("target",)
    search_fields = ("database",)
    date_hierarchy = "sampled_at"


@admin.register(DatabaseSizeSnapshot)
class DatabaseSizeSnapshotAdmin(TelemetryAdmin[DatabaseSizeSnapshot]):
    list_display = ("target", "database", "size_bytes", "sampled_at")
    list_filter = ("target",)
    search_fields = ("database",)
    date_hierarchy = "sampled_at"


@admin.register(RelationSchemaSnapshot)
class RelationSchemaSnapshotAdmin(TelemetryAdmin[RelationSchemaSnapshot]):
    list_display = (
        "target",
        "database",
        "schema",
        "relation",
        "is_hypertable",
        "is_partitioned",
        "autovacuum_enabled",
        "sampled_at",
    )
    list_filter = ("target", "is_hypertable", "is_partitioned", "autovacuum_enabled")
    search_fields = ("database", "schema", "relation")
    date_hierarchy = "sampled_at"


@admin.register(ServerSettingsSnapshot)
class ServerSettingsSnapshotAdmin(TelemetryAdmin[ServerSettingsSnapshot]):
    list_display = ("target", "sampled_at")
    date_hierarchy = "sampled_at"


@admin.register(ServerExtensionsSnapshot)
class ServerExtensionsSnapshotAdmin(TelemetryAdmin[ServerExtensionsSnapshot]):
    list_display = ("target", "sampled_at")
    date_hierarchy = "sampled_at"


@admin.register(XminHorizonSample)
class XminHorizonSampleAdmin(TelemetryAdmin[XminHorizonSample]):
    list_display = (
        "target",
        "oldest_xmin_age",
        "oldest_xmin_source",
        "oldest_xmin_holder",
        "sampled_at",
    )
    list_filter = ("target", "oldest_xmin_source")
    search_fields = ("oldest_xmin_holder",)
    date_hierarchy = "sampled_at"


@admin.register(ReplicationSlotSample)
class ReplicationSlotSampleAdmin(TelemetryAdmin[ReplicationSlotSample]):
    list_display = (
        "target",
        "slot_name",
        "slot_type",
        "active",
        "wal_status",
        "retained_wal_bytes",
        "sampled_at",
    )
    list_filter = ("target", "slot_type", "active", "wal_status")
    search_fields = ("slot_name", "database")
    date_hierarchy = "sampled_at"


@admin.register(ReplicationSample)
class ReplicationSampleAdmin(TelemetryAdmin[ReplicationSample]):
    list_display = (
        "target",
        "pid",
        "usename",
        "application_name",
        "state",
        "sync_state",
        "replay_lag_ms",
        "sampled_at",
    )
    list_filter = ("target", "state", "sync_state")
    search_fields = ("usename", "application_name", "client_addr")
    date_hierarchy = "sampled_at"


@admin.register(ArchiverSample)
class ArchiverSampleAdmin(TelemetryAdmin[ArchiverSample]):
    list_display = (
        "target",
        "archived_count",
        "failed_count",
        "last_archived_wal",
        "last_archived_time",
        "last_failed_time",
        "sampled_at",
    )
    list_filter = ("target",)
    date_hierarchy = "sampled_at"


@admin.register(BgwriterSample)
class BgwriterSampleAdmin(TelemetryAdmin[BgwriterSample]):
    list_display = (
        "target",
        "checkpoints_timed",
        "checkpoints_req",
        "buffers_checkpoint",
        "buffers_clean",
        "buffers_alloc",
        "sampled_at",
    )
    list_filter = ("target",)
    date_hierarchy = "sampled_at"


@admin.register(VacuumProgressSample)
class VacuumProgressSampleAdmin(TelemetryAdmin[VacuumProgressSample]):
    list_display = (
        "target",
        "database",
        "schema",
        "relation",
        "phase",
        "pid",
        "heap_blks_scanned",
        "heap_blks_vacuumed",
        "sampled_at",
    )
    list_filter = ("target", "phase")
    search_fields = ("database", "schema", "relation")
    date_hierarchy = "sampled_at"


@admin.register(HypertableSnapshot)
class HypertableSnapshotAdmin(TelemetryAdmin[HypertableSnapshot]):
    list_display = (
        "target",
        "database",
        "schema",
        "hypertable",
        "num_chunks",
        "num_compressed_chunks",
        "total_bytes",
        "compression_enabled",
        "sampled_at",
    )
    list_filter = ("target", "compression_enabled")
    search_fields = ("database", "schema", "hypertable")
    date_hierarchy = "sampled_at"


@admin.register(TimescaleJobStat)
class TimescaleJobStatAdmin(TelemetryAdmin[TimescaleJobStat]):
    list_display = (
        "target",
        "database",
        "job_id",
        "proc_name",
        "last_run_status",
        "last_run_finished",
        "total_failures",
        "next_start",
        "sampled_at",
    )
    list_filter = ("target", "last_run_status", "scheduled")
    search_fields = ("proc_name", "hypertable_schema", "hypertable_name")
    date_hierarchy = "sampled_at"


@admin.register(ContinuousAggregateSnapshot)
class ContinuousAggregateSnapshotAdmin(TelemetryAdmin[ContinuousAggregateSnapshot]):
    list_display = (
        "target",
        "database",
        "view_schema",
        "view_name",
        "refresh_lag_micros",
        "compression_enabled",
        "materialized_only",
        "finalized",
        "sampled_at",
    )
    list_filter = ("target", "compression_enabled", "materialized_only", "finalized")
    search_fields = ("database", "view_schema", "view_name")
    date_hierarchy = "sampled_at"
