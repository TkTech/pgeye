from __future__ import annotations

from datetime import datetime
from uuid import UUID

from asgiref.sync import sync_to_async
from django.conf import settings
from django.contrib.auth import alogout
from django.db import transaction
from django.http import HttpRequest
from django.middleware.csrf import get_token
from ninja import Router, Schema
from ninja.errors import HttpError

from apps.accounts.middleware import SessionRequest, require_user, session_user
from apps.api.auth import require_recent_auth
from apps.api.schemas import OkOut

from .domains import sso_for_email
from .models import SUPPORTED_LOCALE_CODES, Membership, Organization, User
from .throttle import SSO_LOOKUP_THROTTLE

router = Router()


class UserOut(Schema):
    id: UUID
    email: str
    full_name: str
    locale: str
    is_staff: bool
    email_verified: bool
    has_usable_password: bool


class PlanLimitsOut(Schema):
    plan: str
    max_targets: int | None
    history_minutes: int | None
    max_users: int | None
    notifications: bool
    ingest_enabled: bool
    saml_sso: bool


class OrganizationOut(Schema):
    id: UUID
    name: str
    slug: str
    role: str
    plan: str
    limits: PlanLimitsOut
    created_at: datetime


class BootstrapOut(Schema):
    marketing_enabled: bool
    signup_mode: str
    user: UserOut | None
    organizations: list[OrganizationOut]
    active_organization: str | None


class SwitchOrgIn(Schema):
    slug: str


class SwitchOrgOut(Schema):
    active_organization: str


def _serialize_user(user: User, *, email_verified: bool) -> UserOut:
    """Include email verification and password availability with the profile."""
    return UserOut(
        id=user.id,
        email=user.email,
        full_name=user.full_name,
        locale=user.locale,
        is_staff=user.is_staff,
        email_verified=email_verified,
        has_usable_password=user.has_usable_password(),
    )


def serialize_org(org: Organization, role: str) -> OrganizationOut:
    """Include the caller's role and the limits for the organization's current plan."""
    limits = org.limits
    return OrganizationOut(
        id=org.id,
        name=org.name,
        slug=org.slug,
        role=role,
        plan=limits.slug,
        created_at=org.created_at,
        limits=PlanLimitsOut(
            plan=limits.slug,
            max_targets=limits.max_targets,
            history_minutes=limits.history_minutes,
            max_users=limits.max_users,
            notifications=limits.notifications,
            ingest_enabled=limits.ingest_enabled,
            saml_sso=True,
        ),
    )


@router.get("/bootstrap", response=BootstrapOut, auth=None, operation_id="bootstrap")
async def bootstrap(request: SessionRequest) -> BootstrapOut:
    """Initialize CSRF and return the identity, memberships and active organization for this
    session.
    """
    get_token(request)
    signup_mode = settings.PGEYE_SIGNUP_MODE
    user = await session_user(request)
    if not isinstance(user, User):
        return BootstrapOut(
            marketing_enabled=settings.PGEYE_MARKETING_ENABLED,
            signup_mode=signup_mode,
            user=None,
            organizations=[],
            active_organization=None,
        )
    memberships = [
        m
        async for m in Membership.objects.select_related("organization__plan__expires_to")
        .filter(user=user)
        .order_by("organization__name")
    ]
    active_slug = request.session.get("active_org")
    if not active_slug and memberships:
        active_slug = memberships[0].organization.slug
        request.session["active_org"] = active_slug
        await sync_to_async(request.session.save)()
    email_verified = await sync_to_async(user.has_verified_email)()
    return BootstrapOut(
        marketing_enabled=settings.PGEYE_MARKETING_ENABLED,
        signup_mode=signup_mode,
        user=_serialize_user(user, email_verified=email_verified),
        organizations=[serialize_org(m.organization, role=m.role) for m in memberships],
        active_organization=active_slug,
    )


class SsoLookupOut(Schema):
    sso: bool
    slug: str | None = None
    required: bool = False


@router.get(
    "/sso-lookup",
    response=SsoLookupOut,
    auth=None,
    operation_id="sso_lookup",
    throttle=SSO_LOOKUP_THROTTLE,
)
async def sso_lookup(request: HttpRequest, email: str) -> SsoLookupOut:
    """Identifier-first realm discovery: does this email's domain belong to
    an SSO-enabled org? Discloses domain-level SSO presence only - never
    whether an individual account exists."""
    cfg = await sync_to_async(sso_for_email)(email)
    if cfg is None:
        return SsoLookupOut(sso=False)
    return SsoLookupOut(sso=True, slug=cfg.organization.slug, required=cfg.require_sso)


@router.post("/organizations/switch", response=SwitchOrgOut, operation_id="switch_organization")
async def switch_organization(request: SessionRequest, payload: SwitchOrgIn) -> SwitchOrgOut:
    """Select an organization only if the signed-in user belongs to it."""
    user = await require_user(request)
    membership = await sync_to_async(
        lambda: (
            Membership.objects.select_related("organization__plan__expires_to")
            .filter(user=user, organization__slug=payload.slug)
            .first()
        )
    )()
    if membership is None:
        raise HttpError(403, "Not a member of that organization.")
    request.session["active_org"] = payload.slug
    await sync_to_async(request.session.save)()
    return SwitchOrgOut(active_organization=payload.slug)


class ProfileIn(Schema):
    full_name: str | None = None
    locale: str | None = None


@router.post("/profile", response=UserOut, operation_id="update_profile")
async def update_profile(request: SessionRequest, payload: ProfileIn) -> UserOut:
    """Apply supplied profile fields and validate the requested locale."""
    user = await require_user(request)
    updates = []
    if payload.full_name is not None:
        user.full_name = payload.full_name.strip()[:200]
        updates.append("full_name")
    if payload.locale is not None:
        locale = payload.locale.strip()
        if locale not in SUPPORTED_LOCALE_CODES:
            raise HttpError(400, f"Unsupported locale: {locale!r}")
        user.locale = locale
        updates.append("locale")
    if updates:
        await sync_to_async(user.save)(update_fields=updates)
    email_verified = await sync_to_async(user.has_verified_email)()
    return _serialize_user(user, email_verified=email_verified)


class AccountDeleteIn(Schema):
    confirm_email: str


@router.delete("/account", response=OkOut, operation_id="delete_account")
async def delete_account(request: SessionRequest, payload: AccountDeleteIn) -> OkOut:
    """Require recent authentication and a matching email before deleting the account."""
    user = await require_user(request)
    await require_recent_auth(request)
    if payload.confirm_email.strip().lower() != user.email.lower():
        raise HttpError(400, "Type your email address to confirm deletion.")

    @transaction.atomic
    def _delete() -> None:
        """Handle owned organizations before deleting the user."""
        owned = Membership.objects.filter(user=user, role=Membership.Role.OWNER)
        orgs_to_delete = []
        for org in Organization.objects.filter(pk__in=owned.values("organization_id")):
            others = list(
                Membership.objects.select_for_update()
                .filter(organization=org)
                .exclude(user=user)
                .values_list("role", flat=True)
            )
            if Membership.Role.OWNER in others:
                continue
            if others:
                raise HttpError(
                    400,
                    f"You're the only owner of '{org.name}'. Transfer ownership or "
                    "remove other members before deleting your account.",
                )
            orgs_to_delete.append(org)
        user.delete()
        for org in orgs_to_delete:
            org.delete()

    await sync_to_async(_delete)()
    await alogout(request)
    return OkOut()
