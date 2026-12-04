from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.rules._helpers import SettingsMap
from apps.collection.models import ServerSetting
from tests.advisors.rules.helpers import ctx_for, seed_db_sample

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_counter_totals_ignores_a_regressed_counter(target: Target) -> None:
    """Direct check on the shared helper, independent of any one rule."""
    from apps.advisors.rules._helpers import counter_totals
    from apps.advisors.rules.health import DeadlocksTotals

    now = timezone.now()
    stamp = now - dt.timedelta(days=1)
    for minutes, value in ((50, 100), (40, 110), (30, 0), (20, 5)):
        seed_db_sample(
            target, at=now - dt.timedelta(minutes=minutes), stats_reset=stamp, deadlocks=value
        )

    _, ctx = ctx_for(target, "health.deadlocks")
    rows = counter_totals(
        ctx,
        "collection_databasesample",
        group_by=["database"],
        row=DeadlocksTotals,
        counters=[("deadlocks", "bigint")],
        window_minutes=60,
        reset_counter="deadlocks",
    )

    assert rows[0]["deadlocks"] == 15


def test_comment_safe_strips_control_chars_from_snippets() -> None:
    """A database name reaches a copy-paste snippet inside a SQL line comment; a
    newline must not survive to break the rest of the snippet out as SQL."""
    from apps.advisors.rules.queries import _comment_safe

    assert _comment_safe("app_db") == "app_db"
    assert _comment_safe("evil\nDROP TABLE t") == "evilDROP TABLE t"
    assert "\n" not in _comment_safe("a\r\nb")


def _smap(*entries: ServerSetting) -> SettingsMap:
    return {e["name"]: e for e in entries}


@pytest.mark.parametrize(
    ("value", "unit", "floor", "expected"),
    [
        ("4096", "kB", "64MB", "'64MB'"),
        ("65536", "kB", "64MB", "'128MB'"),
        ("1572864", "kB", "64MB", "'3GB'"),
        ("1024", "MB", "64GB", "'64GB'"),
        ("131072", "MB", "64GB", "'256GB'"),
        ("16384", "8kB", "64MB", "'256MB'"),
        ("5000", "", 10_000, "10000"),
        ("20000", "", 10_000, "40000"),
        ("1024", "MB", None, "'2GB'"),
    ],
)
def test_raised_setting_never_lowers_the_current_value(
    value: str, unit: str, floor: int | str | None, expected: str
) -> None:
    from apps.advisors.rules._helpers import raised_setting
    from tests.advisors.rules.helpers import setting

    assert raised_setting(_smap(setting("x", value, unit)), "x", floor).literal == expected


@pytest.mark.parametrize(
    ("value", "unit", "maximum", "floor", "expected"),
    [
        ("1500000", "kB", "2097152", "64MB", "'2GB'"),
        ("6000", "", "10000", 1000, "10000"),
        ("4096", "kB", "32768", "64MB", "'32MB'"),
        ("65536", "kB", "2147483647", "64MB", "'128MB'"),
    ],
)
def test_raised_setting_is_bounded_by_max_val(
    value: str, unit: str, maximum: str, floor: int | str, expected: str
) -> None:
    from apps.advisors.rules._helpers import raised_setting
    from tests.advisors.rules.helpers import setting

    entry: ServerSetting = {**setting("x", value, unit), "max_val": maximum}
    raised = raised_setting(_smap(entry), "x", floor)
    assert raised.literal == expected
    assert not raised.at_maximum


@pytest.mark.parametrize(
    ("value", "unit", "floor"), [("2097152", "kB", "64MB"), ("10000", "", 100)]
)
def test_raised_setting_at_max_val_is_at_the_ceiling(
    value: str, unit: str, floor: int | str
) -> None:
    """Request a setting increase when its reported value already equals the maximum."""
    from apps.advisors.remediation import render_text
    from apps.advisors.rules._helpers import raised_setting, raised_setting_steps
    from tests.advisors.rules.helpers import setting

    maximum = value
    smap = _smap({**setting("x", value, unit), "max_val": maximum})
    raised = raised_setting(smap, "x", floor)
    assert raised.literal is None
    assert raised.at_maximum

    text = render_text(
        raised_setting_steps(
            smap, "x", floor, "SET x = {value};", at_maximum_note="Reduce the work instead."
        )
    )
    assert "already at its maximum" in text
    assert "Reduce the work instead." in text
    assert "SET x" not in text
    assert "SHOW x;" not in text


@pytest.mark.parametrize("maximum", [None, "", "unknown"])
def test_legacy_work_mem_without_a_known_bound_has_no_numeric_advice(maximum: str | None) -> None:
    """Exercise memory guidance with a legacy sample that omits the upper bound."""
    from apps.advisors.rules._helpers import raised_setting
    from tests.advisors.rules.helpers import setting

    entry = setting("work_mem", "1073741824", "kB")
    del entry["max_val"]
    if maximum is not None:
        entry["max_val"] = maximum
    assert raised_setting(_smap(entry), "work_mem", "64MB").literal is None


@pytest.mark.parametrize("source", ["user", "database", "database user", "session", "client"])
def test_raised_setting_treats_a_session_scoped_value_as_unknown(source: str) -> None:
    """Request cluster-level advice from a value observed only in a session."""
    from apps.advisors.remediation import render_text
    from apps.advisors.rules._helpers import raised_setting, raised_setting_steps
    from tests.advisors.rules.helpers import setting

    smap = _smap({**setting("work_mem", "4096", "kB"), "source": source})
    raised = raised_setting(smap, "work_mem", "64MB")
    assert raised.literal is None
    assert raised.session_scoped

    text = render_text(raised_setting_steps(smap, "work_mem", "64MB", "SET work_mem = {value};"))
    assert "SHOW work_mem;" in text
    assert "'<larger than Step 1>'" in text
    assert "affected role and database" in text
    assert "64MB" not in text


@pytest.mark.parametrize("source", ["", "default", "configuration file", "global", "override"])
def test_raised_setting_trusts_a_cluster_wide_value(source: str) -> None:
    from apps.advisors.rules._helpers import raised_setting
    from tests.advisors.rules.helpers import setting

    smap = _smap({**setting("work_mem", "4096", "kB"), "source": source})
    assert raised_setting(smap, "work_mem", "64MB").literal == "'64MB'"


@pytest.mark.parametrize(
    ("entries", "floor"),
    [
        ((), "64MB"),
        ((("x", "-1", "MB"),), "64GB"),
        ((("x", "4096", ""),), "64MB"),
        ((("x", "4096", "kB"),), 10_000),
        ((("x", "0", "MB"),), None),
        ((("x", "4096", ""),), None),
    ],
)
def test_raised_setting_is_unknown_when_the_current_value_is_unusable(
    entries: SettingsMap, floor: int | str | None
) -> None:
    from apps.advisors.rules._helpers import RaisedSetting, raised_setting
    from tests.advisors.rules.helpers import setting

    smap = _smap(*(setting(*e) for e in entries))
    assert raised_setting(smap, "x", floor) == RaisedSetting()


def test_raised_setting_steps_falls_back_to_show_and_a_placeholder() -> None:
    from apps.advisors.remediation import render_text
    from apps.advisors.rules._helpers import raised_setting_steps

    text = render_text(raised_setting_steps({}, "work_mem", "64MB", "SET work_mem = {value};"))

    assert "SHOW work_mem;" in text
    assert "SET work_mem = '<larger than Step 1>';" in text
    assert "64MB" not in text
