from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.advisors.rules.helpers import run

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_timescale_rules_are_silent_without_the_extension(target: Target) -> None:
    """Evaluate the TimescaleDB rules for a target without the extension."""
    for key in ("timescale.job_failing", "timescale.compression_disabled", "timescale.cagg_stale"):
        assert run(target, key) == []
