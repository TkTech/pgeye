from __future__ import annotations

from datetime import datetime
from uuid import UUID

from asgiref.sync import sync_to_async
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.http import HttpRequest
from django.utils import timezone
from ninja import Router, Schema, Status
from ninja.errors import HttpError

from apps.accounts.middleware import SessionRequest, require_user
from apps.api.auth import check_recent_auth, require_recent_auth
from apps.api.schemas import OkOut
from apps.audit.logger import audit

from . import domains as domains_service
from . import enforcement
from .models import Invitation, Membership, OrganizationDomain, OrganizationSSOConfig
from .permissions import Permission, check_permission, membership_with_permission
from .sso import apply_sso_config, disable_sso_without_domain, sp_urls

router = Router()


class SSOConfigOut(Schema):
    owner_saml_uid: str | None
    enabled: bool
    idp_entity_id: str
    idp_sso_url: str
    idp_x509cert: str
    auto_join: bool
    default_role: str
    require_sso: bool
    has_verified_domain: bool
    pending_invitations: int
    sso_paused: bool
    sp_entity_id: str
    sp_metadata_url: str
    sp_acs_url: str
    login_url: str


class SSOConfigIn(Schema):
    enabled: bool
    idp_entity_id: str = ""
    idp_sso_url: str = ""
    idp_x509cert: str = ""
    auto_join: bool = True
    default_role: str = "member"
    require_sso: bool = False


class DomainOut(Schema):
    id: UUID
    domain: str
    verified: bool
    txt_record_host: str
    txt_record_value: str
    last_checked_at: datetime | None
    check_failing_since: datetime | None
    created_at: datetime


class DomainCreateIn(Schema):
    domain: str


def _serialize_sso(cfg: OrganizationSSOConfig, membership: Membership) -> SSOConfigOut:
    """Include the owner's linked identity with the organization SSO configuration."""
    org = cfg.organization
    return SSOConfigOut(
        owner_saml_uid=membership.owner_saml_account.uid
        if membership.owner_saml_account is not None
        else None,
        enabled=cfg.enabled,
        idp_entity_id=cfg.idp_entity_id,
        idp_sso_url=cfg.idp_sso_url,
        idp_x509cert=cfg.idp_x509cert,
        auto_join=cfg.auto_join,
        default_role=cfg.default_role,
        require_sso=cfg.require_sso,
        has_verified_domain=bool(domains_service.verified_domains(org)),
        pending_invitations=Invitation.objects.pending().filter(organization=org).count(),
        sso_paused=domains_service.org_has_paused_domain(org),
        **sp_urls(org.slug),
    )


def _serialize_domain(record: OrganizationDomain) -> DomainOut:
    return DomainOut(
        id=record.id,
        domain=record.domain,
        verified=record.is_verified,
        txt_record_host=record.domain,
        txt_record_value=record.txt_record_value,
        last_checked_at=record.last_checked_at,
        check_failing_since=record.check_failing_since,
        created_at=record.created_at,
    )


@router.get("/current/domains", response=list[DomainOut], operation_id="list_domains")
async def list_domains(request: HttpRequest) -> list[DomainOut]:
    """List domains attached to the caller's organization."""
    org = await check_permission(request, Permission.SSO_MANAGE)
    rows = await sync_to_async(
        lambda: list(OrganizationDomain.objects.filter(organization=org).order_by("created_at"))
    )()
    return [_serialize_domain(r) for r in rows]


@router.post("/current/domains", response={201: DomainOut}, operation_id="add_domain")
async def add_domain(request: SessionRequest, payload: DomainCreateIn) -> Status[DomainOut]:
    """Validate the domain and issue a new DNS verification challenge."""
    org = await check_permission(request, Permission.SSO_MANAGE)
    user = await require_user(request)
    domain = domains_service.normalize_domain(payload.domain)
    if domain is None:
        raise HttpError(
            400, "Enter a valid company domain (shared email providers can't be claimed)."
        )

    def _create() -> OrganizationDomain:
        """Reject duplicate claims within the organization before recording the challenge."""
        if OrganizationDomain.objects.filter(organization=org, domain=domain).exists():
            raise HttpError(400, "That domain is already claimed by this organization.")
        record = OrganizationDomain.objects.create(
            organization=org, domain=domain, verification_token=domains_service.new_token()
        )
        audit(org, user, "domain.added", label=domain)
        return record

    record = await sync_to_async(_create)()
    return Status(201, _serialize_domain(record))


@router.post(
    "/current/domains/{domain_id}/verify", response=DomainOut, operation_id="verify_domain"
)
async def verify_domain(request: SessionRequest, domain_id: UUID) -> DomainOut:
    """Recheck DNS proof after recent authentication."""
    org = await check_permission(request, Permission.SSO_MANAGE)
    await require_recent_auth(request)

    def _check() -> OrganizationDomain:
        """Compare the latest DNS result with the domain's previous verification state."""
        record = OrganizationDomain.objects.filter(id=domain_id, organization=org).first()
        if record is None:
            raise HttpError(404, "Domain not found.")
        was_verified = record.is_verified
        domains_service.check_verification(record)
        enforcing = OrganizationSSOConfig.objects.enforcing().filter(organization=org)
        if record.is_verified and not was_verified and enforcing.exists():
            enforcement.flush_enforced_sessions(org)
        return record

    record = await sync_to_async(_check)()
    return _serialize_domain(record)


@router.delete("/current/domains/{domain_id}", response=OkOut, operation_id="remove_domain")
async def remove_domain(request: SessionRequest, domain_id: UUID) -> OkOut:
    """Remove a domain only when the organization can keep its required SSO configuration."""
    org = await check_permission(request, Permission.SSO_MANAGE)
    await require_recent_auth(request)
    user = await require_user(request)

    def _delete() -> None:
        """Check the remaining verified domains before deleting the claim."""
        record = OrganizationDomain.objects.filter(id=domain_id, organization=org).first()
        if record is None:
            raise HttpError(404, "Domain not found.")
        if record.is_verified and (
            OrganizationSSOConfig.objects.filter(organization=org, require_sso=True).exists()
        ):
            raise HttpError(
                400,
                "Turn off the single sign-on requirement before removing a verified domain.",
            )
        audit(org, user, "domain.removed", label=record.domain)
        record.delete()
        disable_sso_without_domain(org, user, "last verified domain removed")

    await sync_to_async(_delete)()
    return OkOut()


@router.get("/current/sso", response=SSOConfigOut, operation_id="get_sso_config")
async def get_sso_config(request: SessionRequest) -> SSOConfigOut:
    """Return SSO settings and the current member's identity binding."""
    membership = await membership_with_permission(request, Permission.SSO_MANAGE)
    org = membership.organization

    def _load() -> SSOConfigOut:
        """Load or initialize the organization's SSO configuration."""
        cfg, _ = OrganizationSSOConfig.objects.select_related("organization").get_or_create(
            organization=org
        )
        return _serialize_sso(cfg, membership)

    return await sync_to_async(_load)()


_https_url = URLValidator(schemes=["https"])
_MAX_CERT_LENGTH = 16_384


def _validate_idp_fields(payload: SSOConfigIn) -> None:
    """Sign-in redirects the browser to the SSO URL, so it has to be a real
    https address; the lengths match the columns."""
    sso_url = payload.idp_sso_url.strip()
    if sso_url:
        try:
            _https_url(sso_url)
        except ValidationError as exc:
            raise HttpError(400, "The IdP SSO URL must be a valid https:// URL.") from exc
    if len(sso_url) > 500 or len(payload.idp_entity_id.strip()) > 500:
        raise HttpError(400, "The IdP entity ID and SSO URL are limited to 500 characters.")
    if len(payload.idp_x509cert.strip()) > _MAX_CERT_LENGTH:
        raise HttpError(400, "The x509 certificate is too long.")


@router.put("/current/sso", response=SSOConfigOut, operation_id="update_sso_config")
async def update_sso_config(request: SessionRequest, payload: SSOConfigIn) -> SSOConfigOut:
    """Validate identity-provider settings before changing SSO access or enforcement."""
    membership = await membership_with_permission(request, Permission.SSO_MANAGE)
    org = membership.organization
    await require_recent_auth(request)
    user = await require_user(request)
    complete = (
        payload.idp_entity_id.strip()
        and payload.idp_sso_url.strip()
        and payload.idp_x509cert.strip()
    )
    if payload.enabled and not complete:
        raise HttpError(
            400, "Enabling SSO requires the IdP entity ID, SSO URL, and x509 certificate."
        )
    _validate_idp_fields(payload)
    if payload.default_role not in dict(OrganizationSSOConfig.DefaultRole.choices):
        raise HttpError(400, "Default role must be member or viewer.")
    if payload.require_sso and not payload.enabled:
        raise HttpError(400, "Single sign-on must be enabled to require it.")
    actor_is_owner = membership.role == Membership.Role.OWNER

    @transaction.atomic
    def _save() -> SSOConfigOut:
        """Lock the configuration while applying domain and owner safeguards."""
        if payload.enabled and not domains_service.verified_domains(org):
            raise HttpError(
                400,
                "Verify a company domain first - SSO only accepts sign-ins "
                "from email addresses under your verified domains.",
            )
        cfg, _ = (
            OrganizationSSOConfig.objects.select_for_update(of=("self",))
            .select_related("organization")
            .get_or_create(organization=org)
        )
        if cfg.require_sso and not payload.enabled:
            raise HttpError(400, "Turn off the single sign-on requirement before disabling SSO.")
        enforcement_changing = payload.require_sso != cfg.require_sso
        if enforcement_changing:
            if not actor_is_owner:
                raise HttpError(403, "Only an organization owner can change the SSO requirement.")
            if not user.has_usable_password():
                raise HttpError(
                    400,
                    "Set a password on your account first - it is your "
                    "break-glass sign-in if the identity provider is down.",
                )
            check_recent_auth(request, user, method="password")

        previous_idp = cfg.idp_settings
        previously_enabled = cfg.enabled
        cfg.enabled = payload.enabled
        cfg.idp_entity_id = payload.idp_entity_id.strip()
        cfg.idp_sso_url = payload.idp_sso_url.strip()
        cfg.idp_x509cert = payload.idp_x509cert.strip()
        if cfg.idp_settings != previous_idp:
            Membership.objects.filter(organization=org, owner_saml_account__isnull=False).update(
                owner_saml_account=None
            )
            membership.owner_saml_account = None
        cfg.auto_join = payload.auto_join
        cfg.default_role = payload.default_role
        cfg.require_sso = payload.require_sso
        cfg.updated_at = timezone.now()
        cfg.save()
        apply_sso_config(cfg)

        if enforcement_changing and cfg.require_sso:
            revoked = (
                Invitation.objects.open().filter(organization=org).update(revoked_at=timezone.now())
            )
            flushed = enforcement.flush_enforced_sessions(org)
            audit(
                org,
                user,
                "sso.enforcement_enabled",
                revoked_invitations=revoked,
                flushed_sessions=flushed,
            )
        elif enforcement_changing:
            audit(org, user, "sso.enforcement_disabled")

        if cfg.enabled != previously_enabled:
            audit(
                org,
                user,
                "sso.enabled" if cfg.enabled else "sso.disabled",
                idp_entity_id=cfg.idp_entity_id,
            )
        elif cfg.enabled and not enforcement_changing:
            audit(org, user, "sso.updated", idp_entity_id=cfg.idp_entity_id)
        return _serialize_sso(cfg, membership)

    return await sync_to_async(_save)()
