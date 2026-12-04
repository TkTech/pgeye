from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

import pytest
from django.utils import timezone

from apps.advisors.remediation import is_valid
from apps.advisors.rules.base import REGISTRY
from tests.advisors.rules.helpers import (
    index_def,
    run,
    seed_index,
    seed_schema,
    seed_settings,
    seed_slot,
    setting,
)

if TYPE_CHECKING:
    from apps.targets.models import Target

pytestmark = pytest.mark.django_db(transaction=True)


def test_every_rule_runs_clean_against_an_empty_target(target: Target) -> None:
    """No rule may raise, or hallucinate a finding, with no telemetry at all."""
    target.server_info = {"pg_stat_statements_present": True, "track_io_timing": True}
    target.last_seen_at = timezone.now()
    target.save(update_fields=["server_info", "last_seen_at"])

    for key in REGISTRY:
        assert run(target, key) == [], f"{key} produced a finding from no data"


def test_every_rule_declares_a_valid_params_model() -> None:
    """Validate default parameters for every entry in the advisor registry."""
    for key, rule in REGISTRY.items():
        defaults = rule.defaults()
        assert isinstance(defaults, dict), key
        # The defaults must round-trip, or the settings UI cannot save them back.
        rule.params_model(**defaults)


def test_every_rule_has_a_json_schema() -> None:
    """Generate a form schema for each registered rule's parameters."""
    for key, rule in REGISTRY.items():
        schema = rule.params_model.model_json_schema()
        assert "properties" in schema or schema.get("type") == "object", key


def test_every_rule_emits_well_formed_remediation_blocks(target: Target) -> None:
    """A rule must never hand back a bare string again.

    The old shape mixed prose and SQL in one blob, which is why the UI copy
    button copied the explanation and the chat backends fenced English as SQL.
    """
    seed_settings(target, [setting("autovacuum", "off"), setting("max_connections", 100)])
    seed_index(target, name="idx_unused_probe", scans=0)
    seed_schema(target, indexes=[index_def("idx_unused_probe", ["email"])])
    seed_schema(target, relation="events", autovacuum_enabled=False)
    seed_slot(target, name="probe_slot", retained=8 * 1024**3, active=False)
    target.server_info = {"pg_stat_statements_present": False}
    target.last_seen_at = timezone.now() - dt.timedelta(hours=2)
    target.save(update_fields=["server_info", "last_seen_at"])

    seen = 0
    for key in REGISTRY:
        for obs in run(target, key):
            assert not isinstance(obs.remediation, str), f"{key} returned a string"
            assert is_valid(obs.remediation), f"{key} emitted a malformed block list"
            seen += 1
    assert seen > 0, "the probe data triggered no rules, so nothing was checked"


def test_remediation_snippets_are_code_only(target: Target) -> None:
    """Prose must never leak into a snippet - that is what made Copy useless."""
    seed_index(target, name="idx_unused_probe", scans=0)
    seed_schema(target, indexes=[index_def("idx_unused_probe", ["email"])])

    for obs in run(target, "index.unused"):
        for block in obs.remediation:
            if block["kind"] != "snippet":
                continue
            assert not any(
                line.strip().endswith(".") and " " in line.strip() and ";" not in line
                for line in block["code"].splitlines()
            ), f"prose leaked into a snippet: {block['code']!r}"


def test_every_referenced_param_exists_on_the_rules_model() -> None:
    """Catch a rule that reads ctx.params.x without declaring params=.

    The failure mode is invisible until the rule actually finds something,
    because the attribute access sits inside the loop over its results.
    """
    import inspect
    import re

    for key, rule in REGISTRY.items():
        try:
            source = inspect.getsource(rule.evaluate)
        except OSError:  # pragma: no cover - only for dynamically built rules
            continue
        referenced = set(re.findall(r"ctx\.params\.([a-zA-Z_][a-zA-Z0-9_]*)", source))
        declared = set(rule.params_model.model_fields)
        missing = referenced - declared
        assert not missing, f"{key} reads undeclared params: {', '.join(sorted(missing))}"
