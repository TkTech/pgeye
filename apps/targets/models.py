from __future__ import annotations

import datetime as dt
import hashlib
import secrets
import uuid
from typing import override

from django.db import models, transaction
from django.utils import timezone

from apps.accounts.models import Organization, User

TOKEN_PREFIX = "pgeye_a_"


def generate_ingest_token() -> tuple[str, str]:
    """Return a `(plaintext, sha256_hex)` pair.

    The plaintext form is what the agent sends in ``Authorization: Bearer …``.
    We persist only the hash so a database leak doesn't compromise customer
    agents. The plaintext is shown to the user exactly once at creation time.
    """
    plaintext = TOKEN_PREFIX + secrets.token_urlsafe(32)
    return plaintext, hashlib.sha256(plaintext.encode()).hexdigest()


def hash_token(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode()).hexdigest()


class LiveTargetManager(models.Manager["Target"]):
    @override
    def get_queryset(self) -> models.QuerySet[Target]:
        return super().get_queryset().filter(deleted_at__isnull=True)


class Target(models.Model):
    """A Postgres instance monitored via the pgeye agent.

    The server never holds credentials for the customer's database. Each
    target gets an ingest token; the customer runs the pgeye agent next to
    their database and the agent POSTs telemetry to us authenticated by that
    token. ``last_seen_at`` plus the env's stale-threshold drives ``status``.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for first heartbeat"
        ACTIVE = "active", "Active"
        STALE = "stale", "Stale (no recent data)"
        DISABLED = "disabled", "Disabled"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="targets")
    name = models.CharField(max_length=200)

    deleted_at = models.DateTimeField(null=True, blank=True)

    ingest_token_hash = models.CharField(
        max_length=64,
        unique=True,
        db_index=True,
        help_text="SHA-256 of the ingest token. The plaintext is shown once "
        "on creation and never persisted.",
    )

    agent_id = models.UUIDField(null=True, blank=True)
    agent_version = models.CharField(max_length=32, blank=True)
    hostname_hint = models.CharField(max_length=200, blank=True)
    server_version = models.CharField(max_length=64, blank=True)
    server_version_num = models.IntegerField(null=True, blank=True)
    server_info = models.JSONField(default=dict, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    last_sequence = models.BigIntegerField(default=0)

    status = models.CharField(max_length=16, choices=Status.choices, default=Status.PENDING)

    created_at = models.DateTimeField(default=timezone.now)
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, related_name="targets_created"
    )

    objects = LiveTargetManager()
    all_objects: models.Manager[Target] = models.Manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "name"],
                condition=models.Q(deleted_at__isnull=True),
                name="uniq_live_target_name_per_org",
            ),
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.name} ({self.organization.slug})"

    @transaction.atomic
    def retire(self) -> int:
        """Revoke the ingest token and mark the target for deferred cleanup under its row lock."""
        if not Target.objects.select_for_update().filter(pk=self.pk).exists():
            return 0
        _, revoked_hash = generate_ingest_token()
        return Target.objects.filter(pk=self.pk).update(
            deleted_at=timezone.now(), ingest_token_hash=revoked_hash
        )

    def is_stale(self, *, threshold: dt.timedelta = dt.timedelta(minutes=5)) -> bool:
        """Measure staleness from the last agent receipt."""
        if self.last_seen_at is None:
            return False  # pending, not stale
        return timezone.now() - self.last_seen_at > threshold

    def recompute_status(self) -> str:
        """Derive ``status`` from current agent presence. Does not save."""
        if self.status == self.Status.DISABLED:
            return self.status
        if self.last_seen_at is None:
            self.status = self.Status.PENDING
        elif self.is_stale():
            self.status = self.Status.STALE
        else:
            self.status = self.Status.ACTIVE
        return self.status
