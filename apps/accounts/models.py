from __future__ import annotations

import datetime as dt
import uuid
from typing import TYPE_CHECKING, ClassVar, override

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.db import models
from django.utils import timezone

from apps.billing.plans import Plan, signup_plan_id

if TYPE_CHECKING:
    from collections.abc import Iterable

    from django.db.models.base import ModelBase


class UserManager(BaseUserManager["User"]):
    use_in_migrations = True

    def _create(self, email: str, password: str | None, **extra: object) -> User:
        """Normalize the email and hash the password before saving the user."""
        if not email:
            raise ValueError("Email is required")
        email = self.normalize_email(email).lower()
        user = self.model(email=email, **extra)
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_user(self, email: str, password: str | None = None, **extra: object) -> User:
        extra.setdefault("is_superuser", False)
        return self._create(email, password, **extra)

    def create_superuser(self, email: str, password: str | None = None, **extra: object) -> User:
        extra.setdefault("is_superuser", True)
        extra.setdefault("is_staff", True)
        return self._create(email, password, **extra)


SUPPORTED_LOCALES = [("en", "English")]
SUPPORTED_LOCALE_CODES = frozenset(code for code, _ in SUPPORTED_LOCALES)


class User(AbstractBaseUser, PermissionsMixin):
    """A pgeye user. Identified by email. Belongs to one or more Organizations."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=200, blank=True)
    locale = models.CharField(max_length=16, default="en", choices=SUPPORTED_LOCALES)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    objects = UserManager()

    def __str__(self) -> str:
        return self.email

    def has_verified_email(self) -> bool:
        """Check the verification record for the user's current login address."""
        from allauth.account.models import EmailAddress

        return EmailAddress.objects.filter(
            user=self, email__iexact=self.email, primary=True, verified=True
        ).exists()


class Organization(models.Model):
    """A tenant. Owns Targets, Members, and all collected data."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200)
    slug = models.SlugField(max_length=64, unique=True)
    plan = models.ForeignKey(
        Plan, on_delete=models.PROTECT, default=signup_plan_id, db_column="plan"
    )
    plan_started_at = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(default=timezone.now)
    created_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, related_name="organizations_created"
    )

    def __str__(self) -> str:
        return self.name

    @property
    def plan_ends_at(self) -> dt.datetime | None:
        """Return the end of the assigned term, or None for a permanent plan."""
        if self.plan.duration_days is None:
            return None
        return self.plan_started_at + dt.timedelta(days=self.plan.duration_days)

    @property
    def limits(self) -> Plan:
        """Return the effective plan, including the fallback after the assigned term expires."""
        end = self.plan_ends_at
        if end is not None and timezone.now() >= end:
            fallback = self.plan.expires_to
            if fallback is None:
                raise ValueError("An expiring plan requires a fallback plan")
            return fallback
        return self.plan

    def seats_full(
        self, *, count_pending: bool, exclude_invitation_id: uuid.UUID | None = None
    ) -> bool:
        """Check whether the organization can add another member.

        :param count_pending: Count outstanding invitations against the seat limit.
        :param exclude_invitation_id: Omit this invitation when it becomes a membership.
        """
        limit = self.limits.max_users
        if limit is None:
            return False
        seats = self.memberships.count()
        if count_pending:
            pending = Invitation.objects.pending().filter(organization=self)
            if exclude_invitation_id is not None:
                pending = pending.exclude(pk=exclude_invitation_id)
            seats += pending.count()
        return seats >= limit


class Membership(models.Model):
    """Joins a User to an Organization with a role."""

    if TYPE_CHECKING:
        owner_saml_account_id: int | None

    class Role(models.TextChoices):
        OWNER = "owner", "Owner"
        ADMIN = "admin", "Admin"
        MEMBER = "member", "Member"
        VIEWER = "viewer", "Viewer"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="memberships")
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="memberships"
    )
    role = models.CharField(max_length=16, choices=Role.choices, default=Role.MEMBER)
    owner_saml_account = models.ForeignKey(
        "socialaccount.SocialAccount",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        editable=False,
    )
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "organization"], name="uniq_user_org"),
        ]

    def __str__(self) -> str:
        return f"{self.user.email} @ {self.organization.slug} ({self.role})"

    @override
    def save(
        self,
        force_insert: bool | tuple[ModelBase, ...] = False,
        force_update: bool = False,
        using: str | None = None,
        update_fields: Iterable[str] | None = None,
    ) -> None:
        """Clear the owner-only identity binding when a member changes roles."""
        if self.role != self.Role.OWNER:
            self.owner_saml_account = None
            if update_fields is not None:
                update_fields = {*update_fields, "owner_saml_account"}
        super().save(
            force_insert=force_insert,
            force_update=force_update,
            using=using,
            update_fields=update_fields,
        )


class OrganizationDomain(models.Model):
    """A domain an org claims for SSO trust, proven via a DNS TXT record.

    SAML assertions are only honored for emails under an org's verified
    domains - an IdP can otherwise assert any address, which in a
    global-account model would allow cross-tenant takeover. A domain can be
    verified by at most one org; unverified claims may coexist.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(Organization, on_delete=models.CASCADE, related_name="domains")
    domain = models.CharField(max_length=253)
    verification_token = models.CharField(max_length=64)
    verified_at = models.DateTimeField(null=True, blank=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    check_failing_since = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["organization", "domain"], name="uniq_org_domain"),
            models.UniqueConstraint(
                fields=["domain"],
                condition=models.Q(verified_at__isnull=False),
                name="uniq_verified_domain",
            ),
        ]

    def __str__(self) -> str:
        state = "verified" if self.verified_at else "pending"
        return f"{self.domain} ({self.organization.slug}, {state})"

    @property
    def is_verified(self) -> bool:
        return self.verified_at is not None

    @property
    def txt_record_value(self) -> str:
        return f"pgeye-verification={self.verification_token}"


class OrganizationSSOConfigQuerySet(models.QuerySet["OrganizationSSOConfig"]):
    def live(self) -> OrganizationSSOConfigQuerySet:
        return self.filter(enabled=True)

    def enforcing(self) -> OrganizationSSOConfigQuerySet:
        """The SSO requirement is in force, not merely configured."""
        return self.live().filter(require_sso=True)


class OrganizationSSOConfig(models.Model):
    """Per-org SAML single sign-on.

    Wraps an allauth ``SocialApp`` (provider="saml", client_id=org slug):
    this row is the org-scoped source of truth the SSO tab edits; applying
    it writes the SocialApp allauth actually authenticates against. Common
    providers (Okta, Entra, Google Workspace) and custom IdPs are the same
    config with different metadata.
    """

    class DefaultRole(models.TextChoices):
        MEMBER = "member", "Member"
        VIEWER = "viewer", "Viewer"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.OneToOneField(
        Organization, on_delete=models.CASCADE, related_name="sso_config"
    )
    enabled = models.BooleanField(default=False)
    idp_entity_id = models.CharField(max_length=500, blank=True)
    idp_sso_url = models.URLField(max_length=500, blank=True)
    idp_x509cert = models.TextField(blank=True)
    auto_join = models.BooleanField(default=True)
    require_sso = models.BooleanField(default=False)
    default_role = models.CharField(
        max_length=16, choices=DefaultRole.choices, default=DefaultRole.MEMBER
    )
    updated_at = models.DateTimeField(default=timezone.now)

    objects = OrganizationSSOConfigQuerySet.as_manager()

    def __str__(self) -> str:
        return f"sso({self.organization.slug}, enabled={self.enabled})"

    @property
    def idp_settings(self) -> dict[str, str]:
        return {
            "entity_id": self.idp_entity_id,
            "sso_url": self.idp_sso_url,
            "x509cert": self.idp_x509cert,
        }


class InvitationQuerySet(models.QuerySet["Invitation"]):
    def open(self) -> InvitationQuerySet:
        """Neither accepted nor revoked; may be past expiry."""
        return self.filter(accepted_at__isnull=True, revoked_at__isnull=True)

    def pending(self) -> InvitationQuerySet:
        """Open and still inside its expiry window."""
        from .permissions import invitable_roles, verified_inviter_memberships

        issuer = verified_inviter_memberships(
            models.OuterRef("organization_id"), models.OuterRef("invited_by_id")
        )
        grants = models.Q(pk__in=[])
        for issuer_role in Membership.Role:
            grants |= models.Q(issuer_role=issuer_role, role__in=invitable_roles(issuer_role))
        return (
            self.open()
            .alias(issuer_role=issuer.values("role")[:1])
            .filter(grants, expires_at__gt=timezone.now())
        )


class Invitation(models.Model):
    """An invitation stores the token digest. It grants membership only while open, unexpired
    and backed by an inviter who can still grant the role.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="invitations"
    )
    email = models.EmailField()
    role = models.CharField(max_length=16, choices=Membership.Role.choices)
    token_hash = models.CharField(max_length=64, unique=True, blank=True)
    invited_by = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, related_name="invitations_sent"
    )
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    accepted_at = models.DateTimeField(null=True, blank=True)
    accepted_by = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invitations_accepted",
    )
    created_at = models.DateTimeField(default=timezone.now)

    objects = InvitationQuerySet.as_manager()

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["organization", "email"],
                condition=models.Q(accepted_at__isnull=True, revoked_at__isnull=True),
                name="uniq_pending_invite",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "-created_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.email} → {self.organization.slug} ({self.role})"
