from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run, seed_db_sample, seed_settings, setting

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def _seed_spill(target: Target) -> None:
    """Create a change in temporary bytes over the observation window."""
    now = timezone.now()
    seed_db_sample(target, at=now - dt.timedelta(minutes=60), temp_bytes=0, temp_files=0)
    seed_db_sample(target, at=now, temp_bytes=4 * 1024**3, temp_files=40)


def test_temp_file_spill_is_reported(target: Target) -> None:
    _seed_spill(target)
    seed_settings(target, [setting("work_mem", "4096", "kB")])

    found = run(target, "health.temp_file_spill")

    assert len(found) == 1
    assert "SET LOCAL work_mem = '64MB';" in render_text(found[0].remediation)


def test_temp_file_spill_never_suggests_less_work_mem_than_set(target: Target) -> None:
    _seed_spill(target)
    seed_settings(target, [setting("work_mem", "262144", "kB")])

    text = render_text(run(target, "health.temp_file_spill")[0].remediation)

    assert "SET LOCAL work_mem = '512MB';" in text
    assert "'64MB'" not in text


def test_temp_file_spill_without_settings_emits_no_number(target: Target) -> None:
    _seed_spill(target)

    text = render_text(run(target, "health.temp_file_spill")[0].remediation)

    assert "SHOW work_mem;" in text
    assert "SET LOCAL work_mem = '<larger than Step 1>';" in text
    assert "64MB" not in text
