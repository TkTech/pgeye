from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.advisors.rules.helpers import run, seed_settings

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_autovacuum_off_is_an_alarm(target: Target) -> None:
    seed_settings(target, [{"name": "autovacuum", "value": "off", "unit": "", "vartype": "bool"}])

    found = run(target, "config.autovacuum_off")

    assert len(found) == 1


def test_autovacuum_on_is_quiet(target: Target) -> None:
    seed_settings(target, [{"name": "autovacuum", "value": "on", "unit": "", "vartype": "bool"}])
    assert run(target, "config.autovacuum_off") == []
