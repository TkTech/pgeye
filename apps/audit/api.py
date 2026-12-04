from __future__ import annotations

import base64
import json
from datetime import datetime
from uuid import UUID

from asgiref.sync import sync_to_async
from django.http import HttpRequest
from ninja import Router, Schema

from apps.accounts.middleware import SessionRequest, require_user
from apps.accounts.permissions import Permission, check_permission

from .models import AuditLogEntry

router = Router()


class AuditEntryOut(Schema):
    id: UUID
    actor_email: str | None
    action: str
    target_type: str
    target_id: str
    target_label: str
    metadata: dict[str, object]
    created_at: datetime


class AuditPageOut(Schema):
    items: list[AuditEntryOut]
    next_cursor: str | None


def _encode_cursor(created_at: datetime, pk: UUID) -> str:
    """Encode the timestamp and row ID so entries with equal timestamps paginate consistently."""
    payload = json.dumps([created_at.isoformat(), str(pk)])
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> tuple[datetime, str] | None:
    """Validate the timestamp and UUID before applying the audit cursor."""
    try:
        padding = "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(cursor + padding).decode("utf-8")
        ts, pk = json.loads(raw)
        return datetime.fromisoformat(ts), pk
    except Exception:
        return None


@router.get("", response=AuditPageOut, operation_id="list_audit")
async def list_audit(
    request: HttpRequest, cursor: str | None = None, limit: int = 50
) -> AuditPageOut:
    """Page through the active organization's audit log, newest first."""
    org = await check_permission(request, Permission.AUDIT_VIEW)
    limit = max(1, min(limit, 200))

    def _fetch() -> tuple[list[AuditLogEntry], str | None]:
        """Read one extra entry to determine whether another page exists."""
        qs = (
            AuditLogEntry.objects.select_related("actor")
            .filter(organization=org)
            .order_by("-created_at", "-id")
        )
        if cursor:
            decoded = _decode_cursor(cursor)
            if decoded:
                ts, pk = decoded
                qs = qs.filter(created_at__lt=ts) | qs.filter(created_at=ts, id__lt=pk)
        rows = list(qs[: limit + 1])
        more = len(rows) > limit
        page = rows[:limit]
        next_cursor = None
        if more and page:
            last = page[-1]
            next_cursor = _encode_cursor(last.created_at, last.pk)
        return page, next_cursor

    rows, next_cursor = await sync_to_async(_fetch)()
    return AuditPageOut(items=[_serialize(row) for row in rows], next_cursor=next_cursor)


def _serialize(row: AuditLogEntry) -> AuditEntryOut:
    return AuditEntryOut(
        id=row.id,
        actor_email=row.actor.email if row.actor else None,
        action=row.action,
        target_type=row.target_type,
        target_id=row.target_id,
        target_label=row.target_label,
        metadata=row.metadata or {},
        created_at=row.created_at,
    )


@router.get("/me", response=AuditPageOut, operation_id="list_my_security_events")
async def list_my_security_events(
    request: SessionRequest, cursor: str | None = None, limit: int = 50
) -> AuditPageOut:
    """The requesting user's personal security log (logins, password and
    2FA changes). User-scoped, independent of the active org."""
    user = await require_user(request)
    if not user.is_authenticated:
        from ninja.errors import HttpError

        raise HttpError(401, "Authentication required.")
    limit = max(1, min(limit, 200))

    def _fetch() -> tuple[list[AuditLogEntry], str | None]:
        """Read one extra entry to determine whether another page exists."""
        qs = (
            AuditLogEntry.objects.select_related("actor")
            .filter(user=user)
            .order_by("-created_at", "-id")
        )
        if cursor:
            decoded = _decode_cursor(cursor)
            if decoded:
                ts, pk = decoded
                qs = qs.filter(created_at__lt=ts) | qs.filter(created_at=ts, id__lt=pk)
        rows = list(qs[: limit + 1])
        more = len(rows) > limit
        page = rows[:limit]
        next_cursor = _encode_cursor(page[-1].created_at, page[-1].pk) if more and page else None
        return page, next_cursor

    rows, next_cursor = await sync_to_async(_fetch)()
    return AuditPageOut(items=[_serialize(row) for row in rows], next_cursor=next_cursor)
