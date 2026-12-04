from __future__ import annotations

from typing import Literal, NotRequired, TypedDict, override

from pydantic import BaseModel, Field

from apps.advisors.remediation import render_text

from ..secrets import REDACTED
from .base import Message, NotificationBackend, post_json, register

ENDPOINTS = {
    "us": "https://events.pagerduty.com/v2/enqueue",
    "eu": "https://events.eu.pagerduty.com/v2/enqueue",
}
ALLOWED_HOSTS = frozenset({"events.pagerduty.com", "events.eu.pagerduty.com"})

SEVERITY = {"alarm": "error", "suggestion": "warning", "info": "info"}


class Incident(TypedDict):
    summary: str
    source: str
    severity: str
    component: str
    group: str
    custom_details: dict[str, object]


class PagerDutyPayload(TypedDict):
    routing_key: str
    event_action: str
    dedup_key: str
    payload: NotRequired[Incident]
    links: NotRequired[list[dict[str, str]]]


class PagerDutyConfig(BaseModel):
    routing_key: str = Field(
        title="Integration key",
        description="From an Events API v2 integration on the PagerDuty service.",
        min_length=8,
        json_schema_extra={
            "secret": True,
            "placeholder": "32-character integration key",
            "help_url": "https://support.pagerduty.com/docs/services-and-integrations",
        },
    )
    region: Literal["us", "eu"] = Field(
        default="us",
        title="Service region",
        description="Use EU if your PagerDuty account is in the EU service region.",
    )
    trigger_on_suggestions: bool = Field(
        default=False,
        title="Also trigger for suggestions",
        description="Off by default - suggestions are advisory, not incidents.",
    )


class PagerDutyBackend(NotificationBackend[PagerDutyConfig]):
    key = "pagerduty"
    label = "PagerDuty"
    description = "Trigger and resolve PagerDuty incidents from findings."
    config_model = PagerDutyConfig
    allowed_hosts = ALLOWED_HOSTS

    async def send(self, config: PagerDutyConfig, message: Message) -> None:
        """Apply the channel's trigger policy before sending the event to its regional endpoint."""
        if (
            not message.is_resolved
            and message.level != "alarm"
            and not config.trigger_on_suggestions
        ):
            return
        await post_json(
            ENDPOINTS[config.region],
            self.render(config, message),
            allowed_hosts=self.allowed_hosts,
        )

    @override
    async def send_digest(self, config: PagerDutyConfig, messages: list[Message]) -> None:
        # A digest of incidents is not a thing PagerDuty models; each event
        # still needs its own dedup_key to resolve correctly later.
        """Deliver each finding as a separate PagerDuty event."""
        for message in messages:
            await self.send(config, message)

    def render(self, config: PagerDutyConfig, message: Message) -> PagerDutyPayload:
        """Use the same deduplication key for the trigger and its resolution."""
        action = "resolve" if message.is_resolved else "trigger"
        payload: PagerDutyPayload = {
            "routing_key": config.routing_key,
            "event_action": action,
            "dedup_key": message.dedup_key,
        }
        if action == "resolve":
            return payload

        details = dict(message.facts)
        details["check"] = message.rule_title
        if message.remediation:
            details["suggested_fix"] = render_text(message.remediation)
        payload["payload"] = {
            "summary": f"{message.title} on {message.target_name}"[:1024],
            "source": message.target_name,
            "severity": SEVERITY.get(message.level, "warning"),
            "component": message.rule_key,
            "group": message.organization_name,
            "custom_details": details,
        }
        if message.url:
            payload["links"] = [{"href": message.url, "text": "Open in pgeye"}]
            if message.object_url:
                payload["links"].append(
                    {"href": message.object_url, "text": message.object_label or "View object"}
                )
        return payload

    @override
    async def verify(self, config: PagerDutyConfig) -> None:
        """Trigger and immediately resolve, so a test never leaves an incident."""
        if config.routing_key == REDACTED:
            raise ValueError("Routing key was not provided.")
        test = Message(
            event="opened",
            level="alarm",
            title="pgeye test notification",
            summary="If you can see this, the integration key is valid.",
            rule_key="test.notification",
            rule_title="Test notification",
            target_name="example-server",
            organization_name="your organization",
            url="",
            dedup_key="pgeye-test-verification",
        )
        await post_json(
            ENDPOINTS[config.region], self.render(config, test), allowed_hosts=self.allowed_hosts
        )
        await post_json(
            ENDPOINTS[config.region],
            {
                "routing_key": config.routing_key,
                "event_action": "resolve",
                "dedup_key": "pgeye-test-verification",
            },
            allowed_hosts=self.allowed_hosts,
        )


register(PagerDutyBackend())
