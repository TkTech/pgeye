from __future__ import annotations

import datetime as dt
import logging
import re
import secrets

import dns.exception
import dns.resolver
from django.conf import settings
from django.utils import timezone

from apps.audit.logger import audit

from .models import Organization, OrganizationDomain, OrganizationSSOConfig

log = logging.getLogger("pgeye.accounts")


class DomainLookupError(Exception):
    """The resolver could not answer (timeout, SERVFAIL, network). Distinct
    from a definitive 'no such record', which returns an empty list - a
    failed lookup is not evidence the TXT record is gone."""


def _pause_grace() -> dt.timedelta:
    return dt.timedelta(hours=getattr(settings, "PGEYE_SSO_PAUSE_GRACE_HOURS", 24))


_DOMAIN_RE = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")

BLOCKED_DOMAINS = {
    "gmail.com",
    "googlemail.com",
    "outlook.com",
    "hotmail.com",
    "live.com",
    "yahoo.com",
    "icloud.com",
    "proton.me",
    "protonmail.com",
}


def normalize_domain(raw: str) -> str | None:
    """Extract a DNS name and reject invalid or blocked domains."""
    domain = raw.strip().lower().rstrip(".")
    if domain.startswith("http://") or domain.startswith("https://"):
        domain = domain.split("//", 1)[1]
    domain = domain.split("/", 1)[0].split("@")[-1]
    if not _DOMAIN_RE.match(domain) or domain in BLOCKED_DOMAINS:
        return None
    return domain


def new_token() -> str:
    return secrets.token_urlsafe(24)


def lookup_txt(domain: str) -> list[str]:
    """All TXT strings at the apex.

    An empty list means the resolver answered and the record is absent
    (NXDOMAIN / no TXT). A resolver failure raises DomainLookupError - the
    caller must not treat that as "record gone".
    """
    try:
        answers = dns.resolver.resolve(domain, "TXT", lifetime=5.0)
    except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
        return []
    except (dns.exception.DNSException, OSError) as exc:
        raise DomainLookupError(str(exc)) from exc
    values: list[str] = []
    for answer in answers:
        values.append(b"".join(answer.strings).decode("utf-8", "replace"))
    return values


def email_domain(email: str) -> str:
    return email.rsplit("@", 1)[-1].strip().lower() if "@" in email else ""


def sso_for_email(email: str) -> OrganizationSSOConfig | None:
    """The live SSO config of the org holding the verified claim on this
    email's domain, if any."""
    domain = email_domain(email)
    if not domain:
        return None
    return (
        OrganizationSSOConfig.objects.live()
        .select_related("organization")
        .filter(
            organization__domains__domain=domain,
            organization__domains__verified_at__isnull=False,
        )
        .first()
    )


def check_verification(record: OrganizationDomain) -> bool:
    """Verify the DNS record and audit state changes. Resolver failures preserve the current
    state. If an enforced domain loses its record, retain the claim and start the grace
    period before pausing SAML.
    """
    now = timezone.now()
    record.last_checked_at = now
    try:
        values = lookup_txt(record.domain)
    except DomainLookupError:
        record.save(update_fields=["last_checked_at"])
        return record.is_verified
    found = record.txt_record_value in values
    was_verified = record.is_verified
    if found and not was_verified:
        conflict = (
            OrganizationDomain.objects.filter(domain=record.domain, verified_at__isnull=False)
            .exclude(pk=record.pk)
            .exists()
        )
        if not conflict:
            record.verified_at = now
            audit(
                record.organization,
                None,
                "domain.verified",
                label=record.domain,
            )
    elif not found and was_verified:
        enforcing = OrganizationSSOConfig.objects.enforcing()
        if enforcing.filter(organization=record.organization).exists():
            if record.check_failing_since is None:
                record.check_failing_since = now
                audit(record.organization, None, "sso.domain_check_failed", label=record.domain)
        else:
            record.verified_at = None
            record.check_failing_since = None
            audit(record.organization, None, "domain.unverified", label=record.domain)
    if found and record.check_failing_since is not None:
        record.check_failing_since = None
        audit(record.organization, None, "sso.domain_check_recovered", label=record.domain)
    record.save(update_fields=["verified_at", "last_checked_at", "check_failing_since"])
    return record.is_verified


def verified_domains(org: Organization) -> set[str]:
    return set(
        OrganizationDomain.objects.filter(organization=org, verified_at__isnull=False).values_list(
            "domain", flat=True
        )
    )


def email_under_verified_domain(org: Organization, email: str) -> bool:
    return email_domain(email) in verified_domains(org)


def domain_check_paused(org: Organization, email: str) -> bool:
    """Check whether verification of the email domain has entered its grace period."""
    domain = email_domain(email)
    if not domain:
        return False
    return OrganizationDomain.objects.filter(
        organization=org,
        domain=domain,
        verified_at__isnull=False,
        check_failing_since__lte=timezone.now() - _pause_grace(),
    ).exists()


def org_has_paused_domain(org: Organization) -> bool:
    """Any verified domain whose failing check has outlasted the grace window
    and is now actually blocking sign-ins."""
    return OrganizationDomain.objects.filter(
        organization=org,
        verified_at__isnull=False,
        check_failing_since__lte=timezone.now() - _pause_grace(),
    ).exists()
