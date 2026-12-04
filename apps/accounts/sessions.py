"""Ending login sessions by user, through allauth's per-user session index."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from allauth.usersessions.models import UserSession

if TYPE_CHECKING:
    from uuid import UUID

    from django.http import HttpRequest


def track_session(request: HttpRequest) -> None:
    """Index a session that was opened outside allauth's login flow."""
    UserSession.objects.create_from_request(request)


def end_sessions(user_ids: Iterable[UUID | str], *, keep: str | None = None) -> int:
    """End every live session of the given users, except session key ``keep``.
    Returns how many were ended."""
    sessions = UserSession.objects.filter(user_id__in=list(user_ids))
    if keep:
        sessions = sessions.exclude(session_key=keep)
    ended = 0
    for session in sessions:
        if not session.purge():
            session.end()
            ended += 1
    return ended
