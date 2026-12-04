from __future__ import annotations

from django.db import models
from django.utils import timezone

from apps.targets.models import Target


def display_label(model: type[models.Model], field: str, value: str) -> str:
    """Fit a descriptive wire value to its column, measured in characters."""
    column = model._meta.get_field(field)
    if not isinstance(column, models.CharField):
        raise TypeError(f"{model.__name__}.{field} must be a character field")
    return value[: column.max_length]


class IngestBatch(models.Model):
    """An agent upload staged for processing. Parts with retries left remain available for
    replay. Retention distinguishes completed scans from abandoned or exhausted batches.
    """

    class Status(models.TextChoices):
        WAITING = "waiting", "Awaiting scan parts"
        PENDING = "pending", "Pending"
        PROCESSING = "processing", "Processing"
        PROCESSED = "processed", "Processed"
        FAILED = "failed", "Failed"

    target = models.ForeignKey(
        Target, on_delete=models.CASCADE, db_constraint=False, related_name="ingest_batches"
    )
    # sequence is monotonic per (target, agent_id). Across agent restarts the
    # agent_id changes and sequence resets to 1, so dedupe needs both.
    agent_id = models.UUIDField(null=True, blank=True)
    sequence = models.BigIntegerField()
    scan_start = models.BigIntegerField(null=True)
    scan_parts = models.PositiveIntegerField(default=1)
    payload = models.BinaryField()
    payload_size = models.IntegerField()
    wire_size = models.IntegerField(null=True, blank=True)

    clock_offset_micros = models.BigIntegerField(default=0, db_default=0)
    received_at = models.DateTimeField(default=timezone.now)
    processed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)
    error = models.TextField(blank=True)
    # Failed-processing attempt count. The agent is acked at stage time and
    # never re-sends, so recovery is server-side: the reconciler re-enqueues
    # FAILED batches until this reaches the retry cap, letting a transient
    # error (deadlock, blip) recover instead of permanently dropping ~30s of
    # telemetry, while a genuinely poison payload stops retrying and stays
    # FAILED for an operator to inspect.
    attempts = models.IntegerField(default=0)
    last_attempt_at = models.DateTimeField(null=True, blank=True)
    next_attempt_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(
                fields=["target", "agent_id", "sequence"], name="ingest_target_agent_seq_idx"
            ),
            models.Index(
                fields=["target", "agent_id", "scan_start"],
                condition=models.Q(status="waiting"),
                name="ingest_waiting_scan_idx",
            ),
            models.Index(fields=["target", "-received_at"], name="ingest_target_recv_idx"),
        ]

    def __str__(self) -> str:
        return f"target={self.target_id} seq={self.sequence} {self.status}"


class CollectorRead(models.Model):
    target = models.ForeignKey(Target, on_delete=models.CASCADE)
    source = models.CharField(max_length=32)
    database = models.CharField(max_length=128, blank=True)
    sampled_at = models.DateTimeField()
    first_sampled_at = models.DateTimeField(null=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "source", "database"], name="uniq_collector_read"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.target_id}: {self.source} {self.database} at {self.sampled_at}"


class MonitoringSnapshot(models.Model):
    """Latest successful catalog probe for its target, source and database."""

    database = models.CharField(max_length=128, blank=True, default="")

    target = models.ForeignKey(Target, on_delete=models.CASCADE)
    source = models.CharField(max_length=32)
    sampled_at = models.DateTimeField()
    data = models.JSONField(default=dict)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "source", "database"], name="unique_monitor_snapshot"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.target_id} {self.database} {self.source} at {self.sampled_at}"
