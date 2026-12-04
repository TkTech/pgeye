from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING, NotRequired, TypedDict
from unittest.mock import Mock

import pytest
from django.utils import timezone
from pydantic import BaseModel

from apps.advisors import engine
from apps.advisors.levels import Level
from apps.advisors.models import Finding, FindingIgnore, RuleRunState, RuleSetting
from apps.advisors.remediation import sql
from apps.advisors.rules.base import REGISTRY, NoParams, Observation, Rule

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import Never

    from apps.accounts.models import Organization, User
    from apps.advisors.rules.base import RuleContext
    from apps.targets.models import Target


class StubRule(TypedDict):
    observations: list[Observation]
    fail: NotRequired[bool]


pytestmark = pytest.mark.django_db(transaction=True)

RULE_KEY = "test.stub"


@pytest.fixture
def stub_rule() -> Iterator[StubRule]:
    """Register a rule whose output the test controls, then clean up."""
    state: StubRule = {"observations": []}

    def evaluate(ctx: RuleContext[BaseModel]) -> list[Observation]:
        if state.get("fail"):
            raise RuntimeError("rule evaluation failed")
        return list(state["observations"])

    REGISTRY[RULE_KEY] = Rule(
        key=RULE_KEY,
        title="Stub rule",
        description="Test only.",
        level=Level.ALARM,
        category="health",
        cadence_seconds=0,
        params_model=NoParams,
        evaluate=evaluate,
    )
    yield state
    REGISTRY.pop(RULE_KEY, None)


def _obs(
    subject: str = "thing",
    title: str = "Something happened",
    level: Level | None = None,
    **facts: object,
) -> Observation:
    return Observation(
        subject=subject,
        title=title,
        summary="A summary.",
        facts=facts or {"value": 1},
        remediation=[sql("SELECT 1;")],
        level=level,
    )


def _only_stub(target: Target, now: dt.datetime | None = None) -> list[engine.FindingEvent]:
    """Run just the stub rule, bypassing the other 42 registered rules."""
    settings_map = engine.load_settings(str(target.organization_id), str(target.id))
    resolved = engine.resolve_rule(REGISTRY[RULE_KEY], settings_map.get(RULE_KEY, {}))
    state = RuleRunState.objects.filter(target=target, rule_key=RULE_KEY).first()
    return engine._run_one(target, resolved, state, now or timezone.now())


def _seed_baseline(target: Target, stub_rule: StubRule) -> None:
    """Consume the silent first run so later assertions see real events."""
    stub_rule["observations"] = []
    _only_stub(target)


def test_first_run_is_a_silent_baseline(target: Target, stub_rule: StubRule) -> None:
    stub_rule["observations"] = [_obs(level=Level.SUGGESTION)]
    events = _only_stub(target)

    assert events == []
    finding = Finding.objects.get(rule_key=RULE_KEY)
    assert finding.status == Finding.Status.OPEN
    assert finding.level == Level.SUGGESTION


def test_full_index_subject_survives_open_and_ignore(target: Target, stub_rule: StubRule) -> None:
    subject = "/".join(["i" * 63] * 4)
    stub_rule["observations"] = [_obs(subject=subject)]
    _only_stub(target)
    finding = Finding.objects.get(rule_key=RULE_KEY, subject=subject)
    assert engine.ignore_subject(finding).subject == subject


def test_persistence_error_records_failure_and_next_rule_runs(
    target: Target, stub_rule: StubRule, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inject a persistence failure and check the next rule's evaluation."""
    from dataclasses import replace

    first = engine.resolve_rule(REGISTRY[RULE_KEY], {})
    second = replace(first, rule=replace(first.rule, key="test.next", evaluate=lambda ctx: []))
    monkeypatch.setattr(engine, "due_rules", Mock(return_value=[(first, None), (second, None)]))
    stub_rule["observations"] = [_obs(value=object())]
    engine.evaluate_target(target)
    failed = RuleRunState.objects.get(target=target, rule_key=RULE_KEY)
    assert failed.last_status == RuleRunState.Status.ERROR
    assert failed.last_run_at is None
    assert RuleRunState.objects.get(target=target, rule_key="test.next").last_status == "ok"


def test_first_run_error_does_not_consume_the_baseline(target: Target, stub_rule: StubRule) -> None:
    """A first-run error must not stamp last_run_at and eat the silent baseline."""
    stub_rule["fail"] = True
    assert _only_stub(target) == []
    state = RuleRunState.objects.get(rule_key=RULE_KEY)
    assert state.last_status == RuleRunState.Status.ERROR
    assert state.last_run_at is None

    stub_rule["fail"] = False
    stub_rule["observations"] = [_obs(level=Level.SUGGESTION)]
    assert _only_stub(target) == []
    assert Finding.objects.get(rule_key=RULE_KEY).status == Finding.Status.OPEN


def test_run_one_survives_a_concurrent_finding_collision(
    target: Target, stub_rule: StubRule, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A concurrent run that opens the same finding first raises IntegrityError
    on the live-finding constraint; the losing run skips gracefully instead of
    crashing the whole evaluation."""
    stub_rule["observations"] = [_obs()]

    def _boom(*args: object, **kwargs: object) -> None:
        """Inject a persistence failure during evaluation."""
        for _ in range(2):
            Finding.objects.create(
                target=target, organization=target.organization, rule_key=RULE_KEY, subject="race"
            )

    monkeypatch.setattr(engine, "_diff", _boom)

    assert _only_stub(target) == []
    assert not RuleRunState.objects.filter(target=target, rule_key=RULE_KEY).exists()


def test_opens_and_emits_after_baseline(target: Target, stub_rule: StubRule) -> None:
    _seed_baseline(target, stub_rule)

    stub_rule["observations"] = [_obs()]
    events = _only_stub(target)

    assert [e.event for e in events] == ["opened"]
    assert events[0].rule_key == RULE_KEY
    assert Finding.objects.get(rule_key=RULE_KEY).status == Finding.Status.OPEN


def test_transition_writes_outbox_rows_transactionally(
    target: Target, stub_rule: StubRule, organization: Organization, user: User
) -> None:
    """The engine creates delivery rows with the transition, so a lost dispatch
    enqueue can't drop the event: the reconciler still has rows to send."""
    from apps.notifications.models import NotificationDelivery

    _seed_baseline(target, stub_rule)
    stub_rule["observations"] = [_obs()]
    events = _only_stub(target)

    assert [e.event for e in events] == ["opened"]
    assert NotificationDelivery.objects.filter(event="opened", user=user).exists()


def test_open_finding_escalating_in_level_emits_an_event(
    target: Target, stub_rule: StubRule
) -> None:
    _seed_baseline(target, stub_rule)

    stub_rule["observations"] = [_obs(level=Level.SUGGESTION)]
    assert [e.event for e in _only_stub(target)] == ["opened"]

    stub_rule["observations"] = [_obs(level=Level.ALARM)]
    escalated = _only_stub(target)

    assert [e.event for e in escalated] == ["escalated"]
    assert escalated[0].level == Level.ALARM
    assert Finding.objects.get(rule_key=RULE_KEY).level == Level.ALARM


def test_resolves_when_no_longer_observed(target: Target, stub_rule: StubRule) -> None:
    _seed_baseline(target, stub_rule)
    stub_rule["observations"] = [_obs()]
    _only_stub(target)

    stub_rule["observations"] = []
    events = _only_stub(target)

    assert [e.event for e in events] == ["resolved"]
    finding = Finding.objects.get(rule_key=RULE_KEY)
    assert finding.status == Finding.Status.RESOLVED
    assert finding.resolved_at is not None


def test_repeat_observation_updates_in_place(target: Target, stub_rule: StubRule) -> None:
    """Submit another observation for a subject that already has an open finding."""
    _seed_baseline(target, stub_rule)
    stub_rule["observations"] = [_obs(title="First")]
    _only_stub(target)
    stub_rule["observations"] = [_obs(title="Second", value=99)]
    events = _only_stub(target)

    assert events == []
    assert Finding.objects.filter(rule_key=RULE_KEY).count() == 1
    finding = Finding.objects.get(rule_key=RULE_KEY)
    assert finding.title == "Second"
    assert finding.facts["value"] == 99


def test_resolve_then_reopen_creates_a_second_row(target: Target, stub_rule: StubRule) -> None:
    """Observe the same subject again after its previous finding closes."""
    _seed_baseline(target, stub_rule)
    stub_rule["observations"] = [_obs()]
    _only_stub(target)
    stub_rule["observations"] = []
    _only_stub(target)
    stub_rule["observations"] = [_obs()]
    events = _only_stub(target)

    assert [e.event for e in events] == ["opened"]
    assert Finding.objects.filter(rule_key=RULE_KEY).count() == 2
    assert Finding.objects.filter(status=Finding.Status.RESOLVED).count() == 1
    assert Finding.objects.filter(status=Finding.Status.OPEN).count() == 1


def test_open_after_streak_suppresses_flapping(target: Target, stub_rule: StubRule) -> None:
    """Alternate observed and healthy evaluations around the opening threshold."""
    REGISTRY[RULE_KEY] = Rule(
        key=RULE_KEY,
        title="Stub",
        description="",
        level=Level.ALARM,
        category="health",
        cadence_seconds=0,
        params_model=NoParams,
        evaluate=lambda ctx: list(stub_rule["observations"]),
        open_after=3,
    )
    _seed_baseline(target, stub_rule)

    stub_rule["observations"] = [_obs()]
    assert _only_stub(target) == []
    assert Finding.objects.get(rule_key=RULE_KEY).status == Finding.Status.PENDING

    assert _only_stub(target) == []
    assert Finding.objects.get(rule_key=RULE_KEY).status == Finding.Status.PENDING

    events = _only_stub(target)
    assert [e.event for e in events] == ["opened"]
    assert Finding.objects.get(rule_key=RULE_KEY).status == Finding.Status.OPEN


def test_close_after_streak_delays_resolution(target: Target, stub_rule: StubRule) -> None:
    REGISTRY[RULE_KEY] = Rule(
        key=RULE_KEY,
        title="Stub",
        description="",
        level=Level.ALARM,
        category="health",
        cadence_seconds=0,
        params_model=NoParams,
        evaluate=lambda ctx: list(stub_rule["observations"]),
        close_after=2,
    )
    _seed_baseline(target, stub_rule)
    stub_rule["observations"] = [_obs()]
    _only_stub(target)

    stub_rule["observations"] = []
    assert _only_stub(target) == []
    assert Finding.objects.get(rule_key=RULE_KEY).status == Finding.Status.OPEN

    events = _only_stub(target)
    assert [e.event for e in events] == ["resolved"]


def test_ignored_subject_opens_as_ignored_and_never_emits(
    target: Target, stub_rule: StubRule
) -> None:
    _seed_baseline(target, stub_rule)
    FindingIgnore.objects.create(
        organization=target.organization,
        target=target,
        rule_key=RULE_KEY,
        subject="thing",
        reason="known and accepted",
    )

    stub_rule["observations"] = [_obs()]
    events = _only_stub(target)

    assert events == []
    assert Finding.objects.get(rule_key=RULE_KEY).status == Finding.Status.IGNORED


def test_ignore_survives_resolve_and_reopen(target: Target, stub_rule: StubRule) -> None:
    """The whole point of keying ignores on the subject, not the finding."""
    _seed_baseline(target, stub_rule)
    stub_rule["observations"] = [_obs()]
    _only_stub(target)
    finding = Finding.objects.get(rule_key=RULE_KEY)
    engine.ignore_subject(finding, reason="accepted")

    stub_rule["observations"] = []
    _only_stub(target)
    stub_rule["observations"] = [_obs()]
    events = _only_stub(target)

    assert events == []
    live = Finding.objects.exclude(status=Finding.Status.RESOLVED).get(rule_key=RULE_KEY)
    assert live.status == Finding.Status.IGNORED


def test_unignore_restores_the_finding_as_open(target: Target, stub_rule: StubRule) -> None:
    _seed_baseline(target, stub_rule)
    stub_rule["observations"] = [_obs()]
    _only_stub(target)
    finding = Finding.objects.get(rule_key=RULE_KEY)
    engine.ignore_subject(finding, reason="x")
    assert Finding.objects.get(pk=finding.pk).status == Finding.Status.IGNORED

    engine.unignore_subject(finding)

    assert Finding.objects.get(pk=finding.pk).status == Finding.Status.OPEN
    assert not FindingIgnore.objects.filter(target=target, rule_key=RULE_KEY).exists()


def test_multiple_subjects_are_tracked_independently(target: Target, stub_rule: StubRule) -> None:
    _seed_baseline(target, stub_rule)
    stub_rule["observations"] = [_obs(subject="a"), _obs(subject="b")]
    events = _only_stub(target)
    assert len(events) == 2

    stub_rule["observations"] = [_obs(subject="a")]
    events = _only_stub(target)

    assert [(e.event) for e in events] == ["resolved"]
    assert Finding.objects.get(subject="a").status == Finding.Status.OPEN
    assert Finding.objects.get(subject="b").status == Finding.Status.RESOLVED


def test_rule_setting_overrides_level(target: Target, stub_rule: StubRule) -> None:
    RuleSetting.objects.create(
        organization=target.organization,
        target=None,
        rule_key=RULE_KEY,
        level=Level.INFO,
    )
    _seed_baseline(target, stub_rule)
    stub_rule["observations"] = [_obs()]
    _only_stub(target)

    assert Finding.objects.get(rule_key=RULE_KEY).level == Level.INFO


def test_target_setting_beats_org_setting(target: Target, stub_rule: StubRule) -> None:
    RuleSetting.objects.create(
        organization=target.organization, target=None, rule_key=RULE_KEY, level=Level.INFO
    )
    RuleSetting.objects.create(
        organization=target.organization,
        target=target,
        rule_key=RULE_KEY,
        level=Level.SUGGESTION,
    )
    _seed_baseline(target, stub_rule)
    stub_rule["observations"] = [_obs()]
    _only_stub(target)

    assert Finding.objects.get(rule_key=RULE_KEY).level == Level.SUGGESTION


def test_disabled_rule_is_not_evaluated(target: Target, stub_rule: StubRule) -> None:
    RuleSetting.objects.create(
        organization=target.organization, target=None, rule_key=RULE_KEY, enabled=False
    )
    stub_rule["observations"] = [_obs()]

    target.last_seen_at = timezone.now()
    target.save(update_fields=["last_seen_at"])
    due = [r.rule.key for r, _ in engine.due_rules(target, timezone.now())]

    assert RULE_KEY not in due


def test_stale_target_runs_only_outage_detectors(target: Target, stub_rule: StubRule) -> None:
    """A quiet agent must not mass-resolve the whole board."""
    target.last_seen_at = timezone.now() - dt.timedelta(hours=2)
    target.save(update_fields=["last_seen_at"])

    due = [r.rule.key for r, _ in engine.due_rules(target, timezone.now())]

    assert RULE_KEY not in due
    assert "health.agent_stale" in due
    assert all(REGISTRY[key].runs_when_stale for key in due)


def test_adjacent_scheduler_slots_tolerate_jitter_without_back_to_back_evaluations() -> None:
    base = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    late = base + dt.timedelta(seconds=12)
    assert engine._cadence_due(late, base + dt.timedelta(minutes=5, seconds=2), 300)
    assert engine._cadence_due(late, base + dt.timedelta(hours=1, seconds=1), 3600)
    assert not engine._cadence_due(late, base + dt.timedelta(minutes=55), 3600)
    assert not engine._cadence_due(
        base + dt.timedelta(seconds=299), base + dt.timedelta(seconds=301), 300
    )


def test_cadence_skips_a_rule_that_ran_recently(target: Target) -> None:
    """Run the sweep again before the rule's next eligible evaluation."""
    REGISTRY[RULE_KEY] = Rule(
        key=RULE_KEY,
        title="Stub",
        description="",
        level=Level.ALARM,
        category="health",
        cadence_seconds=3600,
        params_model=NoParams,
        evaluate=lambda ctx: [],
    )
    try:
        target.last_seen_at = timezone.now()
        target.save(update_fields=["last_seen_at"])
        now = timezone.now()
        RuleRunState.objects.create(
            target=target, rule_key=RULE_KEY, last_run_at=now - dt.timedelta(minutes=5)
        )

        due = [r.rule.key for r, _ in engine.due_rules(target, now)]
        assert RULE_KEY not in due

        later = now + dt.timedelta(hours=2)
        due = [r.rule.key for r, _ in engine.due_rules(target, later)]
        assert RULE_KEY in due
    finally:
        REGISTRY.pop(RULE_KEY, None)


def test_min_history_gates_a_young_target(target: Target) -> None:
    """Evaluate the rule before its required telemetry history exists."""
    REGISTRY[RULE_KEY] = Rule(
        key=RULE_KEY,
        title="Stub",
        description="",
        level=Level.ALARM,
        category="health",
        cadence_seconds=0,
        params_model=NoParams,
        evaluate=lambda ctx: [],
        min_history_minutes=7 * 24 * 60,
    )
    try:
        target.last_seen_at = timezone.now()
        target.created_at = timezone.now() - dt.timedelta(days=1)
        target.save(update_fields=["last_seen_at", "created_at"])
        assert RULE_KEY not in [r.rule.key for r, _ in engine.due_rules(target, timezone.now())]

        target.created_at = timezone.now() - dt.timedelta(days=30)
        target.save(update_fields=["created_at"])
        assert RULE_KEY in [r.rule.key for r, _ in engine.due_rules(target, timezone.now())]
    finally:
        REGISTRY.pop(RULE_KEY, None)


def test_a_failing_rule_is_recorded_and_does_not_raise(target: Target) -> None:
    """Raise inside the rule and inspect persisted failure state."""

    def boom(ctx: RuleContext[BaseModel]) -> Never:
        raise RuntimeError("rule exploded")

    REGISTRY[RULE_KEY] = Rule(
        key=RULE_KEY,
        title="Stub",
        description="",
        level=Level.ALARM,
        category="health",
        cadence_seconds=0,
        params_model=NoParams,
        evaluate=boom,
    )
    try:
        events = _only_stub(target)
        assert events == []
        state = RuleRunState.objects.get(target=target, rule_key=RULE_KEY)
        assert state.last_status == RuleRunState.Status.ERROR
        assert "rule exploded" in state.last_error
    finally:
        REGISTRY.pop(RULE_KEY, None)


def test_facts_survive_database_native_types(target: Target, stub_rule: StubRule) -> None:
    """Rules hand back whatever psycopg gives them, which is not always JSON.

    SUM(bigint) arrives as Decimal and would blow up the JSONField write; a
    rule-level test that only inspects the Observation never notices, because
    nothing is persisted.
    """
    import datetime as dt_mod
    from decimal import Decimal
    from uuid import uuid4

    _seed_baseline(target, stub_rule)
    stamp = timezone.now()
    ident = uuid4()
    stub_rule["observations"] = [
        _obs(
            size_bytes=Decimal("230686720"),
            ratio=Decimal("33.33"),
            last_run=stamp,
            elapsed=dt_mod.timedelta(seconds=90),
            target_uuid=ident,
            nested={"inner": Decimal("7")},
            listed=[Decimal("1"), Decimal("2")],
        )
    ]

    _only_stub(target)

    facts = Finding.objects.get(rule_key=RULE_KEY).facts
    assert facts["size_bytes"] == 230686720
    assert isinstance(facts["size_bytes"], int)
    assert facts["ratio"] == 33.33
    assert facts["last_run"] == stamp.isoformat()
    assert facts["elapsed"] == 90.0
    assert facts["target_uuid"] == str(ident)
    assert facts["nested"] == {"inner": 7}
    assert facts["listed"] == [1, 2]


def test_observation_can_override_level_per_subject(target: Target, stub_rule: StubRule) -> None:
    _seed_baseline(target, stub_rule)
    stub_rule["observations"] = [
        Observation(subject="hot", title="Hot", level=Level.ALARM),
        Observation(subject="mild", title="Mild", level=Level.INFO),
    ]
    _only_stub(target)

    assert Finding.objects.get(subject="hot").level == Level.ALARM
    assert Finding.objects.get(subject="mild").level == Level.INFO


def test_subject_ref_persists_and_refreshes(target: Target, stub_rule: StubRule) -> None:
    """Update a subject's reference while the finding remains open."""
    _seed_baseline(target, stub_rule)
    ref = {"type": "relation", "database": "app", "schema": "public", "relation": "users"}
    stub_rule["observations"] = [
        Observation(subject="thing", title="Something happened", subject_ref=ref)
    ]
    _only_stub(target)
    finding = Finding.objects.get(rule_key=RULE_KEY)
    assert finding.subject_ref == ref

    moved = {**ref, "relation": "users_v2"}
    stub_rule["observations"] = [
        Observation(subject="thing", title="Something happened", subject_ref=moved)
    ]
    _only_stub(target)
    finding.refresh_from_db()
    assert finding.subject_ref == moved


def test_missing_collector_freezes_open_finding_until_a_healthy_sample(target: Target) -> None:
    """Remove collector evidence, then supply a healthy read for the same subject."""
    from apps.ingest.jobs import _persist_envelope
    from apps.ingest.proto import pgeye_pb2

    rule = engine.resolve_rule(REGISTRY["connections.idle_in_transaction"], {})
    now = timezone.now()
    finding = Finding.objects.create(
        target=target, organization=target.organization, rule_key=rule.rule.key, subject="server"
    )
    state = RuleRunState.objects.create(
        target=target, rule_key=rule.rule.key, last_run_at=now - dt.timedelta(minutes=10)
    )
    assert engine._run_one(target, rule, state, now) == []
    finding.refresh_from_db()
    assert finding.clear_streak == 0
    env = pgeye_pb2.IngestEnvelope()
    env.backend_activity.add(sampled_at_unix_micros=int(now.timestamp() * 1e6))
    _persist_envelope(target.pk, env, now)
    engine._run_one(target, rule, state, timezone.now())
    finding.refresh_from_db()
    assert finding.clear_streak == 1


def test_disabled_rules_are_excluded_from_evaluation(target: Target) -> None:
    from apps.advisors.engine import due_rules

    target.last_seen_at = timezone.now()
    target.save(update_fields=["last_seen_at"])

    due = {r.rule.key for r, _ in due_rules(target, timezone.now())}
    assert "timescale.cagg_stale" not in due


@pytest.mark.parametrize("level", [Level.SUGGESTION, Level.ALARM])
@pytest.mark.parametrize("open_after", [1, 2, 3])
def test_baseline_notifications_depend_on_confirmed_level(
    target: Target, stub_rule: StubRule, level: Level, open_after: int
) -> None:
    from dataclasses import replace

    REGISTRY[RULE_KEY] = replace(REGISTRY[RULE_KEY], open_after=open_after)
    stub_rule["observations"] = [_obs(level=level)]
    events = [event for _ in range(open_after) for event in _only_stub(target)]
    assert Finding.objects.get(rule_key=RULE_KEY).status == Finding.Status.OPEN
    assert [e.event for e in events] == (["opened"] if level == Level.ALARM else [])
