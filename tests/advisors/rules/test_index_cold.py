from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import render_text
from tests.advisors.rules.helpers import run

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def seed_index_blocks(
    target: Target,
    *,
    name: str,
    relation: str = "users",
    scans: int,
    hit: int,
    read: int,
    size: int,
    parent_schema: str = "",
    parent_relation: str = "",
    parent_index_name: str = "",
) -> None:
    """An index with cache behaviour: one delta row carries the whole
    window's increments - the ingest pipeline already did the diffing."""
    from tests.seeds import seed_index_size_state, seed_index_usage_delta

    parents = (
        parent_schema,
        parent_relation,
        parent_index_name,
    )
    seed_index_size_state(
        target,
        database="app",
        relation=relation,
        index_name=name,
        parents=parents,
        size_bytes=size,
        is_valid=True,
    )
    seed_index_usage_delta(
        target,
        database="app",
        relation=relation,
        index_name=name,
        parents=parents,
        idx_scan=scans,
        idx_blks_hit=hit,
        idx_blks_read=read,
    )


def test_cold_index_is_reported(target: Target) -> None:
    seed_index_blocks(
        target, name="idx_events_ts", scans=5000, hit=200_000, read=800_000, size=500 * 1024**2
    )

    found = run(target, "index.cold")

    assert [o.facts["index_name"] for o in found] == ["idx_events_ts"]
    assert found[0].facts["cache_hit_ratio"] == 0.2


def test_cold_index_never_recommends_a_drop(target: Target) -> None:
    seed_index_blocks(
        target, name="idx_events_ts", scans=5000, hit=200_000, read=800_000, size=500 * 1024**2
    )

    text = render_text(run(target, "index.cold")[0].remediation)

    assert "DROP INDEX" not in text
    assert "REINDEX INDEX CONCURRENTLY" in text


def test_well_cached_index_is_not_cold(target: Target) -> None:
    seed_index_blocks(
        target, name="idx_warm", scans=5000, hit=990_000, read=10_000, size=500 * 1024**2
    )
    assert run(target, "index.cold") == []


def test_unscanned_index_is_not_cold(target: Target) -> None:
    seed_index_blocks(target, name="idx_dead", scans=0, hit=0, read=900_000, size=500 * 1024**2)
    assert run(target, "index.cold") == []


def test_small_index_is_not_cold(target: Target) -> None:
    seed_index_blocks(target, name="idx_tiny", scans=5000, hit=1, read=900_000, size=1024**2)
    assert run(target, "index.cold") == []


def test_low_volume_miss_is_not_cold(target: Target) -> None:
    seed_index_blocks(target, name="idx_quiet", scans=3, hit=0, read=12, size=500 * 1024**2)
    assert run(target, "index.cold") == []


def test_cold_index_rolls_partition_leaves_into_the_parent(target: Target) -> None:
    """Attribute partition activity to the parent when evaluating a cold index."""
    seed_index_blocks(
        target, name="events_ts_idx", relation="events", scans=0, hit=0, read=0, size=0
    )
    for part in ("events_a", "events_b"):
        seed_index_blocks(
            target,
            name=f"{part}_ts_idx",
            relation=part,
            scans=3000,
            hit=100_000,
            read=400_000,
            size=300 * 1024**2,
            parent_schema="public",
            parent_relation="events",
            parent_index_name="events_ts_idx",
        )

    found = run(target, "index.cold")

    assert [o.facts["index_name"] for o in found] == ["events_ts_idx"]
    assert found[0].facts["idx_blks_read"] == 800_000
    assert found[0].facts["size_bytes"] == 600 * 1024**2


def test_cold_index_bytes_follow_the_servers_block_size(target: Target) -> None:
    from apps.collection.models import ServerSettingsSnapshot

    ServerSettingsSnapshot.objects.create(
        target=target,
        sampled_at=timezone.now(),
        settings=[{"name": "block_size", "value": "16384"}],
    )
    seed_index_blocks(
        target, name="idx_events_ts", scans=5000, hit=200_000, read=800_000, size=500 * 1024**2
    )

    found = run(target, "index.cold")

    assert found[0].facts["bytes_read_estimate"] == 800_000 * 16384
