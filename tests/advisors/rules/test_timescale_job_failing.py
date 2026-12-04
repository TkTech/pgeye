from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_timescale_failing_job_is_reported(target: Target) -> None:
    from apps.collection.models import TimescaleJobStat

    TimescaleJobStat.objects.create(
        target=target,
        sampled_at=timezone.now(),
        database="app",
        job_id=1001,
        application_name="Compression Policy [1001]",
        proc_schema="_timescaledb_functions",
        proc_name="policy_compression",
        hypertable_schema="public",
        hypertable_name="metrics",
        scheduled=True,
        last_run_status="Failed",
        last_run_error_message="could not compress chunk",
        total_runs=10,
        total_successes=7,
        total_failures=3,
    )

    found = run(target, "timescale.job_failing")

    assert len(found) == 1
    assert found[0].facts["job_id"] == 1001
    assert "run_job(1001)" in render_text(found[0].remediation)


def test_timescale_job_identity_includes_database(target: Target) -> None:
    """Use the same TimescaleDB job ID in different databases."""
    from apps.collection.models import TimescaleJobStat

    for database, status in (("a", "Failed"), ("b", "Failed"), ("c", "Success")):
        TimescaleJobStat.objects.create(
            target=target,
            sampled_at=timezone.now(),
            database=database,
            job_id=1001,
            last_run_status=status,
            scheduled=True,
        )
    assert {obs.subject for obs in run(target, "timescale.job_failing")} == {"a:1001", "b:1001"}
