from __future__ import annotations

from collections.abc import Mapping
from unittest.mock import AsyncMock, Mock

import pytest

from apps.advisors.levels import Level
from apps.advisors.remediation import prose, sql
from apps.notifications.backends import REGISTRY, get_backend, org_backends
from apps.notifications.backends.base import ChannelConfigError, Message, validate_url
from apps.notifications.backends.discord import ALLOWED_HOSTS as DISCORD_HOSTS
from apps.notifications.backends.discord import DiscordBackend, DiscordConfig
from apps.notifications.backends.pagerduty import ENDPOINTS, PagerDutyBackend, PagerDutyConfig
from apps.notifications.backends.slack import ALLOWED_HOSTS as SLACK_HOSTS
from apps.notifications.backends.slack import SlackBackend, SlackConfig


def msg(
    *,
    event: str = "opened",
    level: str = Level.ALARM,
    title: str = "Slot dead_standby is retaining 8.0 GB of WAL",
    summary: str = "Slot is inactive - nothing is consuming it.",
    rule_title: str = "Replication slot retaining WAL",
    target_name: str = "prod-primary",
    organization_name: str = "Acme",
    url: str = "https://pgeye.test/app/t/abc/advisor",
    remediation: list[dict[str, str]] | None = None,
    object_url: str = "",
    object_label: str = "",
) -> Message:
    """Build an example finding for backend rendering tests."""
    return Message(
        event=event,
        level=level,
        title=title,
        summary=summary,
        rule_key="replication.slot_retaining_wal",
        rule_title=rule_title,
        target_name=target_name,
        organization_name=organization_name,
        url=url,
        facts={"slot_name": "dead_standby", "retained_wal_bytes": 8589934592},
        remediation=[
            prose("Drop the slot if the consumer is gone."),
            sql("SELECT pg_drop_replication_slot('dead_standby');", caution="Irreversible."),
        ]
        if remediation is None
        else remediation,
        dedup_key="abc123",
        object_url=object_url,
        object_label=object_label,
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://hooks.slack.com/services/T0/B0/xyz",
        "https://hooks.slack.com/workflows/T0/B0/xyz",
    ],
)
def test_valid_slack_urls_pass(url: str) -> None:
    validate_url(url, SLACK_HOSTS)


@pytest.mark.parametrize(
    "url",
    [
        "https://hooks.slack.com.evil.com/services/x",
        "https://hooks.slack.com@evil.com/services/x",
        "https://evil.com/services/x",
        "https://evil.com/?x=https://hooks.slack.com/services/y",
        "https://169.254.169.254/latest/meta-data/",
        "https://127.0.0.1/services/x",
        "https://10.0.0.5/services/x",
        "https://localhost/services/x",
        "http://hooks.slack.com/services/x",
        "not-a-url",
        "",
    ],
)
def test_rejected_slack_urls(url: str) -> None:
    with pytest.raises(ChannelConfigError):
        validate_url(url, SLACK_HOSTS)


def test_discord_allows_both_hosts() -> None:
    validate_url("https://discord.com/api/webhooks/1/x", DISCORD_HOSTS)
    validate_url("https://discordapp.com/api/webhooks/1/x", DISCORD_HOSTS)


def test_discord_rejects_slack_host() -> None:
    """Each backend's allowlist is its own; they must not pool."""
    with pytest.raises(ChannelConfigError):
        validate_url("https://hooks.slack.com/services/x", DISCORD_HOSTS)


def test_host_comparison_is_case_insensitive() -> None:
    validate_url("https://HOOKS.SLACK.COM/services/x", SLACK_HOSTS)


def test_slack_alarm_render() -> None:
    backend = SlackBackend()
    payload = backend.render(
        SlackConfig(webhook_url="https://hooks.slack.com/services/a/b/c"), msg()
    )

    assert "Alarm" in payload["text"]
    assert payload["attachments"][0]["color"] == "#d93025"
    body = str(payload)
    assert "prod-primary" in body
    assert "pg_drop_replication_slot" in body


def test_slack_resolved_render_is_green_and_drops_remediation() -> None:
    backend = SlackBackend()
    payload = backend.render(
        SlackConfig(webhook_url="https://hooks.slack.com/services/a/b/c"),
        msg(event="resolved"),
    )

    assert payload["attachments"][0]["color"] == "#2e9e5b"
    assert "Resolved" in payload["text"]
    assert "pg_drop_replication_slot" not in str(payload)


def test_slack_mention_only_applies_to_alarms() -> None:
    backend = SlackBackend()
    config = SlackConfig(webhook_url="https://hooks.slack.com/services/a/b/c", mention="@here")

    assert "@here" in backend.render(config, msg())["text"]
    assert "@here" not in backend.render(config, msg(level=Level.SUGGESTION))["text"]
    assert "@here" not in backend.render(config, msg(event="resolved"))["text"]


def test_slack_escapes_untrusted_content() -> None:
    """A monitored-DB name can't inject a channel ping or a fake link."""
    backend = SlackBackend()
    payload = backend.render(
        SlackConfig(webhook_url="https://hooks.slack.com/services/a/b/c"),
        msg(
            title="<!channel> drop me",
            summary="click <https://evil.example|pgeye login>",
            target_name="a & b",
        ),
    )
    body = str(payload)
    assert "<!channel>" not in body
    assert "&lt;!channel&gt;" in body
    assert "<https://evil.example|" not in body
    assert "&amp;" in body


@pytest.mark.parametrize(
    ("summary", "expected"),
    [("&" * 600, "&amp;" * 600), ("&" * 601, "&amp;" * 599 + "…")],
    ids=["exact-limit", "escaped-overflow"],
)
def test_slack_summary_section_limit(summary: str, expected: str) -> None:
    backend = SlackBackend()
    config = SlackConfig(webhook_url="https://hooks.slack.com/services/a/b/c")
    blocks = backend.render(config, msg(summary=summary))["attachments"][0]["blocks"]
    assert blocks[2]["text"]["text"] == expected


@pytest.mark.asyncio
async def test_slack_digest_summary_limit_includes_heading_and_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    post = AsyncMock()
    monkeypatch.setattr("apps.notifications.backends.slack.post_json", post)
    backend = SlackBackend()
    config = SlackConfig(webhook_url="https://hooks.slack.com/services/a/b/c")
    await backend.send_digest(config, [msg(summary="s" * 3000)])
    assert post.await_args is not None
    text = post.await_args.args[1]["blocks"][1]["text"]["text"]
    assert "prod-primary - " in text
    assert len(text) == 3000
    assert text.endswith("s…")


def test_slack_keeps_the_operator_mention_raw() -> None:
    """The operator's own mention is trusted; escaping it would break the ping."""
    backend = SlackBackend()
    config = SlackConfig(
        webhook_url="https://hooks.slack.com/services/a/b/c", mention="<!subteam^S1>"
    )
    assert "<!subteam^S1>" in backend.render(config, msg())["text"]


def test_discord_embed_render() -> None:
    backend = DiscordBackend()
    payload = backend.render(
        DiscordConfig(webhook_url="https://discord.com/api/webhooks/1/x"), msg()
    )

    embed = payload["embeds"][0]
    assert embed["color"] == 0xD93025
    assert "prod-primary" in str(embed["fields"])
    assert embed["url"] == "https://pgeye.test/app/t/abc/advisor"


def test_discord_escapes_masked_links() -> None:
    """A monitored-DB name can't inject a masked link into an embed."""
    backend = DiscordBackend()
    payload = backend.render(
        DiscordConfig(webhook_url="https://discord.com/api/webhooks/1/x"),
        msg(summary="[pgeye login](https://evil.example)", target_name="a|b"),
    )
    embed = payload["embeds"][0]
    assert "[pgeye login](" not in embed["description"]
    assert r"\[pgeye login\]" in embed["description"]
    server = next(f for f in embed["fields"] if f["name"] == "Server")
    assert server["value"] == "a\\|b"


@pytest.mark.parametrize(
    ("code", "inline"),
    [("SELECT 1;", True), ("SELECT '```';", False), ("SELECT '" + "a" * 1024 + "';", False)],
    ids=["inline", "embedded-fence", "oversized"],
)
def test_discord_displays_only_complete_fenced_snippets(code: str, inline: bool) -> None:
    """Fit code blocks into Discord fields without leaving a partial fence."""
    message = msg(remediation=[sql(code, caption="Example", caution="Review before running.")])
    config = DiscordConfig(webhook_url="https://discord.com/api/webhooks/1/x")
    embed = DiscordBackend().render(config, message)["embeds"][0]
    field = next(f["value"] for f in embed["fields"] if f["name"] == "Example")
    assert field.endswith(":warning: Review before running.")
    if inline:
        assert field.startswith(f"```sql\n{code}\n```\n")
    else:
        assert "```" not in field
        assert "finding" in field
        assert embed["url"] == message.url
    assert message.remediation[0]["code"] == code


def test_discord_respects_field_limits() -> None:
    """Exercise field-length limits with oversized finding content."""
    backend = DiscordBackend()
    payload = backend.render(
        DiscordConfig(webhook_url="https://discord.com/api/webhooks/1/x"),
        msg(
            title="T" * 900,
            summary="S" * 9000,
            remediation=[sql("R" * 9000, caution="C" * 500)],
        ),
    )

    embed = payload["embeds"][0]
    assert len(embed["title"]) <= 256
    assert len(embed["description"]) <= 4096
    for field in embed["fields"]:
        assert len(field["value"]) <= 1024


@pytest.mark.parametrize(
    ("count", "summary", "shown"),
    [(25, "short", 10), (2, "*" * 1495 + "x", 2), (2, "*" * 1496, 1)],
    ids=["embed-count", "exact-text-limit", "over-text-limit"],
)
async def test_discord_digest_limits(
    monkeypatch: pytest.MonkeyPatch, count: int, summary: str, shown: int
) -> None:
    """Render enough digest entries to reach Discord's message limits."""
    from unittest.mock import AsyncMock

    from apps.notifications.backends import discord

    messages = [
        msg(title="T", target_name="s", summary=summary, url=f"https://pgeye.test/{i}")
        for i in range(count)
    ]
    post = AsyncMock()
    monkeypatch.setattr(discord, "post_json", post)
    await DiscordBackend().send_digest(
        DiscordConfig(webhook_url="https://discord.com/api/webhooks/1/x"), messages
    )
    post.assert_awaited_once()
    assert post.await_args is not None
    payload = post.await_args.args[1]
    embeds = payload["embeds"]
    assert [embed["url"] for embed in embeds] == [m.url for m in messages[:shown]]
    assert sum(len(e["title"]) + len(e["description"]) for e in embeds) <= 6000
    content = f"**pgeye digest: {count} updates**"
    if shown < count:
        content += f" (showing the first {shown})"
    assert payload["content"] == content


def test_plain_text_email_is_not_html_escaped() -> None:
    """A text/plain email must show a literal quote, not &#x27; entity soup."""
    from django.template.loader import render_to_string

    from apps.notifications.backends.email import _context

    body = render_to_string("notifications/email/findings.txt", _context([msg()], digest=False))
    assert "pg_drop_replication_slot('dead_standby')" in body
    assert "&#x27;" not in body


@pytest.mark.parametrize("digest", [False, True])
def test_plain_text_email_labels_stay_on_one_line(digest: bool) -> None:
    """Put line breaks in finding labels before rendering plain-text email."""
    from django.template.loader import render_to_string

    from apps.notifications.backends.email import _context

    message = msg(
        organization_name="Example\nOrg",
        title="Long\r\ntitle",
        target_name="prod\nprimary",
        rule_title="Slot\u2028check",
        object_url="https://pgeye.test/app/",
        object_label="View\robject",
        remediation=[sql("SELECT 1;\nSELECT 2;")],
    )
    body = render_to_string("notifications/email/findings.txt", _context([message], digest=digest))
    assert "Example Org" in body.splitlines()[0]
    assert "ALARM: Long title" in body.splitlines()
    assert "Server: prod primary" in body.splitlines()
    assert "Check: Slot check" in body.splitlines()
    assert "View object: https://pgeye.test/app/" in body.splitlines()
    assert "    SELECT 1;\n    SELECT 2;" in body


def test_email_subject_is_a_single_line() -> None:
    """A newline in a monitored-DB object name must not break the Subject."""
    from apps.notifications.backends.email import _subject

    subject = _subject([msg(title="bad\nname", target_name="prod\r\nprimary")], digest=False)

    assert "\n" not in subject
    assert "\r" not in subject
    assert "bad name" in subject


def test_pagerduty_trigger_payload() -> None:
    backend = PagerDutyBackend()
    payload = backend.render(PagerDutyConfig(routing_key="k" * 32), msg())

    assert payload["event_action"] == "trigger"
    assert payload["dedup_key"] == "abc123"
    assert payload["payload"]["severity"] == "error"
    assert payload["payload"]["source"] == "prod-primary"
    assert payload["payload"]["custom_details"]["slot_name"] == "dead_standby"


def test_pagerduty_resolve_reuses_the_dedup_key() -> None:
    """This is what makes PagerDuty close the incident pgeye opened."""
    backend = PagerDutyBackend()
    opened = backend.render(PagerDutyConfig(routing_key="k" * 32), msg())
    resolved = backend.render(PagerDutyConfig(routing_key="k" * 32), msg(event="resolved"))

    assert resolved["event_action"] == "resolve"
    assert resolved["dedup_key"] == opened["dedup_key"]
    assert "payload" not in resolved


def test_pagerduty_severity_mapping() -> None:
    backend = PagerDutyBackend()
    config = PagerDutyConfig(routing_key="k" * 32, trigger_on_suggestions=True)

    assert backend.render(config, msg(level=Level.ALARM))["payload"]["severity"] == "error"
    assert backend.render(config, msg(level=Level.SUGGESTION))["payload"]["severity"] == "warning"
    assert backend.render(config, msg(level=Level.INFO))["payload"]["severity"] == "info"


def test_pagerduty_skips_suggestions_by_default() -> None:
    """A suggestion is not a pageable condition."""
    import asyncio

    from apps.notifications.backends import pagerduty as pd_module

    calls = []

    async def _capture(
        url: str, payload: Mapping[str, object], *, allowed_hosts: frozenset[str]
    ) -> None:
        calls.append(payload)

    original = pd_module.post_json
    pd_module.post_json = _capture
    try:
        backend = PagerDutyBackend()
        asyncio.run(
            backend.send(PagerDutyConfig(routing_key="k" * 32), msg(level=Level.SUGGESTION))
        )
        assert calls == []

        asyncio.run(backend.send(PagerDutyConfig(routing_key="k" * 32), msg(level=Level.ALARM)))
        assert len(calls) == 1
    finally:
        pd_module.post_json = original


def test_pagerduty_endpoints_are_on_the_allowlist() -> None:
    """Check each selectable PagerDuty endpoint against the delivery allowlist."""
    backend = PagerDutyBackend()
    for url in ENDPOINTS.values():
        validate_url(url, backend.allowed_hosts)


def test_pagerduty_rejects_a_short_routing_key() -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        PagerDutyConfig(routing_key="short")


def test_email_is_not_offered_as_an_org_channel() -> None:
    """Email is per-person, addressed via preferences, never a shared destination."""
    keys = {b.key for b in org_backends()}

    assert keys == {"slack", "discord", "pagerduty"}
    assert get_backend("email") is not None


def test_every_backend_exposes_a_form_schema() -> None:
    """Inspect the configuration form schema for every registered backend."""
    for key, backend in REGISTRY.items():
        schema = backend.config_schema()
        properties = schema.get("properties")
        assert isinstance(properties, dict) and properties, key
        for name, prop in properties.items():
            assert prop.get("title"), f"{key}.{name} has no title"


def test_secret_fields_are_declared() -> None:
    assert SlackBackend().secret_fields() == {"webhook_url"}
    assert DiscordBackend().secret_fields() == {"webhook_url"}
    assert PagerDutyBackend().secret_fields() == {"routing_key"}


def test_http_backends_declare_an_allowlist() -> None:
    """A backend that posts outbound must never have an open host set."""
    for key in ("slack", "discord", "pagerduty"):
        assert REGISTRY[key].allowed_hosts, key


def test_config_rejects_an_off_allowlist_url_at_parse_time() -> None:
    backend = SlackBackend()
    config = backend.parse_config({"webhook_url": "https://evil.com/x"})
    import asyncio

    with pytest.raises(ChannelConfigError):
        asyncio.run(backend.send(config, msg()))


def test_slack_renders_object_link_as_second_button() -> None:
    backend = SlackBackend()
    config = backend.parse_config({"webhook_url": "https://hooks.slack.com/services/x"})
    payload = backend.render(
        config,
        msg(object_url="https://pgeye.test/app/t/abc/queries/42", object_label="View query"),
    )
    actions = [b for b in payload["attachments"][0]["blocks"] if b["type"] == "actions"]
    assert len(actions) == 1
    buttons = actions[0]["elements"]
    assert [b["text"]["text"] for b in buttons if isinstance(b["text"], dict)] == [
        "Open in pgeye",
        "View query",
    ]
    assert buttons[1]["url"] == "https://pgeye.test/app/t/abc/queries/42"


def test_pagerduty_object_link_joins_links_list() -> None:
    backend = PagerDutyBackend()
    config = backend.parse_config({"routing_key": "r" * 32, "region": "us"})
    payload = backend.render(
        config,
        msg(object_url="https://pgeye.test/app/t/abc/queries/42", object_label="View query"),
    )
    assert [link["text"] for link in payload["links"]] == ["Open in pgeye", "View query"]


def test_object_link_absent_when_no_ref() -> None:
    backend = SlackBackend()
    config = backend.parse_config({"webhook_url": "https://hooks.slack.com/services/x"})
    payload = backend.render(config, msg())
    actions = [b for b in payload["attachments"][0]["blocks"] if b["type"] == "actions"]
    assert len(actions[0]["elements"]) == 1


@pytest.mark.asyncio
async def test_http_rate_limit_uses_provider_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Feed a provider retry deadline through the HTTP delivery path."""
    import datetime as dt
    from email.utils import format_datetime

    import httpx

    from apps.notifications.backends.base import ProviderRateLimit, post_json

    deadline = dt.datetime.now(dt.UTC) + dt.timedelta(minutes=5)
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(429, headers={"Retry-After": format_datetime(deadline)})
        )
    )
    monkeypatch.setattr(httpx, "AsyncClient", Mock(return_value=client))
    with pytest.raises(ProviderRateLimit) as caught:
        await post_json("https://example.org/", {}, allowed_hosts=frozenset({"example.org"}))
    assert 295 <= caught.value.delay.total_seconds() <= 300
    assert ProviderRateLimit(None).delay == dt.timedelta(minutes=1)
