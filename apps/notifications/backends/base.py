from __future__ import annotations

import datetime as dt
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from typing import ClassVar, override
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from apps.advisors.levels import Level

HTTP_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
MAX_RESPONSE_BYTES = 64 * 1024


class ChannelConfigError(ValueError):
    """Raised when a config fails backend-specific validation."""


class ProviderRateLimit(Exception):
    def __init__(self, header: str | None) -> None:
        """Clamp the provider's retry delay to the supported interval."""
        try:
            seconds = int(header or "")
        except ValueError:
            try:
                when = parsedate_to_datetime(header or "")
                seconds = int((when - dt.datetime.now(dt.UTC)).total_seconds())
            except (ValueError, TypeError, OverflowError):
                seconds = 60
        self.delay = dt.timedelta(seconds=max(1, min(seconds, 86400)))
        super().__init__(f"Provider rate limited delivery (HTTP 429). Retry in {self.delay}.")


@dataclass(frozen=True)
class Message:
    """Backend-neutral rendering of one finding transition.

    Backends translate this into their own presentation. Nothing here is
    provider-specific, which is what lets the digest email and a Slack post
    describe the same event without a second source of truth.
    """

    event: str  # "opened" | "resolved"
    level: str
    title: str
    summary: str
    rule_key: str
    rule_title: str
    target_name: str
    organization_name: str
    url: str
    facts: dict[str, object] = field(default_factory=dict)
    remediation: list[dict[str, str]] = field(default_factory=list)
    # Stable across the open/resolve pair. PagerDuty keys its incident
    # deduplication on this, so it must not vary between the two events.
    dedup_key: str = ""
    object_url: str = ""
    object_label: str = ""

    @property
    def is_resolved(self) -> bool:
        return self.event == "resolved"

    @property
    def remediation_text(self) -> str:
        """Flattened fix, for the plain-text email template."""
        from apps.advisors.remediation import render_text

        return render_text(self.remediation)


LEVEL_COLORS: dict[str, str] = {
    Level.ALARM: "#d93025",
    Level.SUGGESTION: "#f0a020",
    Level.INFO: "#4a86c7",
}
LEVEL_EMOJI: dict[str, str] = {Level.ALARM: "🔴", Level.SUGGESTION: "🟠", Level.INFO: "🔵"}
RESOLVED_COLOR = "#2e9e5b"
RESOLVED_EMOJI = "✅"


class RegisteredBackend(ABC):
    key: ClassVar[str]
    label: ClassVar[str]
    description: ClassVar[str] = ""

    @property
    @abstractmethod
    def config_model(self) -> type[BaseModel]: ...

    allowed_hosts: ClassVar[frozenset[str]] = frozenset()

    @abstractmethod
    async def deliver(self, raw: dict[str, object], message: Message) -> None:
        """Validate a stored configuration and send one message."""

    @abstractmethod
    async def deliver_digest(self, raw: dict[str, object], messages: list[Message]) -> None:
        """Validate a stored configuration and send a digest."""

    @abstractmethod
    async def verify_config(self, raw: dict[str, object]) -> None:
        """Send a test message with the supplied settings."""

    def secret_fields(self) -> set[str]:
        """Identify configuration fields the API must redact."""
        out: set[str] = set()
        for name, info in self.config_model.model_fields.items():
            extra = info.json_schema_extra or {}
            if isinstance(extra, dict) and extra.get("secret"):
                out.add(name)
        return out

    def parse_config(self, raw: dict[str, object]) -> BaseModel:
        return self.config_model(**raw)

    def config_schema(self) -> dict[str, object]:
        return self.config_model.model_json_schema()


class NotificationBackend[Config: BaseModel](RegisteredBackend):
    config_model: type[Config]

    @override
    def parse_config(self, raw: dict[str, object]) -> Config:
        return self.config_model.model_validate(raw)

    @override
    async def deliver(self, raw: dict[str, object], message: Message) -> None:
        await self.send(self.parse_config(raw), message)

    @override
    async def deliver_digest(self, raw: dict[str, object], messages: list[Message]) -> None:
        await self.send_digest(self.parse_config(raw), messages)

    @override
    async def verify_config(self, raw: dict[str, object]) -> None:
        await self.verify(self.parse_config(raw))

    @abstractmethod
    async def send(self, config: Config, message: Message) -> None:
        """Deliver one message. Raise to mark the delivery failed."""

    async def send_digest(self, config: Config, messages: list[Message]) -> None:
        """Deliver a batch. Defaults to one send per message."""
        for message in messages:
            await self.send(config, message)

    async def verify(self, config: Config) -> None:
        """Send a test message. Raise if the destination rejects it."""
        await self.send(config, _TEST_MESSAGE)


_TEST_MESSAGE = Message(
    event="opened",
    level=Level.INFO,
    title="pgeye test notification",
    summary="If you can read this, the channel is configured correctly.",
    rule_key="test.notification",
    rule_title="Test notification",
    target_name="example-server",
    organization_name="your organization",
    url="",
    facts={"triggered_by": "Send test"},
    dedup_key="pgeye-test",
)


def validate_url(url: str, allowed_hosts: frozenset[str]) -> None:
    """Reject anything that is not an https URL on an allowlisted host.

    Compares the *parsed* hostname, never a prefix: ``urlsplit`` resolves
    ``https://hooks.slack.com@evil.com/`` to ``evil.com`` and
    ``https://hooks.slack.com.evil.com/`` is simply not equal, both of which a
    ``startswith`` check would wave through.
    """
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise ChannelConfigError("Webhook URLs must use https.")
    if not parts.hostname or parts.hostname.lower() not in allowed_hosts:
        expected = ", ".join(sorted(allowed_hosts))
        raise ChannelConfigError(f"URL host must be one of: {expected}.")


async def post_json(
    url: str, payload: Mapping[str, object], *, allowed_hosts: frozenset[str]
) -> None:
    """POST JSON to an allowlisted host and raise on a non-2xx response.

    ``follow_redirects`` stays off: an allowlisted host that redirects would
    otherwise be able to hand us an arbitrary next hop, which is the one way
    the host allowlist could be escaped.
    """
    validate_url(url, allowed_hosts)
    async with httpx.AsyncClient(timeout=HTTP_TIMEOUT, follow_redirects=False) as client:
        async with client.stream("POST", url, json=payload) as response:
            if response.status_code == 429:
                raise ProviderRateLimit(response.headers.get("Retry-After"))
            if 200 <= response.status_code < 300:
                return
            body = b""
            async for chunk in response.aiter_bytes():
                body += chunk
                if len(body) >= MAX_RESPONSE_BYTES:
                    break
    detail = body[:500].decode(errors="replace")
    raise ChannelConfigError(f"{response.status_code} from provider: {detail}")


REGISTRY: dict[str, RegisteredBackend] = {}


def register(backend: RegisteredBackend) -> None:
    """Register the backend once and reject key collisions."""
    if backend.key in REGISTRY:
        raise RuntimeError(f"Duplicate notification backend: {backend.key}")
    REGISTRY[backend.key] = backend


def get_backend(key: str) -> RegisteredBackend | None:
    return REGISTRY.get(key)


def org_backends() -> list[RegisteredBackend]:
    """Backends an admin can attach to an organization.

    Email is excluded: it is addressed per person through their notification
    preferences, not configured as a shared destination.
    """
    return [b for b in REGISTRY.values() if b.key != "email"]


__all__ = [
    "LEVEL_COLORS",
    "LEVEL_EMOJI",
    "MAX_RESPONSE_BYTES",
    "REGISTRY",
    "RESOLVED_COLOR",
    "RESOLVED_EMOJI",
    "ChannelConfigError",
    "Message",
    "NotificationBackend",
    "get_backend",
    "org_backends",
    "post_json",
    "register",
    "validate_url",
]
