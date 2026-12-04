from __future__ import annotations

import logging

from chancy import job

from apps.targets.models import Target

from .engine import evaluate_target

log = logging.getLogger("pgeye.advisors")


def _due_target_ids() -> list[str]:
    """Select targets that have sent telemetry."""
    return [
        str(pk)
        for pk in Target.objects.filter(last_seen_at__isnull=False).values_list("id", flat=True)
    ]


def _evaluate_sync(target_id: str) -> list[tuple[str, str]]:
    """Return finding events for notification dispatch after evaluating the target."""
    target = Target.objects.select_related("organization").filter(id=target_id).first()
    if target is None:
        return []
    events = evaluate_target(target)
    return [(e.finding_id, e.event) for e in events]


@job(queue="default")
def evaluate_target_rules(target_id: str) -> None:
    """Run every due rule for one target and queue any resulting notifications."""
    events = _evaluate_sync(target_id)
    if not events:
        return

    from apps.notifications.jobs import dispatch_finding_notifications
    from config.chancy_app import get_chancy

    jobs = [
        dispatch_finding_notifications.job.with_kwargs(finding_id=finding_id, event=event)
        for finding_id, event in events
    ]
    try:
        for _ in get_chancy().sync_push_many(jobs):
            pass
    except Exception:
        log.exception("Failed to enqueue notification dispatch for target %s", target_id)


@job(queue="default")
def evaluate_all_targets() -> None:
    """Fan out one evaluation job per active target."""
    target_ids = _due_target_ids()
    if not target_ids:
        return

    from config.chancy_app import get_chancy

    jobs = [
        evaluate_target_rules.job.with_kwargs(target_id=target_id).with_unique_key(
            f"advisor:{target_id}"
        )
        for target_id in target_ids
    ]
    try:
        for _ in get_chancy().sync_push_many(jobs):
            pass
    except Exception:
        log.exception("Failed to enqueue advisor evaluations")


def _prune_sync() -> int:
    """Delete resolved findings older than the retention period."""
    import datetime as dt

    from django.conf import settings
    from django.utils import timezone

    from .models import Finding

    days = getattr(settings, "PGEYE_ADVISOR_RETENTION_DAYS", 90)
    cutoff = timezone.now() - dt.timedelta(days=days)
    total = 0
    while True:
        batch = list(
            Finding.objects.filter(
                status=Finding.Status.RESOLVED, resolved_at__lt=cutoff
            ).values_list("pk", flat=True)[:5000]
        )
        if not batch:
            break
        deleted, _ = Finding.objects.filter(pk__in=batch).delete()
        total += deleted
    if total:
        log.info("Pruned %d resolved findings older than %d days.", total, days)
    return total


@job(queue="default")
def prune_resolved_findings() -> None:
    """Drop long-resolved findings. Open findings are never pruned."""
    _prune_sync()
