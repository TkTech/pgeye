from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def seed_updates(target: Target, *, upd: int, hot: int, relation: str = "accounts") -> None:
    """Seed observed updates and their HOT subset."""
    from tests.seeds import seed_table_activity

    seed_table_activity(
        target,
        database="app",
        relation=relation,
        n_tup_upd=upd,
        n_tup_hot_upd=hot,
    )


def test_low_hot_ratio_is_reported(target: Target) -> None:
    seed_updates(target, upd=500_000, hot=10_000)

    found = run(target, "storage.low_hot_ratio")

    assert len(found) == 1
    assert found[0].facts["hot_pct"] == 2.0
    assert "fillfactor" in render_text(found[0].remediation)


def test_low_hot_ratio_inspects_existing_fillfactor(target: Target) -> None:
    from django.db import connection, transaction

    seed_updates(target, upd=500_000, hot=10_000, relation="hot_advice_test")
    advice = run(target, "storage.low_hot_ratio")[0].remediation
    (code,) = [block["code"] for block in advice if block["kind"] == "snippet"]
    assert code.startswith("SELECT")
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute("CREATE TABLE hot_advice_test (id integer) WITH (fillfactor=80)")
        cur.execute(code)
        assert "80" in str(cur.fetchone())
        transaction.set_rollback(True)


def test_healthy_hot_ratio_is_quiet(target: Target) -> None:
    seed_updates(target, upd=500_000, hot=400_000)

    assert run(target, "storage.low_hot_ratio") == []


def test_low_volume_table_is_quiet(target: Target) -> None:
    seed_updates(target, upd=5_000, hot=0)

    assert run(target, "storage.low_hot_ratio") == []
