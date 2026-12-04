from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.advisors.rules.helpers import run
from tests.seeds import seed_relation_size

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_toast_heavy_rolls_chunks_into_the_parent(target: Target) -> None:
    """Attribute TOAST bytes from chunks to the user-visible relation."""
    for i, (toast, total) in enumerate([(900 * 1024**2, 1024**3), (800 * 1024**2, 900 * 1024**2)]):
        seed_relation_size(
            target,
            database="app",
            schema="_timescaledb_internal",
            relation=f"_hyper_9_{i}_chunk",
            parents=("public", "events"),
            total_bytes=total,
            toast_bytes=toast,
            heap_bytes=total - toast,
        )

    found = run(target, "storage.toast_heavy")

    assert [o.subject for o in found] == ["app/public.events"]
    toast_share_pct = found[0].facts["toast_share_pct"]
    assert isinstance(toast_share_pct, (int, float))
    assert toast_share_pct > 80


def test_toast_heavy_ignores_orphan_internal_relations(target: Target) -> None:
    seed_relation_size(
        target,
        database="app",
        schema="_timescaledb_internal",
        relation="compress_hyper_2_7_chunk",
        total_bytes=2 * 1024**3,
        toast_bytes=1900 * 1024**2,
        heap_bytes=100 * 1024**2,
    )

    assert run(target, "storage.toast_heavy") == []


def test_toast_heavy_skips_compressed_hypertable_above_both_thresholds(target: Target) -> None:
    from django.utils import timezone

    from apps.collection.models import HypertableSnapshot

    seed_relation_size(
        target,
        database="app",
        schema="public",
        relation="archive",
        total_bytes=2 * 1024**3,
        toast_bytes=1900 * 1024**2,
        heap_bytes=100 * 1024**2,
    )
    assert run(target, "storage.toast_heavy")
    HypertableSnapshot.objects.create(
        target=target,
        database="app",
        schema="public",
        hypertable="archive",
        sampled_at=timezone.now(),
        num_chunks=10,
        num_compressed_chunks=8,
    )
    assert run(target, "storage.toast_heavy") == []
