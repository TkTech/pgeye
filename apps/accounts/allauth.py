from __future__ import annotations

import re
from typing import TYPE_CHECKING, override

from allauth.account.adapter import DefaultAccountAdapter
from allauth.account.models import EmailAddress
from allauth.account.signals import user_logged_in, user_signed_up
from allauth.core.exceptions import ImmediateHttpResponse
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.providers.base import AuthProcess
from django import forms
from django.conf import settings
from django.db import transaction
from django.db.models.signals import pre_delete
from django.dispatch import receiver
from django.http import HttpResponseForbidden, HttpResponseRedirect
from django.utils.text import slugify
from ninja.errors import HttpError

from apps.api.auth import check_recent_auth
from apps.audit.logger import audit

from . import domains as domains_service
from . import enforcement
from .models import Membership, Organization, OrganizationSSOConfig, User

if TYPE_CHECKING:
    from allauth.socialaccount.models import SocialLogin
    from allauth.socialaccount.providers.base import Provider
    from django.contrib.auth.base_user import AbstractBaseUser
    from django.forms import BaseForm
    from django.http import HttpRequest


def account_user(user: AbstractBaseUser | None) -> User:
    """Resolve an allauth principal to the configured Django user model."""
    if isinstance(user, User):
        return user
    raise ValueError("Expected an account from the configured user model")


def slugify_unique(base: str) -> str:
    """Append a numeric suffix until the organization slug is available."""
    candidate = slugify(base) or "org"
    candidate = re.sub(r"-+", "-", candidate)[:48].strip("-") or "org"
    n = 0
    while Organization.objects.filter(slug=candidate if n == 0 else f"{candidate}-{n}").exists():
        n += 1
    return candidate if n == 0 else f"{candidate}-{n}"


def saml_org(sociallogin: SocialLogin | None) -> Organization | None:
    """The org whose IdP produced this sociallogin, or None if not SAML.

    SocialAccount.provider stores the app's provider_id (we set
    ``saml_<slug>``), so the app - and through its client_id, the org -
    is recoverable from the account alone.
    """
    if sociallogin is None:
        return None
    provider_str = sociallogin.account.provider or ""
    if not provider_str.startswith("saml"):
        return None
    from allauth.socialaccount.models import SocialApp

    apps = SocialApp.objects.filter(provider="saml", provider_id=provider_str)
    if sociallogin.provider is not None:
        if sociallogin.provider.app is None:
            raise _sso_login_error("social")
        apps = apps.filter(pk=sociallogin.provider.app.pk)
    app = apps.first()
    if app is not None:
        org = Organization.objects.filter(slug=app.client_id, sso_config__enabled=True).first()
        if org is not None and app.settings.get("organization_id") == str(org.pk):
            return org
    raise _sso_login_error("social")


@receiver(pre_delete, sender=Organization)
def retire_org_saml_provider(
    sender: type[Organization] | None, instance: Organization, using: str, **kwargs: object
) -> None:
    """Remove the organization's SAML identities and provider from the database that held the
    organization.
    """
    from allauth.socialaccount.models import SocialAccount, SocialApp

    SocialAccount.objects.using(using).filter(provider=f"saml_{instance.slug}").delete()
    SocialApp.objects.using(using).filter(provider="saml", client_id=instance.slug).delete()


def _sso_login_error(reason: str, *, linking: bool = False) -> ImmediateHttpResponse:
    """Redirect a failed SSO attempt to the login or account-linking page."""
    base = settings.PGEYE_PUBLIC_URL.rstrip("/")
    path = "/app/org/sso" if linking else "/login"
    return ImmediateHttpResponse(HttpResponseRedirect(f"{base}{path}?error={reason}"))


class AccountAdapter(DefaultAccountAdapter):
    @override
    def is_open_for_signup(self, request: HttpRequest) -> bool:
        """Check whether the signup policy admits this registration."""
        return settings.PGEYE_SIGNUP_MODE == "open"

    @override
    def authenticate(self, request: HttpRequest, **credentials: object) -> User | None:
        """Apply the organization's SSO policy after the password check."""
        email = credentials.get("email")
        org = enforcement.enforcing_org_for_email(email) if isinstance(email, str) else None
        principal = super().authenticate(request, **credentials)
        user = account_user(principal) if principal is not None else None
        if org is not None and not enforcement.is_exempt(org, user):
            raise forms.ValidationError(enforcement.SSO_REQUIRED_MESSAGE)
        return user

    @override
    def clean_email(self, email: str) -> str:
        """Restrict email changes for accounts subject to SSO enforcement."""
        user = getattr(self.request, "user", None)
        if (
            user is not None
            and user.is_authenticated
            and enforcement.enforcing_org_for_user(user) is not None
        ):
            raise forms.ValidationError(enforcement.SSO_REQUIRED_MESSAGE)
        return super().clean_email(email)

    @override
    def send_password_reset_mail(
        self, user: AbstractBaseUser, email: str, context: dict[str, object]
    ) -> None:
        """Suppress password resets for accounts that must use SSO."""
        if enforcement.enforcing_org_for_user(account_user(user)) is not None:
            self.send_mail("account/email/password_reset_sso_required", email, context)
            return
        super().send_password_reset_mail(user, email, context)


@transaction.atomic
def _link_owner_identity(
    request: HttpRequest, membership: Membership, sociallogin: SocialLogin
) -> None:
    """Bind a SAML identity to the signed-in owner under the organization's SSO policy."""
    user = request.user
    if (
        not isinstance(user, User)
        or user.pk != membership.user_id
        or not user.has_usable_password()
    ):
        raise _sso_login_error("sso_owner", linking=True)
    try:
        check_recent_auth(request, user, method="password")
    except HttpError:
        raise _sso_login_error("sso_owner", linking=True) from None
    cfg = (
        OrganizationSSOConfig.objects.select_for_update()
        .filter(organization_id=membership.organization_id, enabled=True)
        .first()
    )
    provider = sociallogin.provider
    if (
        cfg is None
        or provider is None
        or provider.app is None
        or cfg.idp_settings != provider.app.settings.get("idp")
    ):
        raise _sso_login_error("sso_owner", linking=True)
    if not sociallogin.account.pk:
        sociallogin.connect(request, user)
    if not Membership.objects.filter(
        pk=membership.pk, user=user, role=Membership.Role.OWNER
    ).update(owner_saml_account=sociallogin.account):
        raise _sso_login_error("sso_owner", linking=True)


class SocialAdapter(DefaultSocialAccountAdapter):
    @override
    def is_open_for_signup(self, request: HttpRequest, sociallogin: SocialLogin) -> bool:
        """Check whether the signup policy admits this registration."""
        org = saml_org(sociallogin)
        if org is not None:
            cfg = OrganizationSSOConfig.objects.filter(organization=org).first()
            return bool(
                cfg and cfg.enabled and cfg.auto_join and not org.seats_full(count_pending=True)
            )
        return settings.PGEYE_SIGNUP_MODE == "open"

    @transaction.atomic
    @override
    def save_user(
        self, request: HttpRequest, sociallogin: SocialLogin, form: BaseForm | None = None
    ) -> User:
        """Attach the new SAML user to the provider's organization."""
        user = account_user(super().save_user(request, sociallogin, form))
        _ensure_saml_membership(request, user, sociallogin, signup=True)
        return user

    @override
    def pre_social_login(self, request: HttpRequest, sociallogin: SocialLogin) -> None:
        """Check the identity and organization before allauth links or signs in the user."""
        if sociallogin.state.get("process") == AuthProcess.CONNECT and (
            not isinstance(request.user, User)
            or not EmailAddress.objects.filter(
                user=request.user, primary=True, verified=True, email__iexact=request.user.email
            ).exists()
        ):
            raise ImmediateHttpResponse(
                HttpResponseForbidden("Verify your primary email before connecting a provider.")
            )
        principal = account_user(sociallogin.user)
        email = principal.email.lower()
        org = saml_org(sociallogin)
        if org is not None:
            asserted = next((a.email for a in sociallogin.email_addresses if a.primary), "")
            if not all(
                addr and domains_service.email_under_verified_domain(org, addr)
                for addr in (asserted, email)
            ):
                raise _sso_login_error("sso_domain")
            if any(domains_service.domain_check_paused(org, addr) for addr in (asserted, email)):
                raise _sso_login_error("sso_paused")
            connecting = sociallogin.state.get("process") == AuthProcess.CONNECT
            if connecting and (
                not isinstance(request.user, User)
                or request.user.email.casefold() != asserted.casefold()
            ):
                raise _sso_login_error("sso_domain", linking=True)
            owners = Membership.objects.filter(organization=org, role=Membership.Role.OWNER)
            owner = owners.filter(user__email__iexact=asserted).first()
            if owner is None and sociallogin.is_existing:
                owner = owners.filter(user=sociallogin.user).first()
            if owner is not None:
                if email != asserted.lower() or principal.pk != owner.user_id:
                    raise _sso_login_error("sso_owner")
                if connecting:
                    _link_owner_identity(request, owner, sociallogin)
                elif (
                    not sociallogin.account.pk
                    or owner.owner_saml_account_id != sociallogin.account.pk
                ):
                    raise _sso_login_error("sso_owner")
            elif not sociallogin.is_existing and org.seats_full(count_pending=True):
                raise _sso_login_error("sso_seats")
            return
        enforcing = enforcement.enforcing_org_for_email(email) if email else None
        if enforcing is not None:
            existing = User.objects.filter(email=email).first()
            if not enforcement.is_exempt(enforcing, existing):
                raise _sso_login_error("sso_required")

    @override
    def list_providers(self, request: HttpRequest) -> list[Provider]:
        """Offer SAML through organization discovery instead of the public provider list."""
        return [p for p in super().list_providers(request) if p.id != "saml"]

    @override
    def populate_user(
        self, request: HttpRequest, sociallogin: SocialLogin, data: dict[str, object]
    ) -> User:
        """Fill an empty display name from the identity provider's profile."""
        user = account_user(super().populate_user(request, sociallogin, data))
        name = data.get("name")
        if not user.full_name and isinstance(name, str):
            user.full_name = name.strip()
        return user


class SignupExtraForm(forms.Form):
    full_name = forms.CharField(max_length=200, required=False)
    organization_name = forms.CharField(max_length=200, required=False)

    @override
    def clean(self) -> dict[str, object]:
        """Validate signup fields against the organization's domain and registration policy."""
        cleaned = super().clean() or {}
        email = (cleaned.get("email") or "").strip().lower()
        sociallogin = getattr(self, "sociallogin", None)
        org = saml_org(sociallogin)
        if org is not None and sociallogin is not None:
            if (
                not email
                or email != (sociallogin.user.email or "").strip().lower()
                or not domains_service.email_under_verified_domain(org, email)
                or domains_service.domain_check_paused(org, email)
            ):
                raise forms.ValidationError("Use the verified email from your identity provider.")
        elif email and enforcement.enforcing_org_for_email(email) is not None:
            raise forms.ValidationError(enforcement.SSO_REQUIRED_MESSAGE)
        return cleaned

    def signup(self, request: HttpRequest, user: User) -> None:
        """Save the display name and pass the organization name to the signup handler."""
        full_name = (self.cleaned_data.get("full_name") or "").strip()
        if full_name and user.full_name != full_name:
            user.full_name = full_name
            user.save(update_fields=["full_name"])
        request.__dict__["_pgeye_org_name"] = (
            self.cleaned_data.get("organization_name") or ""
        ).strip()


def _ensure_saml_membership(
    request: HttpRequest, user: User, sociallogin: SocialLogin | None, *, signup: bool = False
) -> bool:
    """JIT: join the asserting org (default role) when auto-join is on.
    Returns True when this login belongs to a SAML org."""
    org = saml_org(sociallogin)
    if org is None:
        return False
    member = Membership.objects.filter(user=user, organization=org).exists()
    if not member:
        with transaction.atomic():
            org = Organization.objects.select_for_update().get(pk=org.pk)
            cfg = OrganizationSSOConfig.objects.filter(organization=org, enabled=True).first()
            if cfg and cfg.auto_join and not org.seats_full(count_pending=True):
                membership, created = Membership.objects.get_or_create(
                    user=user, organization=org, defaults={"role": cfg.default_role}
                )
                member = True
                if created:
                    audit(
                        org,
                        user,
                        "member.joined_via_sso",
                        target=membership,
                        label=user.email,
                        role=membership.role,
                    )
            elif signup:
                raise _sso_login_error("sso_seats" if cfg and cfg.auto_join else "social")
    if request is not None and hasattr(request, "session") and member:
        request.session["active_org"] = org.slug
    return True


@receiver(user_signed_up)
def create_default_organization(
    request: HttpRequest, user: User, sociallogin: SocialLogin | None = None, **kwargs: object
) -> None:
    """Give a new user an owner membership unless signup already supplied an organization."""
    if _ensure_saml_membership(request, user, sociallogin):
        return
    if Membership.objects.filter(user=user).exists():
        return
    org_name = getattr(request, "_pgeye_org_name", "") or "My Organization"
    org = Organization.objects.create(name=org_name, slug=slugify_unique(org_name), created_by=user)
    Membership.objects.create(user=user, organization=org, role=Membership.Role.OWNER)
    audit(org, user, "org.created", label=org.name)
    if request is not None and hasattr(request, "session"):
        request.session["active_org"] = org.slug


@receiver(user_logged_in)
def saml_login_membership(
    request: HttpRequest, user: User, sociallogin: SocialLogin | None = None, **kwargs: object
) -> None:
    _ensure_saml_membership(request, user, sociallogin)
