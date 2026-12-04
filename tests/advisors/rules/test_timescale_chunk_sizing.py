from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def seed_hypertable(
    target: Target, *, chunks: int, span_days: int, total: int = 10 * 1024**3, name: str = "metrics"
) -> None:
    """Seed hypertable size and chunk count at the same observation time."""
    from apps.collection.models import HypertableSnapshot

    now = timezone.now()
    newest = int(now.timestamp() * 1_000_000)
    HypertableSnapshot.objects.create(
        target=target,
        sampled_at=now,
        database="app",
        schema="public",
        hypertable=name,
        num_chunks=chunks,
        total_bytes=total,
        oldest_chunk_start_unix_micros=newest - span_days * 86_400_000_000,
        newest_chunk_end_unix_micros=newest,
    )


def test_too_many_chunks_is_reported(target: Target) -> None:
    seed_hypertable(target, chunks=5000, span_days=30)

    found = run(target, "timescale.chunk_sizing")

    assert len(found) == 1
    assert found[0].facts["num_chunks"] == 5000
    assert "timescaledb_information.dimensions" in render_text(found[0].remediation)


def test_giant_chunk_is_reported(target: Target) -> None:
    seed_hypertable(target, chunks=1, span_days=200)

    found = run(target, "timescale.chunk_sizing")

    assert len(found) == 1
    assert "200 days" in found[0].title


def test_sane_chunking_is_quiet(target: Target) -> None:
    seed_hypertable(target, chunks=50, span_days=30)

    assert run(target, "timescale.chunk_sizing") == []


def test_small_giant_chunk_is_quiet(target: Target) -> None:
    seed_hypertable(target, chunks=1, span_days=200, total=100 * 1024**2)

    assert run(target, "timescale.chunk_sizing") == []
