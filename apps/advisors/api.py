"""Advisor API: findings, ignores, and rule configuration."""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from asgiref.sync import sync_to_async
from django.db import transaction
from django.db.models import Case, IntegerField, Q, QuerySet, Value, When
from django.http import HttpRequest
from django.utils import timezone
from ninja import Query, Router, Schema
from ninja.errors import HttpError
from pydantic import Field

from apps.accounts.middleware import SessionRequest, require_user
from apps.accounts.models import Organization
from apps.accounts.permissions import Permission, check_monitoring_permission
from apps.api.pagination import Page, PageParams, decode_cursor, encode_cursor
from apps.api.sql import SqlParameter
from apps.audit.logger import audit
from apps.collection.api._common import clamp
from apps.targets.models import Target

from .engine import ignore_subject, load_settings, resolve_rule, unignore_subject
from .levels import LEVEL_RANK, Level
from .models import Finding, FindingIgnore, RuleRunState, RuleSetting
from .remediation import with_provider_guidance
from .rendering import finding_url, rule_category, rule_title
from .rules.base import CATEGORIES, all_rules, get_rule

router = Router()

_LEVEL_RANK = Case(
    When(level=Level.ALARM, then=Value(2)),
    When(level=Level.SUGGESTION, then=Value(1)),
    default=Value(0),
    output_field=IntegerField(),
)


class FindingOut(Schema):
    id: UUID
    target_id: UUID
    target_name: str
    rule_key: str
    rule_title: str
    category: str
    subject: str
    subject_ref: dict[str, object] | None
    level: str
    status: str
    title: str
    summary: str
    facts: dict[str, object]
    remediation: list[dict[str, str]]
    first_seen_at: datetime
    last_seen_at: datetime
    opened_at: datetime | None
    resolved_at: datetime | None
    url: str


FindingsPage = Page[FindingOut]


class FindingFilters(Schema):
    target_id: UUID | None = None
    level: str | None = Field(default=None, description="alarm | suggestion | info")
    status: str | None = Field(default="open", description="open | resolved | ignored | all")
    category: str | None = None
    rule_key: str | None = None


class SummaryCounts(Schema):
    alarm: int = 0
    suggestion: int = 0
    info: int = 0
    ignored: int = 0
    total: int = 0


class CategoryCount(Schema):
    category: str
    count: int


class AdvisorSummaryOut(Schema):
    counts: SummaryCounts
    by_category: list[CategoryCount]


class TimelinePoint(Schema):
    day: datetime
    alarm: int = 0
    suggestion: int = 0
    info: int = 0


class FindingTimelineOut(Schema):
    days: int
    points: list[TimelinePoint]


class IgnoreIn(Schema):
    snooze_days: int | None = Field(default=None, ge=1, le=365)
    reason: str = Field(default="", max_length=300)


class RuleOut(Schema):
    key: str
    title: str
    description: str
    category: str
    level: str
    default_level: str
    enabled: bool
    cadence_seconds: int
    min_history_minutes: int
    params: dict[str, object]
    params_schema: dict[str, object]
    open_findings: int = 0
    overrides: dict[str, object] = Field(default_factory=dict)
    unavailable_reason: str = ""


class RuleSettingIn(Schema):
    enabled: bool | None = None
    level: str | None = None
    params: dict[str, object] | None = None


class RuleRunStateOut(Schema):
    rule_key: str
    last_usable_at: datetime | None
    last_run_at: datetime | None
    last_status: str
    last_error: str
    last_duration_ms: int
    last_observation_count: int


def _serialize(finding: Finding) -> FindingOut:
    return FindingOut(
        id=finding.id,
        target_id=finding.target_id,
        target_name=finding.target.name,
        rule_key=finding.rule_key,
        rule_title=rule_title(finding.rule_key),
        category=rule_category(finding.rule_key),
        subject=finding.subject,
        subject_ref=finding.subject_ref,
        level=finding.level,
        status=finding.status,
        title=finding.title,
        summary=finding.summary,
        facts=finding.facts or {},
        remediation=with_provider_guidance(finding.remediation),
        first_seen_at=finding.first_seen_at,
        last_seen_at=finding.last_seen_at,
        opened_at=finding.opened_at,
        resolved_at=finding.resolved_at,
        url=finding_url(finding),
    )


def _base_queryset(org: Organization, filters: FindingFilters) -> QuerySet[Finding]:
    """Restrict findings to visible targets and apply the requested status and severity."""
    qs = Finding.objects.select_related("target").filter(
        target__deleted_at__isnull=True, organization=org
    )
    if filters.target_id:
        qs = qs.filter(target_id=filters.target_id)
    if filters.level:
        if filters.level not in Level.values:
            raise HttpError(400, f"Unknown level: {filters.level}")
        qs = qs.filter(level=filters.level)

    status = filters.status or "open"
    if status == "open":
        qs = qs.filter(status=Finding.Status.OPEN)
    elif status == "resolved":
        qs = qs.filter(status=Finding.Status.RESOLVED)
    elif status == "ignored":
        qs = qs.filter(status=Finding.Status.IGNORED)
    elif status != "all":
        raise HttpError(400, f"Unknown status: {status}")
    else:
        qs = qs.exclude(status=Finding.Status.PENDING)

    if filters.rule_key:
        qs = qs.filter(rule_key=filters.rule_key)
    if filters.category:
        keys = [r.key for r in all_rules() if r.category == filters.category]
        qs = qs.filter(rule_key__in=keys)
    return qs


def _decode_findings_cursor(raw: str | None) -> tuple[int, datetime, UUID] | None:
    """Validate the severity rank, timestamp and finding ID used for pagination."""
    cursor = decode_cursor(raw)
    if cursor is None:
        return None
    sort_value, pk = cursor
    if not isinstance(sort_value, list) or len(sort_value) != 2:
        raise HttpError(400, "Invalid cursor.")
    rank, timestamp = sort_value
    if type(rank) is not int or rank not in LEVEL_RANK.values():
        raise HttpError(400, "Invalid cursor.")
    try:
        seen_at = datetime.fromisoformat(timestamp)
        finding_id = UUID(pk)
    except (TypeError, ValueError) as exc:
        raise HttpError(400, "Invalid cursor.") from exc
    if timezone.is_naive(seen_at):
        raise HttpError(400, "Invalid cursor.")
    return rank, seen_at, finding_id


@router.get("/findings", response=FindingsPage, operation_id="list_findings")
async def list_findings(
    request: HttpRequest, filters: Query[FindingFilters], page: Query[PageParams]
) -> dict[str, object]:
    """List matching findings in pages ordered by severity and first occurrence."""
    org = await check_monitoring_permission(request, Permission.TELEMETRY_VIEW)
    cursor = _decode_findings_cursor(page.cursor)

    def _fetch() -> tuple[list[FindingOut], str | None]:
        """Rank open findings by severity and use the timestamp and ID to break ties."""
        qs = _base_queryset(org, filters)
        if page.q:
            qs = qs.filter(
                Q(title__icontains=page.q)
                | Q(subject__icontains=page.q)
                | Q(target__name__icontains=page.q)
            )
        qs = qs.annotate(rank=_LEVEL_RANK).order_by("-rank", "-first_seen_at", "id")
        if cursor is not None:
            cur_rank, cur_ts, cur_id = cursor
            qs = qs.filter(
                Q(rank__lt=cur_rank)
                | Q(rank=cur_rank, first_seen_at__lt=cur_ts)
                | Q(rank=cur_rank, first_seen_at=cur_ts, id__gt=cur_id)
            )
        rows = list(qs[: page.limit + 1])
        has_next = len(rows) > page.limit
        rows = rows[: page.limit]
        next_cursor = (
            encode_cursor(
                [LEVEL_RANK.get(rows[-1].level, 0), rows[-1].first_seen_at.isoformat()],
                str(rows[-1].id),
            )
            if has_next and rows
            else None
        )
        return [_serialize(f) for f in rows], next_cursor

    items, next_cursor = await sync_to_async(_fetch)()
    return {"items": items, "next_cursor": next_cursor}


@router.get("/findings/summary", response=AdvisorSummaryOut, operation_id="get_advisor_summary")
async def get_advisor_summary(
    request: HttpRequest, target_id: UUID | None = None
) -> dict[str, object]:
    """Count open findings by severity and category, and report the number of ignored findings."""
    org = await check_monitoring_permission(request, Permission.TELEMETRY_VIEW)

    def _fetch() -> dict[str, object]:
        """Count findings for visible targets within the selected organization."""
        qs = Finding.objects.filter(target__deleted_at__isnull=True, organization=org)
        if target_id:
            qs = qs.filter(target_id=target_id)

        counts = SummaryCounts()
        open_qs = qs.filter(status=Finding.Status.OPEN)
        for level in Level.values:
            setattr(counts, level, open_qs.filter(level=level).count())
        counts.ignored = qs.filter(status=Finding.Status.IGNORED).count()
        counts.total = counts.alarm + counts.suggestion + counts.info

        by_category: dict[str, int] = dict.fromkeys(CATEGORIES, 0)
        for rule_key, count in _count_by_rule(open_qs):
            by_category[rule_category(rule_key)] = (
                by_category.get(rule_category(rule_key), 0) + count
            )
        return {
            "counts": counts.model_dump(),
            "by_category": [{"category": c, "count": n} for c, n in by_category.items() if n > 0],
        }

    return await sync_to_async(_fetch)()


def _count_by_rule(qs: QuerySet[Finding]) -> list[tuple[str, int]]:
    """Count findings in each rule's group."""
    from django.db.models import Count

    return [(row["rule_key"], row["n"]) for row in qs.values("rule_key").annotate(n=Count("id"))]


@router.get("/findings/timeline", response=FindingTimelineOut, operation_id="get_advisor_timeline")
async def get_advisor_timeline(
    request: HttpRequest, target_id: UUID | None = None, days: int = 30
) -> dict[str, object]:
    """Count open findings by day and current severity. A finding appears on each day its open
    interval touches. Ignored findings stay out of the series.
    """
    org = await check_monitoring_permission(request, Permission.TELEMETRY_VIEW)
    days = clamp(days, lo=7, hi=90)

    def _fetch() -> dict[str, object]:
        """Reconstruct open finding intervals for each day of the requested history."""
        from django.db import connection

        params: dict[str, SqlParameter] = {"org_id": str(org.id), "days": days}
        target_where = ""
        if target_id:
            target_where = "AND f.target_id = %(target_id)s"
            params["target_id"] = str(target_id)
        with connection.cursor() as cur:
            cur.execute(
                f"""
                WITH days AS (
                    SELECT generate_series(
                        date_trunc('day', now()) - make_interval(days => %(days)s - 1),
                        date_trunc('day', now()),
                        interval '1 day'
                    ) AS day
                )
                SELECT d.day, f.level, COUNT(*) AS n
                FROM days d
                JOIN advisors_finding f
                  ON f.opened_at < d.day + interval '1 day'
                 AND COALESCE(f.resolved_at, now()) >= d.day
                JOIN targets_target t ON t.id = f.target_id AND t.deleted_at IS NULL
                WHERE f.organization_id = %(org_id)s
                  AND f.opened_at IS NOT NULL
                  AND f.status != 'ignored'
                  {target_where}
                GROUP BY d.day, f.level
                ORDER BY d.day
                """,
                params,
            )
            rows: list[tuple[datetime, str, int]] = cur.fetchall()

        now = timezone.now()
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        by_day: dict[datetime, dict[str, int]] = {
            start - timedelta(days=offset): {} for offset in range(days - 1, -1, -1)
        }
        for day, level, n in rows:
            if day in by_day and level in Level.values:
                by_day[day][level] = n
        return {
            "days": days,
            "points": [{"day": day, **counts} for day, counts in sorted(by_day.items())],
        }

    return await sync_to_async(_fetch)()


@router.get("/findings/{finding_id}", response=FindingOut, operation_id="get_finding")
async def get_finding(request: HttpRequest, finding_id: UUID) -> FindingOut:
    """Resolve a finding within the caller's organization and visible targets."""
    org = await check_monitoring_permission(request, Permission.TELEMETRY_VIEW)
    finding = await (
        Finding.objects.select_related("target")
        .filter(target__deleted_at__isnull=True, id=finding_id, organization=org)
        .afirst()
    )
    if finding is None:
        raise HttpError(404, "Finding not found.")
    return _serialize(finding)


@router.post("/findings/{finding_id}/ignore", response=FindingOut, operation_id="ignore_finding")
async def ignore_finding(
    request: SessionRequest, finding_id: UUID, payload: IgnoreIn
) -> FindingOut:
    """Suppress the finding's subject until the requested expiry."""
    org = await check_monitoring_permission(request, Permission.ADVISOR_MANAGE)
    actor = await require_user(request)

    def _ignore() -> FindingOut:
        """Record the suppression and its audit event."""
        finding = (
            Finding.objects.select_related("target", "organization")
            .filter(id=finding_id, organization=org, target__deleted_at__isnull=True)
            .first()
        )
        if finding is None:
            raise HttpError(404, "Finding not found.")
        ignore_subject(
            finding,
            actor=actor,
            reason=payload.reason,
            expires_at=timezone.now() + timedelta(days=payload.snooze_days)
            if payload.snooze_days
            else None,
        )
        audit(
            org,
            actor,
            "advisor.finding_ignored",
            target=finding.target,
            label=finding.target.name,
            rule_key=finding.rule_key,
            subject=finding.subject,
            reason=payload.reason,
        )
        finding.refresh_from_db()
        return _serialize(finding)

    return await sync_to_async(_ignore)()


@router.post(
    "/findings/{finding_id}/unignore", response=FindingOut, operation_id="unignore_finding"
)
async def unignore_finding(request: SessionRequest, finding_id: UUID) -> FindingOut:
    """Remove the subject's suppression and record the actor."""
    org = await check_monitoring_permission(request, Permission.ADVISOR_MANAGE)
    actor = await require_user(request)

    def _unignore() -> FindingOut:
        """Clear the subject's ignore record in this organization."""
        finding = (
            Finding.objects.select_related("target", "organization")
            .filter(id=finding_id, organization=org, target__deleted_at__isnull=True)
            .first()
        )
        if finding is None:
            raise HttpError(404, "Finding not found.")
        unignore_subject(finding)
        audit(
            org,
            actor,
            "advisor.finding_unignored",
            target=finding.target,
            label=finding.target.name,
            rule_key=finding.rule_key,
            subject=finding.subject,
        )
        finding.refresh_from_db()
        return _serialize(finding)

    return await sync_to_async(_unignore)()


class IgnoreOut(Schema):
    expires_at: datetime | None
    id: UUID
    target_id: UUID
    target_name: str
    rule_key: str
    rule_title: str
    subject: str
    reason: str
    created_at: datetime


@router.get("/ignores", response=list[IgnoreOut], operation_id="list_finding_ignores")
async def list_finding_ignores(
    request: HttpRequest, target_id: UUID | None = None
) -> list[dict[str, object]]:
    """List ignored subjects for the organization or a single target."""
    org = await check_monitoring_permission(request, Permission.TELEMETRY_VIEW)

    def _fetch() -> list[dict[str, object]]:
        """Load ignore records for visible subjects in the requested scope."""
        qs = FindingIgnore.objects.select_related("target").filter(organization=org)
        if target_id:
            qs = qs.filter(target_id=target_id)
        return [
            {
                "id": i.id,
                "target_id": i.target_id,
                "target_name": i.target.name,
                "rule_key": i.rule_key,
                "rule_title": rule_title(i.rule_key),
                "subject": i.subject,
                "reason": i.reason,
                "expires_at": i.expires_at,
                "created_at": i.created_at,
            }
            for i in qs.order_by("-created_at")[:500]
        ]

    return await sync_to_async(_fetch)()


@router.delete("/ignores/{ignore_id}", response={204: None}, operation_id="delete_finding_ignore")
async def delete_finding_ignore(request: SessionRequest, ignore_id: UUID) -> tuple[int, None]:
    """Remove an ignore record from the caller's organization."""
    org = await check_monitoring_permission(request, Permission.ADVISOR_MANAGE)
    actor = await require_user(request)

    @transaction.atomic
    def remove() -> None:
        """Lock and remove the ignore record to restore the subject."""
        ignore = (
            FindingIgnore.objects.select_for_update().filter(pk=ignore_id, organization=org).first()
        )
        if ignore is None:
            raise HttpError(404, "Suppression not found.")
        unignore_subject(ignore)
        audit(
            org,
            actor,
            "advisor.finding_unignored",
            target=ignore.target,
            label=ignore.target.name,
            rule_key=ignore.rule_key,
            subject=ignore.subject,
        )

    await sync_to_async(remove)()
    return 204, None


def _overrides(row: RuleSetting | None) -> dict[str, object]:
    if row is None:
        return {}
    return {"enabled": row.enabled, "level": row.level or None, "params": row.params}


@router.get("/rules", response=list[RuleOut], operation_id="list_advisor_rules")
async def list_advisor_rules(
    request: HttpRequest, target_id: UUID | None = None
) -> list[dict[str, object]]:
    """Combine rule definitions with effective settings and open finding counts."""
    org = await check_monitoring_permission(request, Permission.TELEMETRY_VIEW)

    def _fetch() -> list[dict[str, object]]:
        """Match rule overrides with catalog entries and current finding counts."""
        overrides = load_settings(str(org.id), str(target_id) if target_id else None)
        scoped = {
            s.rule_key: s for s in RuleSetting.objects.filter(organization=org, target_id=target_id)
        }
        counts = dict(_open_counts(org, target_id))
        out: list[dict[str, object]] = []
        for rule in all_rules():
            resolved = resolve_rule(rule, overrides.get(rule.key, {}))
            out.append(
                {
                    "key": rule.key,
                    "title": rule.title,
                    "description": rule.description,
                    "category": rule.category,
                    "level": resolved.level,
                    "default_level": rule.level,
                    "enabled": resolved.enabled,
                    "cadence_seconds": rule.cadence_seconds,
                    "min_history_minutes": rule.min_history_minutes,
                    "params": resolved.params.model_dump(mode="json"),
                    "params_schema": rule.params_model.model_json_schema(),
                    "open_findings": counts.get(rule.key, 0),
                    "overrides": _overrides(scoped.get(rule.key)),
                    "unavailable_reason": rule.unavailable_reason,
                }
            )
        return out

    return await sync_to_async(_fetch)()


def _open_counts(org: Organization, target_id: UUID | None) -> list[tuple[str, int]]:
    """Count open findings by rule within the selected scope."""
    qs = Finding.objects.filter(
        target__deleted_at__isnull=True, organization=org, status=Finding.Status.OPEN
    )
    if target_id:
        qs = qs.filter(target_id=target_id)
    return _count_by_rule(qs)


@router.put("/rules/{rule_key}", response=RuleOut, operation_id="update_advisor_rule")
async def update_advisor_rule(
    request: SessionRequest,
    rule_key: str,
    payload: RuleSettingIn,
    target_id: UUID | None = None,
) -> dict[str, object]:
    """Validate the override against the rule's parameters and scope."""
    org = await check_monitoring_permission(request, Permission.ADVISOR_MANAGE)
    actor = await require_user(request)

    rule = get_rule(rule_key)
    if rule is None:
        raise HttpError(404, "Unknown rule.")
    if payload.enabled and rule.unavailable_reason:
        raise HttpError(400, rule.unavailable_reason)
    if payload.level and payload.level not in Level.values:
        raise HttpError(400, f"Unknown level: {payload.level}")
    if payload.params is not None:
        # Pydantic would otherwise discard unknown parameter names.
        unknown = set(payload.params) - set(rule.params_model.model_fields)
        if unknown:
            raise HttpError(400, f"Unknown parameter(s): {', '.join(sorted(unknown))}")

    @transaction.atomic
    def _save() -> dict[str, object]:
        """Update the override under the organization lock."""
        type(org).objects.select_for_update().get(pk=org.pk)
        target = None
        if target_id:
            target = Target.objects.filter(id=target_id, organization=org).first()
            if target is None:
                raise HttpError(404, "Target not found.")
        defaults: dict[str, object] = {}
        if "enabled" in payload.model_fields_set:
            defaults["enabled"] = payload.enabled
        if "level" in payload.model_fields_set:
            defaults["level"] = payload.level or ""
        if payload.params is not None:
            defaults["params"] = payload.params
            inherited = (
                load_settings(str(org.id)).get(rule_key, {}).get("params", {}) if target else {}
            )
            candidates = [{**inherited, **payload.params}]
            if not target:
                candidates.extend(
                    {**payload.params, **params}
                    for params in RuleSetting.objects.filter(
                        organization=org, rule_key=rule_key, target__isnull=False
                    ).values_list("params", flat=True)
                )
            try:
                for candidate in candidates:
                    rule.params_model(**candidate)
            except ValueError as exc:
                raise HttpError(400, f"Invalid effective parameters: {exc}") from exc
        saved, _ = RuleSetting.objects.update_or_create(
            organization=org, target=target, rule_key=rule_key, defaults=defaults
        )
        audit(
            org,
            actor,
            "advisor.rule_updated",
            label=rule_key,
            rule_key=rule_key,
            target_scope=str(target_id) if target_id else "organization",
            metadata={k: defaults[k] for k in ("enabled", "level") if k in defaults},
        )
        overrides = load_settings(str(org.id), str(target_id) if target_id else None)
        resolved = resolve_rule(rule, overrides.get(rule_key, {}))
        return {
            "key": rule.key,
            "title": rule.title,
            "description": rule.description,
            "category": rule.category,
            "level": resolved.level,
            "default_level": rule.level,
            "enabled": resolved.enabled,
            "cadence_seconds": rule.cadence_seconds,
            "min_history_minutes": rule.min_history_minutes,
            "params": resolved.params.model_dump(mode="json"),
            "params_schema": rule.params_model.model_json_schema(),
            "open_findings": next(
                (n for key, n in _open_counts(org, target_id) if key == rule_key), 0
            ),
            "overrides": _overrides(saved),
            "unavailable_reason": rule.unavailable_reason,
        }

    return await sync_to_async(_save)()


@router.get(
    "/targets/{target_id}/rule-status",
    response=list[RuleRunStateOut],
    operation_id="list_rule_run_states",
)
async def list_rule_run_states(request: HttpRequest, target_id: UUID) -> list[dict[str, object]]:
    """Return the latest evaluation state of each rule for a target."""
    org = await check_monitoring_permission(request, Permission.TELEMETRY_VIEW)

    def _fetch() -> list[dict[str, object]]:
        """Read the rule states only if the target belongs to the organization."""
        if not Target.objects.filter(id=target_id, organization=org).exists():
            raise HttpError(404, "Target not found.")
        return [
            {
                "rule_key": s.rule_key,
                "last_usable_at": s.last_usable_at,
                "last_run_at": s.last_attempt_at or s.last_run_at,
                "last_status": s.last_status,
                "last_error": s.last_error,
                "last_duration_ms": s.last_duration_ms,
                "last_observation_count": s.last_observation_count,
            }
            for s in RuleRunState.objects.filter(target_id=target_id).order_by("rule_key")
        ]

    return await sync_to_async(_fetch)()


class RuleEvidenceOut(Schema):
    database: str
    first_sample_at: datetime | None
    latest_sample_at: datetime | None
    warmup_remaining_minutes: int
    missing_inputs: list[str]


@router.get(
    "/targets/{target_id}/rules/{rule_key}/evidence",
    response=list[RuleEvidenceOut],
    operation_id="get_advisor_rule_evidence",
)
async def rule_evidence(
    request: HttpRequest, target_id: UUID, rule_key: str
) -> list[dict[str, object]]:
    """Report the collector evidence available for a rule on this target."""
    org = await check_monitoring_permission(request, Permission.TELEMETRY_VIEW)

    def fetch() -> list[dict[str, object]]:
        """Compare the rule's required inputs with telemetry available for the target."""
        from apps.ingest.coverage import PER_DATABASE, evidence_time, fresh_reads

        target = Target.objects.filter(pk=target_id, organization=org).first()
        rule = get_rule(rule_key)
        if not target or not rule:
            raise HttpError(404, "Server or rule not found.")
        if not rule.inputs:
            return []
        now = timezone.now()
        reads = fresh_reads(target, now)
        databases = sorted(
            {db for feed, db in reads if feed in rule.inputs and feed in PER_DATABASE}
        ) or [""]
        rows: list[dict[str, object]] = []
        for db in databases:
            drive = rule.inputs[0]
            key = (drive, db if drive in PER_DATABASE else "")
            first, latest = reads.starts.get(key), reads.latest.get(key)
            minutes = max(0, int((latest - first).total_seconds() // 60)) if latest and first else 0
            rows.append(
                dict(
                    database=db,
                    first_sample_at=first,
                    latest_sample_at=latest,
                    warmup_remaining_minutes=max(0, rule.min_history_minutes - minutes),
                    missing_inputs=[
                        feed
                        for feed in rule.inputs
                        if evidence_time(reads, (feed,), db, now) is None
                    ],
                )
            )
        return rows

    return await sync_to_async(fetch)()


@router.get("/categories", response=list[str], operation_id="list_advisor_categories")
async def list_advisor_categories(request: HttpRequest) -> list[str]:
    """List the categories in the advisor catalog."""
    await check_monitoring_permission(request, Permission.TELEMETRY_VIEW)
    return list(CATEGORIES)
