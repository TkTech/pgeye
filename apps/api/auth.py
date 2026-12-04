from __future__ import annotations

import time
from typing import TYPE_CHECKING

from allauth.account.authentication import get_authentication_records
from allauth.mfa.utils import is_mfa_enabled
from asgiref.sync import sync_to_async
from django.conf import settings
from ninja.errors import HttpError
from ninja.utils import check_csrf

from apps.accounts.middleware import require_user

if TYPE_CHECKING:
    from django.http import HttpRequest

    from apps.accounts.middleware import SessionRequest
    from apps.accounts.models import User

# Matches allauth's headless "reauthenticate" flow id, so the SPA's existing
# usePasswordConfirm retry handles our endpoints the same way.
REAUTH_REQUIRED = "reauthentication_required"
REAUTH_NO_CREDENTIAL = "reauthentication_no_credential"


def check_recent_auth(request: HttpRequest, user: User, *, method: str | None = None) -> None:
    """Check the session when the site requires reauthentication.

    :param method: Limit the check to this authentication method when supplied.
    :raises HttpError: No matching authentication record falls within the timeout."""
    if not settings.ACCOUNT_REAUTHENTICATION_REQUIRED:
        return
    now = time.time()
    if any(
        method in (None, record["method"])
        and 0 <= now - record["at"] < settings.ACCOUNT_REAUTHENTICATION_TIMEOUT
        for record in get_authentication_records(request)
    ):
        return
    promptable = user.has_usable_password() or (method is None and is_mfa_enabled(user))
    raise HttpError(401, REAUTH_REQUIRED if promptable else REAUTH_NO_CREDENTIAL)


async def require_recent_auth(request: SessionRequest, *, method: str | None = None) -> None:
    """Check the signed-in user's authentication history, optionally for a specific method."""
    user = await require_user(request)
    await sync_to_async(check_recent_auth)(request, user, method=method)


def enforce_csrf(request: HttpRequest) -> None:
    """CSRF check for a state-changing ``auth=None`` route, which skips the one
    the session auth class performs."""
    if check_csrf(request) is not None:
        raise HttpError(403, "CSRF check failed")
