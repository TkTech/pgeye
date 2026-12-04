from __future__ import annotations

from typing import TYPE_CHECKING

from django.conf import settings
from django.db import models
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render

from apps.billing.models import Plan

if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponse


def _page_context() -> dict[str, bool]:
    """Return the hosted site's template context or a 404 when the site is disabled."""
    if not settings.PGEYE_MARKETING_ENABLED:
        raise Http404
    return {"signup_open": settings.PGEYE_SIGNUP_MODE == "open"}


def landing(request: HttpRequest) -> HttpResponse:
    """Send authenticated users to the portal and show anonymous visitors the public homepage."""
    if not settings.PGEYE_MARKETING_ENABLED or request.user.is_authenticated:
        return HttpResponseRedirect("/app/")
    return render(request, "marketing/landing.html", _page_context())


def pricing(request: HttpRequest) -> HttpResponse:
    """Render public offers from the plan catalog with the current trial terms."""
    return render(
        request,
        "marketing/pricing.html",
        {
            **_page_context(),
            "offers": Plan.objects.filter(public=True).order_by(
                models.Case(
                    models.When(slug="self_hosted", then=0),
                    models.When(slug="team", then=1),
                    default=2,
                ),
                "name",
            ),
            "trial": Plan.objects.get(pk="trial"),
        },
    )


def privacy(request: HttpRequest) -> HttpResponse:
    return render(request, "marketing/privacy.html", _page_context())


def terms(request: HttpRequest) -> HttpResponse:
    return render(request, "marketing/terms.html", _page_context())
