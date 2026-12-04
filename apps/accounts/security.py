from __future__ import annotations

from typing import TYPE_CHECKING

from allauth.account.signals import (
    email_changed,
    password_changed,
    password_reset,
    user_logged_in,
    user_signed_up,
)
from allauth.mfa.models import Authenticator
from allauth.mfa.signals import (
    authenticator_added,
    authenticator_removed,
    authenticator_reset,
)
from allauth.socialaccount.signals import (
    social_account_added,
    social_account_removed,
)
from django.contrib.auth.signals import user_login_failed
from django.dispatch import receiver

from apps.audit.logger import audit_user

from .models import User
from .sessions import end_sessions

if TYPE_CHECKING:
    from allauth.account.models import EmailAddress
    from allauth.socialaccount.models import SocialAccount, SocialLogin
    from django.http import HttpRequest


def _login_method(sociallogin: SocialLogin | None) -> str:
    """Identify the social provider when present and otherwise record a password login."""
    if sociallogin is not None:
        provider = getattr(sociallogin.account, "provider", "")
        return "saml" if provider.startswith("saml") else (provider or "social")
    return "password"


@receiver(user_logged_in)
def _on_login(
    request: HttpRequest, user: User, sociallogin: SocialLogin | None = None, **kwargs: object
) -> None:
    audit_user(user, "auth.login", method=_login_method(sociallogin))


@receiver(user_login_failed)
def _on_login_failed(
    sender: type | None,
    credentials: dict[str, object],
    request: HttpRequest | None = None,
    **kwargs: object,
) -> None:
    """Record a failed login only when the submitted identifier matches an account."""
    email = (credentials or {}).get("email") or (credentials or {}).get("username")
    if not email:
        return
    user = User.objects.filter(email=str(email).lower()).first()
    if user is not None:
        audit_user(user, "auth.login_failed")


@receiver(user_signed_up)
def _on_signed_up(
    request: HttpRequest, user: User, sociallogin: SocialLogin | None = None, **kwargs: object
) -> None:
    audit_user(user, "auth.signup", method=_login_method(sociallogin))


@receiver(password_changed)
def _on_password_changed(request: HttpRequest, user: User, **kwargs: object) -> None:
    audit_user(user, "auth.password_changed")


@receiver(password_reset)
def _on_password_reset(request: HttpRequest, user: User, **kwargs: object) -> None:
    audit_user(user, "auth.password_reset")


@receiver(email_changed)
def _on_email_changed(
    request: HttpRequest,
    user: User,
    from_email_address: EmailAddress | None,
    to_email_address: EmailAddress | None,
    **kwargs: object,
) -> None:
    audit_user(
        user,
        "auth.email_changed",
        from_email=getattr(from_email_address, "email", ""),
        to_email=getattr(to_email_address, "email", ""),
    )


@receiver(authenticator_added)
def _on_authenticator_added(
    request: HttpRequest, user: User, authenticator: Authenticator, **kwargs: object
) -> None:
    """Record enrollment and handle the additional session requirements for TOTP."""
    audit_user(user, "auth.mfa_added", authenticator_type=authenticator.type)
    if authenticator.type == Authenticator.Type.TOTP:
        end_sessions([user.pk], keep=request.session.session_key)


@receiver(authenticator_removed)
def _on_authenticator_removed(
    request: HttpRequest, user: User, authenticator: Authenticator, **kwargs: object
) -> None:
    audit_user(user, "auth.mfa_removed", authenticator_type=authenticator.type)


@receiver(authenticator_reset)
def _on_authenticator_reset(
    request: HttpRequest, user: User, authenticator: Authenticator, **kwargs: object
) -> None:
    audit_user(user, "auth.mfa_reset", authenticator_type=authenticator.type)


@receiver(social_account_added)
def _on_social_added(request: HttpRequest, sociallogin: SocialLogin, **kwargs: object) -> None:
    from .allauth import account_user

    audit_user(
        account_user(sociallogin.user),
        "auth.social_connected",
        provider=sociallogin.account.provider,
    )


@receiver(social_account_removed)
def _on_social_removed(
    request: HttpRequest, socialaccount: SocialAccount, **kwargs: object
) -> None:
    audit_user(socialaccount.user, "auth.social_disconnected", provider=socialaccount.provider)
