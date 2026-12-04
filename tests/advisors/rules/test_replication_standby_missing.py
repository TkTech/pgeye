from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.advisors.rules.helpers import run, seed_walsender

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_standby_missing_disabled_by_default(target: Target) -> None:
    assert run(target, "replication.standby_missing") == []


def test_standby_missing_alarms_below_expected(target: Target) -> None:
    seed_walsender(target, pid=1, name="replica_a")

    found = run(target, "replication.standby_missing", expected_standbys=2)

    assert len(found) == 1
    assert found[0].facts["connected_streaming"] == 1
    assert found[0].facts["streaming_standbys"] == ["replica_a"]


def test_standby_missing_quiet_when_met(target: Target) -> None:
    seed_walsender(target, pid=1, name="replica_a")

    assert run(target, "replication.standby_missing", expected_standbys=1) == []


def test_standby_missing_ignores_non_streaming(target: Target) -> None:
    seed_walsender(target, pid=1, name="replica_a", state="backup")

    found = run(target, "replication.standby_missing", expected_standbys=1)

    assert len(found) == 1


def test_logical_sender_cannot_replace_physical_standby(target: Target) -> None:
    seed_walsender(target, pid=42, name="logical", logical=True)
    (finding,) = run(target, "replication.standby_missing", expected_standbys=1)
    assert finding.facts["connected_streaming"] == 0
