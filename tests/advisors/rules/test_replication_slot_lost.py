from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from apps.advisors.remediation import render_text, snippets
from tests.advisors.rules.helpers import run, seed_settings, seed_slot, setting

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_lost_slot_is_reported(target: Target) -> None:
    seed_slot(target, name="gone", retained=0, active=False, wal_status="lost")

    found = run(target, "replication.slot_lost")

    assert [o.subject for o in found] == ["gone"]


def test_lost_slot_drop_carries_a_caution(target: Target) -> None:
    seed_slot(target, name="gone", retained=0, active=False, wal_status="lost")

    blocks = snippets(run(target, "replication.slot_lost")[0].remediation)

    drop = next(b for b in blocks if "pg_drop_replication_slot" in b["code"])
    assert "Irreversible" in drop["caution"]


def test_lost_slot_with_unlimited_keep_size_does_not_touch_it(target: Target) -> None:
    seed_slot(target, name="gone", retained=0, active=False, wal_status="lost")
    seed_settings(target, [setting("max_slot_wal_keep_size", "-1", "MB")])

    text = render_text(run(target, "replication.slot_lost")[0].remediation)

    assert "ALTER SYSTEM SET max_slot_wal_keep_size" not in text
    assert "unlimited" in text


def test_lost_slot_doubles_a_small_keep_size(target: Target) -> None:
    seed_slot(target, name="gone", retained=0, active=False, wal_status="lost")
    seed_settings(target, [setting("max_slot_wal_keep_size", "1024", "MB")])

    blocks = snippets(run(target, "replication.slot_lost")[0].remediation)

    alter = next(b for b in blocks if "max_slot_wal_keep_size" in b["code"])
    assert "max_slot_wal_keep_size = '2GB';" in alter["code"]
    assert "WAL volume" in alter["caution"]


def test_lost_slot_never_suggests_a_smaller_keep_size(target: Target) -> None:
    seed_slot(target, name="gone", retained=0, active=False, wal_status="lost")
    seed_settings(target, [setting("max_slot_wal_keep_size", "131072", "MB")])

    text = render_text(run(target, "replication.slot_lost")[0].remediation)

    assert "max_slot_wal_keep_size = '256GB';" in text
    assert "64GB" not in text


def test_lost_slot_without_settings_emits_no_number(target: Target) -> None:
    seed_slot(target, name="gone", retained=0, active=False, wal_status="lost")

    text = render_text(run(target, "replication.slot_lost")[0].remediation)

    assert "SHOW max_slot_wal_keep_size;" in text
    assert "max_slot_wal_keep_size = '<larger than Step 1>';" in text
    assert "-1" in text
    assert "64GB" not in text
