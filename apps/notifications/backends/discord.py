"""Discord webhooks."""

from __future__ import annotations

from typing import NotRequired, TypedDict, override

from pydantic import BaseModel, Field

from .base import (
    LEVEL_COLORS,
    RESOLVED_COLOR,
    Message,
    NotificationBackend,
    post_json,
    register,
)

ALLOWED_HOSTS = frozenset({"discord.com", "discordapp.com"})

MAX_EMBEDS = 10
MAX_FIELD_VALUE = 1024
MAX_DESCRIPTION = 4096
MAX_EMBED_TEXT_PER_MESSAGE = 6000


def _color(message: Message) -> int:
    hex_color = (
        RESOLVED_COLOR if message.is_resolved else LEVEL_COLORS.get(message.level, "#888888")
    )
    return int(hex_color.lstrip("#"), 16)


_MD_SPECIAL = frozenset(r"\`*_~|>[]()")


def _escape(text: str) -> str:
    """Escape Markdown characters in finding text supplied to Discord."""
    return "".join(f"\\{c}" if c in _MD_SPECIAL else c for c in text)


class EmbedField(TypedDict):
    name: str
    value: str
    inline: bool


class DiscordEmbed(TypedDict):
    title: str
    description: str
    color: int
    fields: list[EmbedField]
    footer: dict[str, str]
    url: NotRequired[str]


class DiscordPayload(TypedDict):
    embeds: list[DiscordEmbed]
    content: NotRequired[str]


class DiscordConfig(BaseModel):
    webhook_url: str = Field(
        title="Webhook URL",
        description="Channel settings, then Integrations, then Webhooks.",
        json_schema_extra={
            "secret": True,
            "placeholder": "https://discord.com/api/webhooks/000/xxxx",
            "help_url": "https://support.discord.com/hc/en-us/articles/228383668",
        },
    )
    mention: str = Field(
        default="",
        title="Mention on alarms",
        description="Prepended to alarm messages only. For example @here or <@&ROLE_ID>.",
        json_schema_extra={"placeholder": "@here"},
    )


class DiscordBackend(NotificationBackend[DiscordConfig]):
    key = "discord"
    label = "Discord"
    description = "Post findings to a Discord channel via a webhook."
    config_model = DiscordConfig
    allowed_hosts = ALLOWED_HOSTS

    async def send(self, config: DiscordConfig, message: Message) -> None:
        await post_json(
            config.webhook_url, self.render(config, message), allowed_hosts=self.allowed_hosts
        )

    @override
    async def send_digest(self, config: DiscordConfig, messages: list[Message]) -> None:
        """Fit digest entries within Discord's embed count and text limits."""
        if not messages:
            return
        embeds = []
        remaining = MAX_EMBED_TEXT_PER_MESSAGE
        for message in messages[:MAX_EMBEDS]:
            title = message.title[:256]
            description = f"**{_escape(message.target_name)}** - {_escape(message.summary)}"
            description = description[:MAX_DESCRIPTION]
            size = len(title) + len(description)
            if size > remaining:
                break
            remaining -= size
            embeds.append(
                {
                    "title": title,
                    "description": description,
                    "color": _color(message),
                    "url": message.url or None,
                }
            )
        content = f"**pgeye digest: {len(messages)} updates**"
        if len(messages) > len(embeds):
            content += f" (showing the first {len(embeds)})"
        await post_json(
            config.webhook_url,
            {"content": content, "embeds": embeds},
            allowed_hosts=self.allowed_hosts,
        )

    def render(self, config: DiscordConfig, message: Message) -> DiscordPayload:
        """Build a Discord embed with the finding state and its applicable remediation."""
        resolved = message.is_resolved
        prefix = "Resolved" if resolved else message.level.title()

        fields: list[EmbedField] = [
            {
                "name": "Server",
                "value": _escape(message.target_name)[:MAX_FIELD_VALUE],
                "inline": True,
            },
            {
                "name": "Check",
                "value": _escape(message.rule_title)[:MAX_FIELD_VALUE],
                "inline": True,
            },
        ]
        if message.remediation and not resolved:
            for block in message.remediation:
                if block.get("kind") == "prose":
                    fields.append(
                        {
                            "name": "Suggested fix",
                            "value": _escape(block["text"])[:MAX_FIELD_VALUE],
                            "inline": False,
                        }
                    )
                    continue
                lang = block.get("language", "sql")
                code = block.get("code", "")
                caution = block.get("caution")
                warning = f"\n:warning: {_escape(caution)}" if caution else ""
                value = f"```{lang}\n{code}\n```"
                if "```" in code or len(value) + len(warning) > MAX_FIELD_VALUE:
                    value = "Open the finding in pgeye to view the complete snippet."
                value += warning
                fields.append(
                    {
                        "name": block.get("caption") or "Run",
                        "value": value[:MAX_FIELD_VALUE],
                        "inline": False,
                    }
                )

        embed: DiscordEmbed = {
            "title": f"{prefix}: {message.title}"[:256],
            "description": _escape(message.summary)[:MAX_DESCRIPTION],
            "color": _color(message),
            "fields": fields,
            "footer": {"text": f"pgeye - {message.organization_name}"[:2048]},
        }
        if message.url:
            embed["url"] = message.url
        if message.object_url:
            embed["fields"] = [
                *fields,
                {
                    "name": message.object_label or "View object",
                    "value": message.object_url[:MAX_FIELD_VALUE],
                    "inline": False,
                },
            ]

        payload: DiscordPayload = {"embeds": [embed]}
        if not resolved and message.level == "alarm" and config.mention:
            payload["content"] = config.mention
        return payload


register(DiscordBackend())
