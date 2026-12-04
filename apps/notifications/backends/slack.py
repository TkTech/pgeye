"""Slack incoming webhooks."""

from __future__ import annotations

from typing import NotRequired, TypedDict, override

from pydantic import BaseModel, Field

from .base import (
    LEVEL_COLORS,
    LEVEL_EMOJI,
    RESOLVED_COLOR,
    RESOLVED_EMOJI,
    Message,
    NotificationBackend,
    post_json,
    register,
)

ALLOWED_HOSTS = frozenset({"hooks.slack.com"})
SECTION_TEXT_LIMIT = 3000


def _escape(text: str) -> str:
    """Escape Slack's markup delimiters before inserting user-controlled text."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _limit_section(text: str) -> str:
    """Truncate a Slack section without splitting an escaped HTML entity."""
    if len(text) <= SECTION_TEXT_LIMIT:
        return text
    prefix = text[: SECTION_TEXT_LIMIT - 1]
    amp = prefix.rfind("&")
    if amp > prefix.rfind(";"):
        prefix = prefix[:amp]
    return prefix + "…"


class SlackElement(TypedDict):
    type: str
    text: str | dict[str, str]
    url: NotRequired[str]


class SlackBlock(TypedDict):
    type: str
    text: NotRequired[dict[str, str]]
    elements: NotRequired[list[SlackElement]]
    fields: NotRequired[list[dict[str, str]]]


class SlackAttachment(TypedDict):
    color: str
    blocks: list[SlackBlock]


class SlackPayload(TypedDict):
    text: str
    attachments: list[SlackAttachment]


class SlackConfig(BaseModel):
    webhook_url: str = Field(
        title="Incoming webhook URL",
        description="Create one under Incoming Webhooks in your Slack app settings.",
        json_schema_extra={
            "secret": True,
            "placeholder": "https://hooks.slack.com/services/T000/B000/xxxx",
            "help_url": "https://api.slack.com/messaging/webhooks",
        },
    )
    mention: str = Field(
        default="",
        title="Mention on alarms",
        description="Prepended to alarm messages only. For example @here or <!subteam^ID>.",
        json_schema_extra={"placeholder": "@here"},
    )


class SlackBackend(NotificationBackend[SlackConfig]):
    key = "slack"
    label = "Slack"
    description = "Post findings to a Slack channel via an incoming webhook."
    config_model = SlackConfig
    allowed_hosts = ALLOWED_HOSTS

    async def send(self, config: SlackConfig, message: Message) -> None:
        await post_json(
            config.webhook_url, self.render(config, message), allowed_hosts=self.allowed_hosts
        )

    @override
    async def send_digest(self, config: SlackConfig, messages: list[Message]) -> None:
        """Limit the digest to the number of findings that fit in one Slack message."""
        if not messages:
            return
        blocks: list[SlackBlock] = [
            {
                "type": "header",
                "text": {
                    "type": "plain_text",
                    "text": f"pgeye digest: {len(messages)} updates",
                },
            }
        ]
        for message in messages[:40]:
            emoji = RESOLVED_EMOJI if message.is_resolved else LEVEL_EMOJI.get(message.level, "")
            blocks.append(
                {
                    "type": "section",
                    "text": {
                        "type": "mrkdwn",
                        "text": _limit_section(
                            f"{emoji} *{_escape(message.title)}*\n"
                            f"{_escape(message.target_name)} - {_escape(message.summary)}"
                        ),
                    },
                }
            )
        if len(messages) > 40:
            blocks.append(
                {
                    "type": "context",
                    "elements": [{"type": "mrkdwn", "text": f"...and {len(messages) - 40} more."}],
                }
            )
        await post_json(config.webhook_url, {"blocks": blocks}, allowed_hosts=self.allowed_hosts)

    def render(self, config: SlackConfig, message: Message) -> SlackPayload:
        """Format the finding as Slack blocks with severity and resolution state."""
        resolved = message.is_resolved
        emoji = RESOLVED_EMOJI if resolved else LEVEL_EMOJI.get(message.level, "")
        color = RESOLVED_COLOR if resolved else LEVEL_COLORS.get(message.level, "#888888")
        prefix = "Resolved" if resolved else message.level.title()
        heading = f"{emoji} {prefix}: {_escape(message.title)}"
        if not resolved and message.level == "alarm" and config.mention:
            heading = f"{config.mention} {heading}"

        blocks: list[SlackBlock] = [
            {"type": "section", "text": {"type": "mrkdwn", "text": f"*{heading}*"}},
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*Server*\n{_escape(message.target_name)}"},
                    {"type": "mrkdwn", "text": f"*Check*\n{_escape(message.rule_title)}"},
                ],
            },
        ]
        if message.summary:
            blocks.append(
                {
                    "type": "section",
                    "text": {"type": "mrkdwn", "text": _limit_section(_escape(message.summary))},
                }
            )
        if message.remediation and not resolved:
            for block in message.remediation:
                if block.get("kind") == "prose":
                    blocks.append(
                        {
                            "type": "section",
                            "text": {"type": "mrkdwn", "text": _escape(block["text"])},
                        }
                    )
                    continue
                label = f"*{_escape(block['caption'])}*\n" if block.get("caption") else ""
                warn = f"\n:warning: {_escape(block['caution'])}" if block.get("caution") else ""
                blocks.append(
                    {
                        "type": "section",
                        "text": {
                            "type": "mrkdwn",
                            "text": f"{label}```{_escape(block.get('code', '')[:2500])}```{warn}",
                        },
                    }
                )
        if message.url:
            elements: list[SlackElement] = [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Open in pgeye"},
                    "url": message.url,
                }
            ]
            if message.object_url:
                elements.append(
                    {
                        "type": "button",
                        "text": {
                            "type": "plain_text",
                            "text": message.object_label or "View object",
                        },
                        "url": message.object_url,
                    }
                )
            blocks.append({"type": "actions", "elements": elements})
        return {
            "text": heading,
            "attachments": [{"color": color, "blocks": blocks}],
        }


register(SlackBackend())
