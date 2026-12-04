from __future__ import annotations

from datetime import datetime
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import transaction
from django.http import HttpRequest
from ninja import Router, Schema, Status
from ninja.errors import HttpError

from apps.accounts.middleware import SessionRequest, require_user
from apps.accounts.models import Organization, User
from apps.accounts.permissions import Permission, check_monitoring_permission, check_permission
from apps.api.schemas import OkOut
from apps.audit.logger import audit

from .models import Target, generate_ingest_token

router = Router()


class TargetOut(Schema):
    id: UUID
    name: str
    status: str
    agent_id: UUID | None
    agent_version: str
    hostname_hint: str
    server_version: str
    server_info: dict[str, object]
    last_seen_at: datetime | None
    last_sequence: int
    created_at: datetime


class TargetWithTokenOut(TargetOut):
    ingest_token: str


class TargetCreateIn(Schema):
    name: str


def _require_verified_email(user: User) -> None:
    """Check current email ownership before issuing an ingest credential."""
    if not user.has_verified_email():
        raise HttpError(403, "Verify your email before issuing an ingest token.")


async def _enqueue_quantity_sync(org: Organization) -> None:
    """Queue a Stripe quantity update after a target change on a per-server plan.

    If the queue is unavailable, the scheduled billing job can still update the quantity.
    """
    if not org.limits.per_server_billing:
        return
    try:
        from apps.billing.jobs import sync_subscription_quantity
        from config.chancy_app import get_chancy

        await get_chancy().push(
            sync_subscription_quantity.job.with_kwargs(organization_id=str(org.id))
        )
    except Exception:
        import logging

        logging.getLogger("pgeye.billing").exception("Failed to enqueue quantity sync.")


def _serialize(t: Target, org: Organization) -> TargetOut:
    """Report the target as disabled if its plan pauses ingest."""
    return TargetOut(
        id=t.id,
        name=t.name,
        status=t.status if org.limits.ingest_enabled else Target.Status.DISABLED,
        agent_id=t.agent_id,
        agent_version=t.agent_version,
        hostname_hint=t.hostname_hint,
        server_version=t.server_version,
        server_info=t.server_info or {},
        last_seen_at=t.last_seen_at,
        last_sequence=t.last_sequence,
        created_at=t.created_at,
    )


@router.get("", response=list[TargetOut], operation_id="list_targets")
async def list_targets(request: HttpRequest) -> list[TargetOut]:
    """Return targets visible in the active organization with their current status."""
    org = await check_monitoring_permission(request, Permission.TELEMETRY_VIEW)
    items: list[TargetOut] = []
    async for t in Target.objects.filter(organization=org):
        t.recompute_status()
        items.append(_serialize(t, org))
    return items


@router.post("", response={201: TargetWithTokenOut}, operation_id="create_target")
async def create_target(
    request: SessionRequest, payload: TargetCreateIn
) -> Status[TargetWithTokenOut]:
    """Register a target within the plan limit and return its first ingest token."""
    org = await check_permission(request, Permission.TARGET_CREATE)
    name = payload.name.strip()
    if not name:
        raise HttpError(400, "Name is required.")
    user = await require_user(request)
    plaintext, token_hash = generate_ingest_token()

    def _create() -> Target:
        """Reserve the target and token under the organization lock."""
        with transaction.atomic():
            _require_verified_email(user)
            limits = Organization.objects.select_for_update().get(pk=org.pk).limits
            if not limits.ingest_enabled:
                raise HttpError(403, "Subscribe to resume hosted monitoring.")
            if limits.max_targets is not None:
                if Target.objects.filter(organization=org).count() >= limits.max_targets:
                    noun = "server" if limits.max_targets == 1 else "servers"
                    raise HttpError(
                        403,
                        f"Your plan allows {limits.max_targets} {noun}. "
                        "Contact your organization owner to change the plan.",
                    )
            target = Target.objects.create(
                organization=org,
                name=name,
                ingest_token_hash=token_hash,
                created_by=user,
            )
            audit(org, user, "target.created", target=target, label=target.name)
            return target

    target = await sync_to_async(_create)()
    await _enqueue_quantity_sync(org)
    return Status(
        201, TargetWithTokenOut(**_serialize(target, org).model_dump(), ingest_token=plaintext)
    )


@router.get("/{target_id}", response=TargetOut, operation_id="get_target")
async def get_target(request: HttpRequest, target_id: UUID) -> TargetOut:
    """Resolve a target within the caller's organization and refresh its reported status."""
    org = await check_monitoring_permission(request, Permission.TELEMETRY_VIEW)
    target = await Target.objects.filter(id=target_id, organization=org).afirst()
    if target is None:
        raise HttpError(404, "Target not found.")
    target.recompute_status()
    return _serialize(target, org)


@router.post("/{target_id}/rotate-token", response=TargetWithTokenOut, operation_id="rotate_token")
async def rotate_token(request: SessionRequest, target_id: UUID) -> TargetWithTokenOut:
    """Replace the stored digest and return the new plaintext token once."""
    org = await check_monitoring_permission(request, Permission.TARGET_ROTATE_TOKEN)
    user = await require_user(request)
    plaintext, token_hash = generate_ingest_token()

    @transaction.atomic
    def _save() -> Target:
        """Replace the token digest under the target lock."""
        _require_verified_email(user)
        target = Target.objects.select_for_update().filter(id=target_id, organization=org).first()
        if target is None:
            raise HttpError(404, "Target not found.")
        target.ingest_token_hash = token_hash
        target.save(update_fields=["ingest_token_hash"])
        audit(org, user, "target.token_rotated", target=target, label=target.name)
        return target

    target = await sync_to_async(_save)()
    return TargetWithTokenOut(**_serialize(target, org).model_dump(), ingest_token=plaintext)


@router.delete("/{target_id}", response=OkOut, operation_id="delete_target")
async def delete_target(request: SessionRequest, target_id: UUID) -> OkOut:
    """Retire the target in the active organization and record the actor."""
    org = await check_permission(request, Permission.TARGET_DELETE)
    user = await require_user(request)

    @transaction.atomic
    def _delete() -> bool:
        """Lock the target and record its retirement before scheduling cleanup."""
        target = Target.objects.select_for_update().filter(id=target_id, organization=org).first()
        if target is None:
            return False
        audit(org, user, "target.deleted", target=target, label=target.name)
        target.retire()
        return True

    deleted = await sync_to_async(_delete)()
    if not deleted:
        raise HttpError(404, "Target not found.")
    await _enqueue_quantity_sync(org)
    return OkOut()


__all__ = ["router", "check_permission", "Permission"]
