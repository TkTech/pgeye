from __future__ import annotations

from typing import TYPE_CHECKING, TypedDict

from allauth.socialaccount.models import SocialApp
from django.conf import settings

from apps.audit.logger import audit

from .domains import verified_domains
from .models import OrganizationSSOConfig

if TYPE_CHECKING:
    from apps.accounts.models import Organization, User

_ATTRIBUTE_MAPPING = {
    "uid": [
        "urn:oasis:names:tc:SAML:attribute:subject-id",
        "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/nameidentifier",
    ],
    "email": [
        "urn:oid:0.9.2342.19200300.100.1.3",
        "http://schemas.xmlsoap.org/ws/2005/05/identity/claims/emailaddress",
        "email",
    ],
}


class ServiceProviderUrls(TypedDict):
    sp_entity_id: str
    sp_metadata_url: str
    sp_acs_url: str
    login_url: str


def sp_urls(slug: str) -> ServiceProviderUrls:
    """Build the public SAML service-provider URLs from the organization slug."""
    base = settings.PGEYE_PUBLIC_URL.rstrip("/")
    return {
        "sp_entity_id": f"{base}/accounts/saml/{slug}/metadata/",
        "sp_metadata_url": f"{base}/accounts/saml/{slug}/metadata/",
        "sp_acs_url": f"{base}/accounts/saml/{slug}/acs/",
        "login_url": f"{base}/login?saml={slug}",
    }


def disable_sso_without_domain(org: Organization, actor: User | None, reason: str) -> bool:
    """SAML trust hangs off a verified domain: with none left, switch SSO off."""
    if verified_domains(org):
        return False
    cfg = OrganizationSSOConfig.objects.filter(organization=org, enabled=True).first()
    if cfg is None:
        return False
    cfg.enabled = False
    cfg.save(update_fields=["enabled"])
    apply_sso_config(cfg)
    audit(org, actor, "sso.disabled", reason=reason)
    return True


def apply_sso_config(cfg: OrganizationSSOConfig) -> None:
    """Synchronize the allauth SAML provider with the organization's SSO settings."""
    slug = cfg.organization.slug
    if not cfg.enabled:
        SocialApp.objects.filter(provider="saml", client_id=slug).delete()
        return
    SocialApp.objects.update_or_create(
        provider="saml",
        client_id=slug,
        defaults={
            "provider_id": f"saml_{slug}",
            "name": f"{cfg.organization.name} SSO",
            "settings": {
                "organization_id": str(cfg.organization_id),
                "idp": cfg.idp_settings,
                "attribute_mapping": _ATTRIBUTE_MAPPING,
                "verified_email": True,
                # Require the assertion itself to be signed, not merely the
                # response envelope - harder to wrap, and python3-saml would
                # otherwise accept an assertion signed only at the response
                # level (its default leaves want_assertion_signed off).
                "advanced": {"want_assertion_signed": True},
            },
        },
    )
