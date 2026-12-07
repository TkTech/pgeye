from __future__ import annotations

import datetime as dt
import logging
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING, TypedDict
from uuid import UUID

from django.db import IntegrityError, connection, transaction
from django.db.models import Q
from django.db.models.functions import Greatest
from django.utils import timezone
from pydantic import BaseModel, ValidationError

from apps.ingest.coverage import PER_DATABASE, evidence_time, fresh_reads, supports_feed
from apps.ingest.models import CollectorRead, MonitoringSnapshot

from .levels import LEVEL_RANK, Level
from .models import Finding, FindingIgnore, RuleRunState, RuleSetting
from .rules.base import REGISTRY, Observation, Rule, RuleContext

if TYPE_CHECKING:
    from django.db.models import QuerySet

    from apps.accounts.models import User
    from apps.ingest.coverage import ReadCoverage
    from apps.targets.models import Target

log = logging.getLogger("pgeye.advisors")


@dataclass(frozen=True)
class FindingEvent:
    """A lifecycle transition worth telling someone about."""

    finding_id: str
    event: str  # "opened" | "escalated" | "resolved"
    rule_key: str
    level: str
    target_id: str
    organization_id: str


@dataclass(frozen=True)
class ResolvedRule:
    """A rule plus the org's overrides applied."""

    rule: Rule
    enabled: bool
    level: str
    params: BaseModel
    level_overridden: bool = False


class RuleOverride(TypedDict, total=False):
    level: str
    enabled: bool
    params: dict[str, object]


def load_settings(organization_id: str, target_id: str | None = None) -> dict[str, RuleOverride]:
    """Merge org-wide and per-target rule settings into one lookup.

    Target rows win over org rows field by field, so an org can set a default
    threshold and a single noisy server can override just that one value.
    ``target_id`` of None asks for the org-wide view only.
    """
    merged: dict[str, RuleOverride] = {}
    scope = Q(target_id=None)
    if target_id:
        scope |= Q(target_id=target_id)
    rows = RuleSetting.objects.filter(organization_id=organization_id).filter(scope)
    for row in sorted(rows, key=lambda r: r.target_id is not None):
        entry = merged.setdefault(row.rule_key, {})
        if row.enabled is not None:
            entry["enabled"] = row.enabled
        if row.level:
            entry["level"] = row.level
        if row.params:
            entry.setdefault("params", {}).update(row.params)
    return merged


def resolve_rule(rule: Rule, overrides: RuleOverride) -> ResolvedRule:
    """Apply overrides to a registry rule, falling back to defaults."""
    raw_params = overrides.get("params") or {}
    try:
        params = rule.params_model(**raw_params)
    except ValidationError:
        log.warning(
            "Invalid stored params for rule %s; falling back to defaults.", rule.key, exc_info=True
        )
        params = rule.params_model()
    return ResolvedRule(
        rule=rule,
        enabled=overrides.get("enabled", rule.enabled_by_default),
        level=overrides.get("level") or rule.level,
        params=params,
        level_overridden=bool(overrides.get("level")),
    )


_SWEEP_SECONDS = 300


def _cadence_due(last_run: dt.datetime, now: dt.datetime, cadence_seconds: int) -> bool:
    """Allow a run at the sweep boundary and skip later runs in the same slot."""
    elapsed = (now - last_run).total_seconds()
    if elapsed >= cadence_seconds:
        return True
    if cadence_seconds < _SWEEP_SECONDS or elapsed < _SWEEP_SECONDS / 2:
        return False
    last_slot = int(last_run.timestamp()) // _SWEEP_SECONDS
    current_slot = int(now.timestamp()) // _SWEEP_SECONDS
    return (current_slot - last_slot) * _SWEEP_SECONDS >= cadence_seconds


def due_rules(
    target: Target, now: dt.datetime, starts: dict[str, dt.datetime] | None = None
) -> list[tuple[ResolvedRule, RuleRunState | None]]:
    """Rules whose cadence has elapsed and whose history requirement is met."""
    settings_map = load_settings(str(target.organization_id), str(target.id))
    states = {s.rule_key: s for s in RuleRunState.objects.filter(target=target)}
    if starts is None:
        starts = _source_starts(target)
    stale = target.is_stale() or target.status == target.Status.DISABLED

    out: list[tuple[ResolvedRule, RuleRunState | None]] = []
    for rule in REGISTRY.values():
        resolved = resolve_rule(rule, settings_map.get(rule.key, {}))
        if not resolved.enabled or rule.unavailable_reason:
            continue
        if stale and not rule.runs_when_stale:
            continue
        if _history_minutes(target, rule, starts, now) < rule.min_history_minutes:
            continue
        state = states.get(rule.key)
        if state and state.retry_after and now < state.retry_after:
            continue
        if state is not None and state.last_run_at is not None:
            if not _cadence_due(state.last_run_at, now, rule.cadence_seconds):
                continue
        out.append((resolved, state))
    return out


def json_safe(value: object) -> object:
    """Coerce a fact into something the JSONField can store.

    Aggregates are the usual offender: ``SUM(bigint)`` comes back from
    Postgres as ``numeric``, which psycopg hands over as ``Decimal`` and
    ``json.dumps`` refuses. Normalising here means a rule can put a raw query
    result straight into ``facts`` without every author remembering which
    aggregate widens which type.
    """
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dt.datetime | dt.date):
        return value.isoformat()
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, dict):
        return {str(k): json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_safe(v) for v in value]
    return value


def _source_starts(target: Target) -> dict[str, dt.datetime]:
    """Find when each telemetry source first supplied evidence."""
    starts: dict[str, dt.datetime] = {}
    for source, first, latest in CollectorRead.objects.filter(target=target).values_list(
        "source", "first_sampled_at", "sampled_at"
    ):
        start = first or latest
        starts[source] = min(starts.get(source, start), start)
    return starts


def _history_minutes(
    target: Target, rule: Rule, starts: dict[str, dt.datetime], now: dt.datetime
) -> int:
    """Measure available history from the start of the required feeds."""
    if rule.inputs:
        start = starts.get(rule.inputs[0])
    else:
        start = target.created_at
    return max(0, int((now - start).total_seconds() // 60)) if start else 0


def lock_evaluation(target_id: str | UUID, *, wait: bool = False) -> bool:
    """Serialize evaluations and demo replacement in the current transaction."""
    fn = "pg_advisory_xact_lock" if wait else "pg_try_advisory_xact_lock"
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {fn}(hashtextextended(%s, 0))", [f"advisor:{target_id}"])
        result = cursor.fetchone()[0]
    return wait or result


def _retire(findings: QuerySet[Finding], now: dt.datetime, notify: bool) -> None:
    """Resolve retired findings and close their incidents when requested."""
    from apps.notifications.service import close_retired_incidents

    if notify:
        close_retired_incidents(findings, now)
    findings.update(status=Finding.Status.RESOLVED, resolved_at=now)


@transaction.atomic
def evaluate_target(
    target: Target, *, now: dt.datetime | None = None, notify: bool = True
) -> list[FindingEvent]:
    """Run every due rule for one target. Returns the lifecycle events."""
    now = now or timezone.now()
    if not lock_evaluation(target.pk):
        return []
    for expired in FindingIgnore.objects.select_for_update().filter(
        target=target, expires_at__lte=now
    ):
        unignore_subject(expired)
    settings = load_settings(str(target.organization_id), str(target.pk))
    active: list[str] = [
        r.key
        for r in REGISTRY.values()
        if settings.get(r.key, {}).get("enabled", r.enabled_by_default)
    ]
    if target.status == target.Status.DISABLED:
        active = []
    _retire(
        Finding.objects.filter(target=target, status__in=_LIVE_STATUSES).exclude(
            rule_key__in=active
        ),
        now,
        notify,
    )
    RuleRunState.objects.filter(target=target).exclude(rule_key__in=active).delete()
    if target.status == target.Status.DISABLED:
        return []
    inventory = MonitoringSnapshot.objects.filter(
        target=target, source="database_inventory"
    ).first()
    if inventory:
        scoped = [
            r.key
            for r in REGISTRY.values()
            if PER_DATABASE.intersection(r.inputs)
            or r.key
            in (
                "health.database_unreachable",
                "health.collector_failure",
                "vacuum.database_freeze_age",
            )
        ]
        retired = []
        for row in Finding.objects.filter(
            target=target, status__in=_LIVE_STATUSES, rule_key__in=scoped
        ).only("id", "rule_key", "facts", "subject_ref", "last_evidence_at"):
            name = row.facts.get("database") or (row.subject_ref or {}).get("database")
            if name and row.last_evidence_at and row.last_evidence_at <= inventory.sampled_at:
                member = inventory.data.get(name)
                if (
                    not member
                    or (
                        member.get("new_incarnation")
                        and row.last_evidence_at < dt.datetime.fromisoformat(member["since"])
                    )
                    or any(
                        not supports_feed(member, source)
                        for source in REGISTRY[row.rule_key].inputs
                    )
                ):
                    retired.append(row.pk)
        if retired:
            _retire(Finding.objects.filter(pk__in=retired), now, notify)
    events: list[FindingEvent] = []
    reads = fresh_reads(target, now)
    starts = _source_starts(target)
    for resolved, state in due_rules(target, now, starts):
        events.extend(
            _run_one(target, resolved, state, now, reads=reads, starts=starts, notify=notify)
        )
    return events


def _run_one(
    target: Target,
    resolved: ResolvedRule,
    state: RuleRunState | None,
    now: dt.datetime,
    *,
    reads: ReadCoverage | None = None,
    starts: dict[str, dt.datetime] | None = None,
    notify: bool = True,
) -> list[FindingEvent]:
    """Evaluate the rule and record its outcome before returning finding events."""
    rule = resolved.rule
    is_baseline = state is None or state.last_run_at is None

    started = time.monotonic()
    try:
        if reads is None:
            reads = fresh_reads(target, now)
        ctx = RuleContext(
            target=target,
            organization=target.organization,
            params=resolved.params,
            now=now,
            reads=reads,
            history_minutes=_history_minutes(
                target, rule, _source_starts(target) if starts is None else starts, now
            ),
        )
        missing = any(
            not any(feed == source and stamp for (feed, _), stamp in reads.items())
            for source in rule.inputs
        )
        restricted = bool(
            (
                rule.key == "index.invalid"
                or set(rule.inputs)
                & {
                    "activity",
                    "backend_activity",
                    "replication",
                    "role_connections",
                    "subscription_workers",
                    "vacuum_workers",
                    "vacuum_progress",
                    "lock_waits",
                }
            )
            and (target.server_info or {}).get("all_session_stats_visible") is False
        )
        if missing or restricted:
            _record_state(
                target,
                rule.key,
                now,
                RuleRunState.Status.SKIPPED,
                "Collector lacks access to all session statistics."
                if restricted
                else "Waiting for fresh collector data.",
                started,
                0,
                advance=False,
            )
            return []
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute("SHOW statement_timeout")
            previous_timeout: str = cur.fetchone()[0]
            cur.execute("SELECT set_config('statement_timeout', '30s', true)")
            observations = list(rule.evaluate(ctx))
            cur.execute("SELECT set_config('statement_timeout', %s, true)", [previous_timeout])
        with transaction.atomic():
            events, frozen, measured_at = _diff(
                target,
                resolved,
                observations,
                now,
                reads=reads,
                suppress_events=is_baseline,
                ctx=ctx,
            )
            complete_at = evidence_time(reads, rule.inputs, None, now, rule.min_history_minutes)
            if ctx.measured_subjects and complete_at is not None:
                measured_at = max(measured_at or complete_at, complete_at)
            frozen = frozen or complete_at is None
            status = RuleRunState.Status.OK
            if frozen:
                status = RuleRunState.Status.PARTIAL if measured_at else RuleRunState.Status.SKIPPED
            if events and notify:
                from apps.notifications.service import dispatch_finding

                for ev in events:
                    dispatch_finding(ev.finding_id, ev.event)
            _record_state(
                target,
                rule.key,
                now,
                status,
                "Waiting for complete or newer collector data." if frozen else "",
                started,
                len(observations),
                usable_at=measured_at if frozen else complete_at,
            )
    except Exception as exc:
        if isinstance(exc, IntegrityError) and (
            getattr(getattr(exc.__cause__, "diag", None), "constraint_name", None)
            == "uniq_live_finding"
        ):
            log.info("Concurrent evaluation opened %s for target %s", rule.key, target.id)
            return []
        log.exception("Advisor rule %s failed for target %s", rule.key, target.id)
        _record_state(
            target,
            rule.key,
            now,
            RuleRunState.Status.ERROR,
            str(exc)[:2000],
            started,
            0,
            advance=False,
        )
        return []
    return events


def _record_state(
    target: Target,
    rule_key: str,
    now: dt.datetime,
    status: str,
    error: str,
    started: float,
    count: int,
    *,
    advance: bool = True,
    usable_at: dt.datetime | None = None,
) -> None:
    """Record the latest attempt, retry deadline and usable observation time."""
    defaults: dict[str, object] = {
        "last_attempt_at": now,
        "failures": 0,
        "retry_after": None,
        "last_status": status,
        "last_error": error,
        "last_duration_ms": int((time.monotonic() - started) * 1000),
        "last_observation_count": count,
    }
    if status == RuleRunState.Status.ERROR:
        previous = (
            RuleRunState.objects.filter(target=target, rule_key=rule_key)
            .values_list("failures", flat=True)
            .first()
            or 0
        )
        defaults.update(
            failures=previous + 1,
            retry_after=now + dt.timedelta(minutes=min(5 * 2 ** min(previous, 7), 360)),
        )
    if advance:
        defaults["last_run_at"] = now
    create_defaults = defaults.copy()
    if usable_at is not None:
        defaults["last_usable_at"] = Greatest("last_usable_at", usable_at)
        create_defaults["last_usable_at"] = usable_at
    RuleRunState.objects.update_or_create(
        target=target, rule_key=rule_key, defaults=defaults, create_defaults=create_defaults
    )


def _diff(
    target: Target,
    resolved: ResolvedRule,
    observations: list[Observation],
    now: dt.datetime,
    *,
    suppress_events: bool,
    reads: ReadCoverage,
    ctx: RuleContext[BaseModel],
) -> tuple[list[FindingEvent], bool, dt.datetime | None]:
    """Match observations to locked findings and apply the rule's open and close thresholds."""
    rule = resolved.rule
    events: list[FindingEvent] = []

    live = {
        f.subject: f
        for f in Finding.objects.select_for_update().filter(
            target=target, rule_key=rule.key, status__in=_LIVE_STATUSES
        )
    }
    observed = {o.subject: o for o in observations}
    ignored = set(
        FindingIgnore.objects.filter(target=target, rule_key=rule.key).values_list(
            "subject", flat=True
        )
    )

    measured_at = None
    frozen = bool(ctx.uncertain_subjects or ctx.incomplete_databases)
    for rank, (subject, obs) in enumerate(observed.items()):
        level = resolved.level if resolved.level_overridden else (obs.level or resolved.level)
        database = obs.facts.get("database") or (obs.subject_ref or {}).get("database")
        stamp = evidence_time(
            reads,
            rule.inputs,
            database if isinstance(database, str) else None,
            now,
            rule.min_history_minutes,
        )
        if stamp is None:
            frozen = True
            continue
        measured_at = max(measured_at or stamp, stamp)
        existing = live.get(subject)
        if (
            existing is not None
            and existing.last_evidence_at
            and stamp <= existing.last_evidence_at
        ):
            continue
        if existing is None:
            if rule.discovery_limit and rank >= rule.discovery_limit:
                continue
            events.extend(
                _open_new(
                    target,
                    rule,
                    subject,
                    obs,
                    level,
                    now,
                    subject in ignored,
                    suppress_events,
                    stamp,
                )
            )
            continue

        previous_level = existing.level
        was_open = existing.status == Finding.Status.OPEN
        existing.title = obs.title[:300]
        existing.last_evidence_at = stamp
        existing.summary = obs.summary
        existing.facts = json_safe(obs.facts)
        existing.remediation = obs.remediation
        existing.subject_ref = obs.subject_ref
        existing.level = level
        existing.last_seen_at = now
        existing.open_streak += 1
        existing.clear_streak = 0
        fields = [
            "title",
            "last_evidence_at",
            "summary",
            "facts",
            "remediation",
            "subject_ref",
            "level",
            "last_seen_at",
            "open_streak",
            "clear_streak",
        ]
        if existing.status == Finding.Status.PENDING and existing.open_streak >= rule.open_after:
            if subject in ignored:
                existing.status = Finding.Status.IGNORED
            else:
                existing.status = Finding.Status.OPEN
                existing.opened_at = now
                if not existing.seen_on_first_run or level == Level.ALARM:
                    events.append(_event(existing, "opened"))
            fields += ["status", "opened_at"]
        elif (
            was_open
            and not resolved.level_overridden
            and not suppress_events
            and LEVEL_RANK.get(level, 0) > LEVEL_RANK.get(previous_level, 0)
        ):
            events.append(_event(existing, "escalated"))
        existing.save(update_fields=fields)
        obs.save_evidence(existing)

    for subject, existing in live.items():
        if subject in observed:
            continue
        database = existing.facts.get("database") or (existing.subject_ref or {}).get("database")
        if subject in ctx.uncertain_subjects or (
            subject not in ctx.measured_subjects
            and (database in ctx.incomplete_databases or "*" in ctx.incomplete_databases)
        ):
            continue
        stamp = evidence_time(reads, rule.inputs, database, now, rule.min_history_minutes)
        if stamp is None:
            frozen = True
            continue
        measured_at = max(measured_at or stamp, stamp)
        if existing.last_evidence_at and stamp <= existing.last_evidence_at:
            continue
        existing.last_evidence_at = stamp
        existing.clear_streak += 1
        existing.open_streak = 0
        existing.seen_on_first_run = False
        fields = ["clear_streak", "open_streak", "last_evidence_at", "seen_on_first_run"]
        if existing.clear_streak >= rule.close_after:
            was_open = existing.status == Finding.Status.OPEN
            existing.status = Finding.Status.RESOLVED
            existing.resolved_at = now
            fields += ["status", "resolved_at"]
            if was_open and not suppress_events:
                events.append(_event(existing, "resolved"))
        existing.save(update_fields=fields)

    return events, frozen, measured_at


_LIVE_STATUSES = (Finding.Status.PENDING, Finding.Status.OPEN, Finding.Status.IGNORED)


def _open_new(
    target: Target,
    rule: Rule,
    subject: str,
    obs: Observation,
    level: str,
    now: dt.datetime,
    is_ignored: bool,
    suppress_events: bool,
    stamp: dt.datetime,
) -> list[FindingEvent]:
    """Create the initial finding and emit an event when its status warrants one."""
    opens_now = rule.open_after <= 1
    if is_ignored:
        status = Finding.Status.IGNORED
    elif opens_now:
        status = Finding.Status.OPEN
    else:
        status = Finding.Status.PENDING

    finding = Finding.objects.create(
        organization_id=target.organization_id,
        target=target,
        rule_key=rule.key,
        subject=subject,
        level=level,
        status=status,
        title=obs.title[:300],
        seen_on_first_run=suppress_events,
        last_evidence_at=stamp,
        summary=obs.summary,
        facts=json_safe(obs.facts),
        remediation=obs.remediation,
        subject_ref=obs.subject_ref,
        first_seen_at=now,
        last_seen_at=now,
        opened_at=now if status == Finding.Status.OPEN else None,
        open_streak=1,
        clear_streak=0,
    )
    obs.save_evidence(finding)
    if status == Finding.Status.OPEN and (not suppress_events or level == Level.ALARM):
        return [_event(finding, "opened")]
    return []


def _event(finding: Finding, event: str) -> FindingEvent:
    return FindingEvent(
        finding_id=str(finding.id),
        event=event,
        rule_key=finding.rule_key,
        level=finding.level,
        target_id=str(finding.target_id),
        organization_id=str(finding.organization_id),
    )


@transaction.atomic
def ignore_subject(
    finding: Finding,
    *,
    actor: User | None = None,
    reason: str = "",
    expires_at: dt.datetime | None = None,
) -> FindingIgnore:
    """Suppress a subject and flip its live finding to IGNORED."""
    ignore, _ = FindingIgnore.objects.update_or_create(
        target_id=finding.target_id,
        rule_key=finding.rule_key,
        subject=finding.subject,
        defaults={
            "organization_id": finding.organization_id,
            "reason": reason[:300],
            "expires_at": expires_at,
            "created_by": actor if getattr(actor, "is_authenticated", False) else None,
        },
    )
    Finding.objects.filter(
        target_id=finding.target_id,
        rule_key=finding.rule_key,
        subject=finding.subject,
        status__in=(Finding.Status.PENDING, Finding.Status.OPEN),
    ).update(status=Finding.Status.IGNORED)
    return ignore


@transaction.atomic
def unignore_subject(finding: Finding | FindingIgnore) -> None:
    """Resume the previous lifecycle and retain the original opening time."""
    FindingIgnore.objects.filter(
        target_id=finding.target_id, rule_key=finding.rule_key, subject=finding.subject
    ).delete()
    ignored = Finding.objects.filter(
        target_id=finding.target_id,
        rule_key=finding.rule_key,
        subject=finding.subject,
        status=Finding.Status.IGNORED,
    )
    ignored.filter(opened_at__isnull=False).update(status=Finding.Status.OPEN)
    ignored.filter(opened_at__isnull=True).update(status=Finding.Status.PENDING)


__all__ = [
    "FindingEvent",
    "Level",
    "ResolvedRule",
    "due_rules",
    "evaluate_target",
    "ignore_subject",
    "json_safe",
    "load_settings",
    "resolve_rule",
    "unignore_subject",
]
