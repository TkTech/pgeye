from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run, seed_vacuum_run

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_stuck_vacuum_run_is_reported(target: Target) -> None:
    seed_vacuum_run(target, hours=6)

    found = run(target, "vacuum.stuck_run")

    assert len(found) == 1
    running_hours = found[0].facts["running_hours"]
    assert isinstance(running_hours, (int, float))
    assert running_hours >= 5.5
    assert found[0].facts["relation"] == "events"


def test_short_vacuum_run_is_quiet(target: Target) -> None:
    seed_vacuum_run(target, hours=1)

    assert run(target, "vacuum.stuck_run") == []


def test_finished_vacuum_run_is_quiet(target: Target) -> None:
    seed_vacuum_run(target, hours=6, last_minutes_ago=120)

    assert run(target, "vacuum.stuck_run") == []


def test_repeat_index_passes_point_at_work_mem(target: Target) -> None:
    seed_vacuum_run(target, hours=6, index_passes=3)

    found = run(target, "vacuum.stuck_run")

    assert "autovacuum_work_mem" in render_text(found[0].remediation)


def test_repeated_vacuums_on_same_backend_are_distinct_and_an_empty_scan_ends_a_run(
    target: Target,
) -> None:
    """Observe two runs on one backend with a successful empty read between runs."""
    import datetime as dt

    from apps.collection.models import VacuumProgressSample
    from tests.advisors.rules.helpers import ctx_for

    seed_vacuum_run(target, hours=6)
    samples = VacuumProgressSample.objects.filter(target=target).order_by("sampled_at")
    first, last = samples.first(), samples.last()
    assert first is not None and last is not None
    samples.update(query_start=first.sampled_at)
    rule, ctx = ctx_for(target, "vacuum.stuck_run")
    key = ("vacuum_progress", last.database)
    reads = {key: last.sampled_at}
    ctx = replace(ctx, reads=reads)
    assert list(rule.evaluate(ctx))
    reads[key] += dt.timedelta(seconds=10)
    assert not list(rule.evaluate(ctx))
    last.query_start = last.sampled_at
    last.save()
    reads[key] = last.sampled_at
    assert not list(rule.evaluate(ctx))
