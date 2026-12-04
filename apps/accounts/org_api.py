from __future__ import annotations

from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import transaction
from ninja import Router, Schema
from ninja.errors import HttpError

from apps.accounts.middleware import SessionRequest, require_user
from apps.api.auth import require_recent_auth
from apps.api.schemas import OkOut
from apps.audit.logger import audit

from .api import OrganizationOut, serialize_org
from .models import Membership
from .permissions import Permission, check_permission, membership_with_permission

router = Router()


class OrgUpdateIn(Schema):
    name: str | None = None


class OrgDeleteIn(Schema):
    confirm_slug: str


class TransferOwnershipIn(Schema):
    new_owner_membership_id: UUID


@router.get("/current", response=OrganizationOut, operation_id="get_current_org")
async def get_current_org(request: SessionRequest) -> OrganizationOut:
    """Return the active organization with the caller's role and plan limits."""
    membership = await membership_with_permission(request, Permission.TELEMETRY_VIEW)
    return serialize_org(membership.organization, role=membership.role)


@router.patch("/current", response=OrganizationOut, operation_id="update_current_org")
async def update_current_org(request: SessionRequest, payload: OrgUpdateIn) -> OrganizationOut:
    """Apply the requested organization changes and record the actor."""
    membership = await membership_with_permission(request, Permission.ORG_EDIT)
    org = membership.organization
    user = await require_user(request)

    def _save() -> None:
        """Save only the supplied organization fields and record the change."""
        updates = []
        if payload.name is not None:
            new_name = payload.name.strip()[:200]
            if new_name and new_name != org.name:
                org.name = new_name
                updates.append("name")
        if updates:
            org.save(update_fields=updates)
            audit(org, user, "org.updated", target=org, label=org.name, fields=updates)

    await sync_to_async(_save)()
    return serialize_org(org, role=membership.role)


@router.delete("/current", response=OkOut, operation_id="delete_current_org")
async def delete_current_org(request: SessionRequest, payload: OrgDeleteIn) -> OkOut:
    """Require recent authentication and confirmation of the organization slug."""
    org = await check_permission(request, Permission.ORG_DELETE)
    await require_recent_auth(request)
    if payload.confirm_slug != org.slug:
        raise HttpError(400, f"Type the org slug ({org.slug}) to confirm deletion.")
    user = await require_user(request)

    def _delete() -> None:
        """Record the deletion before removing the organization."""
        audit(org, user, "org.deleted", target=org, label=org.name)
        org.delete()

    await sync_to_async(_delete)()
    return OkOut()


@router.post("/current/transfer", response=OkOut, operation_id="transfer_ownership")
async def transfer_ownership(request: SessionRequest, payload: TransferOwnershipIn) -> OkOut:
    """Grant another member ownership. The caller keeps their owner role."""
    org = await check_permission(request, Permission.ORG_TRANSFER)
    await require_recent_auth(request)
    actor = await require_user(request)

    def _transfer() -> Membership:
        """Grant the owner role and record the transfer in the same transaction."""
        target = (
            Membership.objects.select_related("user")
            .filter(pk=payload.new_owner_membership_id, organization=org)
            .first()
        )
        if target is None:
            raise HttpError(404, "That membership doesn't exist in this org.")
        if target.user_id == actor.id:
            raise HttpError(400, "You're already an owner.")
        with transaction.atomic():
            if target.role != Membership.Role.OWNER:
                target.role = Membership.Role.OWNER
                target.owner_saml_account = None
                target.save(update_fields=["role", "owner_saml_account"])
            audit(
                org,
                actor,
                "org.transferred",
                target=target,
                label=target.user.email,
                new_owner_user_id=str(target.user_id),
            )
        return target

    await sync_to_async(_transfer)()
    return OkOut()
