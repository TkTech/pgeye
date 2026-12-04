"""Resume target retirement from committed batches after a worker restart."""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from chancy import job
from django.db import connection, models, transaction

from .models import Target

if TYPE_CHECKING:
    from uuid import UUID

    from django.db.models import Model, QuerySet


def _cascade_paths() -> list[tuple[type[Model], str]]:
    """Children before parents, using the direct target FK wherever available."""
    paths: dict[type[Model], str] = {}

    def visit(model: type[Model], path: str) -> None:
        """Walk related models to find rows that belong to the target."""
        for relation in model._meta.related_objects:
            if relation.on_delete is not models.CASCADE:
                continue
            child = relation.related_model
            if isinstance(child, str):
                raise ValueError(f"Unresolved cascade relation on {model._meta.label}")
            child_path = f"{relation.field.name}__{path}" if path else relation.field.name
            if child not in paths:
                visit(child, child_path)
                paths[child] = child_path

    visit(Target, "")
    return [
        (model, "target_id" if any(f.name == "target" for f in model._meta.fields) else path)
        for model, path in paths.items()
    ]


def _delete_batch(rows: QuerySet[Model], batch_size: int) -> bool:
    """Bound deletes by time and primary key so TimescaleDB can exclude unrelated chunks."""
    names = {f.name for f in rows.model._meta.fields}
    stamp = next((f for f in ("sampled_at", "received_at") if f in names), None)
    if stamp:
        batch = list(rows.order_by(stamp).values_list("pk", stamp)[:batch_size])
        if not batch:
            return False
        ids = [pk for pk, _ in batch]
        rows = rows.filter(**{f"{stamp}__range": (batch[0][1], batch[-1][1])})
    else:
        ids = list(rows.order_by().values_list("pk", flat=True)[:batch_size])
        if not ids:
            return False
    rows.filter(pk__in=ids).delete()
    return True


def _refresh_statement_hours(target_id: str | UUID) -> None:
    """Refresh affected hourly buckets beyond the normal refresh window."""
    with connection.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT bucket FROM statement_hourly WHERE target_id = %s ORDER BY bucket",
            [target_id],
        )
        buckets: list[tuple[dt.datetime]] = cur.fetchall()
        for (start,) in buckets:
            cur.execute(
                "CALL refresh_continuous_aggregate('statement_hourly', "
                "%s::timestamptz, %s::timestamptz, force => TRUE)",
                [start, start + dt.timedelta(hours=1)],
            )


@job(queue="default")
def purge_target(target_id: str, batch_size: int = 2000) -> None:
    """Delete a retired target's dependent records in bounded transactions."""
    retired = Target.all_objects.filter(pk=target_id, deleted_at__isnull=False)
    if not retired.exists():
        return
    for model, path in _cascade_paths():
        rows = model._base_manager.filter(**{path: target_id})
        while True:
            with transaction.atomic():
                if not retired.select_for_update().exists():
                    return
                if not _delete_batch(rows, batch_size):
                    break
    _refresh_statement_hours(target_id)
    with transaction.atomic():
        target = retired.select_for_update().first()
        if target:
            target.delete()


@job(queue="default")
def schedule_target_purges() -> None:
    """Enqueue cleanup of retired targets."""
    from config.chancy_app import get_chancy

    retired = Target.all_objects.filter(deleted_at__isnull=False).values_list("pk", flat=True)
    jobs = [
        purge_target.job.with_kwargs(target_id=str(pk)).with_unique_key(f"purge:{pk}")
        for pk in retired
    ]
    if jobs:
        for _ in get_chancy().sync_push_many(jobs):
            pass
