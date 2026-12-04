from __future__ import annotations

import datetime as dt

from django.test import override_settings
from django.utils import timezone

from apps.audit.jobs import _prune_sync
from apps.audit.models import AuditLogEntry


def _entry(action: str, *, age_days: int = 0) -> AuditLogEntry:
    return AuditLogEntry.objects.create(
        action=action, created_at=timezone.now() - dt.timedelta(days=age_days)
    )


@override_settings(PGEYE_AUDIT_RETENTION_DAYS=60)
def test_prune_deletes_only_entries_past_retention(transactional_db: None) -> None:
    _entry("old.event", age_days=61)
    _entry("recent.event", age_days=59)
    _entry("fresh.event")

    assert _prune_sync() == 1

    remaining = set(AuditLogEntry.objects.values_list("action", flat=True))
    assert remaining == {"recent.event", "fresh.event"}


@override_settings(PGEYE_AUDIT_RETENTION_DAYS=1)
def test_prune_respects_configured_retention(transactional_db: None) -> None:
    _entry("old.event", age_days=2)
    _entry("fresh.event")

    assert _prune_sync() == 1

    assert list(AuditLogEntry.objects.values_list("action", flat=True)) == ["fresh.event"]


@override_settings(PGEYE_AUDIT_RETENTION_DAYS=60)
def test_prune_noop_when_nothing_is_old(transactional_db: None) -> None:
    _entry("fresh.event")

    assert _prune_sync() == 0
    assert AuditLogEntry.objects.count() == 1
