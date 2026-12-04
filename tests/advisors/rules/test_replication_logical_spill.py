from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run, seed_settings, setting

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def _seed_spill(target: Target) -> None:
    """Establish the change in spilled data across two logical slot samples."""
    from apps.collection.models import LogicalDecodingSample

    now = timezone.now()
    for minutes_ago, spilled in ((60, 0), (0, 2 * 1024**3)):
        LogicalDecodingSample.objects.create(
            target=target,
            sampled_at=now - dt.timedelta(minutes=minutes_ago),
            slot_name="cdc",
            spill_count=spilled // 1024**2,
            spill_bytes=spilled,
        )


def test_logical_spill_raises_from_the_default(target: Target) -> None:
    _seed_spill(target)
    seed_settings(target, [setting("logical_decoding_work_mem", "65536", "kB")])

    found = run(target, "replication.logical_spill")

    assert [o.subject for o in found] == ["cdc"]
    assert "logical_decoding_work_mem = '256MB';" in render_text(found[0].remediation)


def test_logical_spill_never_suggests_less_than_set(target: Target) -> None:
    _seed_spill(target)
    seed_settings(target, [setting("logical_decoding_work_mem", "1048576", "kB")])

    text = render_text(run(target, "replication.logical_spill")[0].remediation)

    assert "logical_decoding_work_mem = '2GB';" in text
    assert "256MB" not in text


def test_logical_spill_without_settings_emits_no_number(target: Target) -> None:
    _seed_spill(target)

    text = render_text(run(target, "replication.logical_spill")[0].remediation)

    assert "SHOW logical_decoding_work_mem;" in text
    assert "logical_decoding_work_mem = '<larger than Step 1>';" in text
    assert "256MB" not in text
