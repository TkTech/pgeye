from __future__ import annotations

from datetime import datetime
from uuid import UUID

from allauth.account.models import EmailAddress
from asgiref.sync import sync_to_async
from django.contrib.auth import alogin
from django.contrib.auth.models import AnonymousUser
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction
from django.http import HttpRequest
from django.utils import timezone
from ninja import Router, Schema, Status
from ninja.errors import HttpError

from apps.accounts.middleware import SessionRequest, require_user, session_user
from apps.api.auth import enforce_csrf
from apps.api.schemas import OkOut
from apps.audit.logger import audit, audit_user

from . import emails, enforcement
from .members_api import assert_role_valid
from .models import Invitation, Membership, Organization, OrganizationSSOConfig, User
from .permissions import Permission, check_permission, invitable_roles, membership_with_permission
from .sessions import track_session
from .throttle import (
    INVITATION_ACCEPT_THROTTLE,
    INVITATION_PREVIEW_THROTTLE,
    check_invitation_send_limit,
)

router = Router()
public_router = Router()


class InvitationOut(Schema):
    id: UUID
    email: str
    role: str
    invited_by_email: str | None
    created_at: datetime
    expires_at: datetime


class InvitationCreateIn(Schema):
    email: str
    role: str


class InvitationPreviewOut(Schema):
    organization_name: str
    inviter_email: str | None
    invited_email: str
    role: str
    expires_at: datetime
    requires_signup: bool


class InvitationAcceptIn(Schema):
    token: str
    password: str | None = None
    full_name: str | None = None


SEATS_FULL_MESSAGE = "Your organization has reached its plan limit for seats."


def _serialize_invitation(inv: Invitation) -> InvitationOut:
    return InvitationOut(
        id=inv.id,
        email=inv.email,
        role=inv.role,
        invited_by_email=inv.invited_by.email if inv.invited_by else None,
        created_at=inv.created_at,
        expires_at=inv.expires_at,
    )


@router.get(
    "/current/invitations",
    response=list[InvitationOut],
    operation_id="list_invitations",
)
async def list_invitations(request: SessionRequest) -> list[InvitationOut]:
    """List pending invitations for the active organization, newest first."""
    org = await check_permission(request, Permission.TELEMETRY_VIEW)
    invites = [
        inv
        async for inv in Invitation.objects.pending()
        .select_related("invited_by")
        .filter(organization=org)
        .order_by("-created_at")
    ]
    return [_serialize_invitation(i) for i in invites]


def _check_send(
    request: HttpRequest, membership: Membership, actor: User, role: str, email: str
) -> None:
    """Check the inviter's verified email, role and organization SSO policy."""
    if not actor.has_verified_email():
        raise HttpError(403, "Verify your email address before inviting others.")
    if role == Membership.Role.OWNER:
        raise HttpError(400, "Invite as Admin or below. Promote to Owner via Transfer Ownership.")
    if role not in invitable_roles(membership.role):
        raise HttpError(403, "Cannot invite a member at or above your own role.")
    if (
        OrganizationSSOConfig.objects.enforcing()
        .filter(organization=membership.organization)
        .exists()
    ):
        raise HttpError(
            403,
            "Invitations are off while single sign-on is required - members "
            "join by signing in through your identity provider instead.",
        )
    check_invitation_send_limit(request, actor.pk, membership.organization.pk, email)


@router.post(
    "/current/invitations",
    response={201: InvitationOut},
    operation_id="create_invitation",
)
async def create_invitation(
    request: SessionRequest, payload: InvitationCreateIn
) -> Status[InvitationOut]:
    """Issue an invitation subject to seat capacity and the inviter's authority."""
    membership = await membership_with_permission(request, Permission.MEMBER_INVITE)
    org = membership.organization
    if await sync_to_async(org.seats_full)(count_pending=True):
        raise HttpError(403, SEATS_FULL_MESSAGE)
    actor = await require_user(request)
    email = payload.email.strip().lower()
    try:
        validate_email(email)
    except ValidationError as exc:
        raise HttpError(400, "A valid email is required.") from exc
    assert_role_valid(payload.role)

    @transaction.atomic
    def _create() -> Invitation:
        """Create or renew an open invitation and record the issuing actor."""
        if Membership.objects.filter(organization=org, user__email=email).exists():
            raise HttpError(400, "That user is already a member of this org.")
        _check_send(request, membership, actor, payload.role, email)
        inv, _ = Invitation.objects.open().update_or_create(
            organization=org,
            email=email,
            defaults={
                "role": payload.role,
                "invited_by": actor,
                "expires_at": timezone.now() + emails.INVITATION_LIFETIME,
                "token_hash": emails.unissued_token_hash(),
            },
        )
        audit(
            org,
            actor,
            "member.invited",
            target=inv,
            label=email,
            role=payload.role,
        )
        return inv

    invitation = await sync_to_async(_create)()
    await emails.enqueue_invitation_email(invitation)
    return Status(201, _serialize_invitation(invitation))


@router.post(
    "/current/invitations/{invitation_id}/resend",
    response=InvitationOut,
    operation_id="resend_invitation",
)
async def resend_invitation(request: SessionRequest, invitation_id: UUID) -> InvitationOut:
    """Recheck capacity and invite authority before sending another invitation."""
    membership = await membership_with_permission(request, Permission.MEMBER_INVITE)
    org = membership.organization
    actor = await require_user(request)

    @transaction.atomic
    def _resend() -> Invitation:
        """Lock the invitation before checking its eligibility for another email."""
        inv = (
            Invitation.objects.open()
            .select_for_update()
            .filter(pk=invitation_id, organization=org)
            .first()
        )
        if inv is None:
            raise HttpError(404, "Invitation not found.")
        if org.seats_full(count_pending=True, exclude_invitation_id=inv.pk):
            raise HttpError(403, SEATS_FULL_MESSAGE)
        _check_send(request, membership, actor, inv.role, inv.email)
        inv.invited_by = actor
        inv.token_hash = emails.unissued_token_hash()
        inv.expires_at = timezone.now() + emails.INVITATION_LIFETIME
        inv.save(update_fields=["invited_by", "token_hash", "expires_at"])
        audit(org, actor, "invitation.resent", target=inv, label=inv.email)
        return inv

    invitation = await sync_to_async(_resend)()
    await emails.enqueue_invitation_email(invitation)
    return _serialize_invitation(invitation)


@router.delete(
    "/current/invitations/{invitation_id}",
    response=OkOut,
    operation_id="revoke_invitation",
)
async def revoke_invitation(request: SessionRequest, invitation_id: UUID) -> OkOut:
    """Close an open invitation in the caller's organization."""
    org = await check_permission(request, Permission.MEMBER_INVITE)
    actor = await require_user(request)

    def _revoke() -> None:
        """Record when the invitation was revoked and who revoked it."""
        inv = Invitation.objects.open().filter(pk=invitation_id, organization=org).first()
        if inv is None:
            raise HttpError(404, "Invitation not found.")
        inv.revoked_at = timezone.now()
        inv.save(update_fields=["revoked_at"])
        audit(org, actor, "invitation.revoked", target=inv, label=inv.email)

    await sync_to_async(_revoke)()
    return OkOut()


@public_router.get(
    "/preview",
    response=InvitationPreviewOut,
    auth=None,
    operation_id="preview_invitation",
    throttle=INVITATION_PREVIEW_THROTTLE,
)
async def preview_invitation(request: HttpRequest, token: str) -> InvitationPreviewOut:
    """Resolve the token and indicate whether the invitee needs a new account."""
    inv = await sync_to_async(emails.lookup_invitation)(token)
    if inv is None:
        raise HttpError(404, "Invitation link is invalid or expired.")
    requires_signup = not await User.objects.filter(email=inv.email).aexists()
    return InvitationPreviewOut(
        organization_name=inv.organization.name,
        inviter_email=inv.invited_by.email if inv.invited_by else None,
        invited_email=inv.email,
        role=inv.role,
        expires_at=inv.expires_at,
        requires_signup=requires_signup,
    )


@public_router.post(
    "/accept",
    response=OkOut,
    auth=None,
    operation_id="accept_invitation",
    throttle=INVITATION_ACCEPT_THROTTLE,
)
async def accept_invitation(request: SessionRequest, payload: InvitationAcceptIn) -> OkOut:
    """Join the invited organization and start a session for a new account."""
    enforce_csrf(request)
    current_user = await session_user(request)
    user, org, signed_up = await sync_to_async(_accept)(current_user, payload)
    if signed_up:
        await alogin(request, user, backend="django.contrib.auth.backends.ModelBackend")
        request.session["active_org"] = org.slug
        await sync_to_async(request.session.save)()
        await sync_to_async(_record_invitation_login)(request, user)
    return OkOut()


def _record_invitation_login(request: HttpRequest, user: User) -> None:
    """Index the new session and record the invitation login."""
    track_session(request)
    audit_user(user, "auth.login", method="invitation")


def _accept(
    current_user: AnonymousUser | User, payload: InvitationAcceptIn
) -> tuple[User, Organization, bool]:
    """Everything an accept changes, in one transaction. The invitation row is
    locked so a double submit can't accept twice, and the org row so concurrent
    accepts can't overshoot the seat cap."""
    with transaction.atomic():
        inv = emails.lookup_invitation(payload.token, for_update=True)
        if inv is None:
            raise HttpError(404, "Invitation link is invalid or expired.")
        org = Organization.objects.select_for_update().get(pk=inv.organization_id)
        if org.seats_full(count_pending=False):
            raise HttpError(403, SEATS_FULL_MESSAGE)
        if OrganizationSSOConfig.objects.enforcing().filter(organization=org).exists():
            raise HttpError(
                403,
                "This organization requires single sign-on - join by signing in "
                "through its identity provider instead.",
            )

        signed_up = isinstance(current_user, AnonymousUser)
        if isinstance(current_user, AnonymousUser):
            user = _sign_up_invitee(inv, payload)
        elif current_user.email.lower() != inv.email.lower():
            raise HttpError(
                400,
                "This invitation is for a different email address. Sign out "
                "and accept it from the invited address, or ask the inviter "
                "to send a new invite to your current address.",
            )
        else:
            user = current_user

        membership, _ = Membership.objects.get_or_create(
            user=user, organization=org, defaults={"role": inv.role}
        )
        inv.accepted_at = timezone.now()
        inv.accepted_by = user
        inv.save(update_fields=["accepted_at", "accepted_by"])
        EmailAddress.objects.update_or_create(
            user=user, email=user.email, defaults={"primary": True, "verified": True}
        )
        audit(
            org,
            user,
            "invitation.accepted",
            target=membership,
            label=user.email,
            role=inv.role,
        )
        return user, org, signed_up


def _sign_up_invitee(inv: Invitation, payload: InvitationAcceptIn) -> User:
    """Anonymous accept: create the account the invitation was addressed to."""
    exists = HttpError(
        401,
        "An account with this email already exists. Sign in first, then accept the invitation.",
    )
    if User.objects.filter(email=inv.email).exists():
        raise exists
    if enforcement.enforcing_org_for_email(inv.email) is not None:
        raise HttpError(
            403,
            "This email is managed by single sign-on at another "
            "organization. Sign in through its identity provider first, "
            "then accept this invitation.",
        )
    if not payload.password:
        raise HttpError(400, "A password is required to create your account.")
    try:
        validate_password(payload.password)
    except ValidationError as exc:
        raise HttpError(400, " ".join(exc.messages)) from exc
    try:
        with transaction.atomic():
            user = User.objects.create_user(
                email=inv.email,
                password=payload.password,
                full_name=(payload.full_name or "").strip(),
            )
    except IntegrityError as exc:
        # Lost a race with another signup for the same address.
        raise exists from exc
    audit_user(user, "auth.signup", method="invitation")
    return user
