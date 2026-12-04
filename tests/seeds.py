from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from datetime import datetime

    from apps.collection.models import (
        IndexIdentity,
        IndexSizeState,
        IndexUsageCursor,
        IndexUsageDelta,
        IoDelta,
        IoIdentity,
        RelationIdentity,
        RelationSizeState,
        StatementDelta,
        StatementIdentity,
        TableActivityDelta,
        TableIoDelta,
        TableStateSample,
    )
    from apps.targets.models import Target


def seed_relation_identity(
    target: Target,
    *,
    relation: str,
    schema: str = "public",
    database: str = "pgeye",
    parents: tuple[str, str] = ("", ""),
) -> RelationIdentity:
    """Reuse the relation identity so state and delta samples refer to the same object."""
    from apps.collection.models import RelationIdentity

    ident, _ = RelationIdentity.objects.get_or_create(
        target=target,
        database=database,
        schema=schema,
        relation=relation,
        defaults={"parent_schema": parents[0], "parent_relation": parents[1]},
    )
    return ident


def seed_index_identity(
    target: Target,
    *,
    relation: str,
    index_name: str,
    schema: str = "public",
    database: str = "pgeye",
    parents: tuple[str, str, str] = ("", "", ""),
) -> IndexIdentity:
    """Reuse the index identity with its relation and parent index coordinates."""
    from apps.collection.models import IndexIdentity

    ident, _ = IndexIdentity.objects.get_or_create(
        target=target,
        database=database,
        schema=schema,
        relation=relation,
        index_name=index_name,
        defaults={
            "parent_schema": parents[0],
            "parent_relation": parents[1],
            "parent_index_name": parents[2],
        },
    )
    return ident


def seed_table_state(
    target: Target,
    *,
    relation: str,
    at: datetime | None = None,
    parents: tuple[str, str] = ("", ""),
    schema: str = "public",
    database: str = "pgeye",
    **kwargs: object,
) -> TableStateSample:
    """Create a gauge sample for the relation and its optional partition parent."""
    from django.utils import timezone

    from apps.collection.models import TableStateSample

    ident = seed_relation_identity(
        target,
        relation=relation,
        schema=schema,
        database=database,
        parents=parents,
    )
    return TableStateSample.objects.create(
        target=target, identity=ident, sampled_at=at or timezone.now(), **kwargs
    )


def seed_table_activity(
    target: Target,
    *,
    relation: str,
    at: datetime | None = None,
    parents: tuple[str, str] = ("", ""),
    schema: str = "public",
    database: str = "pgeye",
    **kwargs: object,
) -> TableActivityDelta:
    """Create a table activity increment against the shared relation identity."""
    from django.utils import timezone

    from apps.collection.models import TableActivityDelta

    ident = seed_relation_identity(
        target,
        relation=relation,
        schema=schema,
        database=database,
        parents=parents,
    )
    return TableActivityDelta.objects.create(
        target=target, identity=ident, sampled_at=at or timezone.now(), **kwargs
    )


def seed_table_io_delta(
    target: Target,
    *,
    relation: str,
    at: datetime | None = None,
    parents: tuple[str, str] = ("", ""),
    schema: str = "public",
    database: str = "pgeye",
    **kwargs: object,
) -> TableIoDelta:
    """Store a table I/O increment using the same identity as its size samples."""
    from django.utils import timezone

    from apps.collection.models import TableIoDelta

    ident = seed_relation_identity(
        target,
        relation=relation,
        schema=schema,
        database=database,
        parents=parents,
    )
    return TableIoDelta.objects.create(
        target=target, identity=ident, sampled_at=at or timezone.now(), **kwargs
    )


def seed_relation_size(
    target: Target,
    *,
    relation: str,
    at: datetime | None = None,
    parents: tuple[str, str] = ("", ""),
    schema: str = "public",
    database: str = "pgeye",
    **kwargs: object,
) -> RelationSizeState:
    """Record the relation's size at the requested instant."""
    from django.utils import timezone

    from apps.collection.models import RelationSizeState

    ident = seed_relation_identity(
        target,
        relation=relation,
        schema=schema,
        database=database,
        parents=parents,
    )
    return RelationSizeState.objects.create(
        target=target, identity=ident, sampled_at=at or timezone.now(), **kwargs
    )


def seed_index_size_state(
    target: Target,
    *,
    relation: str,
    index_name: str,
    at: datetime | None = None,
    parents: tuple[str, str, str] = ("", "", ""),
    schema: str = "public",
    database: str = "pgeye",
    **kwargs: object,
) -> IndexSizeState:
    """Record index size and validity against a stable index identity."""
    from django.utils import timezone

    from apps.collection.models import IndexSizeState

    ident = seed_index_identity(
        target,
        relation=relation,
        index_name=index_name,
        schema=schema,
        database=database,
        parents=parents,
    )
    kwargs.setdefault("build_in_progress", False)
    return IndexSizeState.objects.create(
        target=target, identity=ident, sampled_at=at or timezone.now(), **kwargs
    )


def seed_index_usage_history(
    identity: IndexIdentity, at: datetime
) -> tuple[IndexUsageCursor, bool]:
    """Set the cursor's observation window far enough back to exercise history-based rules."""
    import datetime as dt

    from apps.collection.models import IndexUsageCursor

    return IndexUsageCursor.objects.update_or_create(
        identity=identity,
        defaults={"observed_since": at - dt.timedelta(days=30), "last_sampled_at": at},
    )


def seed_index_usage_delta(
    target: Target,
    *,
    relation: str,
    index_name: str,
    at: datetime | None = None,
    parents: tuple[str, str, str] = ("", "", ""),
    schema: str = "public",
    database: str = "pgeye",
    **kwargs: object,
) -> IndexUsageDelta:
    """Store index activity with the parent identity used by rollups."""
    from django.utils import timezone

    from apps.collection.models import IndexUsageDelta

    ident = seed_index_identity(
        target,
        relation=relation,
        index_name=index_name,
        schema=schema,
        database=database,
        parents=parents,
    )
    return IndexUsageDelta.objects.create(
        target=target, identity=ident, sampled_at=at or timezone.now(), **kwargs
    )


def seed_statement_identity(
    target: Target, *, fingerprint: int, database: str = "pgeye", username: str = "app"
) -> StatementIdentity:
    """Reuse the identity for the statement, database and user."""
    from apps.collection.models import StatementIdentity

    ident, _ = StatementIdentity.objects.get_or_create(
        target=target, fingerprint=fingerprint, database=database, username=username
    )
    return ident


def seed_statement_delta(
    target: Target,
    *,
    fingerprint: int,
    at: datetime | None = None,
    database: str = "pgeye",
    username: str = "app",
    **kwargs: object,
) -> StatementDelta:
    """Attach a statement increment to its canonical identity."""
    from django.utils import timezone

    from apps.collection.models import StatementDelta

    ident = seed_statement_identity(
        target,
        fingerprint=fingerprint,
        database=database,
        username=username,
    )
    return StatementDelta.objects.create(
        target=target, identity=ident, sampled_at=at or timezone.now(), **kwargs
    )


def seed_io_identity(
    target: Target,
    *,
    backend_type: str = "client backend",
    object: str = "relation",
    context: str = "normal",
) -> IoIdentity:
    """Reuse the PostgreSQL I/O identity for the same backend, object and context."""
    from apps.collection.models import IoIdentity

    ident, _ = IoIdentity.objects.get_or_create(
        target=target, backend_type=backend_type, object=object, context=context
    )
    return ident


def seed_io_delta(
    target: Target,
    *,
    at: datetime | None = None,
    backend_type: str = "client backend",
    object: str = "relation",
    context: str = "normal",
    **kwargs: object,
) -> IoDelta:
    """Store a measured increment for the supplied I/O identity."""
    from django.utils import timezone

    from apps.collection.models import IoDelta

    ident = seed_io_identity(
        target,
        backend_type=backend_type,
        object=object,
        context=context,
    )
    return IoDelta.objects.create(
        target=target, identity=ident, sampled_at=at or timezone.now(), **kwargs
    )
