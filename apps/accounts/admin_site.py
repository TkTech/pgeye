from __future__ import annotations

import time
from posixpath import normpath
from typing import TYPE_CHECKING, override
from urllib.parse import unquote, urlencode, urlsplit

from allauth.account.authentication import get_authentication_records
from allauth.mfa.models import Authenticator
from django.contrib.admin import AdminSite
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache

if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponse

MFA_MAX_AGE = 12 * 60 * 60


class PgeyeAdminSite(AdminSite):
    def _factors(self, request: HttpRequest) -> dict[int, str]:
        """Read enrolled authenticators once per request."""
        cached = getattr(request, "_admin_factors", None)
        if cached is None:
            factors: dict[int, str] = dict(
                Authenticator.objects.filter(user=request.user).values_list("pk", "type")
            )
            request.__dict__["_admin_factors"] = factors
            return factors
        return cached

    @override
    def has_permission(self, request: HttpRequest) -> bool:
        """Require staff access, TOTP enrollment and recent MFA with an enrolled authenticator."""
        if not super().has_permission(request):
            return False
        factors = self._factors(request)
        now = time.time()
        return Authenticator.Type.TOTP in factors.values() and any(
            record["method"] == "mfa"
            and record.get("id") in factors
            and 0 <= now - record["at"] < MFA_MAX_AGE
            for record in get_authentication_records(request)
        )

    @method_decorator(never_cache)
    @override
    def login(
        self, request: HttpRequest, extra_context: dict[str, object] | None = None
    ) -> HttpResponse:
        """Redirect to the authentication flow and restrict the return URL to the admin site."""
        index = reverse("admin:index")
        destination = request.GET.get("next", index)
        if not destination.startswith(index) or not url_has_allowed_host_and_scheme(
            destination, allowed_hosts=set()
        ):
            destination = index
        else:
            path = normpath(unquote(urlsplit(destination).path).replace("\\", "/"))
            if not (path + "/").startswith(index) or path == reverse("admin:login").rstrip("/"):
                destination = index
        params = {"next": destination}
        if request.user.is_authenticated:
            if not super().has_permission(request):
                raise PermissionDenied
            if self.has_permission(request):
                return redirect(destination)
            if Authenticator.Type.TOTP not in self._factors(request).values():
                return redirect("/app/profile?admin=2fa")
            params["step"] = "reauthenticate"
        elif request.GET.get("error"):
            params["error"] = "social"
        return redirect("/app/admin-login?" + urlencode(params))
