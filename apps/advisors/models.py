from __future__ import annotations

import uuid
from typing import TYPE_CHECKING
from uuid import UUID

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from .levels import Level


class Finding(models.Model):
    """One live or historical rule observation about one subject."""

    if TYPE_CHECKING:
        organization_id: UUID
        target_id: UUID

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        OPEN = "open", "Open"
        RESOLVED = "resolved", "Resolved"
        IGNORED = "ignored", "Ignored"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "accounts.Organization", on_delete=models.CASCADE, related_name="findings"
    )
    target = models.ForeignKey("targets.Target", on_delete=models.CASCADE, related_name="findings")

    rule_key = models.CharField(max_length=64)
    subject = models.CharField(max_length=255, blank=True)
    # Typed reference to the object page the finding is about (see
    # rules.base.statement_ref and friends). NULL when the advisor entry is
    # the only destination.
    subject_ref = models.JSONField(null=True, blank=True)

    level = models.CharField(max_length=16, choices=Level.choices)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)

    title = models.CharField(max_length=300)
    summary = models.TextField(blank=True)
    facts = models.JSONField(default=dict, blank=True)
    remediation = models.JSONField(default=list, db_default=[], blank=True)

    seen_on_first_run = models.BooleanField(default=False)
    last_evidence_at = models.DateTimeField(null=True, blank=True)
    first_seen_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)
    opened_at = models.DateTimeField(null=True, blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    open_streak = models.PositiveIntegerField(default=0)
    clear_streak = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "rule_key", "subject"],
                condition=~Q(status="resolved"),
                name="uniq_live_finding",
            )
        ]
        indexes = [
            models.Index(fields=["organization", "status", "level"]),
            models.Index(fields=["target", "status"]),
            models.Index(fields=["target", "rule_key"]),
            models.Index(fields=["resolved_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.rule_key}:{self.subject or self.target_id}"


class IndexRecommendationEvidence(models.Model):
    """Replay inputs retained and pruned with the finding that used them."""

    if TYPE_CHECKING:
        finding_id: UUID

    finding = models.OneToOneField(Finding, primary_key=True, on_delete=models.CASCADE)
    queries = models.JSONField()
    warnings = models.JSONField()
    catalogs = models.JSONField()
    catalog_by_query = models.JSONField()

    def __str__(self) -> str:
        return f"Index recommendation evidence for {self.finding_id}"


class FindingIgnore(models.Model):
    """A durable "don't tell me about this again" for one subject.

    Keyed on the subject rather than the finding id so it survives the
    resolve/re-open cycle - dropping and recreating the same index should not
    silently un-ignore it.
    """

    if TYPE_CHECKING:
        target_id: UUID

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "accounts.Organization", on_delete=models.CASCADE, related_name="finding_ignores"
    )
    target = models.ForeignKey(
        "targets.Target", on_delete=models.CASCADE, related_name="finding_ignores"
    )
    rule_key = models.CharField(max_length=64)
    subject = models.CharField(max_length=255, blank=True)
    reason = models.CharField(max_length=300, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="finding_ignores",
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["target", "rule_key", "subject"], name="uniq_finding_ignore"
            )
        ]
        indexes = [models.Index(fields=["organization", "created_at"])]

    def __str__(self) -> str:
        return f"ignore {self.rule_key}:{self.subject}"


class RuleSetting(models.Model):
    """Per-org (and optionally per-target) override of a rule's defaults.

    ``target`` null means "the org-wide default for this rule". A row with a
    target set wins over the org-wide row, which wins over the registry
    default. Null/blank fields inherit rather than override, so a setting that
    only tunes a threshold doesn't freeze the shipped level.
    """

    if TYPE_CHECKING:
        target_id: UUID | None

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "accounts.Organization", on_delete=models.CASCADE, related_name="rule_settings"
    )
    target = models.ForeignKey(
        "targets.Target",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="rule_settings",
    )
    rule_key = models.CharField(max_length=64)

    enabled = models.BooleanField(null=True, blank=True)
    level = models.CharField(max_length=16, choices=Level.choices, blank=True)
    params = models.JSONField(default=dict, blank=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "rule_key"],
                condition=Q(target__isnull=True),
                name="uniq_org_rule_setting",
            ),
            models.UniqueConstraint(
                fields=["organization", "target", "rule_key"],
                condition=Q(target__isnull=False),
                name="uniq_target_rule_setting",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.rule_key} @ {self.target_id or 'org'}"


class RuleRunState(models.Model):
    """Bookkeeping for cadence scheduling and rule observability.

    last_run_at records an evaluated scan. Errors and missing telemetry leave
    a new target eligible for its first successful evaluation.
    """

    if TYPE_CHECKING:
        target_id: UUID

    class Status(models.TextChoices):
        OK = "ok", "OK"
        ERROR = "error", "Error"
        SKIPPED = "skipped", "Skipped"
        PARTIAL = "partial", "Partial"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    target = models.ForeignKey(
        "targets.Target", on_delete=models.CASCADE, related_name="rule_run_states"
    )
    rule_key = models.CharField(max_length=64)

    last_attempt_at = models.DateTimeField(null=True, blank=True)
    retry_after = models.DateTimeField(null=True, blank=True)
    failures = models.PositiveIntegerField(default=0)
    last_run_at = models.DateTimeField(null=True, blank=True)
    last_usable_at = models.DateTimeField(null=True, blank=True)
    last_status = models.CharField(max_length=16, choices=Status.choices, default=Status.OK)
    last_error = models.TextField(blank=True)
    last_duration_ms = models.PositiveIntegerField(default=0)
    last_observation_count = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["target", "rule_key"], name="uniq_rule_run_state")
        ]

    def __str__(self) -> str:
        return f"{self.rule_key} @ {self.target_id}"
