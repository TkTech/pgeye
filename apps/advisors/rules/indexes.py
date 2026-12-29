from __future__ import annotations

import datetime as dt
from collections import defaultdict
from collections.abc import Iterable
from typing import Required, TypedDict

from pydantic import BaseModel, Field

from ..levels import Level
from ..remediation import prose, quote_ident, sql
from ._helpers import (
    INDEX_USAGE_COVERAGE,
    RELATION_STATE_STALENESS_MINUTES,
    UNUSED_MIN_WINDOW_MINUTES,
    ZERO_SCAN_INDEX_PREDICATE,
    counter_totals,
    human_bytes,
    human_count,
    identity_delta_cte,
    index_size_source,
    latest_relation_state,
    live_relations,
    relation_size_source,
    resolve_block_size,
)
from .base import NoParams, Observation, RuleContext, catalog_subject, index_ref, relation_ref, rule


class CatalogIndex(TypedDict, total=False):
    index_name: Required[str]
    definition: str
    method: str
    columns: list[str]
    key_columns: list[str]
    is_primary: bool
    is_immediate: bool
    is_unique: bool
    is_valid: bool
    is_exclusion: bool


class CatalogForeignKey(TypedDict, total=False):
    name: Required[str]
    columns: list[str]
    inherited: bool
    ref_schema: str
    ref_relation: str


class Partition(TypedDict):
    schema: str
    relation: str


type RelationKey = tuple[str, str, str]
type IndexKey = tuple[str, str, str, str]
type IndexCoverage = dict[IndexKey, list[tuple[str, list[str]]]]


class MissingIndexSuspectTotals(TypedDict):
    database: str
    schema: str
    relation: str
    seq_scan: int
    idx_scan: int


class MissingIndexSuspectState(TypedDict):
    database: str
    schema: str
    relation: str
    n_live_tup: int
    sampled_at: dt.datetime


class FkUnindexedState(TypedDict):
    database: str
    schema: str
    relation: str
    n_live_tup: int
    parent_schema: str
    parent_relation: str
    sampled_at: dt.datetime


class UnusedIndex(TypedDict):
    database: str
    schema: str
    relation: str
    index_name: str
    size_bytes: int
    is_unique: bool
    is_primary: bool
    is_valid: bool
    is_partitioned: bool
    children: list[list[str]]
    partitions: list[Partition] | None
    partitions_truncated: int | None
    has_usage_history: bool | None
    idx_scan: int


class InvalidIndex(TypedDict):
    database: str
    schema: str
    relation: str
    index_name: str
    size_bytes: int
    build_in_progress: bool | None


class IndexDefinitions(TypedDict):
    database: str
    schema: str
    relation: str
    indexes: list[CatalogIndex]


class IndexBytes(TypedDict):
    database: str
    schema: str
    relation: str
    index_name: str
    size_bytes: int


class IndexGrowth(TypedDict):
    database: str
    schema: str
    relation: str
    index_name: str
    first_bytes: int
    last_bytes: int


class RelationGrowth(TypedDict):
    database: str
    schema: str
    relation: str
    first_bytes: int
    last_bytes: int


class RelationKeys(TypedDict):
    database: str
    schema: str
    relation: str
    indexes: list[CatalogIndex]
    foreign_keys: list[CatalogForeignKey]
    indexes_truncated: int
    is_partitioned: bool
    is_hypertable: bool
    partition_of_schema: str
    partition_of_relation: str


class IndexConstraints(TypedDict):
    database: str
    schema: str
    relation: str
    indexes: list[CatalogIndex]
    foreign_keys: list[CatalogForeignKey]


class IndexUsage(TypedDict):
    database: str
    schema: str
    relation: str
    index_name: str
    size_bytes: int
    idx_scan: int
    idx_blks_read: int
    idx_blks_hit: int


def _still_reported(alias: str) -> str:
    """A newer size inventory that omitted this index supersedes its last gauge."""
    return f"""NOT EXISTS (
        SELECT FROM ingest_collectorread r WHERE r.target_id = %(target_id)s
          AND r.source = 'index_sizes' AND r.database = {alias}.database
          AND r.sampled_at > GREATEST({alias}.sampled_at, (
              SELECT c.last_sampled_at FROM collection_indexsizecursor c
              WHERE c.identity_id = {alias}.identity_id
          ))
    )"""


def _current_index_sizes() -> str:
    """Limit index sizes to objects still present in the current catalog."""
    source = index_size_source("AND sampled_at >= %(current_since)s")
    return f"(SELECT s.* FROM {source} s WHERE {_still_reported('s')})"


class UnusedIndexParams(BaseModel):
    lookback_days: int = Field(
        default=14,
        ge=7,
        le=35,
        title="Lookback (days)",
        description="An index must go unscanned for this long to be reported.",
    )
    min_size_bytes: int = Field(
        default=10 * 1024**2,
        ge=0,
        title="Minimum index size",
        description="Ignore indexes smaller than this - dropping them saves nothing.",
    )


@rule(
    key="index.unused",
    discovery_limit=200,
    inputs=("index_sizes", "index_usage", "relation_schemas"),
    title="Unused index",
    description="An index that has not been scanned over the lookback window. It "
    "still costs write throughput and disk on every insert and update.",
    level=Level.SUGGESTION,
    category="indexes",
    cadence_seconds=6 * 3600,
    min_history_minutes=UNUSED_MIN_WINDOW_MINUTES,
    params=UnusedIndexParams,
    close_after=2,
)
def unused_index(ctx: RuleContext[UnusedIndexParams]) -> Iterable[Observation]:
    """Require sufficient observation history before treating an index as unused."""
    lookback = ctx.params.lookback_days * 24 * 60
    usage_cte = identity_delta_cte(
        name="usage_diffs",
        delta_table="collection_indexusagedelta",
        identity_table="collection_indexidentity",
        natural_key=["database", "schema", "relation", "index_name"],
        counters=[("idx_scan", "bigint")],
    )
    rows = ctx.fetch(
        f"""
        WITH {usage_cte},
        usage AS (
            SELECT database, schema, relation, index_name,
                   COALESCE(SUM(idx_scan), 0)::bigint AS idx_scan
            FROM usage_diffs
            GROUP BY database, schema, relation, index_name
        ),
        sizes AS (
            SELECT DISTINCT ON (database, schema, relation, index_name)
                   database, schema, relation, index_name,
                   identity_id, parent_schema, parent_relation, parent_index_name,
                   size_bytes, is_unique, is_primary, is_valid
            FROM {_current_index_sizes()} src
            ORDER BY database, schema, relation, index_name, sampled_at DESC
        ),
        size_usage AS (
            SELECT s.database, s.schema, s.relation, s.index_name,
                   s.parent_schema, s.parent_relation, s.parent_index_name,
                   s.size_bytes, s.is_unique, s.is_primary, s.is_valid,
                   {INDEX_USAGE_COVERAGE} AS has_usage_history,
                   COALESCE(u.idx_scan, 0) AS idx_scan
            FROM sizes s
            LEFT JOIN collection_indexusagecursor uc ON uc.identity_id = s.identity_id
            LEFT JOIN usage u USING (database, schema, relation, index_name)
        ),
        -- Roll leaf partition/chunk scans into the parent index: a partitioned
        -- index whose leaves are hot must never read as unused.
        rolled AS (
            SELECT z.database, z.schema, z.relation, z.index_name,
                   (z.size_bytes + COALESCE(SUM(c.size_bytes), 0))::bigint AS size_bytes,
                   z.is_unique, z.is_primary, z.is_valid,
                   COALESCE(r.is_partitioned, false) AS is_partitioned,
                   COALESCE(jsonb_agg(jsonb_build_array(c.schema, c.relation, c.index_name))
                            FILTER (WHERE c.index_name IS NOT NULL), '[]') AS children,
                   r.partitions, r.partitions_truncated,
                   ((z.has_usage_history OR (r.is_partitioned AND count(c.index_name) > 0))
                    AND COALESCE(BOOL_AND(c.has_usage_history), TRUE))
                    AS has_usage_history,
                   (z.idx_scan + COALESCE(SUM(c.idx_scan), 0))::bigint AS idx_scan
            FROM size_usage z
            LEFT JOIN size_usage c
              ON c.database = z.database
             AND c.parent_schema = z.schema
             AND c.parent_relation = z.relation
             AND c.parent_index_name = z.index_name
            LEFT JOIN collection_relationschemasnapshot r
              ON r.target_id = %(target_id)s AND r.database = z.database
             AND r.schema = z.schema AND r.relation = z.relation
            WHERE z.parent_index_name = ''
            GROUP BY z.database, z.schema, z.relation, z.index_name,
                     z.size_bytes, z.is_unique, z.is_primary, z.is_valid, z.idx_scan,
                     z.has_usage_history, r.is_partitioned, r.partitions, r.partitions_truncated
        )
        SELECT * FROM rolled
        WHERE size_bytes >= %(min_size)s AND {ZERO_SCAN_INDEX_PREDICATE}
        ORDER BY size_bytes DESC
        """,
        {
            "target_id": str(ctx.target.id),
            "since": ctx.since(lookback),
            "current_since": ctx.since(RELATION_STATE_STALENESS_MINUTES),
            "min_size": ctx.params.min_size_bytes,
        },
        row=UnusedIndex,
    )
    for row in rows:
        if not row["has_usage_history"]:
            ctx.uncertain_subjects.add(
                catalog_subject(row["database"], row["schema"], row["relation"], row["index_name"])
            )
    rows = [row for row in rows if row["has_usage_history"]]
    if not rows:
        return []
    relations = {(row["database"], row["schema"], row["relation"]) for row in rows}
    for row in rows:
        for schema, relation, _ in row["children"]:
            relations.add((row["database"], schema, relation))
    facts = _index_facts(ctx, relations)
    candidates = []
    for row in rows:
        key = (row["database"], row["schema"], row["relation"], row["index_name"])
        if key not in facts:
            continue
        covers = facts[key]
        if row["is_partitioned"]:
            children = row["children"]
            known = {(schema, relation) for schema, relation, _ in children}
            expected = {(child["schema"], child["relation"]) for child in (row["partitions"] or [])}
            if row["partitions_truncated"] or not expected or known != expected:
                continue
            if any(
                facts.get((row["database"], schema, table, index)) != []
                for schema, table, index in children
            ):
                continue
        if covers and any(len(names) == 1 for _fk, names in covers):
            continue
        candidates.append((row, covers))
    out = []
    for row, covers in candidates:
        shared = [
            prose(
                f"Foreign key {fk_name} is covered by {', '.join(names)}. Keep at least one of "
                "them, or every delete on the referenced table will scan this table."
            )
            for fk_name, names in covers or []
        ]
        out.append(
            Observation(
                subject=catalog_subject(
                    row["database"], row["schema"], row["relation"], row["index_name"]
                ),
                title=f"{row['index_name']} has gone unused",
                summary=f"No scans in {lookback // (24 * 60)} days; "
                f"{human_bytes(row['size_bytes'])} on disk.",
                facts={
                    "database": row["database"],
                    "schema": row["schema"],
                    "relation": row["relation"],
                    "index_name": row["index_name"],
                    "size_bytes": row["size_bytes"],
                    "lookback_days": lookback // (24 * 60),
                },
                subject_ref=index_ref(
                    row["database"], row["schema"], row["relation"], row["index_name"]
                ),
                remediation=[
                    prose(
                        "Index usage is per-server, and this reflects only what this server saw. "
                        "Confirm against your read replicas and any reporting jobs before "
                        "dropping."
                    ),
                    *shared,
                    prose("Review the partitioned index and its attached leaf indexes together.")
                    if row["is_partitioned"] or row["children"]
                    else sql(
                        f"DROP INDEX CONCURRENTLY {quote_ident(row['schema'], row['index_name'])};",
                        caution="Irreversible. Rebuilding it later on a large table takes time "
                        "and disk.",
                    ),
                ],
            )
        )
    return out


@rule(
    params=NoParams,
    key="index.invalid",
    inputs=("index_sizes",),
    title="Invalid index",
    description="An index left behind by a failed CREATE INDEX CONCURRENTLY. The "
    "planner ignores it but it still consumes disk and slows writes.",
    level=Level.ALARM,
    category="indexes",
    cadence_seconds=3600,
)
def invalid_index(ctx: RuleContext[BaseModel]) -> Iterable[Observation]:
    """Report indexes that remain invalid in the observed catalog."""
    rows = ctx.fetch(
        f"""
        WITH observations AS (
            SELECT src.*, lag(is_valid OR build_in_progress IS DISTINCT FROM FALSE) OVER (
                PARTITION BY identity_id ORDER BY sampled_at
            ) AS previously_valid
            FROM {index_size_source("AND sampled_at >= %(since)s")} src
        ), latest AS (
            SELECT DISTINCT ON (identity_id) * FROM observations
            ORDER BY identity_id, sampled_at DESC
        )
        SELECT database, schema, relation, index_name, size_bytes, build_in_progress FROM latest l
        WHERE NOT is_valid AND (build_in_progress IS NULL
              OR (previously_valid IS FALSE AND build_in_progress IS FALSE))
          AND {_still_reported("l")}
          AND NOT EXISTS (
              SELECT 1 FROM collection_relationschemasnapshot r
              WHERE r.target_id = %(target_id)s AND r.database = l.database
                AND r.schema = l.schema AND r.relation = l.relation AND r.is_partitioned
          )
        """,
        {"target_id": str(ctx.target.id), "since": ctx.since(RELATION_STATE_STALENESS_MINUTES)},
        row=InvalidIndex,
    )
    out = []
    for row in rows:
        subject = catalog_subject(
            row["database"], row["schema"], row["relation"], row["index_name"]
        )
        if row["build_in_progress"] is None:
            ctx.uncertain_subjects.add(subject)
            continue
        out.append(
            Observation(
                subject=subject,
                title=f"{row['index_name']} is invalid",
                summary="The index was invalid in consecutive catalog samples.",
                facts={
                    "database": row["database"],
                    "schema": row["schema"],
                    "relation": row["relation"],
                    "index_name": row["index_name"],
                    "size_bytes": row["size_bytes"],
                },
                subject_ref=index_ref(
                    row["database"], row["schema"], row["relation"], row["index_name"]
                ),
                remediation=[
                    prose(
                        "Check for a concurrent build or reindex in this database. If the build "
                        "has finished, inspect its result and the index definition before repair."
                    ),
                    sql("SELECT * FROM pg_stat_progress_create_index;"),
                ],
            )
        )
    return out


class RedundantParams(BaseModel):
    min_size_bytes: int = Field(default=10 * 1024**2, ge=0, title="Minimum index size")


@rule(
    key="index.redundant",
    inputs=("index_sizes", "relation_schemas", "tables"),
    title="Overlapping index columns",
    description="An index whose columns are a leading prefix of another index on "
    "the same table. Review their definitions and query plans.",
    level=Level.SUGGESTION,
    category="indexes",
    cadence_seconds=6 * 3600,
    params=RedundantParams,
)
def redundant_index(ctx: RuleContext[RedundantParams]) -> Iterable[Observation]:
    """Compare index definitions for compatible key prefixes on the same relation."""
    schemas = ctx.fetch(
        """
        SELECT database, schema, relation, indexes
        FROM collection_relationschemasnapshot
        WHERE target_id = %(target_id)s AND jsonb_array_length(indexes::jsonb) > 1
          -- Chunk indexes mirror the hypertable's definition, so the parent
          -- entry already yields the one actionable finding; chunk subjects
          -- would just churn as retention rotates chunks.
          AND schema <> '_timescaledb_internal' AND partition_of_relation = ''
        """,
        {"target_id": str(ctx.target.id)},
        row=IndexDefinitions,
    )
    sizes = {
        (r["database"], r["schema"], r["relation"], r["index_name"]): r["size_bytes"]
        for r in ctx.fetch(
            f"""
            SELECT DISTINCT ON (database, schema, relation, index_name)
                   database, schema, relation, index_name, size_bytes
            FROM {_current_index_sizes()} src
            ORDER BY database, schema, relation, index_name, sampled_at DESC
            """,
            {
                "target_id": str(ctx.target.id),
                "current_since": ctx.since(RELATION_STATE_STALENESS_MINUTES),
            },
            row=IndexBytes,
        )
    }

    live = live_relations(ctx)
    out = []
    for entry in schemas:
        if (entry["database"], entry["schema"], entry["relation"]) not in live:
            continue
        relation_key = (entry["database"], entry["schema"], entry["relation"])
        indexes = [
            ix
            for ix in entry["indexes"] or []
            if isinstance(ix, dict) and (*relation_key, ix["index_name"]) in sizes
        ]
        for candidate in indexes:
            cols = candidate.get("key_columns") or []
            if not cols:
                continue
            if (
                candidate.get("is_primary")
                or candidate.get("is_unique")
                or candidate.get("is_exclusion")
            ):
                continue
            if _has_expression_key(candidate):
                continue
            covering = _find_covering(candidate, cols, indexes)
            if covering is None:
                continue
            key = (entry["database"], entry["schema"], entry["relation"], candidate["index_name"])
            size = sizes[key] or 0
            if size < ctx.params.min_size_bytes:
                continue
            out.append(
                Observation(
                    subject=catalog_subject(
                        entry["database"], entry["schema"], entry["relation"], key[3]
                    ),
                    title=f"{key[3]} has overlapping index columns",
                    summary=f"Its columns ({', '.join(cols)}) are a leading prefix of "
                    f"{covering['index_name']}.",
                    facts={
                        "database": entry["database"],
                        "schema": entry["schema"],
                        "relation": entry["relation"],
                        "index_name": key[3],
                        "columns": cols,
                        "covered_by": covering["index_name"],
                        "covered_by_columns": covering.get("key_columns") or [],
                        "size_bytes": size,
                    },
                    subject_ref=index_ref(
                        entry["database"], entry["schema"], entry["relation"], key[3]
                    ),
                    remediation=[
                        prose(
                            "Compare key and INCLUDE columns, operator classes, collations, "
                            "sort order, constraints, and query plans before changing either index."
                        ),
                    ],
                )
            )
    return out


def _find_covering(
    candidate: CatalogIndex, cols: list[str], indexes: list[CatalogIndex]
) -> CatalogIndex | None:
    """Find a wider index that starts with exactly ``cols``.

    Deliberately conservative: same access method, strict prefix, and the
    candidate must not be a constraint index. Partial indexes are skipped on
    both sides because their WHERE clause changes what they can answer.
    """
    method = candidate.get("method")
    if _is_partial(candidate):
        return None
    for other in indexes:
        if other is candidate or other.get("index_name") == candidate.get("index_name"):
            continue
        if other.get("method") != method or _is_partial(other):
            continue
        if not other.get("is_valid", True) or _has_expression_key(other):
            continue
        other_cols = other.get("key_columns") or []
        if len(other_cols) <= len(cols):
            continue
        if other_cols[: len(cols)] == cols:
            return other
    return None


def _is_partial(index: CatalogIndex) -> bool:
    return " WHERE " in (index.get("definition") or "").upper()


def _key_list(definition: str) -> str:
    """Find the index key list while balancing nested parentheses."""
    depth = 0
    start = -1
    for i, ch in enumerate(definition):
        if ch == "(":
            if depth == 0:
                start = i + 1
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return definition[start:i]
    return ""


def _has_expression_key(index: CatalogIndex) -> bool:
    return "(" in _key_list(index.get("definition") or "")


class BloatParams(BaseModel):
    min_size_bytes: int = Field(default=100 * 1024**2, ge=1024**2, title="Minimum index size")
    growth_pct: float = Field(default=50.0, ge=10.0, title="Growth over window (%)")
    window_days: int = Field(default=7, ge=2, le=30, title="Window (days)")
    outpace_factor: float = Field(
        default=2.0,
        ge=1.1,
        title="Times faster than the table",
        description="An index that grows in step with its table is storing real data, not bloat. "
        "It has to outgrow the table by this factor to be reported.",
    )


@rule(
    key="index.rapid_growth",
    inputs=("index_sizes", "relation_sizes"),
    title="Index growing faster than its table",
    description="Index size grew faster than heap size over the observation window.",
    level=Level.SUGGESTION,
    category="indexes",
    cadence_seconds=12 * 3600,
    min_history_minutes=2 * 24 * 60,
    params=BloatParams,
)
def rapid_growth(ctx: RuleContext[BloatParams]) -> Iterable[Observation]:
    """Compare index size growth with growth of the underlying relation."""
    window = min(ctx.params.window_days * 24 * 60, ctx.history_minutes)
    rows = ctx.fetch(
        f"""
        WITH src AS (
            SELECT * FROM {index_size_source("AND sampled_at >= %(since)s")} s
        ),
        bounds AS (
            SELECT database, schema, relation, index_name,
                   MIN(sampled_at) AS first_at, MAX(sampled_at) AS last_at
            FROM src
            GROUP BY database, schema, relation, index_name
            HAVING MIN(sampled_at) < MAX(sampled_at)
        )
        SELECT b.database, b.schema, b.relation, b.index_name,
               first.size_bytes AS first_bytes,
               last.size_bytes  AS last_bytes
        FROM bounds b
        JOIN src first
          ON first.sampled_at = b.first_at
         AND first.database = b.database AND first.schema = b.schema
         AND first.relation = b.relation AND first.index_name = b.index_name
        JOIN src last
          ON last.sampled_at = b.last_at
         AND last.database = b.database AND last.schema = b.schema
         AND last.relation = b.relation AND last.index_name = b.index_name
        WHERE last.size_bytes >= %(min_size)s AND last.sampled_at >= %(current_since)s
          AND {_still_reported("last")}
        """,
        {
            "target_id": str(ctx.target.id),
            "since": ctx.since(window),
            "current_since": ctx.since(RELATION_STATE_STALENESS_MINUTES),
            "min_size": ctx.params.min_size_bytes,
        },
        row=IndexGrowth,
    )
    table_growth = _relation_growth(ctx, window)

    out = []
    for row in rows:
        first, last = row["first_bytes"] or 0, row["last_bytes"] or 0
        if first <= 0:
            continue
        growth = ((last - first) / first) * 100
        if growth < ctx.params.growth_pct:
            continue
        rel_growth = table_growth.get((row["database"], row["schema"], row["relation"]))
        if rel_growth is None:
            continue
        if rel_growth > 0 and growth < rel_growth * ctx.params.outpace_factor:
            continue
        out.append(
            Observation(
                subject=catalog_subject(
                    row["database"], row["schema"], row["relation"], row["index_name"]
                ),
                title=f"{row['index_name']} grew {growth:.0f}% in {window // (24 * 60)} days",
                summary=f"{human_bytes(first)} to {human_bytes(last)}, while "
                f"the heap of {row['schema']}.{row['relation']} grew {rel_growth:.0f}%.",
                facts={
                    "database": row["database"],
                    "schema": row["schema"],
                    "relation": row["relation"],
                    "index_name": row["index_name"],
                    "first_bytes": first,
                    "last_bytes": last,
                    "growth_pct": round(growth, 1),
                    "table_growth_pct": round(rel_growth, 1),
                },
                subject_ref=index_ref(
                    row["database"], row["schema"], row["relation"], row["index_name"]
                ),
                remediation=[
                    prose(
                        "Compare the index definition, key distribution and update workload. "
                        "Measure free space before considering a rebuild."
                    ),
                    sql(
                        "REINDEX INDEX CONCURRENTLY "
                        f"{quote_ident(row['schema'], row['index_name'])};",
                        caution="Does not block writes, but needs disk for a second copy of the "
                        "index while it runs.",
                    ),
                ],
            )
        )
    return out


def _relation_growth(ctx: RuleContext[BaseModel], window_minutes: int) -> dict[RelationKey, float]:
    """Percentage growth of each relation's heap over the window."""
    rows = ctx.fetch(
        f"""
        WITH src AS (
            SELECT * FROM {relation_size_source("AND sampled_at >= %(since)s")} s
        ),
        bounds AS (
            SELECT database, schema, relation,
                   MIN(sampled_at) AS first_at, MAX(sampled_at) AS last_at
            FROM src
            GROUP BY database, schema, relation
            HAVING MIN(sampled_at) < MAX(sampled_at)
        )
        SELECT b.database, b.schema, b.relation,
               f.heap_bytes AS first_bytes, l.heap_bytes AS last_bytes
        FROM bounds b
        JOIN src f
          ON f.sampled_at = b.first_at
         AND f.database = b.database AND f.schema = b.schema AND f.relation = b.relation
        JOIN src l
          ON l.sampled_at = b.last_at
         AND l.database = b.database AND l.schema = b.schema AND l.relation = b.relation
        """,
        {"target_id": str(ctx.target.id), "since": ctx.since(window_minutes)},
        row=RelationGrowth,
    )
    out: dict[RelationKey, float] = {}
    for row in rows:
        first, last = row["first_bytes"] or 0, row["last_bytes"] or 0
        if first <= 0:
            continue
        out[(row["database"], row["schema"], row["relation"])] = ((last - first) / first) * 100
    return out


class SeqScanParams(BaseModel):
    min_seq_scans: int = Field(default=1000, ge=10, title="Minimum sequential scans")
    min_rows: int = Field(default=100_000, ge=1000, title="Minimum live rows")
    window_minutes: int = Field(default=24 * 60, ge=60, title="Window")


@rule(
    key="index.missing_suspect",
    discovery_limit=50,
    inputs=("tables",),
    title="Large table read by sequential scan",
    description="A big table is being scanned end to end rather than looked up through an index.",
    level=Level.SUGGESTION,
    category="indexes",
    cadence_seconds=6 * 3600,
    min_history_minutes=24 * 60,
    params=SeqScanParams,
    open_after=2,
)
def missing_index_suspect(ctx: RuleContext[SeqScanParams]) -> Iterable[Observation]:
    """Use measured sequential scans and relation size to flag candidates for index review."""
    scans = counter_totals(
        ctx,
        group_by=["database", "schema", "relation"],
        counters=[("seq_scan", "bigint"), ("idx_scan", "bigint")],
        window_minutes=ctx.params.window_minutes,
        delta_table="collection_tableactivitydelta",
        identity_table="collection_relationidentity",
        extra_where="AND schema <> '_timescaledb_internal'",
        row=MissingIndexSuspectTotals,
    )
    sizes = {
        (r["database"], r["schema"], r["relation"]): r["n_live_tup"]
        for r in latest_relation_state(ctx, ["n_live_tup"], row=MissingIndexSuspectState)
    }
    rows = sorted(scans, key=lambda r: -(r["seq_scan"] or 0))
    out = []
    for row in rows:
        seq, idx = row["seq_scan"] or 0, row["idx_scan"] or 0
        live_tup = sizes.get((row["database"], row["schema"], row["relation"])) or 0
        if seq < ctx.params.min_seq_scans or live_tup < ctx.params.min_rows:
            continue
        if idx > seq:
            continue
        ident = f"{row['database']}/{row['schema']}.{row['relation']}"
        out.append(
            Observation(
                subject=catalog_subject(row["database"], row["schema"], row["relation"]),
                title=f"{ident} is scanned sequentially",
                summary=f"{human_count(seq)} sequential scans against {human_count(idx)} index "
                f"scans over {ctx.params.window_minutes // 60}h, on {human_count(live_tup)} "
                "rows.",
                facts={
                    "database": row["database"],
                    "schema": row["schema"],
                    "relation": row["relation"],
                    "seq_scans": seq,
                    "idx_scans": idx,
                    "live_rows": live_tup,
                },
                subject_ref=relation_ref(row["database"], row["schema"], row["relation"]),
                remediation=[
                    prose(
                        "Find the statements hitting this table on the Queries tab and check "
                        "their WHERE clauses for an unindexed predicate. A sequential scan is the "
                        "right plan for a small table or one that is usually read whole, so "
                        "confirm the access pattern before adding an index."
                    ),
                ],
            )
        )
    return out


class FkUnindexedParams(BaseModel):
    min_referenced_rows: int = Field(
        default=10_000,
        ge=0,
        title="Minimum rows in the referencing table",
        description="Small tables scan fast enough that the missing index is noise.",
    )


@rule(
    key="index.fk_unindexed",
    inputs=("tables", "relation_schemas"),
    title="Foreign key without a covering index",
    description="The referencing side of a foreign key has no index starting "
    "with its columns. Every DELETE or key UPDATE on the referenced table "
    "then sequentially scans this one while holding its locks.",
    level=Level.SUGGESTION,
    category="indexes",
    cadence_seconds=6 * 3600,
    params=FkUnindexedParams,
)
def fk_unindexed(ctx: RuleContext[FkUnindexedParams]) -> Iterable[Observation]:
    """Check child foreign-key columns against the available indexes on each relevant table."""
    schemas = ctx.fetch(
        """
        SELECT database, schema, relation, indexes, foreign_keys, indexes_truncated,
               is_partitioned, is_hypertable, partition_of_schema, partition_of_relation
        FROM collection_relationschemasnapshot
        WHERE target_id = %(target_id)s AND (
            jsonb_array_length(foreign_keys::jsonb) > 0 OR partition_of_relation <> '')
        """,
        {"target_id": str(ctx.target.id)},
        row=RelationKeys,
    )
    by_key = {(r["database"], r["schema"], r["relation"]): r for r in schemas}
    sizes = defaultdict(int)
    descendants = defaultdict(list)
    parents = {}
    live = set()
    states = latest_relation_state(
        ctx, ["n_live_tup", "parent_schema", "parent_relation"], row=FkUnindexedState
    )
    for row in states:
        key = (row["database"], row["schema"], row["relation"])
        live.add(key)
        schema = by_key.get(key)
        if schema and schema["partition_of_relation"]:
            parents[key] = (
                row["database"],
                schema["partition_of_schema"],
                schema["partition_of_relation"],
            )
        elif row["parent_relation"]:
            parents[key] = (row["database"], row["parent_schema"], row["parent_relation"])
    for row in states:
        key = (row["database"], row["schema"], row["relation"])
        rows = row["n_live_tup"] or 0
        sizes[key] += rows
        ancestor = parents.get(key)
        visited = {key}
        while ancestor and ancestor not in visited:
            visited.add(ancestor)
            sizes[ancestor] += rows
            descendants[ancestor].append(key)
            ancestor = parents.get(ancestor)
    out = []
    for key, entry in by_key.items():
        if (
            entry["indexes_truncated"]
            or key not in live
            or sizes[key] < ctx.params.min_referenced_rows
        ):
            continue
        parent_key = parents.get(key)
        parent = by_key.get(parent_key) if parent_key is not None else None
        parent_keys = {tuple(cols) for cols, _ in _foreign_keys(parent)} if parent else set()
        for fk_cols, fk, covering in _fk_cover_map(entry) or []:
            if fk.get("inherited") or tuple(fk_cols) in parent_keys:
                continue
            family = descendants.get(key, [])
            if family:
                if not any(_leaf_missing_fk_index(by_key.get(child), fk_cols) for child in family):
                    continue
            elif covering or entry["is_partitioned"]:
                continue
            ident = f"{entry['database']}/{entry['schema']}.{entry['relation']}"
            cols_sql = ", ".join(quote_ident(c) for c in fk_cols)
            out.append(
                Observation(
                    subject=catalog_subject(
                        entry["database"], entry["schema"], entry["relation"], fk.get("name", "")
                    ),
                    title=f"{fk.get('name', 'foreign key')} on {ident} has no index",
                    summary=f"References {fk.get('ref_schema', '')}."
                    f"{fk.get('ref_relation', '')} on ({', '.join(fk_cols)}); deletes "
                    "there scan this table row by row.",
                    facts={
                        "database": entry["database"],
                        "schema": entry["schema"],
                        "relation": entry["relation"],
                        "constraint": fk.get("name", ""),
                        "columns": fk_cols,
                        "references": f"{fk.get('ref_schema', '')}.{fk.get('ref_relation', '')}",
                        "live_rows": sizes.get(key, 0),
                    },
                    subject_ref=relation_ref(entry["database"], entry["schema"], entry["relation"]),
                    remediation=[
                        prose(
                            "Postgres indexes the referenced side of a foreign key "
                            "automatically but never the referencing side. Without one, "
                            "every DELETE or key UPDATE on the parent scans this table "
                            "while holding row locks."
                        ),
                        prose(
                            "Create the index on the hypertable so it propagates to its chunks."
                            if entry["is_hypertable"]
                            else "Create the parent index on ONLY the partitioned table, build "
                            "matching indexes concurrently on its leaves, then attach the indexes "
                            "up the partition hierarchy."
                        )
                        if family or entry["is_hypertable"]
                        else sql(
                            "CREATE INDEX CONCURRENTLY "
                            f"{quote_ident(entry['relation'] + '_' + '_'.join(fk_cols) + '_idx')}\n"
                            f"    ON {quote_ident(entry['schema'], entry['relation'])} "
                            f"({cols_sql});",
                            caution="Builds without blocking writes, but takes time and "
                            "disk on a large table.",
                        ),
                    ],
                )
            )
    return out


def _foreign_keys(
    entry: RelationKeys | IndexConstraints,
) -> list[tuple[list[str], CatalogForeignKey]]:
    """``(columns, fk)`` for each well-formed foreign key in a schema snapshot row."""
    out = []
    for fk in entry["foreign_keys"] or []:
        if not isinstance(fk, dict):
            continue
        fk_cols = [c for c in (fk.get("columns") or []) if c]
        if fk_cols:
            out.append((fk_cols, fk))
    return out


def _leaf_missing_fk_index(leaf: RelationKeys | None, fk_cols: list[str]) -> bool:
    """Report a missing foreign-key index only when the leaf's index inventory is complete."""
    if leaf is None or leaf["indexes_truncated"] or leaf["is_partitioned"]:
        return False
    return all(
        isinstance(ix, dict) and "key_columns" in ix and not _covers_fk(ix, fk_cols)
        for ix in leaf["indexes"] or []
    )


def _covers_fk(index: CatalogIndex, fk_cols: list[str]) -> bool:
    """Whether ``index`` serves the FK check on ``fk_cols``.

    Any-order prefix: the FK check needs equality on every FK column, so a valid,
    non-partial index whose first ``len(fk_cols)`` key positions are plain
    columns forming exactly that set serves it. INCLUDE columns never count.
    """
    if not index.get("is_valid", True) or _is_partial(index):
        return False
    prefix = (index.get("key_columns") or [])[: len(fk_cols)]
    return len(prefix) == len(fk_cols) and all(prefix) and set(prefix) == set(fk_cols)


def _fk_cover_map(
    entry: RelationKeys | IndexConstraints,
) -> list[tuple[list[str], CatalogForeignKey, list[str]]] | None:
    """``(columns, fk, covering index names)`` per foreign key of a schema snapshot row.

    None when an index predates ``key_columns``: the relation cannot be judged
    until a fresh snapshot arrives.
    """
    indexes = [ix for ix in (entry["indexes"] or []) if isinstance(ix, dict)]
    if any("key_columns" not in ix for ix in indexes):
        return None
    return [
        (fk_cols, fk, [ix["index_name"] for ix in indexes if _covers_fk(ix, fk_cols)])
        for fk_cols, fk in _foreign_keys(entry)
    ]


def _index_facts(ctx: RuleContext[BaseModel], relations: set[RelationKey]) -> IndexCoverage:
    """FK coverage for confirmed, non-exclusion indexes on fully sampled relations."""
    databases, schemas, tables = zip(*relations, strict=True)
    entries = ctx.fetch(
        """
        SELECT database, schema, relation, indexes, foreign_keys
        FROM collection_relationschemasnapshot
        WHERE target_id = %(target_id)s AND indexes_truncated = 0 AND foreign_keys_truncated = 0
          AND (database, schema, relation) IN (
              SELECT * FROM unnest(%(databases)s::text[], %(schemas)s::text[], %(tables)s::text[])
          )
        """,
        {
            "target_id": str(ctx.target.id),
            "databases": list(databases),
            "schemas": list(schemas),
            "tables": list(tables),
        },
        row=IndexConstraints,
    )
    facts: IndexCoverage = {}
    for entry in entries:
        covers = _fk_cover_map(entry)
        if covers is None:
            continue
        relation = (entry["database"], entry["schema"], entry["relation"])
        for ix in entry["indexes"] or []:
            if isinstance(ix, dict) and ix.get("is_exclusion") is False:
                facts[(*relation, ix["index_name"])] = []
        for _cols, fk, names in covers:
            for name in names:
                key = (*relation, name)
                if key in facts:
                    facts[key].append((fk["name"], names))
    return facts


class ColdIndexParams(BaseModel):
    min_size_bytes: int = Field(
        default=100 * 1024**2,
        ge=1024**2,
        title="Minimum index size",
        description="Small indexes miss cache harmlessly - they are cheap to re-read.",
    )
    max_hit_ratio: float = Field(
        default=0.90,
        ge=0.10,
        le=0.999,
        title="Cache hit ratio below",
        description="Fraction of index blocks served from shared buffers.",
    )
    min_blks_read: int = Field(
        default=100_000,
        ge=1000,
        title="Minimum blocks read",
        description="Ignore indexes that barely miss - the ratio is noise at low volume.",
    )
    window_minutes: int = Field(default=24 * 60, ge=60, le=35 * 24 * 60, title="Window")


@rule(
    key="index.cold",
    discovery_limit=200,
    inputs=("index_sizes", "index_usage"),
    title="Index does not fit in cache",
    description="An index that is being used, but whose blocks keep coming from "
    "outside the buffer pool. Unlike an unused index this one is earning its "
    "keep - the fix is never to drop it.",
    level=Level.SUGGESTION,
    category="indexes",
    cadence_seconds=6 * 3600,
    params=ColdIndexParams,
    close_after=2,
)
def cold_index(ctx: RuleContext[ColdIndexParams]) -> Iterable[Observation]:
    """Complements index.unused, which is the only other rule that costs an
    index anything. Unused says DROP; this says the index is worth keeping and
    something else has to give. Emitting DROP here would be actively harmful,
    so the remediation never contains one.
    """
    window = min(ctx.params.window_minutes, ctx.history_minutes)
    block_size = resolve_block_size(str(ctx.target.id))
    usage_cte = identity_delta_cte(
        name="usage_diffs",
        delta_table="collection_indexusagedelta",
        identity_table="collection_indexidentity",
        natural_key=["database", "schema", "relation", "index_name"],
        counters=[
            ("idx_scan", "bigint"),
            ("idx_blks_read", "bigint"),
            ("idx_blks_hit", "bigint"),
        ],
    )
    rows = ctx.fetch(
        f"""
        WITH {usage_cte},
        usage AS (
            SELECT database, schema, relation, index_name,
                   COALESCE(SUM(idx_scan), 0)::bigint      AS idx_scan,
                   COALESCE(SUM(idx_blks_read), 0)::bigint AS idx_blks_read,
                   COALESCE(SUM(idx_blks_hit), 0)::bigint  AS idx_blks_hit
            FROM usage_diffs
            GROUP BY database, schema, relation, index_name
        ),
        sizes AS (
            SELECT DISTINCT ON (database, schema, relation, index_name)
                   database, schema, relation, index_name,
                   parent_schema, parent_relation, parent_index_name, size_bytes
            FROM {_current_index_sizes()} isrc
            ORDER BY database, schema, relation, index_name, sampled_at DESC
        ),
        size_usage AS (
            SELECT s.database, s.schema, s.relation, s.index_name,
                   s.parent_schema, s.parent_relation, s.parent_index_name, s.size_bytes,
                   COALESCE(u.idx_scan, 0)      AS idx_scan,
                   COALESCE(u.idx_blks_read, 0) AS idx_blks_read,
                   COALESCE(u.idx_blks_hit, 0)  AS idx_blks_hit
            FROM sizes s
            LEFT JOIN usage u USING (database, schema, relation, index_name)
        ),
        -- Same roll-up as index.unused: a partitioned parent's cache behaviour
        -- is its family's, or every hot chunk index would be judged separately
        -- against a size the parent alone does not have.
        rolled AS (
            SELECT z.database, z.schema, z.relation, z.index_name,
                   (z.size_bytes + COALESCE(SUM(c.size_bytes), 0))::bigint AS size_bytes,
                   (z.idx_scan + COALESCE(SUM(c.idx_scan), 0))::bigint AS idx_scan,
                   (z.idx_blks_read + COALESCE(SUM(c.idx_blks_read), 0))::bigint AS idx_blks_read,
                   (z.idx_blks_hit + COALESCE(SUM(c.idx_blks_hit), 0))::bigint AS idx_blks_hit
            FROM size_usage z
            LEFT JOIN size_usage c
              ON c.database = z.database
             AND c.parent_schema = z.schema
             AND c.parent_relation = z.relation
             AND c.parent_index_name = z.index_name
            WHERE z.parent_index_name = ''
            GROUP BY z.database, z.schema, z.relation, z.index_name,
                     z.size_bytes, z.idx_scan, z.idx_blks_read, z.idx_blks_hit
        )
        SELECT database, schema, relation, index_name, size_bytes,
               idx_scan, idx_blks_read, idx_blks_hit
        FROM rolled
        WHERE idx_scan > 0
          AND size_bytes >= %(min_size)s
          AND idx_blks_read >= %(min_read)s
          AND (idx_blks_hit + idx_blks_read) > 0
          AND idx_blks_hit::numeric / (idx_blks_hit + idx_blks_read) < %(max_ratio)s
        ORDER BY idx_blks_read DESC
        """,
        {
            "target_id": str(ctx.target.id),
            "since": ctx.since(window),
            "current_since": ctx.since(RELATION_STATE_STALENESS_MINUTES),
            "min_size": ctx.params.min_size_bytes,
            "min_read": ctx.params.min_blks_read,
            "max_ratio": ctx.params.max_hit_ratio,
        },
        row=IndexUsage,
    )

    out = []
    for row in rows:
        total = row["idx_blks_hit"] + row["idx_blks_read"]
        ratio = row["idx_blks_hit"] / total
        missed_bytes = row["idx_blks_read"] * block_size
        out.append(
            Observation(
                subject=catalog_subject(
                    row["database"], row["schema"], row["relation"], row["index_name"]
                ),
                title=f"{row['index_name']} is served from outside the buffer pool",
                summary=f"{ratio:.0%} of its blocks came from shared buffers over "
                f"{window // 60}h; {human_bytes(missed_bytes)} had to be fetched across "
                f"{human_count(row['idx_scan'])} scans. The index is "
                f"{human_bytes(row['size_bytes'])}.",
                facts={
                    "database": row["database"],
                    "schema": row["schema"],
                    "relation": row["relation"],
                    "index_name": row["index_name"],
                    "size_bytes": row["size_bytes"],
                    "cache_hit_ratio": round(ratio, 4),
                    "idx_scan": row["idx_scan"],
                    "idx_blks_read": row["idx_blks_read"],
                    "idx_blks_hit": row["idx_blks_hit"],
                    "bytes_read_estimate": missed_bytes,
                    "window_minutes": window,
                },
                subject_ref=index_ref(
                    row["database"], row["schema"], row["relation"], row["index_name"]
                ),
                remediation=[
                    prose(
                        "This index is being scanned, so it is doing its job - do not drop it. "
                        "A block counted as read was not in shared_buffers; it may still have "
                        "come from the OS page cache rather than the disk, so treat this as an "
                        "upper bound on physical I/O."
                    ),
                    prose(
                        "Three things make an index too big for the pool: it genuinely exceeds "
                        "shared_buffers, it is bloated and mostly empty pages, or it is being "
                        "scanned in a random order that defeats readahead. Check bloat first - "
                        "it is the cheapest to fix."
                    ),
                    sql(
                        f"REINDEX INDEX CONCURRENTLY "
                        f"{quote_ident(row['schema'], row['index_name'])};",
                        caution="Rebuilds the index in the background. Needs free disk equal to "
                        "the finished index, and holds a brief lock at the end.",
                    ),
                ],
            )
        )
    return out
