from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def seed_sizes(
    target: Target,
    *,
    relation: str,
    index_name: str,
    at: dt.datetime,
    index_bytes: int,
    table_bytes: int,
) -> None:
    """Record index and relation sizes at both ends of the comparison window."""
    from tests.seeds import seed_index_size_state, seed_relation_size

    seed_index_size_state(
        target,
        database="app",
        relation=relation,
        index_name=index_name,
        at=at,
        size_bytes=index_bytes,
        is_valid=True,
    )
    seed_relation_size(
        target,
        database="app",
        relation=relation,
        at=at,
        total_bytes=table_bytes,
        heap_bytes=table_bytes,
        toast_bytes=0,
        indexes_bytes=index_bytes,
    )


def test_index_growing_in_step_with_its_table_is_not_bloat(target: Target) -> None:
    """The rule is titled "growing faster than its table" - so it has to check."""
    now = timezone.now()
    seed_sizes(
        target,
        relation="events",
        index_name="idx_events_ts",
        at=now - dt.timedelta(days=6),
        index_bytes=200 * 1024**2,
        table_bytes=2 * 1024**3,
    )
    seed_sizes(
        target,
        relation="events",
        index_name="idx_events_ts",
        at=now,
        index_bytes=400 * 1024**2,
        table_bytes=4 * 1024**3,
    )

    assert run(target, "index.rapid_growth") == []


def test_index_outgrowing_a_flat_table_is_reported(target: Target) -> None:
    now = timezone.now()
    seed_sizes(
        target,
        relation="events",
        index_name="idx_events_ts",
        at=now - dt.timedelta(days=6),
        index_bytes=200 * 1024**2,
        table_bytes=4 * 1024**3,
    )
    seed_sizes(
        target,
        relation="events",
        index_name="idx_events_ts",
        at=now,
        index_bytes=400 * 1024**2,
        table_bytes=4 * 1024**3 + 1024**2,
    )

    found = run(target, "index.rapid_growth")

    assert len(found) == 1
    assert found[0].facts["growth_pct"] == 100.0
    table_growth_pct = found[0].facts["table_growth_pct"]
    assert isinstance(table_growth_pct, (int, float))
    assert table_growth_pct < 1
    assert "REINDEX" in render_text(found[0].remediation)
