from __future__ import annotations

from enum import StrEnum
from typing import TYPE_CHECKING

from django.db.models import F
from ninja.errors import HttpError

from .models import Invitation, Membership

if TYPE_CHECKING:
    from uuid import UUID

    from django.db.models import OuterRef, QuerySet
    from django.http import HttpRequest

    from apps.accounts.models import Organization


class Permission(StrEnum):
    ORG_DELETE = "org.delete"
    ORG_TRANSFER = "org.transfer"
    ORG_EDIT = "org.edit"
    MEMBER_INVITE = "member.invite"
    MEMBER_REMOVE = "member.remove"
    MEMBER_CHANGE_ROLE = "member.change_role"
    TARGET_CREATE = "target.create"
    TARGET_DELETE = "target.delete"
    TARGET_ROTATE_TOKEN = "target.rotate_token"
    TELEMETRY_VIEW = "telemetry.view"
    AUDIT_VIEW = "audit.view"
    BILLING_MANAGE = "billing.manage"
    SSO_MANAGE = "sso.manage"
    ADVISOR_MANAGE = "advisor.manage"
    ALERT_MANAGE = "alert.manage"


_ALL: set[Permission] = set(Permission)
_OWNER = _ALL
_ADMIN = _OWNER - {Permission.ORG_DELETE, Permission.ORG_TRANSFER, Permission.SSO_MANAGE}
_MEMBER = {
    Permission.TARGET_CREATE,
    Permission.TARGET_DELETE,
    Permission.TARGET_ROTATE_TOKEN,
    Permission.TELEMETRY_VIEW,
    Permission.ADVISOR_MANAGE,
}
_VIEWER = {Permission.TELEMETRY_VIEW}

ROLE_PERMISSIONS: dict[str, set[Permission]] = {
    Membership.Role.OWNER: _OWNER,
    Membership.Role.ADMIN: _ADMIN,
    Membership.Role.MEMBER: _MEMBER,
    Membership.Role.VIEWER: _VIEWER,
}


ROLE_RANK: dict[str, int] = {
    Membership.Role.VIEWER: 0,
    Membership.Role.MEMBER: 1,
    Membership.Role.ADMIN: 2,
    Membership.Role.OWNER: 3,
}


def has_permission(membership: Membership | None, permission: Permission) -> bool:
    if membership is None:
        return False
    return permission in ROLE_PERMISSIONS.get(membership.role, set())


async def membership_with_permission(request: HttpRequest, permission: Permission) -> Membership:
    """Return the active membership if its role grants the requested permission.

    :raises HttpError: 401 for an anonymous caller, or 403 for a missing membership or permission.
    """
    membership: Membership | None = getattr(request, "membership", None)
    if membership is None:
        user = await request.auser()
        if not user.is_authenticated:
            raise HttpError(401, "Authentication required.")
        raise HttpError(403, "Active organization required.")
    if not has_permission(membership, permission):
        raise HttpError(
            403,
            f"Your role does not permit this action ({permission.value}).",
        )
    return membership


async def check_permission(request: HttpRequest, permission: Permission) -> Organization:
    """Return the organization in which the caller has the requested permission."""
    membership = await membership_with_permission(request, permission)
    return membership.organization


async def check_monitoring_permission(request: HttpRequest, permission: Permission) -> Organization:
    """Check the caller's role and the organization's access to monitoring data.

    :raises HttpError: If the caller lacks permission or the plan has paused monitoring.
    """
    org = await check_permission(request, permission)
    if not org.limits.ingest_enabled:
        raise HttpError(403, "An active monitoring plan is required to access this data.")
    return org


def invitable_roles(issuer_role: str) -> tuple[str, ...]:
    """Limit invitations to roles below the issuer's rank."""
    if Permission.MEMBER_INVITE not in ROLE_PERMISSIONS.get(issuer_role, ()):
        return ()
    return tuple(role for role, rank in ROLE_RANK.items() if rank < ROLE_RANK[issuer_role])


def verified_inviter_memberships(
    org_id: UUID | OuterRef, user_id: UUID | OuterRef
) -> QuerySet[Membership]:
    """Find active memberships whose user has verified the email on their account."""
    return Membership.objects.filter(
        organization_id=org_id,
        user_id=user_id,
        user__is_active=True,
        user__emailaddress__email=F("user__email"),
        user__emailaddress__verified=True,
    )


def lock_invitation_authority(invitation: Invitation) -> bool:
    """Lock the issuer's membership and confirm it still permits the invitation."""
    if invitation.invited_by_id is None:
        return False
    membership = (
        verified_inviter_memberships(invitation.organization_id, invitation.invited_by_id)
        .select_for_update(no_key=True)
        .first()
    )
    return membership is not None and invitation.role in invitable_roles(membership.role)
