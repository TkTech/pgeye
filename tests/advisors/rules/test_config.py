from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run, seed_settings, setting

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_configuration_advice_matches_postgres_recovery_behavior(target: Target) -> None:
    seed_settings(target, [setting("fsync", "off"), setting("autovacuum", "off")])
    fsync = render_text(run(target, "config.fsync_off")[0].remediation)
    assert "reload" in fsync.lower()
    assert "flush" in fsync.lower()
    vacuum = run(target, "config.autovacuum_off")[0]
    assert "anti-wraparound" in render_text(vacuum.remediation).lower()
    assert "refuses new transactions" not in vacuum.summary


def test_missing_settings_snapshot_is_handled(target: Target) -> None:
    """A target that has not reported settings yet must not raise."""
    for key in (
        "config.autovacuum_off",
        "config.fsync_off",
        "config.shared_buffers_default",
        "config.statement_timeout_unset",
        "config.max_connections_high",
        "connections.saturation",
    ):
        assert run(target, key) == []
