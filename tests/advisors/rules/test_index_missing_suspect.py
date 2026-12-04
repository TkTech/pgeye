from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from tests.advisors.rules.helpers import run
from tests.seeds import seed_table_activity, seed_table_state

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_missing_index_suspect_fires_for_a_public_table(target: Target) -> None:
    seed_table_state(
        target, database="app", schema="public", relation="orders", n_live_tup=1_000_000
    )
    seed_table_activity(
        target,
        database="app",
        schema="public",
        relation="orders",
        at=timezone.now() - dt.timedelta(minutes=30),
        seq_scan=1_200_000,
    )

    found = run(target, "index.missing_suspect")

    assert [o.facts["relation"] for o in found] == ["orders"]


def test_missing_index_suspect_skips_timescale_chunks(target: Target) -> None:
    seed_table_state(
        target,
        database="app",
        schema="_timescaledb_internal",
        relation="_hyper_1_1_chunk",
        n_live_tup=1_000_000,
    )
    seed_table_activity(
        target,
        database="app",
        schema="_timescaledb_internal",
        relation="_hyper_1_1_chunk",
        at=timezone.now() - dt.timedelta(minutes=30),
        seq_scan=1_200_000,
    )

    assert run(target, "index.missing_suspect") == []
