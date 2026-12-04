from __future__ import annotations

import asyncio
import logging
import os

import django
from chancy import Worker
from chancy.plugins.cron import Cron

log = logging.getLogger("pgeye.worker")


async def main() -> None:
    """Start the job worker with its configured queues and recurring schedules."""
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()
    from config.chancy_app import declare_queues, get_chancy

    app = get_chancy()
    async with app:
        await app.migrate()
        await declare_queues(app)
        from apps.accounts.jobs import recheck_domains
        from apps.advisors.jobs import evaluate_all_targets, prune_resolved_findings
        from apps.audit.jobs import prune_audit_log
        from apps.billing.jobs import (
            cancel_deleted_org_subscriptions,
            reconcile_subscription_quantities,
            rollup_usage,
        )
        from apps.collection.jobs import prune_catalogs
        from apps.ingest.jobs import (
            analyze_hypertable_parents,
            prune_processed_ingest_batches,
            reconcile_stranded_ingest_batches,
        )
        from apps.notifications.jobs import (
            reconcile_stranded_deliveries,
            send_daily_digests,
            send_weekly_digests,
        )
        from apps.targets.jobs import schedule_target_purges

        await Cron.schedule(
            app, "* * * * *", schedule_target_purges.job.with_unique_key("target_purge_sweep")
        )
        await Cron.schedule(
            app,
            "* * * * *",
            reconcile_stranded_ingest_batches.job.with_unique_key("ingest_reconciler"),
        )
        await Cron.schedule(
            app,
            "* * * * *",
            cancel_deleted_org_subscriptions.job.with_unique_key("billing_cancellations"),
        )
        await Cron.schedule(
            app,
            "*/15 * * * *",
            rollup_usage.job.with_unique_key("usage_rollup"),
        )
        await Cron.schedule(app, "17 * * * *", prune_catalogs.job.with_unique_key("catalog_prune"))
        await Cron.schedule(
            app,
            "15 3 * * *",
            prune_processed_ingest_batches.job.with_unique_key("ingest_prune"),
        )
        await Cron.schedule(
            app,
            "*/15 * * * *",
            reconcile_subscription_quantities.job.with_unique_key("billing_quantity_reconcile"),
        )
        await Cron.schedule(
            app,
            "30 3 * * *",
            prune_audit_log.job.with_unique_key("audit_prune"),
        )
        await Cron.schedule(
            app,
            "0 4 * * *",
            recheck_domains.job.with_unique_key("domain_recheck"),
        )
        await Cron.schedule(
            app,
            "*/5 * * * *",
            evaluate_all_targets.job.with_unique_key("advisor_evaluate"),
        )
        await Cron.schedule(
            app,
            "* * * * *",
            reconcile_stranded_deliveries.job.with_unique_key("notification_reconciler"),
        )
        await Cron.schedule(
            app,
            "0 13 * * *",
            send_daily_digests.job.with_unique_key("notification_daily_digest"),
        )
        await Cron.schedule(
            app,
            "0 13 * * 1",
            send_weekly_digests.job.with_unique_key("notification_weekly_digest"),
        )
        await Cron.schedule(
            app,
            "15 3 * * *",
            prune_resolved_findings.job.with_unique_key("advisor_prune"),
        )
        await Cron.schedule(
            app,
            "45 3 * * 0",
            analyze_hypertable_parents.job.with_unique_key("hypertable_parent_analyze"),
        )
        async with Worker(app) as worker:
            log.info("Chancy worker started (id=%s).", worker.worker_id)
            await worker.wait_for_shutdown()


if __name__ == "__main__":
    asyncio.run(main())
