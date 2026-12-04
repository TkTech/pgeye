from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run, seed_settings, setting

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_shared_buffers_unit_conversion(target: Target) -> None:
    seed_settings(target, [setting("shared_buffers", 16384, unit="8kB")])

    found = run(target, "config.shared_buffers_default")

    assert len(found) == 1
    assert found[0].facts["bytes"] == 128 * 1024**2
    text = render_text(found[0].remediation)
    assert "'4GB'" not in text
    assert "RAM" in text


def test_large_shared_buffers_is_quiet(target: Target) -> None:
    seed_settings(target, [setting("shared_buffers", 524288, unit="8kB")])  # 4GB
    assert run(target, "config.shared_buffers_default") == []
