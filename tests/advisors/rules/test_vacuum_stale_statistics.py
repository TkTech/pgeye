from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.advisors.rules.helpers import run, seed_schema, seed_settings, setting

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_stale_statistics_scales_with_table_size(target: Target) -> None:
    """A large table's real autoanalyze trigger dwarfs the flat floor."""
    from tests.seeds import seed_table_state

    seed_table_state(
        target,
        database="app",
        relation="big",
        n_mod_since_analyze=200_000,
        n_live_tup=1_000_000_000,
    )
    seed_table_state(
        target, database="app", relation="small", n_mod_since_analyze=60_000, n_live_tup=1_000
    )

    seed_settings(
        target,
        [
            setting("autovacuum_analyze_threshold", 50),
            setting("autovacuum_analyze_scale_factor", 0.1),
        ],
    )
    for rel in ("small", "big"):
        seed_schema(target, relation=rel, live=False)
    found = {o.facts["relation"] for o in run(target, "vacuum.stale_statistics")}

    assert found == {"small"}
