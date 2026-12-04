from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from chancy import job

from . import domains as domains_service
from . import emails
from .models import Invitation, OrganizationDomain
from .sso import disable_sso_without_domain

if TYPE_CHECKING:
    from apps.accounts.models import Organization

log = logging.getLogger("pgeye.accounts")


def _recheck_sync() -> None:
    """Recheck organization domain proofs and handle changes in verification."""
    for record in OrganizationDomain.objects.select_related("organization").filter(
        verified_at__isnull=False
    ):
        org = record.organization
        was_paused = record.check_failing_since is not None
        still_verified = domains_service.check_verification(record)
        if record.check_failing_since is not None:
            if not was_paused:
                _alert_owners(org, record.domain)
                log.warning(
                    "Domain %s (%s) failed re-verification; SSO paused, owners alerted.",
                    record.domain,
                    org.slug,
                )
            continue
        if still_verified:
            continue
        if disable_sso_without_domain(org, None, "verified domain lost"):
            log.warning("Disabled SSO for %s: last verified domain lost.", org.slug)


def _alert_owners(org: Organization, domain: str) -> None:
    """Notify organization owners when their domain needs attention."""
    from django.conf import settings
    from django.core.mail import send_mail

    from .models import Membership

    owner_emails = list(
        Membership.objects.filter(organization=org, role=Membership.Role.OWNER).values_list(
            "user__email", flat=True
        )
    )
    if not owner_emails:
        return
    send_mail(
        subject=f"[pgeye] Action needed: SSO paused, domain verification failing for {domain}",
        message=(
            f"Hi,\n\n"
            f"The DNS verification record for {domain} could not be found. "
            f"Because your organization ({org.name}) requires single sign-on, "
            f"SSO sign-ins for this domain are paused until verification "
            f"succeeds again - a missing record can mean the domain changed "
            f"hands, so pgeye will not accept identity assertions for it.\n\n"
            f"Members under {domain} cannot sign in right now. Restore the "
            f"TXT record and run a check from Settings > Single sign-on, or "
            f"sign in with your owner password to turn the requirement off.\n\n"
            f"- The pgeye team\n"
        ),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=owner_emails,
        fail_silently=True,
    )


@job(queue="priority")
def send_invitation(invitation_id: str) -> None:
    """Send an invitation only while it remains pending."""
    invitation = (
        Invitation.objects.pending()
        .select_related("organization", "invited_by")
        .filter(pk=invitation_id)
        .first()
    )
    if invitation is not None:
        emails.issue_invitation_token(invitation)


@job(queue="default")
def recheck_domains() -> None:
    _recheck_sync()
