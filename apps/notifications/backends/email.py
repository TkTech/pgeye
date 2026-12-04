from __future__ import annotations

from typing import override

from asgiref.sync import sync_to_async
from django.conf import settings
from django.core.mail import send_mail
from django.template.loader import render_to_string
from pydantic import BaseModel, Field

from .base import Message, NotificationBackend, register


class EmailConfig(BaseModel):
    recipient: str = Field(title="Email address")
    display_name: str = Field(default="", title="Display name")


def _context(messages: list[Message], *, digest: bool) -> dict[str, object]:
    """Count unresolved alarms and prepare values shared by both email templates."""
    alarms = [m for m in messages if m.level == "alarm" and not m.is_resolved]
    return {
        "messages": messages,
        "digest": digest,
        "count": len(messages),
        "alarm_count": len(alarms),
        "organization_name": messages[0].organization_name if messages else "",
        "public_url": settings.PGEYE_PUBLIC_URL.rstrip("/"),
    }


def _subject(messages: list[Message], *, digest: bool) -> str:
    """Build a subject for a digest or a single finding transition."""
    if digest:
        alarms = sum(1 for m in messages if m.level == "alarm" and not m.is_resolved)
        suffix = f", {alarms} alarm{'s' if alarms != 1 else ''}" if alarms else ""
        return f"pgeye: {len(messages)} update{'s' if len(messages) != 1 else ''}{suffix}"
    message = messages[0]
    prefix = "Resolved" if message.is_resolved else message.level.title()
    subject = f"pgeye {prefix}: {message.title} on {message.target_name}"
    return " ".join(subject.splitlines())


def _send_sync(recipient: str, messages: list[Message], *, digest: bool) -> None:
    """Render the text and HTML alternatives and send them as one email."""
    ctx = _context(messages, digest=digest)
    send_mail(
        subject=_subject(messages, digest=digest),
        message=render_to_string("notifications/email/findings.txt", ctx),
        html_message=render_to_string("notifications/email/findings.html", ctx),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[recipient],
    )


class EmailBackend(NotificationBackend[EmailConfig]):
    key = "email"
    label = "Email"
    description = "Send findings to a member's email address."
    config_model = EmailConfig

    async def send(self, config: EmailConfig, message: Message) -> None:
        await sync_to_async(_send_sync)(config.recipient, [message], digest=False)

    @override
    async def send_digest(self, config: EmailConfig, messages: list[Message]) -> None:
        """Send a single email for a nonempty digest."""
        if not messages:
            return
        await sync_to_async(_send_sync)(config.recipient, messages, digest=True)


register(EmailBackend())
