from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import quote

from django.conf import settings

from .models import Finding
from .remediation import with_provider_guidance
from .rules.base import PAGES, get_rule

if TYPE_CHECKING:
    from apps.notifications.backends.base import Message


def finding_url(finding: Finding) -> str:
    base = settings.PGEYE_PUBLIC_URL.rstrip("/")
    if finding.rule_key == "index.recommendation":
        return f"{base}/app/t/{finding.target_id}/indexes/recommendations/{finding.id}"
    return f"{base}/app/t/{finding.target_id}/advisor?finding={finding.id}"


_OBJECT_LABELS = {
    "statement": "View query",
    "relation": "View table",
    "index": "View index",
    "page": "View page",
}


def object_url(finding: Finding) -> str:
    """Deep link to the object page a finding's subject_ref points at.

    Unlike finding_url this survives the finding row itself - the query or
    table page exists as long as the data does, so a notification link keeps
    working after the finding resolves and is eventually pruned. Empty string
    when there is no ref or it doesn't map to a real SPA route.
    """
    ref = finding.subject_ref or {}
    base = f"{settings.PGEYE_PUBLIC_URL.rstrip('/')}/app/t/{finding.target_id}"

    def seg(key: str) -> str:
        return quote(str(ref.get(key, "")), safe="")

    match ref.get("type"):
        case "statement" if ref.get("fingerprint"):
            db = f"?db={seg('database')}" if ref.get("database") else ""
            return f"{base}/queries/{seg('fingerprint')}{db}"
        case "relation" if ref.get("relation"):
            return f"{base}/tables/{seg('database')}/{seg('schema')}/{seg('relation')}"
        case "index" if ref.get("index"):
            return (
                f"{base}/indexes/{seg('database')}/{seg('schema')}/{seg('relation')}/{seg('index')}"
            )
        case "page" if ref.get("page") in PAGES:
            return f"{base}/{ref['page']}"
    return ""


def object_label(finding: Finding) -> str:
    ref = finding.subject_ref or {}
    return _OBJECT_LABELS.get(ref.get("type", ""), "")


def dedup_key(finding: Finding) -> str:
    """Each occurrence shares one incident key across its opening and recovery."""
    return str(finding.pk)


def rule_title(rule_key: str) -> str:
    rule = get_rule(rule_key)
    return rule.title if rule else rule_key


def rule_category(rule_key: str) -> str:
    rule = get_rule(rule_key)
    return rule.category if rule else "health"


def to_message(finding: Finding, event: str) -> Message:
    """Build the backend-neutral message for one finding transition."""
    from apps.notifications.backends.base import Message

    return Message(
        event=event,
        level=finding.level,
        title=finding.title,
        summary=finding.summary,
        rule_key=finding.rule_key,
        rule_title=rule_title(finding.rule_key),
        target_name=finding.target.name,
        organization_name=finding.organization.name,
        url=finding_url(finding),
        object_url=object_url(finding),
        object_label=object_label(finding),
        facts=finding.facts or {},
        remediation=with_provider_guidance(finding.remediation),
        dedup_key=dedup_key(finding),
    )


__all__ = [
    "dedup_key",
    "finding_url",
    "object_label",
    "object_url",
    "rule_category",
    "rule_title",
    "to_message",
]
