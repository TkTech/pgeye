from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from tests.advisors.rules.helpers import run, seed_db_sample, seed_settings, setting
from tests.seeds import seed_statement_delta

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.mark.parametrize(
    ("key", "name", "bad", "healthy"),
    [
        ("config.full_page_writes_off", "full_page_writes", "off", "on"),
        ("config.log_min_duration_disabled", "log_min_duration_statement", "-1", "0"),
    ],
)
def test_configuration_threshold(
    target: Target, key: str, name: str, bad: str, healthy: str
) -> None:
    seed_settings(target, [setting(name, bad)])
    assert run(target, key)[0].subject == name
    seed_settings(target, [setting(name, healthy)])
    assert run(target, key) == []


def test_io_timing_setting(target: Target) -> None:
    target.server_info = {"track_io_timing": False}
    assert run(target, "health.track_io_timing_off")[0].facts["setting"] == "track_io_timing"
    target.server_info["track_io_timing"] = True
    assert run(target, "health.track_io_timing_off") == []


def test_rollback_ratio_uses_transactions(target: Target) -> None:
    now = timezone.now()
    seed_db_sample(target, at=now - dt.timedelta(minutes=10))
    seed_db_sample(target, at=now, xact_commit=8000, xact_rollback=2000)
    (finding,) = run(target, "health.rollback_ratio")
    assert finding.facts["rollback_pct"] == 20.0


def test_buffer_reads_and_regression_compare_their_declared_windows(target: Target) -> None:
    now = timezone.now()
    seed_statement_delta(
        target, fingerprint=9, at=now - dt.timedelta(hours=2), calls=1000, total_exec_time_ms=10000
    )
    seed_statement_delta(
        target, fingerprint=9, at=now, calls=200, total_exec_time_ms=40000, shared_blks_read=1000000
    )
    (io,) = run(target, "query.io_heavy")
    assert io.facts["blocks_read"] == 1000000
    assert "shared buffers" in io.title
    (regression,) = run(target, "query.regression")
    assert regression.facts["factor"] == 20
