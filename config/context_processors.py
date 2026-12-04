from django.conf import settings
from django.http import HttpRequest


def analytics(request: HttpRequest) -> dict[str, str]:
    return {
        "umami_site_id": settings.PGEYE_UMAMI_SITE_ID,
        "frontend_sentry_dsn": settings.PGEYE_FRONTEND_SENTRY_DSN,
    }
