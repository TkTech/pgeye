from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run, seed_settings, seed_walsender, setting

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_sync_quorum_quiet_when_policy_off(target: Target) -> None:
    seed_settings(target, [setting("synchronous_standby_names", "")])
    seed_walsender(target, pid=1, name="a")

    assert run(target, "replication.sync_quorum_unmet") == []


def test_sync_quorum_met_is_quiet(target: Target) -> None:
    seed_settings(target, [setting("synchronous_standby_names", "FIRST 1 (a, b)")])
    at = timezone.now()
    seed_walsender(target, pid=1, name="a", sync_state="sync", at=at)
    seed_walsender(target, pid=2, name="b", sync_state="potential", at=at)

    assert run(target, "replication.sync_quorum_unmet") == []


def test_sync_quorum_unmet_alarms(target: Target) -> None:
    seed_settings(target, [setting("synchronous_standby_names", "FIRST 1 (a)")])
    seed_walsender(target, pid=2, name="other", sync_state="async")

    found = run(target, "replication.sync_quorum_unmet")

    assert len(found) == 1
    assert found[0].facts["required"] == 1
    assert found[0].facts["syncing"] == 0
    assert "pg_stat_replication" in render_text(found[0].remediation)


def test_sync_quorum_wildcard_counts_any_sync_standby(target: Target) -> None:
    seed_settings(target, [setting("synchronous_standby_names", "*")])
    seed_walsender(target, pid=1, name="whatever", sync_state="sync")

    assert run(target, "replication.sync_quorum_unmet") == []


def test_sync_quorum_matches_names_case_insensitively(target: Target) -> None:
    seed_settings(target, [setting("synchronous_standby_names", 'FIRST 1 ("Standby_A")')])
    seed_walsender(target, pid=1, name="standby_a", sync_state="sync")

    assert run(target, "replication.sync_quorum_unmet") == []


def test_sync_quorum_quiet_on_a_standby(target: Target) -> None:
    target.server_info = {"primary_or_replica": "replica"}
    target.save(update_fields=["server_info"])
    seed_settings(target, [setting("synchronous_standby_names", "FIRST 1 (a)")])

    assert run(target, "replication.sync_quorum_unmet") == []


def test_sync_quorum_fires_on_a_primary(target: Target) -> None:
    target.server_info = {"primary_or_replica": "primary"}
    target.save(update_fields=["server_info"])
    seed_settings(target, [setting("synchronous_standby_names", "FIRST 1 (a)")])

    found = run(target, "replication.sync_quorum_unmet")

    assert len(found) == 1
    removal = next(
        b for b in found[0].remediation if "synchronous_standby_names = ''" in b.get("code", "")
    )
    assert removal["caption"].startswith("Last resort")
    assert "until you set the policy back" in removal["caution"]


def test_sync_quorum_quorum_mode_counts_quorum_state(target: Target) -> None:
    seed_settings(target, [setting("synchronous_standby_names", "ANY 2 (a, b, c)")])
    at = timezone.now()
    seed_walsender(target, pid=1, name="a", sync_state="quorum", at=at)
    seed_walsender(target, pid=2, name="b", sync_state="quorum", at=at)

    assert run(target, "replication.sync_quorum_unmet") == []
