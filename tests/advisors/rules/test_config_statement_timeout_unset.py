from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run, seed_settings, setting

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_statement_timeout_unset(target: Target) -> None:
    seed_settings(target, [setting("statement_timeout", 0, unit="ms")])
    (obs,) = run(target, "config.statement_timeout_unset")
    assert "collector session" in obs.title.lower()
    assert all(block["kind"] == "prose" for block in obs.remediation)
    assert "workload" in render_text(obs.remediation).lower()

    seed_settings(target, [setting("statement_timeout", 60000, unit="ms")])
    assert run(target, "config.statement_timeout_unset") == []
