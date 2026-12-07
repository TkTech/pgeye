from __future__ import annotations

from importlib import import_module

from .base import (
    CATEGORIES,
    REGISTRY,
    NoParams,
    Observation,
    Rule,
    RuleContext,
    all_rules,
    get_rule,
    rule,
)

for module in (
    "configuration",
    "connections",
    "health",
    "indexes",
    "index_recommendations",
    "monitoring",
    "queries",
    "replication",
    "storage",
    "timescale",
    "vacuum",
):
    import_module(f".{module}", __name__)


__all__ = [
    "CATEGORIES",
    "REGISTRY",
    "NoParams",
    "Observation",
    "Rule",
    "RuleContext",
    "all_rules",
    "get_rule",
    "rule",
]
