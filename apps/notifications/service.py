from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Mapping
from dataclasses import asdict
from typing import TYPE_CHECKING

from apps.accounts.models import Membership
from apps.advisors.levels import Level, at_least
from apps.advisors.models import Finding
from apps.advisors.rendering import to_message

from .models import (
    DeliveryMode,
    NotificationChannel,
    NotificationDelivery,
    UserNotificationPreference,
)

if TYPE_CHECKING:
    from django.db.models import QuerySet

    from apps.accounts.models import User

log = logging.getLogger("pgeye.notifications")

DEFAULT_MODE = DeliveryMode.DAILY
DEFAULT_MIN_LEVEL = Level.ALARM


def channel_matches(channel: NotificationChannel, finding: Finding, event: str) -> bool:
    """Match finding severity, rule, target and event against the channel's routing policy."""
    if not channel.enabled:
        return False
    if event == "resolved" and not channel.notify_on_resolve:
        return False
    if not at_least(finding.level, channel.min_level):
        return False
    if channel.rule_keys and finding.rule_key not in channel.rule_keys:
        return False
    if channel.target_ids and str(finding.target_id) not in channel.target_ids:
        return False
    return True


def resolve_user_preference(
    prefs: dict[str, UserNotificationPreference], rule_key: str
) -> UserNotificationPreference | None:
    """Rule-specific preference if one exists, else the member's default."""
    return prefs.get(rule_key) or prefs.get("")


def _load_preferences(
    organization_id: str,
) -> dict[str, dict[str, UserNotificationPreference]]:
    """Index personal delivery overrides by user and rule within one organization."""
    out: dict[str, dict[str, UserNotificationPreference]] = {}
    for pref in UserNotificationPreference.objects.filter(organization_id=organization_id):
        out.setdefault(str(pref.user_id), {})[pref.rule_key] = pref
    return out


def dispatch_finding(finding_id: str, event: str) -> int:
    """Queue notifications for a finding transition.

    :returns: Number of new deliveries. Repeated calls skip existing deliveries.
    """
    finding = (
        Finding.objects.select_related("target", "organization__plan__expires_to")
        .filter(id=finding_id, target__deleted_at__isnull=True)
        .first()
    )
    if finding is None:
        return 0
    if finding.status == Finding.Status.IGNORED:
        return 0
    if not finding.organization.limits.notifications:
        return 0

    transition_at = {
        "opened": finding.opened_at,
        "resolved": finding.resolved_at,
        "escalated": finding.last_seen_at,
    }.get(event) or finding.first_seen_at
    message = asdict(to_message(finding, event))
    created = 0
    org_id = str(finding.organization_id)

    prior_channels: set[str] = set()
    prior_users: set[str] = set()
    if event == "resolved":
        for channel_id, user_id in NotificationDelivery.objects.filter(
            finding_id=finding_id, event__in=("opened", "escalated")
        ).values_list("channel_id", "user_id"):
            if channel_id:
                prior_channels.add(str(channel_id))
            if user_id:
                prior_users.add(str(user_id))

    for channel in NotificationChannel.objects.filter(organization_id=org_id):
        if event == "resolved":
            if not channel.enabled or not channel.notify_on_resolve:
                continue
            if str(channel.id) not in prior_channels:
                continue
        elif not channel_matches(channel, finding, event):
            continue
        created += _create(
            finding, event, transition_at, message, channel=channel, mode=DeliveryMode.IMMEDIATE
        )

    prefs_by_user = _load_preferences(org_id)
    members = Membership.objects.filter(organization_id=org_id).select_related("user")
    for membership in members:
        user_prefs = prefs_by_user.get(str(membership.user_id), {})
        pref = resolve_user_preference(user_prefs, finding.rule_key)
        mode = pref.mode if pref is not None else DEFAULT_MODE
        min_level = pref.min_level if pref is not None else DEFAULT_MIN_LEVEL
        if mode == DeliveryMode.OFF:
            continue
        if event == "resolved":
            if mode != DeliveryMode.IMMEDIATE or str(membership.user_id) not in prior_users:
                continue
        elif not at_least(finding.level, min_level):
            continue
        created += _create(finding, event, transition_at, message, user=membership.user, mode=mode)

    return created


def close_retired_incidents(findings: QuerySet[Finding], now: dt.datetime) -> None:
    """Send resolution events for previously triggered PagerDuty incidents."""
    triggers = (
        NotificationDelivery.objects.filter(
            finding__in=findings,
            channel__backend="pagerduty",
            channel__enabled=True,
            channel__notify_on_resolve=True,
            event__in=("opened", "escalated"),
            status__in=(NotificationDelivery.Status.SENT, NotificationDelivery.Status.SENDING),
        )
        .select_related("channel", "finding__target", "finding__organization__plan__expires_to")
        .order_by("finding_id", "channel_id", "created_at")
        .distinct("finding_id", "channel_id")
    )
    for trigger in triggers:
        finding = trigger.finding
        message = asdict(to_message(finding, "resolved"))
        message["summary"] = "Monitoring for this finding ended."
        if key := trigger.message.get("dedup_key"):
            message["dedup_key"] = key
        _create(
            finding, "resolved", now, message, mode=DeliveryMode.IMMEDIATE, channel=trigger.channel
        )


def _create(
    finding: Finding,
    event: str,
    transition_at: dt.datetime,
    message: Mapping[str, object],
    *,
    mode: DeliveryMode | str,
    channel: NotificationChannel | None = None,
    user: User | None = None,
) -> int:
    """Create a delivery once per event and recipient and count only newly created rows."""
    _, created = NotificationDelivery.objects.get_or_create(
        finding=finding,
        event=event,
        transition_at=transition_at,
        channel=channel,
        user=user,
        defaults={"organization_id": finding.organization_id, "message": message, "mode": mode},
    )
    return int(created)


def backoff_delay(attempts: int) -> dt.timedelta:
    """Exponential backoff, capped. Attempt 1 waits a minute, 5 waits an hour."""
    seconds = min(60 * (2 ** max(attempts - 1, 0)), 3600)
    return dt.timedelta(seconds=seconds)


def digest_window(mode: str, now: dt.datetime) -> dt.datetime:
    """Oldest delivery a digest run should include."""
    if mode == DeliveryMode.WEEKLY:
        return now - dt.timedelta(days=7)
    return now - dt.timedelta(days=1)


__all__ = [
    "DEFAULT_MIN_LEVEL",
    "DEFAULT_MODE",
    "backoff_delay",
    "channel_matches",
    "digest_window",
    "dispatch_finding",
    "resolve_user_preference",
]
