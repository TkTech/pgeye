from __future__ import annotations

from typing import TYPE_CHECKING, cast
from uuid import UUID

from django.conf import settings
from django.core.cache import BaseCache, caches
from django.utils.connection import ConnectionProxy
from django_ratelimit.core import get_usage
from ninja.errors import HttpError, Throttled
from ninja.throttling import AnonRateThrottle
from redis.exceptions import RedisError

if TYPE_CHECKING:
    from django.http import HttpRequest


class WorkerLocalAnonThrottle(AnonRateThrottle):
    """Ninja evaluates throttles synchronously inside async endpoints, so
    the DB-backed default cache would raise SynchronousOnlyOperation."""

    cache = cast(BaseCache, ConnectionProxy(caches, "throttles"))


INVITATION_ACCEPT_THROTTLE = WorkerLocalAnonThrottle("10/m")
INVITATION_PREVIEW_THROTTLE = WorkerLocalAnonThrottle("30/m")
SSO_LOOKUP_THROTTLE = WorkerLocalAnonThrottle("30/m")

INVITATION_SENDER_RATE = "30/h"
INVITATION_RECIPIENT_RATE = "3/h"


def check_invitation_send_limit(
    request: HttpRequest, actor_id: UUID, org_id: UUID, email: str
) -> None:
    """Create and resend share both budgets. django-ratelimit hashes the cache keys."""
    if not settings.RATELIMIT_ENABLE:
        return
    for group, identity, rate in (
        ("invite.sender", str(actor_id), INVITATION_SENDER_RATE),
        ("invite.recipient", f"{org_id}:{email.lower()}", INVITATION_RECIPIENT_RATE),
    ):
        try:
            usage = get_usage(
                request,
                group=group,
                key=lambda group, request, value=identity: value,
                rate=rate,
                increment=True,
            )
        except RedisError as exc:
            raise HttpError(503, "Invitation sending is temporarily unavailable.") from exc
        if usage is None:
            raise HttpError(503, "Invitation sending is temporarily unavailable.")
        if usage["should_limit"]:
            raise Throttled(max(1, usage["time_left"] + 1))
