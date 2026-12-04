"""Deployment-infrastructure middleware."""

from __future__ import annotations

from typing import TYPE_CHECKING

from asgiref.sync import markcoroutinefunction
from django.http import HttpResponse

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from django.http import HttpRequest


class HealthCheckMiddleware:
    """Answer the proxy's health probe before Django validates the container ID in its Host
    header. The probe checks application availability without querying the database.
    """

    async_capable = True
    sync_capable = False

    def __init__(self, get_response: Callable[[HttpRequest], Awaitable[HttpResponse]]) -> None:
        self.get_response = get_response
        markcoroutinefunction(self)

    async def __call__(self, request: HttpRequest) -> HttpResponse:
        """Answer health probes before Django validates the proxy's Host header."""
        if request.path == "/healthz":
            return HttpResponse("ok", content_type="text/plain")
        return await self.get_response(request)
