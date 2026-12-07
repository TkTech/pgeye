from __future__ import annotations

import datetime as dt
import hashlib
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from functools import wraps
from typing import TYPE_CHECKING, TypeGuard

from pydantic import BaseModel

from apps.api.sql import SqlParameter, fetch_rows

from ..levels import Level

if TYPE_CHECKING:
    from apps.accounts.models import Organization
    from apps.advisors.models import Finding
    from apps.targets.models import Target


class NoParams(BaseModel):
    """Default params model for rules with nothing to tune."""


@dataclass(frozen=True)
class Observation:
    """One subject a rule currently considers interesting.

    ``subject`` is the stable identity within the rule - it is what ignore
    records and finding dedupe key on, so it must not embed a measurement
    that changes between runs.
    """

    subject: str
    title: str
    summary: str = ""
    facts: dict[str, object] = field(default_factory=dict)
    remediation: list[dict[str, str]] = field(default_factory=list)
    level: str | None = None
    subject_ref: dict[str, str] | None = None

    def save_evidence(self, finding: Finding) -> None:
        """Persist any detailed evidence in the same transaction as the finding."""


def catalog_subject(database: str, *parts: str) -> str:
    """Use a readable subject for simple identifiers and hash components that could collide or
    exceed the limit.
    """
    readable = database + "/" + ".".join(parts)
    if len(readable) <= 255 and all(
        not any(c in part for c in "./:@") for part in (database, *parts)
    ):
        return readable
    components = json.dumps([database, *parts], ensure_ascii=False).encode()
    return "object:" + hashlib.sha256(components).hexdigest()


def statement_ref(database: str, fingerprint: int | str) -> dict[str, str]:
    return {"type": "statement", "database": database, "fingerprint": str(fingerprint)}


def relation_ref(database: str, schema: str, relation: str) -> dict[str, str]:
    return {"type": "relation", "database": database, "schema": schema, "relation": relation}


def index_ref(database: str, schema: str, relation: str, index_name: str) -> dict[str, str]:
    return {
        "type": "index",
        "database": database,
        "schema": schema,
        "relation": relation,
        "index": index_name,
    }


PAGES = {
    "overview",
    "backends",
    "locks",
    "queries",
    "tables",
    "indexes",
    "statistics",
    "vacuum",
    "io",
    "replication",
    "timescale",
    "configuration",
    "settings",
}


def page_ref(page: str) -> dict[str, str]:
    """Reject page references outside the SPA route vocabulary."""
    if page not in PAGES:
        raise ValueError(f"Unknown SPA page for page_ref: {page!r}")
    return {"type": "page", "page": page}


@dataclass(frozen=True)
class RuleContext[Params: BaseModel]:
    """Inputs and coverage evidence for a single rule evaluation."""

    target: Target
    organization: Organization
    params: Params
    now: dt.datetime
    history_minutes: int
    reads: Mapping[tuple[str, str], dt.datetime | None] = field(default_factory=dict)
    measured_subjects: set[str] = field(default_factory=set)
    uncertain_subjects: set[str] = field(default_factory=set)
    incomplete_databases: set[str] = field(default_factory=set)

    def fetch[Row: Mapping[str, object]](
        self, sql: str, params: Mapping[str, SqlParameter] | None = None, *, row: type[Row]
    ) -> list[Row]:
        """Return rows keyed by column name. Statements without results return an empty list."""
        return fetch_rows(sql, params or {}, row)

    def since(self, minutes: int) -> dt.datetime:
        return self.now - dt.timedelta(minutes=minutes)


type Evaluator[P: BaseModel] = Callable[[RuleContext[P]], Iterable[Observation]]


def _has_params[P: BaseModel](
    ctx: RuleContext[BaseModel], model: type[P]
) -> TypeGuard[RuleContext[P]]:
    """Narrow the shared registry context to the model declared by this rule."""
    return isinstance(ctx.params, model)


@dataclass(frozen=True)
class Rule:
    key: str
    title: str
    description: str
    level: str
    category: str
    cadence_seconds: int
    params_model: type[BaseModel]
    evaluate: Evaluator[BaseModel]
    min_history_minutes: int = 0
    open_after: int = 1
    close_after: int = 1
    enabled_by_default: bool = True
    runs_when_stale: bool = False
    inputs: tuple[str, ...] = ()
    discovery_limit: int = 0
    unavailable_reason: str = ""

    def defaults(self) -> dict[str, object]:
        return self.params_model().model_dump(mode="json")


REGISTRY: dict[str, Rule] = {}

CATEGORIES: tuple[str, ...] = (
    "health",
    "connections",
    "vacuum",
    "indexes",
    "queries",
    "replication",
    "storage",
    "configuration",
    "timescale",
)


def rule[P: BaseModel](
    *,
    key: str,
    title: str,
    description: str,
    level: str,
    category: str,
    cadence_seconds: int,
    min_history_minutes: int = 0,
    params: type[P],
    open_after: int = 1,
    close_after: int = 1,
    enabled_by_default: bool = True,
    runs_when_stale: bool = False,
    inputs: tuple[str, ...] = (),
    discovery_limit: int = 0,
    unavailable_reason: str = "",
) -> Callable[[Evaluator[P]], Evaluator[P]]:
    """Register an evaluation function under a unique key in a known category."""

    def decorator(fn: Evaluator[P]) -> Evaluator[P]:
        """Validate the registry entry and return the original evaluation function."""
        if key in REGISTRY:
            raise RuntimeError(f"Duplicate advisor rule key: {key}")
        if category not in CATEGORIES:
            raise RuntimeError(f"Unknown advisor category {category!r} on rule {key}")

        @wraps(fn)
        def evaluate(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
            if not _has_params(ctx, params):
                raise TypeError(f"{key} requires {params.__name__} parameters")
            return fn(ctx)

        REGISTRY[key] = Rule(
            key=key,
            title=title,
            description=description,
            level=level,
            category=category,
            cadence_seconds=cadence_seconds,
            min_history_minutes=min_history_minutes,
            params_model=params,
            evaluate=evaluate,
            open_after=open_after,
            close_after=close_after,
            enabled_by_default=enabled_by_default,
            runs_when_stale=runs_when_stale,
            inputs=inputs,
            discovery_limit=discovery_limit,
            unavailable_reason=unavailable_reason,
        )
        return fn

    return decorator


def get_rule(key: str) -> Rule | None:
    return REGISTRY.get(key)


def all_rules() -> list[Rule]:
    """Order rules by display category and then by key."""
    order = {name: i for i, name in enumerate(CATEGORIES)}
    return sorted(REGISTRY.values(), key=lambda r: (order.get(r.category, 99), r.key))


__all__ = [
    "CATEGORIES",
    "PAGES",
    "REGISTRY",
    "Level",
    "NoParams",
    "Observation",
    "Rule",
    "RuleContext",
    "all_rules",
    "get_rule",
    "index_ref",
    "page_ref",
    "relation_ref",
    "rule",
    "statement_ref",
]
