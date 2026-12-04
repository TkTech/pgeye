from __future__ import annotations

import datetime as dt
import hashlib
import secrets

from django.conf import settings
from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.utils import timezone

from .models import Invitation
from .permissions import lock_invitation_authority


def _hash(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def _make_token() -> tuple[str, str]:
    """Return the invitation secret and the digest to store."""
    plaintext = secrets.token_urlsafe(32)
    return plaintext, _hash(plaintext)


def _absolute_url(path: str) -> str:
    base = settings.PGEYE_PUBLIC_URL.rstrip("/")
    return f"{base}{path}"


INVITATION_LIFETIME = dt.timedelta(days=7)


def unissued_token_hash() -> str:
    """A hash nobody holds the token for: an invitation's state until the
    worker issues its real token and sends the email."""
    return _make_token()[1]


async def enqueue_invitation_email(invitation: Invitation) -> None:
    """Queue delivery by invitation ID so the worker can recheck its state."""
    from config.chancy_app import get_chancy

    from .jobs import send_invitation

    job = send_invitation.job.with_kwargs(invitation_id=str(invitation.id))
    await get_chancy().push(job.with_max_attempts(3))


def issue_invitation_token(invitation: Invitation) -> str | None:
    """Generate a fresh token for an invitation, store the hash, send the
    email. Returns the plaintext token, or None if the job was superseded."""
    plaintext, token_hash = _make_token()
    expires_at = timezone.now() + INVITATION_LIFETIME
    if (
        not Invitation.objects.open()
        .filter(pk=invitation.pk, token_hash=invitation.token_hash)
        .update(token_hash=token_hash, expires_at=expires_at)
    ):
        return None
    invitation.token_hash = token_hash
    invitation.expires_at = expires_at
    link = _absolute_url(f"/accept-invite/{plaintext}")
    inviter_name = (
        invitation.invited_by.full_name or invitation.invited_by.email
        if invitation.invited_by
        else "An admin"
    )
    ctx = {
        "invitation": invitation,
        "inviter_name": inviter_name,
        "org_name": invitation.organization.name,
        "role": invitation.role,
        "link": link,
    }
    send_mail(
        subject=f"You're invited to join {invitation.organization.name} on pgeye",
        message=render_to_string("accounts/email/invite.txt", ctx),
        html_message=render_to_string("accounts/email/invite.html", ctx),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[invitation.email],
    )
    return plaintext


def lookup_invitation(plaintext: str, *, for_update: bool = False) -> Invitation | None:
    """Look up a pending invitation by plaintext token. Returns None if the
    token is invalid, the invite is consumed/revoked, or it's past expiry.
    ``for_update`` locks the row for the rest of the transaction."""
    invitations = Invitation.objects.pending().select_related("organization", "invited_by")
    if for_update:
        invitations = invitations.select_for_update(of=("self",))
    invitation = invitations.filter(token_hash=_hash(plaintext)).first()
    if invitation and for_update and not lock_invitation_authority(invitation):
        return None
    return invitation
