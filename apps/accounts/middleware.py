from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from asgiref.sync import markcoroutinefunction, sync_to_async
from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.http import HttpRequest
from ninja.errors import HttpError

from .models import Membership, User

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from django.http import HttpResponse

    from apps.accounts.models import Organization
    from apps.billing.plans import Plan

_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "connect-src {connect_src}; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)
_CSP_ADMIN = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)
_PERMISSIONS_POLICY = "geolocation=(), camera=(), microphone=(), payment=(), usb=()"


class SessionRequest(HttpRequest):
    organization: Organization | None
    membership: Membership | None
    plan_limits: Plan | None


async def session_user(request: HttpRequest) -> User | AnonymousUser:
    """Resolve Django's session principal to the configured user model."""
    user = await request.auser()
    if isinstance(user, (User, AnonymousUser)):
        return user
    raise TypeError("Authentication backend returned an unexpected user model")


async def require_user(request: HttpRequest) -> User:
    """Return the account for an authenticated API request."""
    user = await session_user(request)
    if not isinstance(user, User):
        raise HttpError(401, "Authentication required.")
    return user


class SecurityHeadersMiddleware:
    async_capable = True
    sync_capable = False

    def __init__(self, get_response: Callable[[HttpRequest], Awaitable[HttpResponse]]) -> None:
        sources = ["'self'"]
        if settings.PGEYE_UMAMI_SITE_ID:
            sources.append("https://gateway.umami.is")
        if settings.PGEYE_FRONTEND_SENTRY_DSN:
            dsn = urlsplit(settings.PGEYE_FRONTEND_SENTRY_DSN)
            sources.append(f"{dsn.scheme}://{dsn.netloc.rsplit('@', 1)[-1]}")
        self.csp = _CSP.format(connect_src=" ".join(sources))
        self.get_response = get_response
        markcoroutinefunction(self)

    async def __call__(self, request: HttpRequest) -> HttpResponse:
        """Apply response security headers with the policy appropriate to the admin site."""
        response = await self.get_response(request)
        # WhiteNoise omits CSP on 304 responses. A cached worker needs the same policy.
        if (
            request.path == f"{settings.STATIC_URL}spa/pgwhatif/worker.mjs"
            and response.status_code in (200, 206, 304)
        ):
            response.setdefault(
                "Content-Security-Policy",
                "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; connect-src 'self'",
            )
        elif request.path.rstrip("/") == "/app/query-lab":
            response.setdefault("Content-Security-Policy", _CSP.format(connect_src="'self'"))
            response.setdefault("Referrer-Policy", "no-referrer")
        elif request.path.startswith("/admin/"):
            response.setdefault("Content-Security-Policy", _CSP_ADMIN)
        else:
            response.setdefault("Content-Security-Policy", self.csp)
        response.setdefault("Permissions-Policy", _PERMISSIONS_POLICY)
        return response


class OrganizationMiddleware:
    async_capable = True
    sync_capable = False

    def __init__(self, get_response: Callable[[HttpRequest], Awaitable[HttpResponse]]) -> None:
        self.get_response = get_response
        markcoroutinefunction(self)

    async def __call__(self, request: SessionRequest) -> HttpResponse:
        """Resolve the session's active membership and attach its organization and plan to the
        request.
        """
        request.organization = None
        request.membership = None
        request.plan_limits = None

        user = await request.auser() if hasattr(request, "auser") else request.user
        if user.is_authenticated:
            slug = request.headers.get("X-Pgeye-Org") or request.session.get("active_org")
            if slug:
                membership = await sync_to_async(
                    lambda: (
                        Membership.objects.select_related("organization__plan__expires_to")
                        .filter(user=user, organization__slug=slug)
                        .first()
                    )
                )()
                if membership:
                    request.organization = membership.organization
                    request.membership = membership
                    request.plan_limits = membership.organization.limits
        return await self.get_response(request)
