"""Expire dictionaries after their telemetry has aged out of the 35-day history."""

from __future__ import annotations

import datetime as dt
import logging
from typing import TYPE_CHECKING

from chancy import job
from django.db import OperationalError, connection, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from apps.ingest.models import MonitoringSnapshot
from apps.targets.models import Target

from . import models

if TYPE_CHECKING:
    from uuid import UUID

CATALOG_RETENTION = dt.timedelta(days=60)
PRUNE_BATCH = 1000


@transaction.atomic
def _prune_target(target_id: str | UUID, cutoff: dt.datetime) -> None:
    """Remove expired catalog records for one target."""
    with connection.cursor() as cursor:
        cursor.execute("SET LOCAL statement_timeout = '10s'")
        cursor.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))",
            [f"ingest-scan:{target_id}"],
        )
        if not cursor.fetchone()[0]:
            return
    target = Target.objects.filter(pk=target_id).only("server_info").first()
    if not target:
        return

    history_start = timezone.now() - dt.timedelta(days=35)
    MonitoringSnapshot.objects.filter(
        target_id=target_id, source="annotation_vacuums", sampled_at__lt=history_start
    ).delete()
    models.Annotation.objects.filter(
        Q(end__lt=history_start) | Q(end__isnull=True, last_observed_at__lt=history_start),
        target_id=target_id,
    ).delete()

    for model, cursors, histories in (
        (models.StatementIdentity, ["cursor"], ["deltas"]),
        (models.IoIdentity, ["cursor"], ["deltas"]),
        (models.IndexIdentity, ["usage_cursor", "size_cursor"], ["usage_deltas", "size_states"]),
        (
            models.RelationIdentity,
            ["io_cursor", "stats_cursor", "size_cursor"],
            ["io_deltas", "activity_deltas", "states", "size_states"],
        ),
    ):
        stale = model.objects.filter(target_id=target_id)
        for name in cursors:
            stale = stale.exclude(**{f"{name}__last_sampled_at__gte": cutoff})
        for name in histories:
            stale = stale.exclude(**{f"{name}__isnull": False})
        ids = list(stale.order_by("pk").values_list("pk", flat=True)[:PRUNE_BATCH])
        model.objects.filter(pk__in=ids).delete()

    if not (target.server_info or {}).get("refreshes_catalogs"):
        return
    for model in (
        models.RelationSchemaSnapshot,
        models.RelationColumnStats,
        models.SequenceSnapshot,
        models.PublicationSnapshot,
    ):
        stale = model.objects.filter(target_id=target_id, sampled_at__lt=cutoff)
        ids = list(stale.order_by("pk").values_list("pk", flat=True)[:PRUNE_BATCH])
        model.objects.filter(pk__in=ids).delete()

    identities = models.StatementIdentity.objects.filter(
        target_id=target_id, fingerprint=OuterRef("fingerprint")
    )
    texts = models.StatementText.objects.filter(
        target_id=target_id, last_reported_at__lt=cutoff
    ).filter(~Exists(identities))
    fingerprints = list(texts.order_by("pk").values_list("fingerprint", flat=True)[:PRUNE_BATCH])
    for model in (models.StatementTableRef, models.StatementText):
        model.objects.filter(target_id=target_id, fingerprint__in=fingerprints).delete()


@job(queue="default")
def prune_catalogs() -> None:
    """Use the same retention cutoff when pruning each target."""
    cutoff = timezone.now() - CATALOG_RETENTION
    for target_id in Target.objects.order_by("pk").values_list("pk", flat=True).iterator():
        try:
            _prune_target(target_id, cutoff)
        except OperationalError as exc:
            if getattr(exc.__cause__, "sqlstate", None) != "57014":
                raise
            logging.getLogger(__name__).warning("Catalog prune timed out for target %s", target_id)
