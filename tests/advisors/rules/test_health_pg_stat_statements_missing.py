from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run, seed_settings, setting

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_pg_stat_statements_missing(target: Target) -> None:
    target.server_info = {"pg_stat_statements_present": False}
    target.save(update_fields=["server_info"])

    found = run(target, "health.pg_stat_statements_missing")

    assert len(found) == 1
    assert "CREATE EXTENSION" in render_text(found[0].remediation)


def test_pg_stat_statements_missing_appends_to_existing_preload(target: Target) -> None:
    target.server_info = {"pg_stat_statements_present": False}
    target.save(update_fields=["server_info"])
    seed_settings(target, [setting("shared_preload_libraries", "timescaledb")])

    found = run(target, "health.pg_stat_statements_missing")

    text = render_text(found[0].remediation)
    assert "shared_preload_libraries = 'timescaledb', 'pg_stat_statements';" in text
    assert "= 'pg_stat_statements'" not in text


def _preload_statement(target: Target, current: str) -> str:
    """Evaluate preload advice with statement statistics explicitly absent."""
    target.server_info = {"pg_stat_statements_present": False}
    target.save(update_fields=["server_info"])
    seed_settings(target, [setting("shared_preload_libraries", current)])
    found = run(target, "health.pg_stat_statements_missing")
    return next(
        line
        for line in render_text(found[0].remediation).splitlines()
        if "ALTER SYSTEM SET shared_preload_libraries" in line
    ).strip()


@pytest.mark.parametrize(
    ("current", "expected"),
    [
        ("timescaledb,auto_explain", "'timescaledb', 'auto_explain', 'pg_stat_statements'"),
        ("  timescaledb ,  auto_explain ", "'timescaledb', 'auto_explain', 'pg_stat_statements'"),
        ('"$libdir/cron", timescaledb', "'$libdir/cron', 'timescaledb', 'pg_stat_statements'"),
        ("o'lib", "'o''lib', 'pg_stat_statements'"),
        ('"vendor,metrics",auto_explain', "'vendor,metrics', 'auto_explain', 'pg_stat_statements'"),
        ('"odd""name", auto_explain', "'odd\"name', 'auto_explain', 'pg_stat_statements'"),
    ],
)
def test_pg_stat_statements_preload_lists_each_library_separately(
    target: Target, current: str, expected: str
) -> None:
    assert _preload_statement(target, current) == (
        f"ALTER SYSTEM SET shared_preload_libraries = {expected};"
    )


@pytest.mark.parametrize(
    "current",
    ['"vendor,metrics, auto_explain', 'auto_explain, "unterminated', "timescaledb,,auto_explain"],
)
def test_pg_stat_statements_unparseable_preload_falls_back_to_manual_steps(
    target: Target, current: str
) -> None:
    target.server_info = {"pg_stat_statements_present": False}
    target.save(update_fields=["server_info"])
    seed_settings(target, [setting("shared_preload_libraries", current)])

    text = render_text(run(target, "health.pg_stat_statements_missing")[0].remediation)

    assert "SHOW shared_preload_libraries;" in text
    assert "'<library 1>', '<library 2>', 'pg_stat_statements'" in text
    assert "vendor" not in text
    assert "unterminated" not in text


def test_parse_preload_list_matches_postgres_splitting() -> None:
    from apps.advisors.rules.health import _parse_preload_list

    assert _parse_preload_list("") == []
    assert _parse_preload_list('"vendor,metrics",auto_explain') == [
        "vendor,metrics",
        "auto_explain",
    ]
    assert _parse_preload_list('"a""b"') == ['a"b']
    assert _parse_preload_list(' "spaced name" , x ') == ["spaced name", "x"]
    assert _parse_preload_list('"unbalanced') is None
    assert _parse_preload_list('"a" b') is None
    assert _parse_preload_list("a,") is None


def test_pg_stat_statements_unknown_preload_never_shows_a_single_quoted_list(
    target: Target,
) -> None:
    target.server_info = {"pg_stat_statements_present": False}
    target.save(update_fields=["server_info"])

    found = run(target, "health.pg_stat_statements_missing")

    text = render_text(found[0].remediation)
    assert "SHOW shared_preload_libraries;" in text
    assert "'<library 1>', '<library 2>', 'pg_stat_statements'" in text
    assert ",pg_stat_statements'" not in text
    assert "its own quoted value" in text


def test_pg_stat_statements_already_preloaded_only_creates_extension(target: Target) -> None:
    target.server_info = {"pg_stat_statements_present": False}
    target.save(update_fields=["server_info"])
    seed_settings(target, [setting("shared_preload_libraries", "pg_stat_statements")])

    found = run(target, "health.pg_stat_statements_missing")

    text = render_text(found[0].remediation)
    assert "CREATE EXTENSION" in text
    assert "ALTER SYSTEM" not in text
