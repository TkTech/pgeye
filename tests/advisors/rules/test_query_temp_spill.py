from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run, seed_settings, setting

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def seed_statement_temp(
    target: Target, *, fingerprint: int = 77, temp_blks: int, calls: int = 500
) -> None:
    """Link statement text to the temporary block counters attributed to its fingerprint."""
    from apps.collection.models import StatementText
    from tests.seeds import seed_statement_delta

    StatementText.objects.create(
        target=target, fingerprint=fingerprint, query_text="SELECT big FROM sorty ORDER BY big"
    )
    seed_statement_delta(
        target,
        fingerprint=fingerprint,
        database="app",
        username="svc",
        calls=calls,
        temp_blks_written=temp_blks,
    )


def test_temp_spill_is_reported_per_statement(target: Target) -> None:
    seed_statement_temp(target, temp_blks=200_000)

    found = run(target, "query.temp_spill")

    assert len(found) == 1
    assert found[0].facts["spilled_bytes"] == 200_000 * 8192
    assert found[0].subject_ref is not None
    assert found[0].subject_ref["type"] == "statement"
    assert "work_mem" in render_text(found[0].remediation)


def test_temp_spill_never_suggests_less_work_mem_than_set(target: Target) -> None:
    seed_statement_temp(target, temp_blks=200_000)
    seed_settings(target, [setting("work_mem", "262144", "kB")])

    text = render_text(run(target, "query.temp_spill")[0].remediation)

    assert "SET LOCAL work_mem = '512MB';" in text
    assert "'64MB'" not in text


def test_temp_spill_session_scoped_work_mem_emits_no_number(target: Target) -> None:
    seed_statement_temp(target, temp_blks=200_000)
    seed_settings(target, [{**setting("work_mem", "4096", "kB"), "source": "user"}])

    text = render_text(run(target, "query.temp_spill")[0].remediation)

    assert "SHOW work_mem;" in text
    assert "'<larger than Step 1>'" in text
    assert "64MB" not in text
    assert "affected role and database" in text


def test_temp_spill_at_max_work_mem_offers_no_snippet(target: Target) -> None:
    seed_statement_temp(target, temp_blks=200_000)
    seed_settings(target, [{**setting("work_mem", "2147483647", "kB"), "max_val": "2147483647"}])

    text = render_text(run(target, "query.temp_spill")[0].remediation)

    assert "work_mem is already at its maximum" in text
    assert "SET LOCAL work_mem" not in text
    assert "SHOW work_mem;" not in text


def test_temp_spill_without_settings_emits_no_number(target: Target) -> None:
    seed_statement_temp(target, temp_blks=200_000)

    text = render_text(run(target, "query.temp_spill")[0].remediation)

    assert "SHOW work_mem;" in text
    assert "'<larger than Step 1>'" in text
    assert "64MB" not in text


def test_small_spill_is_quiet(target: Target) -> None:
    seed_statement_temp(target, temp_blks=1_000)

    assert run(target, "query.temp_spill") == []
