from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from django.utils import timezone
from pydantic import BaseModel

from apps.advisors.rules.base import REGISTRY, RuleContext
from apps.advisors.rules.indexes import CatalogIndex

if TYPE_CHECKING:
    from apps.advisors.rules.base import Observation, Rule
    from apps.collection.models import (
        ActivitySample,
        BackendActivitySample,
        DatabaseSample,
        RelationSchemaSnapshot,
        ReplicationSlotSample,
        ServerSetting,
    )
    from apps.targets.models import Target


def ctx_for(
    target: Target, rule_key: str, *, history_days: int = 30, **param_overrides: object
) -> tuple[Rule, RuleContext[BaseModel]]:
    """Build the registered rule's context with validated parameter overrides."""
    rule = REGISTRY[rule_key]
    return rule, RuleContext(
        target=target,
        organization=target.organization,
        params=rule.params_model(**param_overrides),
        now=timezone.now(),
        history_minutes=history_days * 24 * 60,
    )


def run(
    target: Target, rule_key: str, *, history_days: int = 30, **overrides: object
) -> list[Observation]:
    """Evaluate the rule and consume all yielded observations."""
    rule, ctx = ctx_for(target, rule_key, history_days=history_days, **overrides)
    return list(rule.evaluate(ctx))


def seed_settings(target: Target, entries: list[ServerSetting]) -> None:
    """Install the settings snapshot used by rules for this target."""
    from apps.collection.models import ServerSettingsSnapshot

    ServerSettingsSnapshot.objects.update_or_create(
        target=target,
        defaults={"sampled_at": timezone.now(), "settings": entries},
    )


def setting(name: str, value: float | int | str, unit: str = "") -> ServerSetting:
    return {
        "name": name,
        "value": str(value),
        "unit": unit,
        "vartype": "integer",
        "source": "default",
        "max_val": "2147483647",
    }


def seed_index(
    target: Target,
    *,
    name: str,
    relation: str = "users",
    scans: int = 0,
    size: int = 50 * 1024**2,
    at: dt.datetime | None = None,
    parent_schema: str = "",
    parent_relation: str = "",
    parent_index_name: str = "",
    is_unique: bool = False,
    is_primary: bool = False,
    is_valid: bool = True,
) -> None:
    """Seed index gauges and the usage history needed by history-based rules."""
    from tests.seeds import seed_index_size_state, seed_index_usage_delta, seed_index_usage_history

    at = at or timezone.now()
    parents = (
        parent_schema,
        parent_relation,
        parent_index_name,
    )
    state = seed_index_size_state(
        target,
        database="app",
        relation=relation,
        index_name=name,
        at=at,
        parents=parents,
        size_bytes=size,
        is_unique=is_unique,
        is_primary=is_primary,
        is_valid=is_valid,
    )
    seed_index_usage_history(state.identity, at)
    if scans:
        seed_index_usage_delta(
            target,
            database="app",
            relation=relation,
            index_name=name,
            at=at,
            parents=parents,
            idx_scan=scans,
        )


def index_def(
    name: str,
    keys: list[str],
    *,
    include: list[str] | tuple[str, ...] = (),
    relation: str = "orders",
    legacy: bool = False,
    method: str = "btree",
    is_valid: bool = True,
    is_primary: bool = False,
    is_unique: bool = False,
    is_exclusion: bool = False,
    definition: str | None = None,
) -> CatalogIndex:
    """A stored schema-snapshot index; "" in ``keys`` is an expression key.

    ``legacy`` drops the fields snapshots lacked before key structure was collected.
    """
    key_sql = ", ".join(k or "lower(email)" for k in keys)
    include_sql = f" INCLUDE ({', '.join(include)})" if include else ""
    kind = "UNIQUE INDEX" if is_unique else "INDEX"
    index: CatalogIndex = {
        "index_name": name,
        "definition": definition
        or f"CREATE {kind} {name} ON public.{relation} USING btree ({key_sql})" + include_sql,
        "is_unique": is_unique,
        "is_primary": is_primary,
        "is_valid": is_valid,
        "method": method,
        "columns": [k for k in keys if k] + list(include),
        "key_columns": list(keys),
        "is_exclusion": is_exclusion,
    }
    if legacy:
        del index["key_columns"], index["is_exclusion"]
    else:
        index["is_immediate"] = True
    return index


def seed_schema(
    target: Target,
    *,
    relation: str = "users",
    indexes: list[CatalogIndex] | None = None,
    live: bool = True,
    **kwargs: object,
) -> tuple[RelationSchemaSnapshot, bool]:
    """Optionally create live table state alongside the schema snapshot."""
    from apps.collection.models import RelationSchemaSnapshot
    from tests.seeds import seed_table_state

    if live:
        seed_table_state(target, database="app", relation=relation)
    return RelationSchemaSnapshot.objects.update_or_create(
        target=target,
        database="app",
        schema="public",
        relation=relation,
        defaults={
            "sampled_at": timezone.now(),
            "indexes": indexes or [],
            "foreign_keys_truncated": 0,
            "frozen_xid_age": kwargs.get("frozen_xid_age", 0),
            "autovacuum_enabled": kwargs.get("autovacuum_enabled", True),
            "autovacuum_freeze_max_age": kwargs.get("autovacuum_freeze_max_age"),
        },
    )


def seed_activity(
    target: Target,
    *,
    active: int = 0,
    idle: int = 0,
    idle_in_tx: int = 0,
    waiting: int = 0,
    at: dt.datetime | None = None,
    wait_events: list[dict[str, str | int]] | None = None,
) -> ActivitySample:
    """Record an activity sample with optional wait events."""
    from apps.collection.models import ActivitySample

    extra = {} if wait_events is None else {"wait_events": wait_events}
    return ActivitySample.objects.create(
        target=target,
        sampled_at=at or timezone.now(),
        backends_active=active,
        backends_idle=idle,
        backends_idle_in_transaction=idle_in_tx,
        backends_waiting=waiting,
        **extra,
    )


def seed_backend(
    target: Target,
    *,
    pid: int,
    at: dt.datetime | None = None,
    state: str = "",
    backend_type: str = "client backend",
    username: str = "app",
    application_name: str = "",
    wait_event_type: str = "",
    wait_event: str = "",
    blocking: list[int] | None = None,
    state_change: dt.datetime | None = None,
    backend_start: dt.datetime | None = None,
    xact_start: dt.datetime | None = None,
    query_start: dt.datetime | None = None,
) -> BackendActivitySample:
    from apps.collection.models import BackendActivitySample

    return BackendActivitySample.objects.create(
        target=target,
        sampled_at=at or timezone.now(),
        pid=pid,
        database="app",
        username=username,
        application_name=application_name,
        backend_type=backend_type,
        state=state,
        wait_event_type=wait_event_type,
        wait_event=wait_event,
        blocking_pids=blocking or [],
        state_change=state_change,
        backend_start=backend_start,
        xact_start=xact_start,
        query_start=query_start,
    )


def seed_db_sample(target: Target, *, at: dt.datetime, **counters: object) -> DatabaseSample:
    """Seed database counters with defaults for the unused metrics."""
    from apps.collection.models import DatabaseSample

    defaults = {
        "xact_commit": 0,
        "xact_rollback": 0,
        "blks_read": 0,
        "blks_hit": 0,
        "deadlocks": 0,
        "temp_files": 0,
        "temp_bytes": 0,
    }
    return DatabaseSample.objects.create(
        target=target, sampled_at=at, database="app", **{**defaults, **counters}
    )


def seed_slot(
    target: Target, *, name: str, retained: int, active: bool = True, wal_status: str = "reserved"
) -> ReplicationSlotSample:
    from apps.collection.models import ReplicationSlotSample

    return ReplicationSlotSample.objects.create(
        target=target,
        sampled_at=timezone.now(),
        slot_name=name,
        slot_type="physical",
        database="app",
        active=active,
        wal_status=wal_status,
        retained_wal_bytes=retained,
        safe_wal_size_bytes=0,
    )


def seed_walsender(
    target: Target,
    *,
    pid: int,
    name: str,
    state: str = "streaming",
    sync_state: str = "async",
    at: dt.datetime | None = None,
    logical: bool = False,
) -> None:
    from apps.collection.models import ReplicationSample

    ReplicationSample.objects.create(
        target=target,
        sampled_at=at or timezone.now(),
        pid=pid,
        application_name=name,
        state=state,
        sync_state=sync_state,
        logical_sender=logical,
    )


def seed_dead(target: Target, *, minutes_ago: int, dead: int, relation: str = "orders") -> None:
    from tests.seeds import seed_table_state

    seed_table_state(
        target,
        database="app",
        relation=relation,
        at=timezone.now() - dt.timedelta(minutes=minutes_ago),
        n_dead_tup=dead,
    )


def _seed_dead_series(
    target: Target, start: int, end: int, *, points: int = 12, span_minutes: int = 23 * 60
) -> None:
    """Distribute dead tuple samples across the requested lookback interval."""
    step = span_minutes // (points - 1)
    for i in range(points):
        frac = i / (points - 1)
        seed_dead(
            target,
            minutes_ago=span_minutes - i * step,
            dead=int(start + (end - start) * frac),
        )


def seed_vacuum_run(
    target: Target, *, pid: int = 555, hours: int, last_minutes_ago: int = 1, index_passes: int = 0
) -> None:
    """Record progress samples that identify a single vacuum run."""
    from apps.collection.models import VacuumProgressSample

    now = timezone.now()
    backend_start = now - dt.timedelta(hours=hours + 1)
    for minutes_ago in (hours * 60, hours * 30, last_minutes_ago):
        VacuumProgressSample.objects.create(
            target=target,
            sampled_at=now - dt.timedelta(minutes=minutes_ago),
            pid=pid,
            backend_start=backend_start,
            database="app",
            schema="public",
            relation="events",
            phase="vacuuming indexes",
            heap_blks_total=1_000_000,
            heap_blks_scanned=400_000,
            index_vacuum_count=index_passes,
        )
