from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run, seed_index

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_invalid_index_is_reported(target: Target) -> None:
    seed_index(target, name="idx_broken", at=timezone.now() - dt.timedelta(hours=1), is_valid=False)
    assert run(target, "index.invalid") == []
    seed_index(target, name="idx_broken", is_valid=False)

    found = run(target, "index.invalid")

    assert [o.facts["index_name"] for o in found] == ["idx_broken"]
    assert run(target, "index.unused") == []
    assert "DROP INDEX" not in render_text(found[0].remediation)
    seed_index(target, name="idx_broken", is_valid=True)
    assert run(target, "index.invalid") == []


def test_unknown_build_progress_is_inconclusive(target: Target) -> None:
    from tests.advisors.rules.helpers import ctx_for
    from tests.seeds import seed_index_size_state

    seed_index_size_state(
        target,
        database="app",
        relation="orders",
        index_name="orders_ccnew",
        is_valid=False,
        build_in_progress=None,
    )
    rule, ctx = ctx_for(target, "index.invalid")
    assert not list(rule.evaluate(ctx))
    assert ctx.uncertain_subjects == {"app/public.orders.orders_ccnew"}
