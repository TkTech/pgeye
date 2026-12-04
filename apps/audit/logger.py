"""Audit-log helper. Synchronous; wrap in ``sync_to_async`` from async views."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from .models import AuditLogEntry

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser
    from django.db.models import Model

    from apps.accounts.models import Organization, User


def audit(
    organization: Organization | None,
    actor: User | AnonymousUser | None,
    action: str,
    *,
    target: Model | None = None,
    label: str | None = None,
    user: User | None = None,
    metadata: Mapping[str, object] | None = None,
    **details: object,
) -> AuditLogEntry:
    """Save the event with a snapshot of the target's identity.

    :param actor: The user who acted. System and anonymous events store a null actor.
    :param user: Include the event in this user's personal security log.
    """
    if actor is not None and not getattr(actor, "is_authenticated", True):
        actor = None
    return AuditLogEntry.objects.create(
        organization=organization,
        user=user,
        actor=actor,
        action=action,
        target_type=type(target).__name__.lower() if target is not None else "",
        target_id=str(target.pk) if target is not None else "",
        target_label=(label or (str(target) if target is not None else ""))[:200],
        metadata={**(metadata or {}), **details},
    )


def audit_user(user: User, action: str, **metadata: object) -> AuditLogEntry:
    """Record a user-scoped security event (login, password change, ...)."""
    return audit(None, user, action, user=user, metadata=metadata)
