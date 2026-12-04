from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from apps.advisors.remediation import render_text, snippets
from tests.advisors.rules.helpers import run, seed_slot

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_inactive_slot_retaining_wal_is_an_alarm(target: Target) -> None:
    seed_slot(target, name="dead_standby", retained=8 * 1024**3, active=False)

    found = run(target, "replication.slot_retaining_wal")

    assert len(found) == 1
    assert found[0].level == "alarm"
    drop = next(
        b for b in snippets(found[0].remediation) if "pg_drop_replication_slot" in b["code"]
    )
    assert "Irreversible" in drop["caution"]


def test_active_slot_retaining_wal_is_only_a_suggestion(target: Target) -> None:
    seed_slot(target, name="lagging_standby", retained=8 * 1024**3, active=True)

    found = run(target, "replication.slot_retaining_wal")

    assert found[0].level == "suggestion"
    assert "pg_drop_replication_slot" not in render_text(found[0].remediation)
