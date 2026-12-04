from __future__ import annotations

from datetime import datetime
from uuid import UUID

from allauth.account.models import EmailAddress
from allauth.mfa.models import Authenticator
from asgiref.sync import sync_to_async
from django.db import transaction
from django.db.models import F
from django.http import HttpRequest
from ninja import Router, Schema
from ninja.errors import HttpError

from apps.accounts.middleware import SessionRequest, require_user
from apps.api.schemas import OkOut
from apps.audit.logger import audit

from . import enforcement
from .models import Membership
from .permissions import (
    ROLE_PERMISSIONS,
    ROLE_RANK,
    Permission,
    has_permission,
    membership_with_permission,
)

router = Router()


class MemberOut(Schema):
    id: UUID
    user_id: UUID
    email: str
    full_name: str
    role: str
    created_at: datetime
    mfa_enabled: bool | None
    email_verified: bool | None


class MemberUpdateIn(Schema):
    role: str


def _serialize_members(memberships: list[Membership], viewer: Membership) -> list[MemberOut]:
    """Sync-only (touches the DB). Who has 2FA or an unverified email is only
    shown to members who manage the roster, in two queries for any list size."""
    mfa_ids = verified_ids = None
    if has_permission(viewer, Permission.MEMBER_CHANGE_ROLE):
        user_ids = [m.user_id for m in memberships]
        mfa_ids = set(
            Authenticator.objects.filter(user_id__in=user_ids).values_list("user_id", flat=True)
        )
        verified_ids = set(
            EmailAddress.objects.filter(
                user_id__in=user_ids, verified=True, email=F("user__email")
            ).values_list("user_id", flat=True)
        )
    return [
        MemberOut(
            id=m.id,
            user_id=m.user_id,
            email=m.user.email,
            full_name=m.user.full_name,
            role=m.role,
            created_at=m.created_at,
            mfa_enabled=None if mfa_ids is None else m.user_id in mfa_ids,
            email_verified=None if verified_ids is None else m.user_id in verified_ids,
        )
        for m in memberships
    ]


def assert_role_valid(role: str) -> None:
    """Reject roles outside the membership choices."""
    if role not in {choice for choice, _ in Membership.Role.choices}:
        raise HttpError(400, f"Unknown role: {role!r}.")


def _assert_not_last_owner(membership: Membership) -> None:
    """Refuse if ``membership`` is the last Owner. Locks the org's Owner rows (so
    the caller must hold a transaction) so two concurrent demotions can't both
    pass and strand the org ownerless."""
    if membership.role != Membership.Role.OWNER:
        return
    owner_pks = list(
        Membership.objects.filter(organization=membership.organization, role=Membership.Role.OWNER)
        .select_for_update()
        .values_list("pk", flat=True)
    )
    if not any(pk != membership.pk for pk in owner_pks):
        raise HttpError(
            400,
            "Can't remove or demote the last Owner. Promote another member "
            "to Owner first, or transfer ownership.",
        )


def _assert_actor_outranks(
    actor_membership: Membership,
    target_membership: Membership,
    *,
    new_role: str | None = None,
) -> None:
    """Require the actor to outrank both the target and the proposed role. Owners can manage
    other owners.
    """
    actor_rank = ROLE_RANK[actor_membership.role]
    target_rank = ROLE_RANK[target_membership.role]

    if actor_membership.role == Membership.Role.OWNER:
        return

    if target_rank >= actor_rank:
        raise HttpError(
            403,
            "Cannot modify a member with an equal or higher role than your own.",
        )
    if new_role is not None and ROLE_RANK[new_role] >= actor_rank:
        raise HttpError(
            403,
            "Cannot assign a role at or above your own.",
        )


class RoleMatrixOut(Schema):
    roles: list[str]  # highest to lowest
    permissions: list[str]  # stable order for rendering
    grants: dict[str, list[str]]  # role -> permission keys it holds


_ROLE_ORDER = [
    Membership.Role.OWNER,
    Membership.Role.ADMIN,
    Membership.Role.MEMBER,
    Membership.Role.VIEWER,
]


@router.get("/roles", response=RoleMatrixOut, operation_id="list_role_permissions")
async def list_role_permissions(request: HttpRequest) -> RoleMatrixOut:
    """The role -> permission matrix, straight from ROLE_PERMISSIONS so the UI
    legend can't drift from what the server actually enforces. Same for every
    org, so it needs authentication but no active-org context."""
    ordered = [p.value for p in Permission]
    grants = {
        role.value: [p.value for p in Permission if p in ROLE_PERMISSIONS[role]]
        for role in _ROLE_ORDER
    }
    return RoleMatrixOut(
        roles=[role.value for role in _ROLE_ORDER],
        permissions=ordered,
        grants=grants,
    )


@router.get("/current/members", response=list[MemberOut], operation_id="list_members")
async def list_members(request: SessionRequest) -> list[MemberOut]:
    """Return the organization's members and the actions available to the caller."""
    actor_membership = await membership_with_permission(request, Permission.TELEMETRY_VIEW)
    org = actor_membership.organization

    def _load() -> list[MemberOut]:
        """Resolve user details for the membership list in one database query."""
        members = (
            Membership.objects.select_related("user")
            .filter(organization=org)
            .order_by("user__email")
        )
        return _serialize_members(list(members), actor_membership)

    return await sync_to_async(_load)()


@router.patch(
    "/current/members/{membership_id}",
    response=MemberOut,
    operation_id="update_member_role",
)
async def update_member_role(
    request: SessionRequest, membership_id: UUID, payload: MemberUpdateIn
) -> MemberOut:
    """Check the actor's rank before changing another member's role."""
    actor_membership = await membership_with_permission(request, Permission.MEMBER_CHANGE_ROLE)
    assert_role_valid(payload.role)
    org = actor_membership.organization
    actor = await require_user(request)

    def _update() -> MemberOut:
        """Lock the membership before applying the role change."""
        with transaction.atomic():
            membership = (
                Membership.objects.select_related("user")
                .filter(pk=membership_id, organization=org)
                .first()
            )
            if membership is None:
                raise HttpError(404, "Member not found.")
            if membership.role == payload.role:
                return _serialize_members([membership], actor_membership)[0]
            _assert_actor_outranks(actor_membership, membership, new_role=payload.role)
            if payload.role == Membership.Role.OWNER:
                raise HttpError(400, "Promote to Owner via Transfer Ownership.")
            if membership.role == Membership.Role.OWNER and payload.role != Membership.Role.OWNER:
                _assert_not_last_owner(membership)
            old_role = membership.role
            membership.role = payload.role
            membership.save(update_fields=["role"])
            audit(
                org,
                actor,
                "member.role_changed",
                target=membership,
                label=membership.user.email,
                old_role=old_role,
                new_role=payload.role,
            )
            if old_role == Membership.Role.OWNER:
                enforcement.end_sessions_if_enforced(membership.user)
            return _serialize_members([membership], actor_membership)[0]

    return await sync_to_async(_update)()


@router.delete(
    "/current/members/{membership_id}",
    response=OkOut,
    operation_id="remove_member",
)
async def remove_member(request: SessionRequest, membership_id: UUID) -> OkOut:
    """Remove an eligible member or process the caller's own departure."""
    actor = await require_user(request)
    org = request.organization

    def _resolve_target() -> Membership | None:
        """Find the membership within the active organization."""
        if org is None:
            return None
        return (
            Membership.objects.select_related("user")
            .filter(pk=membership_id, organization=org)
            .first()
        )

    membership = await sync_to_async(_resolve_target)()
    if membership is None:
        raise HttpError(404, "Member not found.")

    if membership.user_id != actor.id:
        actor_membership = await membership_with_permission(request, Permission.MEMBER_REMOVE)
        _assert_actor_outranks(actor_membership, membership)

    def _delete() -> None:
        """Recheck ownership constraints inside the removal transaction."""
        with transaction.atomic():
            _assert_not_last_owner(membership)
            user, was_owner = membership.user, membership.role == Membership.Role.OWNER
            membership.delete()
            audit(org, actor, "member.removed", target=None, label=user.email)
            if was_owner:
                enforcement.end_sessions_if_enforced(user)

    await sync_to_async(_delete)()
    return OkOut()
