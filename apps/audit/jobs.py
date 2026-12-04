from __future__ import annotations

import datetime as dt
import logging

from chancy import job
from django.conf import settings
from django.utils import timezone

from .models import AuditLogEntry

log = logging.getLogger("pgeye.audit")

_BATCH = 10_000


def _prune_sync() -> int:
    """Delete expired audit entries in batches."""
    cutoff = timezone.now() - dt.timedelta(days=settings.PGEYE_AUDIT_RETENTION_DAYS)
    total = 0
    while True:
        batch = list(
            AuditLogEntry.objects.filter(created_at__lt=cutoff).values_list("pk", flat=True)[
                :_BATCH
            ]
        )
        if not batch:
            break
        deleted, _ = AuditLogEntry.objects.filter(pk__in=batch).delete()
        total += deleted
    if total:
        log.info(
            "Pruned %d audit entries older than %d days.",
            total,
            settings.PGEYE_AUDIT_RETENTION_DAYS,
        )
    return total


@job(queue="default")
def prune_audit_log() -> None:
    _prune_sync()
