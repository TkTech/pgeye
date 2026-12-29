from __future__ import annotations

from typing import Required, TypedDict, override

from django.contrib.postgres.fields import ArrayField
from django.contrib.postgres.indexes import GinIndex
from django.db import models
from django.db.backends.base.base import BaseDatabaseWrapper
from django.db.models.functions import Now
from psycopg.types.multirange import Int8Multirange

from apps.targets.models import Target


class Annotation(models.Model):
    """A point ends at its start. A range stays open until its producer supplies an end."""

    target = models.ForeignKey(Target, on_delete=models.CASCADE)
    at = models.DateTimeField()
    end = models.DateTimeField(null=True)
    last_observed_at = models.DateTimeField(null=True)
    kind = models.CharField(max_length=100)
    key = models.CharField(max_length=128)
    priority = models.CharField(max_length=6, default="normal")
    scopes = ArrayField(models.TextField(), default=list)
    payload = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "at", "kind", "key"], name="annotation_identity"
            ),
            models.CheckConstraint(
                condition=models.Q(end__isnull=True) | models.Q(end__gte=models.F("at")),
                name="annotation_end_order",
            ),
            models.CheckConstraint(
                condition=models.Q(priority__in=("low", "normal", "high")),
                name="annotation_priority",
            ),
        ]
        indexes = [
            models.Index(fields=["target", "end"]),
            models.Index(
                fields=["target", "end"],
                name="annotation_ranges",
                condition=models.Q(end__isnull=True) | models.Q(end__gt=models.F("at")),
            ),
            GinIndex(fields=["scopes"]),
        ]

    def __str__(self) -> str:
        return f"{self.kind} on {self.target_id} at {self.at:%Y-%m-%d %H:%M}"


class StatementText(models.Model):
    TRUNCATION_MARKER = " /* truncated */"

    target = models.ForeignKey(Target, on_delete=models.CASCADE, related_name="statement_texts")
    fingerprint = models.BigIntegerField()
    query_text = models.TextField()
    first_seen_at = models.DateTimeField(auto_now_add=True)
    last_reported_at = models.DateTimeField(auto_now=True, db_default=Now())

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "fingerprint"], name="stmt_text_target_fp_uniq"
            ),
        ]

    def __str__(self) -> str:
        return f"target={self.target_id} fp={self.fingerprint}"


class StatementTableRef(models.Model):
    """A relation name referenced by a statement fingerprint. Bare names stay unqualified
    because the same fingerprint can occur in several databases. Resolve them against the
    selected database catalog.
    """

    target = models.ForeignKey(
        Target,
        on_delete=models.CASCADE,
        db_constraint=False,
        related_name="statement_table_refs",
    )
    fingerprint = models.BigIntegerField()
    schema_name = models.CharField(max_length=200, blank=True)
    relation = models.CharField(max_length=200)
    is_write = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "fingerprint", "schema_name", "relation"],
                name="stmt_tableref_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["target", "relation"], name="stmt_tableref_rel_idx"),
        ]

    def __str__(self) -> str:
        rel = f"{self.schema_name}.{self.relation}" if self.schema_name else self.relation
        return f"{rel} fp={self.fingerprint}"


class StatementIdentity(models.Model):
    """Dictionary row for one (fingerprint, database, username) triple ever
    observed on a target. Shared by statement deltas and their cursor."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="statement_identities"
    )

    fingerprint = models.BigIntegerField()
    database = models.CharField(max_length=200, blank=True)
    username = models.CharField(max_length=200, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "fingerprint", "database", "username"],
                name="statement_identity_uniq",
            ),
        ]

    def __str__(self) -> str:
        return f"fp={self.fingerprint} db={self.database} user={self.username}"


class StatementDelta(models.Model):
    """Per-interval increments of pg_stat_statements counters, derived at
    ingest by diffing each sample against the identity's cursor. All-zero
    intervals are not stored."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="statement_deltas"
    )
    identity = models.ForeignKey(
        StatementIdentity, on_delete=models.CASCADE, db_constraint=False, related_name="deltas"
    )

    interval_start = models.DateTimeField(null=True, blank=True)
    sampled_at = models.DateTimeField()

    calls = models.BigIntegerField(default=0)
    total_exec_time_ms = models.FloatField(default=0)
    total_plan_time_ms = models.FloatField(default=0)
    rows = models.FloatField(default=0)

    shared_blks_hit = models.BigIntegerField(default=0)
    shared_blks_read = models.BigIntegerField(default=0)
    shared_blks_dirtied = models.BigIntegerField(default=0)
    shared_blks_written = models.BigIntegerField(default=0)
    blk_read_time_ms = models.FloatField(default=0)
    blk_write_time_ms = models.FloatField(default=0)
    wal_records = models.BigIntegerField(default=0)
    wal_fpi = models.BigIntegerField(default=0)
    wal_bytes = models.BigIntegerField(default=0)
    temp_blks_read = models.BigIntegerField(default=0)
    temp_blks_written = models.BigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["identity", "sampled_at"],
                name="statement_delta_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["target", "-sampled_at"], name="stmt_delta_time_idx"),
        ]

    def __str__(self) -> str:
        return f"identity={self.identity_id} at={self.sampled_at} calls=+{self.calls}"


class IdentitySetField(models.Field[Int8Multirange, Int8Multirange]):
    @override
    def db_type(self, connection: BaseDatabaseWrapper) -> str:
        return "int8multirange"


class IdleCounterSample(models.Model):
    """Identities with a measured zero increment, grouped by collector read."""

    target = models.ForeignKey(Target, on_delete=models.CASCADE, db_constraint=False)
    source = models.CharField(max_length=16)
    sampled_at = models.DateTimeField()
    identities = IdentitySetField()

    class Meta:
        indexes = [
            models.Index(fields=["target", "source", "-sampled_at"], name="idle_counter_time_idx")
        ]

    def __str__(self) -> str:
        return f"{self.source} idle counters at {self.sampled_at}"


class StatementCursor(models.Model):
    """Latest cumulative pg_stat_statements counters per statement identity:
    the diff base for the next sample. ``stats_reset`` mirrors the cluster-wide
    pg_stat_statements_info.stats_reset seen with the sample - a change is a
    reset even when no counter decreased (per-entry eviction refills at zero).
    Locked in identity order during ingest."""

    identity = models.OneToOneField(
        StatementIdentity,
        on_delete=models.CASCADE,
        db_constraint=False,
        primary_key=True,
        related_name="cursor",
    )

    source_epoch = models.BigIntegerField(null=True, blank=True)
    last_sampled_at = models.DateTimeField()
    stats_reset = models.DateTimeField(null=True, blank=True)

    calls = models.BigIntegerField(default=0)
    total_exec_time_ms = models.FloatField(default=0)
    total_plan_time_ms = models.FloatField(default=0)
    rows = models.FloatField(default=0)

    shared_blks_hit = models.BigIntegerField(default=0)
    shared_blks_read = models.BigIntegerField(default=0)
    shared_blks_dirtied = models.BigIntegerField(default=0)
    shared_blks_written = models.BigIntegerField(default=0)
    blk_read_time_ms = models.FloatField(default=0)
    blk_write_time_ms = models.FloatField(default=0)
    wal_records = models.BigIntegerField(default=0)
    wal_fpi = models.BigIntegerField(default=0)
    wal_bytes = models.BigIntegerField(default=0)
    temp_blks_read = models.BigIntegerField(default=0)
    temp_blks_written = models.BigIntegerField(default=0)

    def __str__(self) -> str:
        return f"identity={self.identity_id} at={self.last_sampled_at}"


class StatementsInfoSample(models.Model):
    """Cluster-wide pg_stat_statements bookkeeping (extension 1.9+). The
    dealloc counter is the eviction rate: sustained growth means
    pg_stat_statements.max is too small and per-query stats are quietly
    lossy - including our own delta computation, which reads an eviction as
    an unstamped reset."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="statements_info"
    )
    source_epoch = models.BigIntegerField(null=True)
    sampled_at = models.DateTimeField()
    stats_reset = models.DateTimeField(null=True, blank=True)
    dealloc = models.BigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["target", "sampled_at"], name="stmts_info_sample_uniq"),
        ]
        indexes = [
            models.Index(fields=["target", "-sampled_at"], name="stmts_info_time_idx"),
        ]

    def __str__(self) -> str:
        return f"target={self.target_id} dealloc={self.dealloc}"


class SequenceSnapshot(models.Model):
    """Latest pg_sequences position per sequence, upserted like
    RelationColumnStats. Cycled sequences never arrive (filtered at the
    agent). A dropped sequence stops refreshing and ages out of the
    exhaustion rule via its stale sampled_at."""

    target = models.ForeignKey(Target, on_delete=models.CASCADE, related_name="sequences")
    sampled_at = models.DateTimeField()
    database = models.CharField(max_length=200)
    schema = models.CharField(max_length=200)
    sequence = models.CharField(max_length=200)
    last_value = models.BigIntegerField(default=0)
    max_value = models.BigIntegerField(default=0)
    start_value = models.BigIntegerField(null=True)
    increment_by = models.BigIntegerField(null=True)
    min_value = models.BigIntegerField(null=True)
    position_known = models.BooleanField(null=True)
    scan_size = models.BigIntegerField(null=True)
    owned_column_type = models.CharField(max_length=128, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "database", "schema", "sequence"],
                name="uniq_sequence_snapshot",
            ),
        ]
        indexes = [
            models.Index(
                fields=["target", "database", "schema", "sequence"],
                name="seq_snapshot_lookup_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.database}/{self.schema}.{self.sequence}"


class ActivitySample(models.Model):
    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="activity_samples"
    )

    sampled_at = models.DateTimeField()

    backends_active = models.IntegerField(default=0)
    backends_idle = models.IntegerField(default=0)
    backends_idle_in_transaction = models.IntegerField(default=0)
    backends_waiting = models.IntegerField(default=0)

    wait_events = models.JSONField(default=list, blank=True)
    longest_running = models.JSONField(null=True, blank=True)

    class Meta:
        # The wait_events JSON is read with SUM((we->>'count')::int) in the
        # activity series endpoint, so a duplicate row (worker retry,
        # at-least-once redelivery) would double-count its bucket. The
        # natural-key constraint plus ignore_conflicts=True on bulk_create
        # makes the persist path idempotent.
        constraints = [
            models.UniqueConstraint(fields=["target", "sampled_at"], name="activity_sample_uniq"),
        ]
        indexes = [
            models.Index(fields=["target", "-sampled_at"], name="act_target_time_idx"),
        ]

    def __str__(self) -> str:
        return f"target={self.target_id} at={self.sampled_at:%Y-%m-%d %H:%M:%S}"


class BackendActivitySample(models.Model):
    """One row per backend per sample point (pg_stat_activity). Distinct from
    ActivitySample, which is the cluster-wide aggregate. Converted to a
    hypertable (see the timescale migration) - this is the highest-cardinality
    activity table, ~one row per connection per fast cycle.

    Query text is never stored; only the agent-computed fingerprint, joined to
    StatementText for display."""

    target = models.ForeignKey(
        Target,
        on_delete=models.CASCADE,
        db_constraint=False,
        related_name="backend_activity",
    )
    sampled_at = models.DateTimeField()
    pid = models.IntegerField()
    database = models.CharField(max_length=200, blank=True)
    username = models.CharField(max_length=200, blank=True)
    application_name = models.CharField(max_length=128, blank=True)
    client_addr = models.CharField(max_length=64, blank=True)
    backend_type = models.CharField(max_length=64, blank=True)
    state = models.CharField(max_length=32, blank=True)
    wait_event_type = models.CharField(max_length=64, blank=True)
    wait_event = models.CharField(max_length=64, blank=True)
    fingerprint = models.BigIntegerField(default=0)

    backend_start = models.DateTimeField(null=True, blank=True)
    xact_start = models.DateTimeField(null=True, blank=True)
    query_start = models.DateTimeField(null=True, blank=True)
    state_change = models.DateTimeField(null=True, blank=True)

    backend_xid = models.BigIntegerField(default=0)
    backend_xmin = models.BigIntegerField(default=0)
    blocking_pids = models.JSONField(default=list, blank=True)

    class Meta:
        constraints = [
            # pg_stat_activity has one row per pid at a given instant, so
            # (target, sampled_at, pid) is a natural key. It makes persistence
            # idempotent - a redelivered or concurrently-reprocessed envelope
            # can't create duplicate backend rows (which would double-count the
            # connection/idle-in-txn/leaderboard panels). sampled_at is the
            # hypertable partition column and target the compression segment,
            # so the unique index is Timescale-legal on the compressed table.
            models.UniqueConstraint(
                fields=["target", "sampled_at", "pid"], name="backend_act_sample_uniq"
            ),
        ]
        indexes = [
            models.Index(fields=["target", "-sampled_at"], name="backend_act_time_idx"),
        ]

    def __str__(self) -> str:
        return f"pid={self.pid} at={self.sampled_at:%Y-%m-%d %H:%M:%S}"


class DatabaseSample(models.Model):
    """Cumulative pg_stat_database counters + upstream stats_reset timestamp.

    ``stats_reset`` comes from pg_stat_database; when it changes between two
    samples the server treats it as a fresh partition for delta computation,
    so a pg_stat_reset() doesn't inflate the totals.
    """

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="database_samples"
    )

    source_epoch = models.BigIntegerField(null=True)
    sampled_at = models.DateTimeField()
    # Upstream pg_stat_database.stats_reset; NULL if never reset on the source.
    stats_reset = models.DateTimeField(null=True, blank=True)

    database = models.CharField(max_length=200)
    numbackends = models.IntegerField(default=0)
    xact_commit = models.BigIntegerField(default=0)
    xact_rollback = models.BigIntegerField(default=0)
    blks_read = models.BigIntegerField(default=0)
    blks_hit = models.BigIntegerField(default=0)
    tup_returned = models.BigIntegerField(default=0)
    tup_fetched = models.BigIntegerField(default=0)
    tup_inserted = models.BigIntegerField(default=0)
    tup_updated = models.BigIntegerField(default=0)
    tup_deleted = models.BigIntegerField(default=0)
    conflicts = models.BigIntegerField(default=0)
    temp_files = models.BigIntegerField(default=0)
    temp_bytes = models.BigIntegerField(default=0)
    deadlocks = models.BigIntegerField(default=0)
    blk_read_time_ms = models.FloatField(default=0)
    blk_write_time_ms = models.FloatField(default=0)
    # Session counters (PG14+); zero from older servers and older agents.
    sessions = models.BigIntegerField(default=0)
    sessions_abandoned = models.BigIntegerField(default=0)
    sessions_fatal = models.BigIntegerField(default=0)
    sessions_killed = models.BigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "sampled_at", "database"],
                name="db_sample_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["target", "database", "-sampled_at"], name="db_sample_time_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.database} at={self.sampled_at:%Y-%m-%d %H:%M}"


class DatabaseSizeSnapshot(models.Model):
    target = models.ForeignKey(
        Target,
        on_delete=models.CASCADE,
        db_constraint=False,
        related_name="database_size_snapshots",
    )
    sampled_at = models.DateTimeField()
    database = models.CharField(max_length=200)
    size_bytes = models.BigIntegerField(default=0)

    class Meta:
        indexes = [
            models.Index(fields=["target", "database", "-sampled_at"], name="db_size_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.database} size={self.size_bytes}B at={self.sampled_at:%Y-%m-%d %H:%M}"


class RelationSchemaSnapshot(models.Model):
    """Latest catalog snapshot for one relation. Not partitioned - one row per
    (target, database, schema, relation), upserted by the ingest worker."""

    target = models.ForeignKey(Target, on_delete=models.CASCADE, related_name="schema_snapshots")
    sampled_at = models.DateTimeField()
    database = models.CharField(max_length=200)
    schema = models.CharField(max_length=200)
    relation = models.CharField(max_length=200)

    planner_metadata = models.JSONField(default=dict, db_default={}, blank=True)
    table_comment = models.TextField(blank=True)
    is_partitioned = models.BooleanField(default=False)
    partition_strategy = models.CharField(max_length=16, blank=True)
    partition_key = models.JSONField(default=list, blank=True)
    partition_of_schema = models.CharField(max_length=200, blank=True)
    partition_of_relation = models.CharField(max_length=200, blank=True)
    partition_bounds = models.TextField(blank=True)

    columns = models.JSONField(default=list, blank=True)
    indexes = models.JSONField(default=list, blank=True)
    partitions = models.JSONField(default=list, blank=True)
    foreign_keys = models.JSONField(default=list, blank=True)
    columns_truncated = models.IntegerField(default=0)
    indexes_truncated = models.IntegerField(default=0)
    partitions_truncated = models.IntegerField(default=0)
    # NULL for snapshots ingested before this count was recorded.
    foreign_keys_truncated = models.IntegerField(null=True)

    # Wraparound risk + per-table autovacuum overrides. NULL means no override
    # (the global setting applies); 0 is an explicit value.
    frozen_xid_age = models.BigIntegerField(default=0)
    autovacuum_enabled = models.BooleanField(default=True)
    autovacuum_overrides_known = models.BooleanField(default=True)
    autovacuum_vacuum_max_threshold = models.BigIntegerField(null=True)
    autovacuum_vacuum_threshold = models.BigIntegerField(null=True)
    autovacuum_vacuum_scale_factor = models.FloatField(null=True)
    autovacuum_analyze_threshold = models.BigIntegerField(null=True)
    autovacuum_analyze_scale_factor = models.FloatField(null=True)
    autovacuum_freeze_max_age = models.BigIntegerField(null=True)

    is_hypertable = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "database", "schema", "relation"],
                name="uniq_relation_schema",
            ),
        ]
        indexes = [
            models.Index(
                fields=["target", "database", "schema", "relation"],
                name="rel_schema_lookup_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.database}/{self.schema}.{self.relation}"


class RelationColumnStats(models.Model):
    """Latest planner statistics for a relation. Statistics have a separate snapshot so ANALYZE
    does not invalidate the schema hash.
    """

    target = models.ForeignKey(Target, on_delete=models.CASCADE, related_name="column_stats")
    sampled_at = models.DateTimeField()
    database = models.CharField(max_length=200)
    schema = models.CharField(max_length=200)
    relation = models.CharField(max_length=200)

    columns = models.JSONField(default=list, blank=True)
    extended_statistics = models.JSONField(default=list, db_default=[], blank=True)
    extended_sampled_at = models.DateTimeField(null=True)
    index_oid = models.PositiveBigIntegerField(null=True)
    columns_truncated = models.IntegerField(default=0)

    via_helper = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "database", "schema", "relation"],
                name="uniq_relation_column_stats",
            ),
        ]
        indexes = [
            models.Index(
                fields=["target", "database", "schema", "relation"],
                name="col_stats_lookup_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.database}/{self.schema}.{self.relation}"


class RelationIdentity(models.Model):
    """Dictionary row for one physical relation ever observed on a target.

    Shared by every per-relation sample vertical. Ancestry is latest-
    observed-wins."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="relation_identities"
    )

    database = models.CharField(max_length=200)
    schema = models.CharField(max_length=200)
    relation = models.CharField(max_length=200)
    parent_schema = models.CharField(max_length=200, blank=True, default="")
    parent_relation = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "database", "schema", "relation"],
                name="relation_identity_uniq",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.database}/{self.schema}.{self.relation}"


class TableIoDelta(models.Model):
    """Per-interval increments of pg_statio_user_tables counters, derived at
    ingest by diffing each sample against the identity's cursor. All-zero
    intervals are not stored."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="table_io_deltas"
    )
    identity = models.ForeignKey(
        RelationIdentity, on_delete=models.CASCADE, db_constraint=False, related_name="io_deltas"
    )

    interval_start = models.DateTimeField(null=True, blank=True)
    sampled_at = models.DateTimeField()

    heap_blks_read = models.BigIntegerField(default=0)
    heap_blks_hit = models.BigIntegerField(default=0)
    idx_blks_read = models.BigIntegerField(default=0)
    idx_blks_hit = models.BigIntegerField(default=0)
    toast_blks_read = models.BigIntegerField(default=0)
    toast_blks_hit = models.BigIntegerField(default=0)
    tidx_blks_read = models.BigIntegerField(default=0)
    tidx_blks_hit = models.BigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["identity", "sampled_at"],
                name="table_io_delta_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["target", "-sampled_at"], name="table_io_delta_time_idx"),
        ]

    def __str__(self) -> str:
        return f"identity={self.identity_id} at={self.sampled_at} heap=+{self.heap_blks_read}"


class TableIoCursor(models.Model):
    """Latest cumulative pg_statio counters per relation identity: the diff
    base for the next sample. Locked in identity order during ingest."""

    identity = models.OneToOneField(
        RelationIdentity,
        on_delete=models.CASCADE,
        db_constraint=False,
        primary_key=True,
        related_name="io_cursor",
    )

    source_epoch = models.BigIntegerField(null=True, blank=True)
    last_sampled_at = models.DateTimeField()

    heap_blks_read = models.BigIntegerField(default=0)
    heap_blks_hit = models.BigIntegerField(default=0)
    idx_blks_read = models.BigIntegerField(default=0)
    idx_blks_hit = models.BigIntegerField(default=0)
    toast_blks_read = models.BigIntegerField(default=0)
    toast_blks_hit = models.BigIntegerField(default=0)
    tidx_blks_read = models.BigIntegerField(default=0)
    tidx_blks_hit = models.BigIntegerField(default=0)

    def __str__(self) -> str:
        return f"identity={self.identity_id} at={self.last_sampled_at}"


class TableActivityDelta(models.Model):
    """Per-interval increments of pg_stat_user_tables counters, derived at
    ingest by diffing each sample against the identity's cursor. All-zero
    intervals are not stored."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="table_activity_deltas"
    )
    identity = models.ForeignKey(
        RelationIdentity,
        on_delete=models.CASCADE,
        db_constraint=False,
        related_name="activity_deltas",
    )

    interval_start = models.DateTimeField(null=True, blank=True)
    sampled_at = models.DateTimeField()

    seq_scan = models.BigIntegerField(default=0)
    seq_tup_read = models.BigIntegerField(default=0)
    idx_scan = models.BigIntegerField(default=0)
    idx_tup_fetch = models.BigIntegerField(default=0)
    n_tup_ins = models.BigIntegerField(default=0)
    n_tup_upd = models.BigIntegerField(default=0)
    n_tup_del = models.BigIntegerField(default=0)
    n_tup_hot_upd = models.BigIntegerField(default=0)
    vacuum_count = models.BigIntegerField(default=0)
    autovacuum_count = models.BigIntegerField(default=0)
    analyze_count = models.BigIntegerField(default=0)
    autoanalyze_count = models.BigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["identity", "sampled_at"],
                name="table_activity_delta_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["target", "-sampled_at"], name="tbl_act_delta_time_idx"),
        ]

    def __str__(self) -> str:
        return f"identity={self.identity_id} at={self.sampled_at} upd=+{self.n_tup_upd}"


STATE_HEARTBEAT_MINUTES = 180


class TableStateSample(models.Model):
    """Point-in-time pg_stat_user_tables gauges, written only when a value
    changed or the heartbeat interval elapsed. A quiet table keeps its
    latest state readable (bounded staleness = the heartbeat) without a row
    per collection cycle; reads that need a series carry the last value
    forward across the silent stretches."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="table_states"
    )
    identity = models.ForeignKey(
        RelationIdentity, on_delete=models.CASCADE, db_constraint=False, related_name="states"
    )

    sampled_at = models.DateTimeField()

    n_live_tup = models.BigIntegerField(default=0)
    n_dead_tup = models.BigIntegerField(default=0)
    n_mod_since_analyze = models.BigIntegerField(default=0)
    last_vacuum = models.DateTimeField(null=True, blank=True)
    last_autovacuum = models.DateTimeField(null=True, blank=True)
    last_analyze = models.DateTimeField(null=True, blank=True)
    last_autoanalyze = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["identity", "sampled_at"],
                name="table_state_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["target", "-sampled_at"], name="table_state_time_idx"),
        ]

    def __str__(self) -> str:
        return f"identity={self.identity_id} at={self.sampled_at} dead={self.n_dead_tup}"


class TableStatsCursor(models.Model):
    """Latest cumulative counters AND gauges per relation identity: the diff
    base for activity deltas and the change detector for state samples.
    last_state_at drives the state heartbeat. Locked in identity order
    during ingest."""

    identity = models.OneToOneField(
        RelationIdentity,
        on_delete=models.CASCADE,
        db_constraint=False,
        primary_key=True,
        related_name="stats_cursor",
    )

    source_epoch = models.BigIntegerField(null=True, blank=True)
    last_sampled_at = models.DateTimeField()
    last_state_at = models.DateTimeField(null=True, blank=True)
    frozen_xid_age = models.PositiveBigIntegerField(null=True)

    seq_scan = models.BigIntegerField(default=0)
    seq_tup_read = models.BigIntegerField(default=0)
    idx_scan = models.BigIntegerField(default=0)
    idx_tup_fetch = models.BigIntegerField(default=0)
    n_tup_ins = models.BigIntegerField(default=0)
    n_tup_upd = models.BigIntegerField(default=0)
    n_tup_del = models.BigIntegerField(default=0)
    n_tup_hot_upd = models.BigIntegerField(default=0)
    vacuum_count = models.BigIntegerField(default=0)
    autovacuum_count = models.BigIntegerField(default=0)
    analyze_count = models.BigIntegerField(default=0)
    autoanalyze_count = models.BigIntegerField(default=0)

    n_live_tup = models.BigIntegerField(default=0)
    n_dead_tup = models.BigIntegerField(default=0)
    n_mod_since_analyze = models.BigIntegerField(default=0)
    last_vacuum = models.DateTimeField(null=True, blank=True)
    last_autovacuum = models.DateTimeField(null=True, blank=True)
    last_analyze = models.DateTimeField(null=True, blank=True)
    last_autoanalyze = models.DateTimeField(null=True, blank=True)

    def __str__(self) -> str:
        return f"identity={self.identity_id} at={self.last_sampled_at}"


class RelationSizeState(models.Model):
    """Point-in-time relation size gauges, written on change or heartbeat.
    A table whose size holds still writes nothing and stays readable at
    its last value."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="relation_size_states"
    )
    identity = models.ForeignKey(
        RelationIdentity, on_delete=models.CASCADE, db_constraint=False, related_name="size_states"
    )

    sampled_at = models.DateTimeField()

    total_bytes = models.BigIntegerField(default=0)
    heap_bytes = models.BigIntegerField(default=0)
    toast_bytes = models.BigIntegerField(default=0)
    indexes_bytes = models.BigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["identity", "sampled_at"],
                name="relation_size_state_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["target", "-sampled_at"], name="rel_size_state_time_idx"),
        ]

    def __str__(self) -> str:
        return f"identity={self.identity_id} at={self.sampled_at} total={self.total_bytes}"


class RelationSizeCursor(models.Model):
    """Latest size gauges per relation identity; the change detector for
    RelationSizeState. Locked in identity order during ingest."""

    identity = models.OneToOneField(
        RelationIdentity,
        on_delete=models.CASCADE,
        db_constraint=False,
        primary_key=True,
        related_name="size_cursor",
    )

    last_sampled_at = models.DateTimeField()
    last_state_at = models.DateTimeField(null=True, blank=True)

    catalog_tuples = models.FloatField(null=True)
    catalog_pages = models.PositiveBigIntegerField(null=True)
    all_visible_pages = models.PositiveBigIntegerField(null=True)

    total_bytes = models.BigIntegerField(default=0)
    heap_bytes = models.BigIntegerField(default=0)
    toast_bytes = models.BigIntegerField(default=0)
    indexes_bytes = models.BigIntegerField(default=0)

    def __str__(self) -> str:
        return f"identity={self.identity_id} at={self.last_sampled_at}"


class IndexIdentity(models.Model):
    """Dictionary row for one physical index ever observed on a target.

    Delta and state rows reference this id; the names and the latest-
    observed partition ancestry live here."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="index_identities"
    )

    database = models.CharField(max_length=200)
    schema = models.CharField(max_length=200)
    relation = models.CharField(max_length=200)
    index_name = models.CharField(max_length=200)
    parent_schema = models.CharField(max_length=200, blank=True, default="")
    parent_relation = models.CharField(max_length=200, blank=True, default="")
    parent_index_name = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "database", "schema", "relation", "index_name"],
                name="index_identity_uniq",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.database}/{self.schema}.{self.relation}.{self.index_name}"


class IndexUsageDelta(models.Model):
    """Per-interval increments of pg_stat_user_indexes counters, derived at
    ingest by diffing each sample against the identity's cursor.

    All-zero intervals are not stored: an idle index writes no rows but
    stays fully represented via its identity and cursor. Reads treat
    absence as zero and use target-level aliveness to tell idle from
    agent-down."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="index_usage_deltas"
    )
    identity = models.ForeignKey(
        IndexIdentity, on_delete=models.CASCADE, db_constraint=False, related_name="usage_deltas"
    )

    interval_start = models.DateTimeField(null=True, blank=True)
    sampled_at = models.DateTimeField()

    idx_scan = models.BigIntegerField(default=0)
    idx_tup_read = models.BigIntegerField(default=0)
    idx_tup_fetch = models.BigIntegerField(default=0)
    idx_blks_read = models.BigIntegerField(default=0)
    idx_blks_hit = models.BigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["identity", "sampled_at"],
                name="idx_usage_delta_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["target", "-sampled_at"], name="idx_usage_delta_time_idx"),
        ]

    def __str__(self) -> str:
        return f"identity={self.identity_id} at={self.sampled_at} scans=+{self.idx_scan}"


class IndexSizeState(models.Model):
    """Point-in-time index size and validity gauges, written on change or
    heartbeat."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="index_size_states"
    )
    identity = models.ForeignKey(
        IndexIdentity, on_delete=models.CASCADE, db_constraint=False, related_name="size_states"
    )

    sampled_at = models.DateTimeField()

    size_bytes = models.BigIntegerField(default=0)
    is_unique = models.BooleanField(default=False)
    is_primary = models.BooleanField(default=False)
    build_in_progress = models.BooleanField(null=True)
    is_valid = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["identity", "sampled_at"],
                name="index_size_state_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["target", "-sampled_at"], name="idx_size_state_time_idx"),
        ]

    def __str__(self) -> str:
        return f"identity={self.identity_id} at={self.sampled_at} bytes={self.size_bytes}"


class IndexSizeCursor(models.Model):
    """Latest size gauges per index identity; the change detector for
    IndexSizeState. Locked in identity order during ingest."""

    identity = models.OneToOneField(
        IndexIdentity,
        on_delete=models.CASCADE,
        db_constraint=False,
        primary_key=True,
        related_name="size_cursor",
    )

    last_sampled_at = models.DateTimeField()
    last_state_at = models.DateTimeField(null=True, blank=True)

    index_oid = models.PositiveBigIntegerField(null=True)
    size_bytes = models.BigIntegerField(default=0)
    is_unique = models.BooleanField(default=False)
    is_primary = models.BooleanField(default=False)
    build_in_progress = models.BooleanField(null=True)
    is_valid = models.BooleanField(default=True)

    def __str__(self) -> str:
        return f"identity={self.identity_id} at={self.last_sampled_at}"


class IndexUsageCursor(models.Model):
    """Latest cumulative counters per index identity: the diff base for the
    next sample. One row per identity, updated in the same transaction as
    the deltas it anchors. Rows are locked in identity order during ingest
    so concurrent envelopes for one target serialize instead of both
    diffing against the same base."""

    identity = models.OneToOneField(
        IndexIdentity,
        on_delete=models.CASCADE,
        db_constraint=False,
        primary_key=True,
        related_name="usage_cursor",
    )

    observed_since = models.DateTimeField(null=True)
    source_epoch = models.BigIntegerField(null=True, blank=True)
    last_sampled_at = models.DateTimeField()

    idx_scan = models.BigIntegerField(default=0)
    idx_tup_read = models.BigIntegerField(default=0)
    idx_tup_fetch = models.BigIntegerField(default=0)
    idx_blks_read = models.BigIntegerField(default=0)
    idx_blks_hit = models.BigIntegerField(default=0)

    def __str__(self) -> str:
        return f"identity={self.identity_id} at={self.last_sampled_at} scans={self.idx_scan}"


class ServerSetting(TypedDict, total=False):
    name: Required[str]
    value: str
    unit: str
    boot_val: str
    reset_val: str
    short_desc: str
    category: str
    min_val: str
    source: str
    vartype: str
    max_val: str | None
    pending_restart: bool


class ServerSettingsSnapshot(models.Model):
    """Latest pg_settings values for a target. The agent redacts connection credentials before
    transmission.
    """

    target = models.OneToOneField(Target, on_delete=models.CASCADE, related_name="server_settings")
    sampled_at = models.DateTimeField()
    settings = models.JSONField(default=list, blank=True)

    def __str__(self) -> str:
        return f"target={self.target_id} at={self.sampled_at:%Y-%m-%d %H:%M}"


class ServerExtensionsSnapshot(models.Model):
    """Latest snapshot of installed extensions across every database the
    agent monitors. Extensions are per-database in Postgres so the JSON
    list carries `{database, name, schema, version, description}` per
    entry; the same extension installed in two databases shows up twice.

    One row per target (upserted) - extensions change rarely and we don't
    need historical audit yet.
    """

    target = models.OneToOneField(
        Target, on_delete=models.CASCADE, related_name="server_extensions"
    )
    sampled_at = models.DateTimeField()
    extensions = models.JSONField(default=list, blank=True)

    def __str__(self) -> str:
        return f"target={self.target_id} at={self.sampled_at:%Y-%m-%d %H:%M}"


class XminHorizonSample(models.Model):
    """Snapshot of the oldest xmin across live backends, replication slots,
    and prepared transactions. The single most useful "why isn't vacuum
    keeping up?" diagnostic - when oldest_xmin_age grows unbounded, dead
    tuples can't be reclaimed."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="xmin_horizon"
    )
    sampled_at = models.DateTimeField()
    oldest_xmin_age = models.BigIntegerField(default=0)
    oldest_xmin_source = models.CharField(max_length=32, blank=True)
    oldest_xmin_holder = models.CharField(max_length=200, blank=True)
    backend_xmin_age = models.BigIntegerField(default=0)
    replication_slot_xmin_age = models.BigIntegerField(default=0)
    prepared_xact_xmin_age = models.BigIntegerField(default=0)

    class Meta:
        indexes = [
            models.Index(fields=["target", "-sampled_at"], name="xmin_horizon_time_idx"),
        ]

    def __str__(self) -> str:
        return f"target={self.target_id} oldest_age={self.oldest_xmin_age}"


class ReplicationSlotSample(models.Model):
    """Snapshot of pg_replication_slots. A logical slot whose consumer stops
    draining pins WAL until the disk fills - the most important metric here
    is ``retained_wal_bytes``."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="replication_slots"
    )
    sampled_at = models.DateTimeField()
    slot_name = models.CharField(max_length=200)
    slot_type = models.CharField(max_length=32, blank=True)
    database = models.CharField(max_length=200, blank=True)
    active = models.BooleanField(default=False)
    wal_status = models.CharField(max_length=32, blank=True)
    retained_wal_bytes = models.BigIntegerField(default=0)
    safe_wal_size_bytes = models.BigIntegerField(null=True)
    invalidation_reason = models.CharField(max_length=64, blank=True)
    restart_lsn = models.CharField(max_length=64, blank=True)
    confirmed_flush_lsn = models.CharField(max_length=64, blank=True)
    # PG16+: logical-on-standby slot invalidated by recovery conflict.
    conflicting = models.BooleanField(default=False)
    # PG17+: slot replicated to synchronized_standby_slots, survives failover.
    failover = models.BooleanField(default=False)

    class Meta:
        indexes = [
            models.Index(fields=["target", "-sampled_at"], name="repl_slot_target_time_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.slot_name} retained={self.retained_wal_bytes}B"


class PublicationSnapshot(models.Model):
    """Latest snapshot of pg_publication + pg_publication_tables per
    (target, database, pubname). Publications change rarely - we keep
    only the current state and replace on each cycle, like
    ServerExtensionsSnapshot."""

    target = models.ForeignKey(
        Target,
        on_delete=models.CASCADE,
        db_constraint=False,
        related_name="publications",
    )
    sampled_at = models.DateTimeField()
    database = models.CharField(max_length=200)
    pubname = models.CharField(max_length=200)
    pubowner = models.CharField(max_length=200, blank=True)
    puballtables = models.BooleanField(default=False)
    pubinsert = models.BooleanField(default=True)
    pubupdate = models.BooleanField(default=True)
    pubdelete = models.BooleanField(default=True)
    pubtruncate = models.BooleanField(default=True)
    pubviaroot = models.BooleanField(default=False)
    tables = models.JSONField(default=list)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "database", "pubname"],
                name="publication_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["target", "database"], name="publication_db_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.database}.{self.pubname}"


class LogicalDecodingSample(models.Model):
    """Cumulative pg_stat_replication_slots (PG14+) counters per logical
    slot. High spill_bytes growth indicates logical_decoding_work_mem is
    too small; high stream_bytes means the consumer supports streaming
    and large in-progress xacts are being shipped before commit."""

    target = models.ForeignKey(
        Target,
        on_delete=models.CASCADE,
        db_constraint=False,
        related_name="logical_decoding",
    )
    source_epoch = models.BigIntegerField(null=True)
    sampled_at = models.DateTimeField()
    slot_name = models.CharField(max_length=200)
    spill_txns = models.BigIntegerField(default=0)
    spill_count = models.BigIntegerField(default=0)
    spill_bytes = models.BigIntegerField(default=0)
    stream_txns = models.BigIntegerField(default=0)
    stream_count = models.BigIntegerField(default=0)
    stream_bytes = models.BigIntegerField(default=0)
    total_txns = models.BigIntegerField(default=0)
    total_bytes = models.BigIntegerField(default=0)
    stats_reset = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "sampled_at", "slot_name"],
                name="logical_decoding_sample_uniq",
            ),
        ]
        indexes = [
            models.Index(
                fields=["target", "slot_name", "-sampled_at"],
                name="logical_decoding_slot_time_idx",
            ),
            models.Index(fields=["target", "-sampled_at"], name="logical_decoding_time_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.slot_name} spill={self.spill_bytes}B"


class ArchiverSample(models.Model):
    """Snapshot of pg_stat_archiver. archive_failing = last_failed_time >
    last_archived_time - PITR is silently dead in that case."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="archiver"
    )
    source_epoch = models.BigIntegerField(null=True)
    sampled_at = models.DateTimeField()
    archived_count = models.BigIntegerField(default=0)
    failed_count = models.BigIntegerField(default=0)
    last_archived_wal = models.CharField(max_length=64, blank=True)
    last_archived_time = models.DateTimeField(null=True, blank=True)
    last_failed_wal = models.CharField(max_length=64, blank=True)
    last_failed_time = models.DateTimeField(null=True, blank=True)
    stats_reset = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["target", "-sampled_at"], name="archiver_target_time_idx"),
        ]

    def __str__(self) -> str:
        return f"target={self.target_id} archived={self.archived_count} failed={self.failed_count}"


class VacuumProgressSample(models.Model):
    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="vacuum_progress"
    )
    query_start = models.DateTimeField(null=True)
    sampled_at = models.DateTimeField()
    pid = models.IntegerField()
    # With pid, the stable session identity run stitching keys on (PIDs are
    # recycled). NULL from agents that predate the field.
    backend_start = models.DateTimeField(null=True, blank=True)
    database = models.CharField(max_length=200)
    schema = models.CharField(max_length=200)
    relation = models.CharField(max_length=200)
    parent_schema = models.CharField(max_length=200, blank=True, default="")
    parent_relation = models.CharField(max_length=200, blank=True, default="")
    phase = models.CharField(max_length=64)
    heap_blks_total = models.BigIntegerField(default=0)
    heap_blks_scanned = models.BigIntegerField(default=0)
    heap_blks_vacuumed = models.BigIntegerField(default=0)
    index_vacuum_count = models.BigIntegerField(default=0)
    max_dead_tuples = models.BigIntegerField(default=0)
    num_dead_tuples = models.BigIntegerField(default=0)

    class Meta:
        indexes = [
            models.Index(
                fields=["target", "database", "schema", "relation", "-sampled_at"],
                name="vac_progress_rel_idx",
            ),
            models.Index(fields=["target", "-sampled_at"], name="vac_progress_time_idx"),
            models.Index(
                fields=["target", "database", "parent_schema", "parent_relation", "-sampled_at"],
                name="vac_progress_parent_idx",
            ),
        ]
        constraints = [
            # Natural key (one backend vacuums one relation at a time);
            # makes redelivered envelopes idempotent.
            models.UniqueConstraint(
                fields=["target", "sampled_at", "pid"],
                name="vac_progress_sample_uniq",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.schema}.{self.relation} phase={self.phase} pid={self.pid}"


class BgwriterSample(models.Model):
    """Cumulative pg_stat_bgwriter + pg_stat_checkpointer (PG17+) counters.
    Cluster-wide singleton - one row per target per sample."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="bgwriter"
    )

    source_epoch = models.BigIntegerField(null=True)
    sampled_at = models.DateTimeField()
    # Upstream stats_reset (pg_stat_checkpointer on PG17+, else pg_stat_bgwriter);
    # NULL if never reset. A change splits the delta series.
    stats_reset = models.DateTimeField(null=True, blank=True)

    checkpoints_timed = models.BigIntegerField(default=0)
    checkpoints_req = models.BigIntegerField(default=0)
    checkpoint_write_time_ms = models.FloatField(default=0)
    checkpoint_sync_time_ms = models.FloatField(default=0)
    buffers_checkpoint = models.BigIntegerField(default=0)
    buffers_clean = models.BigIntegerField(default=0)
    maxwritten_clean = models.BigIntegerField(default=0)
    buffers_backend = models.BigIntegerField(default=0)
    buffers_backend_fsync = models.BigIntegerField(default=0)
    buffers_alloc = models.BigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["target", "sampled_at"], name="bgwriter_sample_uniq"),
        ]
        indexes = [models.Index(fields=["target", "-sampled_at"], name="bgwriter_time_idx")]

    def __str__(self) -> str:
        return f"target={self.target_id} at={self.sampled_at:%Y-%m-%d %H:%M}"


class ReplicationSample(models.Model):
    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="replication"
    )
    sampled_at = models.DateTimeField()
    pid = models.IntegerField()
    usename = models.CharField(max_length=200, blank=True)
    application_name = models.CharField(max_length=200, blank=True)
    client_addr = models.CharField(max_length=64, blank=True)
    state = models.CharField(max_length=32, blank=True)
    sync_state = models.CharField(max_length=32, blank=True)
    write_lag_bytes = models.BigIntegerField(default=0)
    flush_lag_bytes = models.BigIntegerField(default=0)
    replay_lag_bytes = models.BigIntegerField(default=0)
    write_lag_ms = models.FloatField(default=0)
    flush_lag_ms = models.FloatField(default=0)
    replay_lag_ms = models.FloatField(default=0)
    sent_lsn = models.CharField(max_length=32, blank=True)
    write_lsn = models.CharField(max_length=32, blank=True)
    flush_lsn = models.CharField(max_length=32, blank=True)
    replay_lsn = models.CharField(max_length=32, blank=True)
    logical_sender = models.BooleanField(null=True)
    slot_name = models.CharField(max_length=128, default="")

    class Meta:
        indexes = [
            models.Index(fields=["target", "-sampled_at"], name="repl_time_idx"),
        ]

    def __str__(self) -> str:
        return f"pid={self.pid} state={self.state} at={self.sampled_at:%Y-%m-%d %H:%M}"


class IoIdentity(models.Model):
    """A target's pg_stat_io series, identified by backend type, object and context. Delta rows
    reference this identity by its integer key.
    """

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="io_identities"
    )

    backend_type = models.CharField(max_length=32)
    object = models.CharField(max_length=32)
    context = models.CharField(max_length=32)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "backend_type", "object", "context"],
                name="io_identity_uniq",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.backend_type}/{self.object}/{self.context}"


class IoDelta(models.Model):
    """Per-interval increments of pg_stat_io (PG16+) counters, derived at
    ingest by diffing each sample against the identity's cursor. All-zero
    intervals are not stored, so an idle backend type writes no rows."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="io_deltas"
    )
    identity = models.ForeignKey(
        IoIdentity, on_delete=models.CASCADE, db_constraint=False, related_name="deltas"
    )

    interval_start = models.DateTimeField(null=True, blank=True)
    sampled_at = models.DateTimeField()

    reads = models.BigIntegerField(default=0)
    writes = models.BigIntegerField(default=0)
    writebacks = models.BigIntegerField(default=0)
    extends = models.BigIntegerField(default=0)
    hits = models.BigIntegerField(default=0)
    evictions = models.BigIntegerField(default=0)
    reuses = models.BigIntegerField(default=0)
    fsyncs = models.BigIntegerField(default=0)
    read_time_ms = models.FloatField(default=0)
    write_time_ms = models.FloatField(default=0)
    writeback_time_ms = models.FloatField(default=0)
    extend_time_ms = models.FloatField(default=0)
    fsync_time_ms = models.FloatField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["identity", "sampled_at"],
                name="io_delta_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["target", "-sampled_at"], name="io_delta_time_idx"),
        ]

    def __str__(self) -> str:
        return f"identity={self.identity_id} at={self.sampled_at} reads=+{self.reads}"


class IoCursor(models.Model):
    """Latest cumulative pg_stat_io counters per identity: the diff base for
    the next sample. Locked in identity order during ingest."""

    identity = models.OneToOneField(
        IoIdentity,
        on_delete=models.CASCADE,
        db_constraint=False,
        primary_key=True,
        related_name="cursor",
    )

    source_epoch = models.BigIntegerField(null=True, blank=True)
    last_sampled_at = models.DateTimeField()

    reads = models.BigIntegerField(default=0)
    writes = models.BigIntegerField(default=0)
    writebacks = models.BigIntegerField(default=0)
    extends = models.BigIntegerField(default=0)
    hits = models.BigIntegerField(default=0)
    evictions = models.BigIntegerField(default=0)
    reuses = models.BigIntegerField(default=0)
    fsyncs = models.BigIntegerField(default=0)
    read_time_ms = models.FloatField(default=0)
    write_time_ms = models.FloatField(default=0)
    writeback_time_ms = models.FloatField(default=0)
    extend_time_ms = models.FloatField(default=0)
    fsync_time_ms = models.FloatField(default=0)

    def __str__(self) -> str:
        return f"identity={self.identity_id} at={self.last_sampled_at}"


class LockSnapshot(models.Model):
    """pg_locks taken at activity-sample time, only when contention is present.
    Entries are stored as JSON to keep one row per snapshot."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="lock_snapshots"
    )
    sampled_at = models.DateTimeField()
    entries = models.JSONField(default=list, blank=True)
    entries_truncated = models.IntegerField(default=0)

    class Meta:
        indexes = [
            models.Index(fields=["target", "-sampled_at"], name="locks_time_idx"),
        ]

    def __str__(self) -> str:
        return f"target={self.target_id} at={self.sampled_at:%Y-%m-%d %H:%M:%S}"


class HypertableSnapshot(models.Model):
    """Per-hypertable aggregate size + compression stats. One row per
    hypertable per size cycle, so the time series shows growth and
    compression progress over time."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="hypertables"
    )
    sampled_at = models.DateTimeField()
    database = models.CharField(max_length=200)
    schema = models.CharField(max_length=200)
    hypertable = models.CharField(max_length=200)

    num_dimensions = models.IntegerField(default=1)
    num_chunks = models.IntegerField(default=0)

    table_bytes = models.BigIntegerField(default=0)
    index_bytes = models.BigIntegerField(default=0)
    toast_bytes = models.BigIntegerField(default=0)
    total_bytes = models.BigIntegerField(default=0)

    compression_enabled = models.BooleanField(default=False)
    num_compressed_chunks = models.IntegerField(default=0)
    before_compression_total_bytes = models.BigIntegerField(default=0)
    after_compression_total_bytes = models.BigIntegerField(default=0)

    oldest_chunk_start_unix_micros = models.BigIntegerField(default=0)
    newest_chunk_end_unix_micros = models.BigIntegerField(default=0)

    class Meta:
        indexes = [
            models.Index(
                fields=["target", "database", "schema", "hypertable", "-sampled_at"],
                name="hypertable_lookup_idx",
            ),
            models.Index(fields=["target", "-sampled_at"], name="hypertable_time_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.schema}.{self.hypertable} chunks={self.num_chunks}"


class TimescaleJobStat(models.Model):
    """Snapshot of timescaledb_information.jobs joined with job_stats. One
    row per (target, database, job_id) per regular cycle so the UI can
    show "compression policy last ran 8 minutes ago" and flag jobs whose
    last_run_status != 'Success'."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="timescale_jobs"
    )
    sampled_at = models.DateTimeField()
    database = models.CharField(max_length=200)
    job_id = models.IntegerField()
    application_name = models.CharField(max_length=200, blank=True)
    proc_schema = models.CharField(max_length=200, blank=True)
    proc_name = models.CharField(max_length=200, blank=True)

    hypertable_schema = models.CharField(max_length=200, blank=True)
    hypertable_name = models.CharField(max_length=200, blank=True)

    scheduled = models.BooleanField(default=False)
    schedule_interval = models.CharField(max_length=64, blank=True)

    last_run_started = models.DateTimeField(null=True, blank=True)
    last_run_finished = models.DateTimeField(null=True, blank=True)
    last_run_status = models.CharField(max_length=32, blank=True)
    last_run_error_message = models.TextField(blank=True)

    total_runs = models.BigIntegerField(default=0)
    total_successes = models.BigIntegerField(default=0)
    total_failures = models.BigIntegerField(default=0)

    next_start = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["target", "database", "job_id", "-sampled_at"],
                name="ts_job_lookup_idx",
            ),
            models.Index(fields=["target", "-sampled_at"], name="ts_job_time_idx"),
        ]

    def __str__(self) -> str:
        return f"job={self.job_id} {self.proc_name} status={self.last_run_status or 'n/a'}"


class ContinuousAggregateSnapshot(models.Model):
    """timescaledb_information.continuous_aggregates plus a computed
    refresh-lag value. One row per (target, database, view) per size
    cycle."""

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="continuous_aggregates"
    )
    sampled_at = models.DateTimeField()
    database = models.CharField(max_length=200)
    view_schema = models.CharField(max_length=200)
    view_name = models.CharField(max_length=200)
    materialization_hypertable_schema = models.CharField(max_length=200, blank=True)
    materialization_hypertable_name = models.CharField(max_length=200, blank=True)
    materialized_only = models.BooleanField(default=False)
    finalized = models.BooleanField(default=False)
    compression_enabled = models.BooleanField(default=False)
    refresh_lag_micros = models.BigIntegerField(default=0)

    class Meta:
        indexes = [
            models.Index(
                fields=["target", "database", "view_schema", "view_name", "-sampled_at"],
                name="cagg_lookup_idx",
            ),
            models.Index(fields=["target", "-sampled_at"], name="cagg_time_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.view_schema}.{self.view_name} lag={self.refresh_lag_micros}us"
