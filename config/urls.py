from __future__ import annotations

from typing import TYPE_CHECKING

from django.contrib import admin
from django.http import HttpResponseRedirect
from django.urls import include, path
from django.views.generic import TemplateView

from apps.billing.webhooks import stripe_webhook
from config.api import api

if TYPE_CHECKING:
    from collections.abc import Callable

    from django.http import HttpRequest

admin.site.site_header = "pgeye admin"
admin.site.site_title = "pgeye admin"
admin.site.index_title = "Operations dashboard"
admin.site.empty_value_display = "-"


def _redirect_to_app(target_path: str) -> Callable[..., HttpResponseRedirect]:
    """Builder for redirects that send a short URL to its /app/* equivalent
    while preserving any query string. Used for sharable links (email
    verification, password reset, invitation acceptance) so the email body
    can use the shorter form."""

    def view(request: HttpRequest, tail: str = "") -> HttpResponseRedirect:
        """Preserve the request's query string when redirecting into the SPA."""
        qs = request.META.get("QUERY_STRING", "")
        url = f"/app{target_path}{tail}"
        if qs:
            url = f"{url}?{qs}"
        return HttpResponseRedirect(url)

    return view


spa_view = TemplateView.as_view(template_name="spa.html")


urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/", api.urls),
    path("api/ingest/", include("apps.ingest.urls")),
    path("_allauth/", include("allauth.headless.urls")),
    path("accounts/", include("allauth.urls")),
    path("webhooks/stripe", stripe_webhook, name="stripe-webhook"),
    path("login", _redirect_to_app("/login")),
    path("signup", _redirect_to_app("/signup")),
    path("forgot", _redirect_to_app("/forgot")),
    path("reset", _redirect_to_app("/reset")),
    path("verify-email", _redirect_to_app("/verify-email")),
    path("accept-invite/<path:tail>", _redirect_to_app("/accept-invite/")),
    path("profile", _redirect_to_app("/profile")),
    path("app/query-lab", spa_view, {"public_lab": True}, name="public-query-lab"),
    path("app/query-lab/", spa_view, {"public_lab": True}),
    path("app/", spa_view, name="spa"),
    path("app/<path:_>", spa_view),
    path("", include("apps.marketing.urls")),
]
