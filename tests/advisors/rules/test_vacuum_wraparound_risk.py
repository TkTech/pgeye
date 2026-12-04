from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.collection.models import RelationIdentity, TableStatsCursor
from tests.advisors.rules.helpers import run, seed_schema, seed_settings, setting

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_wraparound_risk_uses_per_table_override(target: Target) -> None:
    """A per-table storage parameter wins over the cluster setting."""
    seed_settings(target, [setting("autovacuum_freeze_max_age", 500_000_000)])
    seed_schema(
        target,
        relation="events",
        frozen_xid_age=300_000_000,
        autovacuum_freeze_max_age=100_000_000,
    )

    found = run(target, "vacuum.wraparound_risk")

    assert len(found) == 1
    assert found[0].facts["freeze_trigger_age"] == 100_000_000
    assert found[0].facts["overdue_factor"] == 3.0


def test_wraparound_severity_tracks_the_real_ceiling(target: Target) -> None:
    """Severity comes from headroom to the shutdown limit, not from the trigger."""
    seed_settings(target, [setting("autovacuum_freeze_max_age", 200_000_000)])
    seed_schema(target, relation="a", frozen_xid_age=400_000_000)
    seed_schema(target, relation="b", frozen_xid_age=1_600_000_000)

    by_subject = {o.facts["relation"]: o for o in run(target, "vacuum.wraparound_risk")}

    assert by_subject["a"].level == "suggestion"
    assert by_subject["b"].level == "alarm"


def test_wraparound_ignores_a_dropped_table(target: Target) -> None:
    seed_settings(target, [setting("autovacuum_freeze_max_age", 200_000_000)])
    seed_schema(target, relation="gone", frozen_xid_age=1_600_000_000, live=False)

    assert run(target, "vacuum.wraparound_risk") == []


def test_absolute_freeze_alarm_is_independent_of_overdue_factor(target: Target) -> None:
    seed_settings(target, [setting("autovacuum_freeze_max_age", 1_500_000_000)])
    seed_schema(target, relation="near_limit", frozen_xid_age=2_000_000_000)
    seed_schema(target, relation="healthy", frozen_xid_age=300_000_000)
    found = run(target, "vacuum.wraparound_risk")
    assert [(o.facts["relation"], o.level) for o in found] == [("near_limit", "alarm")]


def test_wraparound_at_the_freeze_trigger_is_routine(target: Target) -> None:
    """Reaching autovacuum_freeze_max_age is what *causes* the freeze.

    Treating it as the danger line made routine operation look like an
    emergency.
    """
    seed_settings(target, [setting("autovacuum_freeze_max_age", 200_000_000)])
    seed_schema(target, relation="events", frozen_xid_age=190_000_000)

    assert run(target, "vacuum.wraparound_risk") == []


def test_wraparound_well_past_the_trigger_is_reported(target: Target) -> None:
    seed_settings(target, [setting("autovacuum_freeze_max_age", 200_000_000)])
    seed_schema(target, relation="events", frozen_xid_age=400_000_000)

    found = run(target, "vacuum.wraparound_risk")

    assert len(found) == 1
    assert found[0].level == "suggestion"
    assert found[0].facts["overdue_factor"] == 2.0


def test_wraparound_near_the_shutdown_limit_is_an_alarm(target: Target) -> None:
    seed_settings(target, [setting("autovacuum_freeze_max_age", 200_000_000)])
    seed_schema(target, relation="events", frozen_xid_age=1_500_000_000)

    found = run(target, "vacuum.wraparound_risk")

    assert found[0].level == "alarm"
    headroom_used_pct = found[0].facts["headroom_used_pct"]
    assert isinstance(headroom_used_pct, (int, float))
    assert headroom_used_pct > 50


def test_wraparound_uses_latest_table_age_after_freeze(target: Target) -> None:
    """A newer table sample clears a schema snapshot's old wraparound alarm."""
    seed_schema(target, relation="events", frozen_xid_age=1_500_000_000)
    assert run(target, "vacuum.wraparound_risk")
    identity = RelationIdentity.objects.get(target=target, relation="events")
    TableStatsCursor.objects.create(
        identity=identity, last_sampled_at=timezone.now(), frozen_xid_age=0
    )
    assert run(target, "vacuum.wraparound_risk") == []
