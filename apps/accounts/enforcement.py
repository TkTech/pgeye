from __future__ import annotations

from django.db.models import Q

from .domains import sso_for_email
from .models import Membership, Organization, OrganizationDomain, User
from .sessions import end_sessions

SSO_REQUIRED_MESSAGE = (
    "Your organization requires single sign-on. Sign in through your identity provider."
)


def enforcing_org_for_email(email: str) -> Organization | None:
    cfg = sso_for_email(email)
    return cfg.organization if cfg is not None and cfg.require_sso else None


def is_exempt(org: Organization, user: User | None) -> bool:
    """Check whether the user qualifies for the organization's owner exemption."""
    if user is None:
        return False
    return Membership.objects.filter(
        user=user, organization=org, role=Membership.Role.OWNER
    ).exists()


def enforcing_org_for_user(user: User) -> Organization | None:
    """The org whose SSO this user must use, or None if unrestricted."""
    org = enforcing_org_for_email(user.email)
    if org is None or is_exempt(org, user):
        return None
    return org


def end_sessions_if_enforced(user: User) -> int:
    """For a user who may have just lost an exemption (demoted or removed
    owner): their password sessions must not outlive it."""
    return end_sessions([user.pk]) if enforcing_org_for_user(user) is not None else 0


def flush_enforced_sessions(org: Organization) -> int:
    """Kill active sessions of everyone ``org`` now enforces, so enabling the
    requirement cuts off password sessions instead of letting them ride out
    the cookie lifetime. Owners (break-glass) are spared. Returns the count.
    """
    domains = OrganizationDomain.objects.filter(
        organization=org, verified_at__isnull=False
    ).values_list("domain", flat=True)
    domain_q = Q()
    for domain in domains:
        domain_q |= Q(email__iendswith=f"@{domain}")
    if not domain_q:
        return 0
    owners = Membership.objects.filter(organization=org, role=Membership.Role.OWNER)
    enforced = User.objects.filter(domain_q).exclude(pk__in=owners.values("user_id"))
    return end_sessions(enforced.values_list("pk", flat=True))
