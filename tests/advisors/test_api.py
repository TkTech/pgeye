from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from asgiref.sync import sync_to_async
from django.utils import timezone

from apps.advisors.levels import Level
from apps.advisors.models import Finding, FindingIgnore, RuleSetting
from apps.advisors.remediation import sql
from apps.api.pagination import encode_cursor

if TYPE_CHECKING:
    from collections.abc import Awaitable

    from django.test import AsyncClient
    from django.test.client import _MonkeyPatchedASGIResponse as ClientResponse

    from apps.accounts.models import Organization, User
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


HEADERS = {"X-Pgeye-Org": "acme"}


def make_finding(target: Target, **overrides: object) -> Finding:
    """Create a finding in the target's organization with optional field overrides."""
    defaults = {
        "organization": target.organization,
        "target": target,
        "rule_key": "index.unused",
        "subject": "app/public.users.idx_a",
        "level": Level.SUGGESTION,
        "status": Finding.Status.OPEN,
        "title": "idx_a has gone unused",
        "summary": "No scans in 14 days.",
        "facts": {"index_name": "idx_a"},
        "remediation": [sql("DROP INDEX CONCURRENTLY public.idx_a;")],
        "opened_at": timezone.now(),
    }
    return Finding.objects.create(**{**defaults, **overrides})


async def test_list_findings_returns_open_by_default(
    authed_client: AsyncClient, target: Target
) -> None:
    """Request findings without a status filter while both open and closed records exist."""
    await sync_to_async(make_finding)(target)
    await sync_to_async(make_finding)(
        target, subject="resolved_one", status=Finding.Status.RESOLVED
    )

    resp = await authed_client.get("/api/advisors/findings", headers=HEADERS)

    assert resp.status_code == 200
    items = resp.json()["items"]
    assert len(items) == 1
    assert items[0]["subject"] == "app/public.users.idx_a"
    assert items[0]["rule_title"] == "Unused index"
    assert items[0]["category"] == "indexes"
    assert items[0]["url"].endswith(f"/app/t/{target.id}/advisor?finding={items[0]['id']}")


async def test_managed_database_guidance_is_shared_with_notifications(
    authed_client: AsyncClient, target: Target
) -> None:
    """Compare provider-specific guidance in the API and outbound notification."""
    from apps.advisors.rendering import to_message

    blocks = [
        sql("SHOW shared_preload_libraries;"),
        sql(
            "ALTER SYSTEM SET shared_preload_libraries = 'other,pg_stat_statements';",
            caution="Requires a restart.",
        ),
    ]
    finding = await sync_to_async(make_finding)(target, remediation=blocks)
    response = await authed_client.get("/api/advisors/findings", headers=HEADERS)
    rendered = response.json()["items"][0]["remediation"]
    assert len(rendered) == 3
    assert rendered[0] == blocks[0]
    assert rendered[1]["kind"] == "prose"
    assert "provider" in rendered[1]["text"]
    assert "shared_preload_libraries" in rendered[1]["text"]
    assert rendered[2] == blocks[1]
    message = await sync_to_async(to_message)(finding, "opened")
    assert message.remediation == rendered
    await finding.arefresh_from_db()
    assert finding.remediation == blocks


async def test_pending_findings_are_never_listed(
    authed_client: AsyncClient, target: Target
) -> None:
    """Below their streak they are deliberately invisible."""
    await sync_to_async(make_finding)(target, status=Finding.Status.PENDING)

    resp = await authed_client.get("/api/advisors/findings?status=all", headers=HEADERS)

    assert resp.json()["items"] == []


async def test_findings_sort_alarms_first(authed_client: AsyncClient, target: Target) -> None:
    await sync_to_async(make_finding)(
        target, subject="info", level=Level.INFO, last_seen_at=timezone.now()
    )
    await sync_to_async(make_finding)(
        target,
        subject="alarm",
        level=Level.ALARM,
        last_seen_at=timezone.now() - dt.timedelta(hours=5),
    )

    resp = await authed_client.get("/api/advisors/findings", headers=HEADERS)

    assert [i["subject"] for i in resp.json()["items"]] == ["alarm", "info"]


async def test_findings_paginate_across_severities(
    authed_client: AsyncClient, target: Target
) -> None:
    """Cross a severity boundary while following the findings cursor."""

    def _seed() -> None:
        """Seed enough findings to exercise pagination across severity boundaries."""
        for i in range(5):
            make_finding(target, subject=f"a{i}", level=Level.ALARM)
        for i in range(5):
            make_finding(target, subject=f"i{i}", level=Level.INFO)

    await sync_to_async(_seed)()

    seen = []
    url = "/api/advisors/findings?limit=3"
    for _ in range(10):
        resp = await authed_client.get(url, headers=HEADERS)
        body = resp.json()
        seen.extend(i["subject"] for i in body["items"])
        if not body["next_cursor"]:
            break
        url = f"/api/advisors/findings?limit=3&cursor={body['next_cursor']}"

    assert len(seen) == 10
    assert len(set(seen)) == 10, "pagination repeated or dropped rows"
    assert seen[:5] == sorted(seen[:5]) or all(s.startswith("a") for s in seen[:5])


async def test_findings_reject_malformed_cursor_values(authed_client: AsyncClient) -> None:
    """Try malformed rank, timestamp and identifier values inside a cursor."""
    timestamp = "2026-01-01T00:00:00+00:00"
    finding_id = "00000000-0000-0000-0000-000000000001"
    invalid: tuple[tuple[list[int | str], str], ...] = (
        ([], finding_id),
        ([True, timestamp], finding_id),
        ([3, timestamp], finding_id),
        ([0, "invalid"], finding_id),
        ([0, "2026-01-01T00:00:00"], finding_id),
        ([0, timestamp], "invalid"),
    )
    for sort_value, pk in invalid:
        resp = await authed_client.get(
            "/api/advisors/findings", {"cursor": encode_cursor(sort_value, pk)}, headers=HEADERS
        )
        assert resp.status_code == 400, (sort_value, pk)
        assert resp.json()["detail"] == "Invalid cursor."


async def test_filter_by_level_and_category(authed_client: AsyncClient, target: Target) -> None:
    await sync_to_async(make_finding)(target, subject="idx", level=Level.SUGGESTION)
    await sync_to_async(make_finding)(
        target, subject="conn", rule_key="connections.saturation", level=Level.ALARM
    )

    resp = await authed_client.get("/api/advisors/findings?level=alarm", headers=HEADERS)
    assert [i["subject"] for i in resp.json()["items"]] == ["conn"]

    resp = await authed_client.get("/api/advisors/findings?category=indexes", headers=HEADERS)
    assert [i["subject"] for i in resp.json()["items"]] == ["idx"]


async def test_filter_rejects_an_unknown_level(authed_client: AsyncClient, target: Target) -> None:
    resp = await authed_client.get("/api/advisors/findings?level=catastrophe", headers=HEADERS)
    assert resp.status_code == 400


async def test_summary_counts_by_level_and_category(
    authed_client: AsyncClient, target: Target
) -> None:
    """Compare summary counts with a known distribution of findings."""

    def _seed() -> None:
        """Seed findings at multiple severities for the summary counts."""
        make_finding(target, subject="a", level=Level.ALARM)
        make_finding(target, subject="b", level=Level.SUGGESTION)
        make_finding(target, subject="c", level=Level.SUGGESTION)
        make_finding(target, subject="d", level=Level.INFO, status=Finding.Status.IGNORED)

    await sync_to_async(_seed)()

    resp = await authed_client.get("/api/advisors/findings/summary", headers=HEADERS)

    body = resp.json()
    assert body["counts"]["alarm"] == 1
    assert body["counts"]["suggestion"] == 2
    assert body["counts"]["ignored"] == 1
    assert body["counts"]["total"] == 3
    assert {c["category"]: c["count"] for c in body["by_category"]}["indexes"] == 3


async def test_ignore_then_unignore_round_trip(authed_client: AsyncClient, target: Target) -> None:
    """Ignore a subject and restore it through the public endpoints."""
    finding = await sync_to_async(make_finding)(target)

    resp = await authed_client.post(
        f"/api/advisors/findings/{finding.id}/ignore",
        data={"reason": "intentional for reporting"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "ignored"
    assert await FindingIgnore.objects.filter(target=target).acount() == 1

    resp = await authed_client.get("/api/advisors/findings", headers=HEADERS)
    assert resp.json()["items"] == []
    resp = await authed_client.get("/api/advisors/findings?status=ignored", headers=HEADERS)
    assert len(resp.json()["items"]) == 1

    resp = await authed_client.post(
        f"/api/advisors/findings/{finding.id}/unignore", headers=HEADERS
    )
    assert resp.status_code == 200
    assert resp.json()["status"] == "open"
    assert await FindingIgnore.objects.filter(target=target).acount() == 0

    resp = await authed_client.get("/api/advisors/findings", headers=HEADERS)
    assert len(resp.json()["items"]) == 1


async def test_ignore_writes_an_audit_entry(authed_client: AsyncClient, target: Target) -> None:
    from apps.audit.models import AuditLogEntry

    finding = await sync_to_async(make_finding)(target)
    await authed_client.post(
        f"/api/advisors/findings/{finding.id}/ignore",
        data={"reason": "known"},
        content_type="application/json",
        headers=HEADERS,
    )

    entry = await AuditLogEntry.objects.filter(action="advisor.finding_ignored").afirst()
    assert entry is not None
    assert entry.metadata["rule_key"] == "index.unused"
    assert entry.metadata["reason"] == "known"


async def test_ignores_are_listable(authed_client: AsyncClient, target: Target) -> None:
    finding = await sync_to_async(make_finding)(target)
    await authed_client.post(
        f"/api/advisors/findings/{finding.id}/ignore",
        data={"reason": "known"},
        content_type="application/json",
        headers=HEADERS,
    )

    resp = await authed_client.get("/api/advisors/ignores", headers=HEADERS)

    body = resp.json()
    assert len(body) == 1
    assert body[0]["rule_title"] == "Unused index"
    assert body[0]["reason"] == "known"


async def test_findings_are_scoped_to_the_organization(
    authed_client: AsyncClient, target: Target, transactional_db: None
) -> None:
    """Another org's finding must be invisible and un-ignorable."""

    def _other() -> Finding:
        """Create a separate organization and target for authorization checks."""
        from apps.accounts.models import Organization, User
        from apps.targets.models import Target, generate_ingest_token

        other_user = User.objects.create_user(email="bob@other.test", password="x")
        other_org = Organization.objects.create(name="Other", slug="other", created_by=other_user)
        _, digest = generate_ingest_token()
        other_target = Target.objects.create(
            organization=other_org, name="theirs", ingest_token_hash=digest
        )
        return make_finding(other_target, organization=other_org)

    foreign = await sync_to_async(_other)()

    resp = await authed_client.get("/api/advisors/findings", headers=HEADERS)
    assert resp.json()["items"] == []

    resp = await authed_client.get(f"/api/advisors/findings/{foreign.id}", headers=HEADERS)
    assert resp.status_code == 404

    resp = await authed_client.post(
        f"/api/advisors/findings/{foreign.id}/ignore",
        data={"reason": "x"},
        content_type="application/json",
        headers=HEADERS,
    )
    assert resp.status_code == 404


async def test_rules_catalog_exposes_schemas_and_counts(
    authed_client: AsyncClient, target: Target
) -> None:
    """Read effective parameter schemas and finding counts from the rule catalog."""
    await sync_to_async(make_finding)(target)

    resp = await authed_client.get("/api/advisors/rules", headers=HEADERS)

    rules = {r["key"]: r for r in resp.json()}
    assert len(rules) >= 40
    unused = rules["index.unused"]
    assert unused["category"] == "indexes"
    assert unused["level"] == "suggestion"
    assert unused["open_findings"] == 1
    assert "lookback_days" in unused["params"]
    assert "lookback_days" in unused["params_schema"]["properties"]


async def test_update_rule_threshold(
    authed_client: AsyncClient, organization: Organization
) -> None:
    resp = await authed_client.put(
        "/api/advisors/rules/index.unused",
        data={"params": {"lookback_days": 30}},
        content_type="application/json",
        headers=HEADERS,
    )

    assert resp.status_code == 200
    assert resp.json()["params"]["lookback_days"] == 30
    setting = await RuleSetting.objects.filter(rule_key="index.unused").afirst()
    assert setting is not None
    assert setting.params["lookback_days"] == 30


async def test_update_rule_rejects_an_out_of_range_threshold(
    authed_client: AsyncClient, organization: Organization
) -> None:
    """The rule's own pydantic model is the validator, so limits hold here too."""
    resp = await authed_client.put(
        "/api/advisors/rules/index.unused",
        data={"params": {"lookback_days": 900}},
        content_type="application/json",
        headers=HEADERS,
    )

    assert resp.status_code == 400
    assert not await RuleSetting.objects.aexists()


async def test_update_rule_rejects_an_unknown_param(
    authed_client: AsyncClient, organization: Organization
) -> None:
    """A misspelled param must be rejected, not silently dropped at eval time."""
    resp = await authed_client.put(
        "/api/advisors/rules/index.unused",
        data={"params": {"lookback_dayz": 30}},
        content_type="application/json",
        headers=HEADERS,
    )

    assert resp.status_code == 400
    assert not await RuleSetting.objects.aexists()


async def test_update_rule_rejects_unknown_rule(
    authed_client: AsyncClient, organization: Organization
) -> None:
    resp = await authed_client.put(
        "/api/advisors/rules/not.a.rule",
        data={"enabled": False},
        content_type="application/json",
        headers=HEADERS,
    )
    assert resp.status_code == 404


async def test_disable_a_rule_for_the_org(
    authed_client: AsyncClient, organization: Organization
) -> None:
    resp = await authed_client.put(
        "/api/advisors/rules/index.unused",
        data={"enabled": False},
        content_type="application/json",
        headers=HEADERS,
    )

    assert resp.status_code == 200
    assert resp.json()["enabled"] is False


async def test_categories_endpoint(authed_client: AsyncClient, organization: Organization) -> None:
    resp = await authed_client.get("/api/advisors/categories", headers=HEADERS)

    assert resp.status_code == 200
    assert "indexes" in resp.json()


async def test_anonymous_access_is_rejected(client: AsyncClient, target: Target) -> None:
    resp = await client.get("/api/advisors/findings", headers=HEADERS)
    assert resp.status_code in (401, 403)


@pytest.mark.parametrize(
    ("role", "can_ignore"),
    [("owner", True), ("admin", True), ("member", True), ("viewer", False)],
)
async def test_ignore_requires_advisor_manage(
    client: AsyncClient,
    user: User,
    organization: Organization,
    target: Target,
    role: str,
    can_ignore: bool,
) -> None:
    """Attempt to suppress a finding from a membership without advisor-management permission."""
    from importlib import import_module

    from django.conf import settings as dj_settings
    from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY

    from apps.accounts.models import Membership

    await Membership.objects.filter(user=user, organization=organization).aupdate(role=role)
    finding = await sync_to_async(make_finding)(target)

    engine = import_module(dj_settings.SESSION_ENGINE)
    session = engine.SessionStore()
    session[SESSION_KEY] = str(user.pk)
    session[HASH_SESSION_KEY] = await sync_to_async(user.get_session_auth_hash)()
    session[BACKEND_SESSION_KEY] = "django.contrib.auth.backends.ModelBackend"
    session["active_org"] = organization.slug
    await sync_to_async(session.save)()
    client.cookies[dj_settings.SESSION_COOKIE_NAME] = session.session_key

    resp = await client.post(
        f"/api/advisors/findings/{finding.id}/ignore",
        data={"reason": "x"},
        content_type="application/json",
        headers=HEADERS,
    )

    if can_ignore:
        assert resp.status_code == 200
    else:
        assert resp.status_code == 403
        resp = await client.get("/api/advisors/findings", headers=HEADERS)
        assert resp.status_code == 200


async def test_finding_exposes_subject_ref(authed_client: AsyncClient, target: Target) -> None:
    ref = {
        "type": "index",
        "database": "app",
        "schema": "public",
        "relation": "users",
        "index": "idx_a",
    }
    await sync_to_async(make_finding)(target, subject_ref=ref)

    resp = await authed_client.get("/api/advisors/findings", headers=HEADERS)

    assert resp.status_code == 200
    items = resp.json()["items"]
    assert items[0]["subject_ref"] == ref


async def test_finding_subject_ref_null_when_absent(
    authed_client: AsyncClient, target: Target
) -> None:
    await sync_to_async(make_finding)(target)

    resp = await authed_client.get("/api/advisors/findings", headers=HEADERS)

    assert resp.json()["items"][0]["subject_ref"] is None


async def test_object_url_builds_per_ref_type(target: Target) -> None:
    """Resolve deep links for the different subject reference shapes."""
    from apps.advisors.rendering import object_label, object_url

    seq = iter(range(100))

    def finding_with(ref: dict[str, str]) -> Awaitable[Finding]:
        """Build a finding with a distinct subject for each reference shape."""
        return sync_to_async(make_finding)(target, subject=f"s-{next(seq)}", subject_ref=ref)

    base = f"/app/t/{target.id}"
    f = await finding_with({"type": "statement", "database": "app", "fingerprint": "42"})
    assert object_url(f).endswith(f"{base}/queries/42?db=app")
    assert object_label(f) == "View query"

    f = await finding_with(
        {"type": "relation", "database": "app", "schema": "public", "relation": "user events"}
    )
    assert object_url(f).endswith(f"{base}/tables/app/public/user%20events")

    f = await finding_with({"type": "page", "page": "replication"})
    assert object_url(f).endswith(f"{base}/replication")

    f = await finding_with({"type": "page", "page": "not-a-page"})
    assert object_url(f) == ""


async def test_timeline_counts_open_intervals_by_day(
    authed_client: AsyncClient, target: Target
) -> None:
    """Count a finding on the days its open interval overlaps."""
    now = timezone.now()
    await sync_to_async(make_finding)(
        target, subject="alarm-a", level=Level.ALARM, opened_at=now - dt.timedelta(days=10)
    )
    await sync_to_async(make_finding)(
        target,
        subject="sugg-b",
        status=Finding.Status.RESOLVED,
        opened_at=now - dt.timedelta(days=5),
        resolved_at=now - dt.timedelta(days=2),
    )
    await sync_to_async(make_finding)(
        target,
        subject="ignored-c",
        status=Finding.Status.IGNORED,
        opened_at=now - dt.timedelta(days=10),
    )

    resp = await authed_client.get("/api/advisors/findings/timeline?days=7", headers=HEADERS)

    assert resp.status_code == 200
    body = resp.json()
    assert body["days"] == 7
    points = body["points"]
    assert len(points) == 7
    assert points[-1]["alarm"] == 1
    assert points[-1]["suggestion"] == 0
    assert points[-3]["suggestion"] == 1
    assert points[-2]["suggestion"] == 0
    assert all(p["alarm"] == 1 for p in points)


async def test_timeline_scopes_to_target(authed_client: AsyncClient, target: Target) -> None:
    import uuid

    await sync_to_async(make_finding)(target, opened_at=timezone.now())

    resp = await authed_client.get(
        f"/api/advisors/findings/timeline?days=7&target_id={uuid.uuid4()}", headers=HEADERS
    )

    assert resp.status_code == 200
    total = sum(p["alarm"] + p["suggestion"] + p["info"] for p in resp.json()["points"])
    assert total == 0


async def test_sequence_thresholds_validate_across_scopes_and_reset(
    authed_client: AsyncClient, target: Target
) -> None:
    """Apply organization and target threshold overrides, then remove the override."""
    url = "/api/advisors/rules/storage.sequence_exhaustion"
    scoped = f"{url}?target_id={target.pk}"

    async def put(path: str, **data: object) -> ClientResponse:
        return await authed_client.put(
            path, data=data, content_type="application/json", headers=HEADERS
        )

    assert (await put(url, params={"suggestion_pct": 60})).status_code == 200
    assert (await put(scoped, params={"alarm_pct": 70}, level="info")).status_code == 200
    assert (await put(url, params={"suggestion_pct": 80})).status_code == 400
    reset = await put(scoped, params={}, level=None)
    assert reset.status_code == 200
    assert reset.json()["params"]["suggestion_pct"] == 60
    assert reset.json()["params"]["alarm_pct"] == 90
    assert reset.json()["level"] == "suggestion"


async def test_unavailable_rule_cannot_be_enabled(authed_client: AsyncClient) -> None:
    response = await authed_client.put(
        "/api/advisors/rules/timescale.cagg_stale",
        data={"enabled": True},
        content_type="application/json",
        headers=HEADERS,
    )
    assert response.status_code == 400


async def test_evidence_endpoint_reports_database_warmup_and_missing_feed(
    authed_client: AsyncClient, target: Target
) -> None:
    from apps.ingest.models import CollectorRead

    now = timezone.now()
    await CollectorRead.objects.acreate(
        target=target,
        source="index_usage",
        database="app",
        first_sampled_at=now - dt.timedelta(days=1),
        sampled_at=now,
    )
    response = await authed_client.get(
        f"/api/advisors/targets/{target.pk}/rules/index.unused/evidence", headers=HEADERS
    )
    assert response.status_code == 200
    (row,) = response.json()
    assert row["database"] == "app" and row["warmup_remaining_minutes"] > 0
    assert (
        "relation_schemas" in row["missing_inputs"] and "index_usage" not in row["missing_inputs"]
    )
