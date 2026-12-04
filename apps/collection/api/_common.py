from __future__ import annotations

import datetime as dt
import math
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from django.db.models.functions import Left
from django.utils import timezone
from ninja import Router
from ninja.errors import HttpError

from apps.accounts.permissions import Permission, check_monitoring_permission
from apps.collection.models import STATE_HEARTBEAT_MINUTES, StatementText
from apps.targets.models import Target

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from django.http import HttpRequest

router = Router()


async def resolve_target(request: HttpRequest, target_id: UUID) -> Target:
    """Find a target the caller can monitor in the active organization.

    :raises HttpError: If monitoring is unavailable or the target is outside that scope.
    """
    org = await check_monitoring_permission(request, Permission.TELEMETRY_VIEW)
    target = (
        await Target.objects.filter(id=target_id, organization=org)
        .exclude(status=Target.Status.DISABLED)
        .afirst()
    )
    if target is None:
        raise HttpError(404, "Target not found.")
    return target


def clamp(value: int, *, lo: int, hi: int) -> int:
    return max(lo, min(value, hi))


STATEMENT_TEXT_LIST_MAX = 500


async def statement_previews(target: Target, fingerprints: Iterable[int]) -> dict[int, str]:
    """Limit each query preview to the display budget before fetching its text."""
    rows = StatementText.objects.filter(target=target, fingerprint__in=fingerprints).values_list(
        "fingerprint", Left("query_text", STATEMENT_TEXT_LIST_MAX)
    )
    return {fp: preview async for fp, preview in rows}


def history_limit_minutes(request: HttpRequest) -> int:
    """The current plan's read window, capped at the 35-day hypertable retention."""
    hi = 60 * 24 * 35
    limits = getattr(request, "plan_limits", None)
    if limits is not None and limits.history_minutes is not None:
        hi = min(hi, limits.history_minutes)
    return hi


def clamp_minutes(request: HttpRequest, minutes: int, *, lo: int = 60) -> int:
    return clamp(minutes, lo=lo, hi=history_limit_minutes(request))


@dataclass(frozen=True)
class Window:
    """The half-open time range ``[since, until)`` a read covers."""

    since: dt.datetime
    until: dt.datetime
    minutes: int
    live: bool


def resolve_window(request: HttpRequest, minutes: int, until: dt.datetime | None = None) -> Window:
    """The range a request asked for: ``minutes`` long, ending at ``until``
    (now when omitted), trimmed to the plan's history."""
    now = timezone.now()
    if until is not None and timezone.is_naive(until):
        until = until.replace(tzinfo=dt.UTC)
    live = until is None or until >= now
    end = now if live else until
    earliest = now - dt.timedelta(minutes=history_limit_minutes(request))
    if end <= earliest:
        raise HttpError(400, "That time range is outside your plan's history.")
    start = max(end - dt.timedelta(minutes=max(minutes, 1)), earliest)
    length = math.ceil((end - start).total_seconds() / 60)
    return Window(since=start, until=end, minutes=max(length, 1), live=live)


def resolve_as_of(request: HttpRequest, until: dt.datetime | None = None) -> dt.datetime:
    """The instant a current-state read describes: now, or the end of a past
    range within the plan's history. Liveness and "latest" lookups measure
    from it instead of from the clock."""
    now = timezone.now()
    if until is None:
        return now
    if timezone.is_naive(until):
        until = until.replace(tzinfo=dt.UTC)
    if until >= now:
        return now
    if until <= now - dt.timedelta(minutes=history_limit_minutes(request)):
        raise HttpError(400, "That time range is outside your plan's history.")
    return until


FUTURE_STAMP_TOLERANCE = dt.timedelta(minutes=5)


def latest_ceiling(as_of: dt.datetime) -> dt.datetime:
    """Upper bound for a "latest sample" lookup. A read of the present still
    admits rows stamped slightly ahead of this server's clock; a read of the
    past stops exactly at its instant."""
    live = as_of >= timezone.now() - dt.timedelta(minutes=1)
    return as_of + FUTURE_STAMP_TOLERANCE if live else as_of


UNTIL_WHERE = "AND sampled_at < %(until)s"


def resolve_compare_window(
    request: HttpRequest, window: Window, compare_until: dt.datetime | None
) -> Window | None:
    """The window a list compares against: as long as ``window``, ending at
    ``compare_until``. None when no comparison was asked for."""
    if compare_until is None:
        return None
    if timezone.is_naive(compare_until):
        compare_until = compare_until.replace(tzinfo=dt.UTC)
    earliest = timezone.now() - dt.timedelta(minutes=history_limit_minutes(request))
    if compare_until <= earliest:
        raise HttpError(400, "That comparison range is outside your plan's history.")
    start = max(compare_until - (window.until - window.since), earliest)
    return Window(since=start, until=compare_until, minutes=window.minutes, live=False)


def as_comparison(sql: str) -> str:
    """Point a windowed source at the comparison window: its %(since)s and
    %(until)s become %(was_since)s and %(was_until)s, so both windows can be
    read in one statement."""
    return sql.replace("%(since)s", "%(was_since)s").replace("%(until)s", "%(was_until)s")


# Fixed agent collection cadence per tier, in seconds. These mirror the
# agent's fixed schedules (agent/crates/pgeye-agent/src/collectors/mod.rs) and
# are a contract, not configurable. A read-side bucket must never be finer
# than the tier that produced a series, or the chart renders mostly-NULL with
# delta spikes at the sample instants.
#
# activity: pg_stat_activity, locks, vacuum progress.
# metrics:  statements, bgwriter, archiver, replication + slots, logical
#           decoding, per-database stats, pg_stat_io, xmin horizon.
# full:     per-relation stats/sizes, schema, settings, extensions,
#           hypertables.
SAMPLE_INTERVAL_SECONDS = {"activity": 10, "metrics": 60, "full": 600}


MAX_SERIES_BUCKETS = 1_200


# Bucket widths a series may default to, and the finest one per tier. The
# floor sits above the raw cadence where sample jitter would otherwise leave
# some buckets empty and shade them as gaps.
_BUCKET_STEPS = (60, 120, 300, 600, 900, 1800, 3600, 7200, 10_800, 21_600, 43_200, 86_400)
_BUCKET_FLOOR_SECONDS = {"activity": 60, "metrics": 120, "full": 600}
_TARGET_SERIES_BUCKETS = 300


def auto_bucket_seconds(tier: str, minutes: int) -> int:
    """The bucket width for a window of any length: the finest step that
    keeps the series near _TARGET_SERIES_BUCKETS points."""
    want = max(_BUCKET_FLOOR_SECONDS[tier], minutes * 60 / _TARGET_SERIES_BUCKETS)
    return next((step for step in _BUCKET_STEPS if step >= want), _BUCKET_STEPS[-1])


def resolve_bucket_seconds(requested: int | None, *, minutes: int, tier: str) -> int:
    """Size a series for the effective plan window, including partial edge buckets."""
    cadence = SAMPLE_INTERVAL_SECONDS[tier]
    min_steps = math.ceil(minutes * 60 / ((MAX_SERIES_BUCKETS - 2) * cadence))
    chosen = requested if requested is not None else auto_bucket_seconds(tier, minutes)
    return clamp(chosen, lo=max(1, min_steps) * cadence, hi=24 * 3600)


def floor_to_bucket(ts: dt.datetime, bucket_seconds: int) -> dt.datetime:
    """Align a timestamp down to an epoch-based bucket boundary (matching the
    grid's date_bin(..., 'epoch')). Series floor their window start to this so
    the leading bucket is whole and the raw and hourly tiers agree at the edge -
    otherwise the hourly tier drops its partial first hour and the chart shows a
    seam right at the 48h cutover."""
    epoch = ts.timestamp()
    return dt.datetime.fromtimestamp(epoch - epoch % bucket_seconds, tz=dt.UTC)


# Every bucket in the window, so a series spans the range the caller asked for
# instead of the range its data happens to cover. Expects %(bs)s, %(since)s and
# %(until)s; the end is exclusive, so a window closing on a boundary does not
# gain an empty trailing bucket.
# LEFT JOIN against it and a bucket the agent never reported comes back NULL,
# which the charts shade as a gap rather than drawing as a real zero.
BUCKET_GRID_CTE = """
    grid AS (
        SELECT g.bucket FROM generate_series(
            date_bin(make_interval(secs => %(bs)s)::interval,
                     %(since)s::timestamptz, 'epoch'::timestamptz),
            date_bin(make_interval(secs => %(bs)s)::interval,
                     %(until)s::timestamptz - interval '1 microsecond',
                     'epoch'::timestamptz),
            make_interval(secs => %(bs)s)
        ) AS g(bucket)
    )
"""


def bucket_grid(window: Window, bucket_seconds: int) -> list[dt.datetime]:
    """Python-side BUCKET_GRID_CTE, for series that densify after the fetch."""
    step = dt.timedelta(seconds=bucket_seconds)
    bucket = floor_to_bucket(window.since, bucket_seconds)
    end = floor_to_bucket(window.until - dt.timedelta(microseconds=1), bucket_seconds)
    out: list[dt.datetime] = []
    while bucket <= end:
        out.append(bucket)
        bucket += step
    return out


def densify[Key: tuple[str, ...]](
    grid: list[dt.datetime], sampled: set[dt.datetime], values: dict[tuple[dt.datetime, Key], int]
) -> Iterator[tuple[dt.datetime, Key, int | None]]:
    """Fill a sampled bucket with zero and leave an unsampled bucket empty."""
    keys = sorted({key for _, key in values})
    for bucket in grid:
        for key in keys:
            yield bucket, key, values.get((bucket, key), 0) if bucket in sampled else None


def freshness_horizon(tier: str, as_of: dt.datetime | None = None) -> dt.datetime:
    """Cutoff for "latest sample" lookups: three cadence intervals before
    ``as_of`` (now when omitted).

    Anything older than ~2 missed cycles is stale enough to stop presenting
    as current state. Derived from the cadence contract so a cadence change
    can never silently starve a liveness view again.
    """
    return (as_of or timezone.now()) - dt.timedelta(seconds=3 * SAMPLE_INTERVAL_SECONDS[tier])


METRICS_SERIES_SEED = 3 * SAMPLE_INTERVAL_SECONDS["metrics"]


_AUTOVACUUM_GUC_DEFAULTS = {
    "autovacuum_freeze_max_age": 200_000_000,
    "autovacuum_vacuum_threshold": 50.0,
    "autovacuum_vacuum_scale_factor": 0.2,
    "autovacuum_analyze_threshold": 50.0,
    "autovacuum_analyze_scale_factor": 0.1,
}


def autovacuum_gucs(target_id: str) -> dict[str, float]:
    """The server's autovacuum thresholds and scale factors, falling back to the
    Postgres defaults. A due/stale flag uses these as the fallback for a table
    with no per-table reloption override, so it matches what autovacuum actually
    does rather than assuming the built-in defaults.
    """
    version, settings = Target.objects.values_list(
        "server_version_num", "server_settings__settings"
    ).get(pk=target_id)
    values = dict(_AUTOVACUUM_GUC_DEFAULTS)
    values["autovacuum_vacuum_max_threshold"] = 100_000_000 if (version or 0) >= 180000 else -1
    by_name = {s.get("name"): s.get("value") for s in settings or []}
    for name in values:
        try:
            values[name] = float(by_name[name])
        except (KeyError, TypeError, ValueError):
            pass
    return values


def server_setting(target_id: str, name: str) -> str | None:
    """One value from the target's latest settings snapshot. None when there
    is no snapshot or no such setting."""
    from ..models import ServerSettingsSnapshot

    row = ServerSettingsSnapshot.objects.filter(target_id=target_id).first()
    if row is None:
        return None
    for s in row.settings or []:
        if s.get("name") == name:
            return (s.get("value") or "").strip()
    return None


DEFAULT_BLOCK_SIZE = 8192


def resolve_block_size(target_id: str) -> int:
    """The target's Postgres block size, from its pg_settings snapshot.

    ``block_size`` is a preset (read-only) GUC, so it is present in every
    snapshot the agent takes - we collect pg_settings unfiltered. Falls back to
    DEFAULT_BLOCK_SIZE only before the first snapshot arrives.
    """
    from ..models import ServerSettingsSnapshot

    row = ServerSettingsSnapshot.objects.filter(target_id=target_id).first()
    if row is None:
        return DEFAULT_BLOCK_SIZE
    for s in row.settings or []:
        if s.get("name") == "block_size":
            try:
                size = int(s.get("value"))
            except (TypeError, ValueError):
                return DEFAULT_BLOCK_SIZE
            return size if size > 0 else DEFAULT_BLOCK_SIZE
    return DEFAULT_BLOCK_SIZE


ZERO_SCAN_INDEX_PREDICATE = "idx_scan = 0 AND NOT is_primary AND NOT is_unique AND is_valid"
UNUSED_INDEX_PREDICATE = f"has_usage_history AND {ZERO_SCAN_INDEX_PREDICATE}"

UNUSED_MIN_WINDOW_MINUTES = 7 * 24 * 60


def cumulative_delta_cte(
    name: str,
    table: str,
    natural_key: list[str],
    counters: list[tuple[str, str]],
    *,
    reset_counter: str | None = None,
    stats_reset_col: str | None = None,
    extra_where: str = "",
    seed_lookback_seconds: int | None = None,
) -> str:
    """Build SQL for per-sample increments, partitioned by series and reset. The first sample after
    a reset has no increment.

    :param natural_key: Columns that identify one series within the target.
    :param counters: Pairs of counter column names and SQL cast types.
    :param reset_counter: Counter whose decrease identifies a reset. Defaults to the first
        counter.
    :param stats_reset_col: Optional source timestamp that identifies a statistics reset.
    :param extra_where: Additional SQL predicates with parameters supplied by the caller.
    :param seed_lookback_seconds: Maximum age of a pre-window sample used to calculate the first
        increment. The seed stays outside the results.
    :returns: A named CTE with the series key, sample timestamp and counter increments.
    """
    if not counters:
        raise ValueError("cumulative_delta_cte requires at least one counter")
    if reset_counter is None:
        reset_counter = counters[0][0]

    key_cols = ", ".join(natural_key)
    counter_cols = ", ".join(c for c, _ in counters)

    stats_reset_select = f", {stats_reset_col}" if stats_reset_col else ""
    stats_reset_lag = (
        f", LAG({stats_reset_col}) OVER w AS prev_{stats_reset_col}" if stats_reset_col else ""
    )
    reset_predicate = f"{reset_counter} < prev_{reset_counter}"
    if stats_reset_col:
        reset_predicate = (
            f"({reset_predicate} OR {stats_reset_col} IS DISTINCT FROM prev_{stats_reset_col})"
        )
    if table in {
        "collection_archiversample",
        "collection_databasesample",
        "collection_bgwritersample",
        "collection_logicaldecodingsample",
        "collection_statementsinfosample",
    }:
        stats_reset_select += ", source_epoch"
        stats_reset_lag += ", LAG(source_epoch) OVER w AS prev_source_epoch"
        reset_predicate += " OR source_epoch IS DISTINCT FROM prev_source_epoch"
    diff_exprs = ",\n            ".join(
        f"CASE WHEN LAG(sampled_at) OVER w IS NULL THEN NULL "
        f"ELSE GREATEST({col} - LAG({col}) OVER w, 0)::{cast} END AS {col}"
        for col, cast in counters
    )

    seed_branch = ""
    if seed_lookback_seconds is not None:
        if not isinstance(seed_lookback_seconds, int) or seed_lookback_seconds <= 0:
            raise ValueError("seed_lookback_seconds must be a positive int")
        seed_branch = f"""
        UNION ALL
        SELECT {key_cols}, sampled_at, {counter_cols}{stats_reset_select}
        FROM (
            SELECT DISTINCT ON ({key_cols})
                   {key_cols}, sampled_at, {counter_cols}{stats_reset_select}
            FROM {table}
            WHERE target_id = %(target_id)s
              AND sampled_at <  %(since)s
              AND sampled_at >= %(since)s - make_interval(secs => {seed_lookback_seconds})
              {extra_where}
            ORDER BY {key_cols}, sampled_at DESC
        ) {name}_seed"""

    diff_body = f"""SELECT {key_cols}, sampled_at,
            {diff_exprs}
        FROM {name}_partitioned
        WINDOW w AS (
            PARTITION BY {key_cols}, reset_partition ORDER BY sampled_at
        )"""
    if seed_branch:
        final_ctes = f"""{name}_diffed AS (
        {diff_body}
    ),
    {name} AS (
        SELECT {key_cols}, sampled_at, {counter_cols}
        FROM {name}_diffed
        WHERE sampled_at >= %(since)s
    )"""
    else:
        final_ctes = f"""{name} AS (
        {diff_body}
    )"""

    return f"""{name}_raw AS (
        SELECT {key_cols}, sampled_at, {counter_cols}{stats_reset_select}
        FROM {table}
        WHERE target_id = %(target_id)s
          AND sampled_at >= %(since)s
          {extra_where}{seed_branch}
    ),
    {name}_lagged AS (
        SELECT *,
               LAG({reset_counter}) OVER w AS prev_{reset_counter}
               {stats_reset_lag}
        FROM {name}_raw
        WINDOW w AS (PARTITION BY {key_cols} ORDER BY sampled_at)
    ),
    {name}_partitioned AS (
        SELECT *,
               SUM(CASE WHEN {reset_predicate} THEN 1 ELSE 0 END)
                   OVER (PARTITION BY {key_cols} ORDER BY sampled_at)
                   AS reset_partition
        FROM {name}_lagged
    ),
    {final_ctes}"""


def identity_delta_cte(
    name: str,
    *,
    delta_table: str,
    identity_table: str,
    natural_key: list[str],
    counters: list[tuple[str, str]],
    extra_where: str = "",
    identity_columns: list[str] | None = None,
) -> str:
    """Join stored increments to their series identities. The result has the same columns as
    :func:`cumulative_delta_cte`. Ingest omits zero increments.

    :param identity_columns: Include every identity column used by the additional
        predicates.
    """
    exposed = identity_columns if identity_columns is not None else natural_key
    missing = [c for c in natural_key if c not in exposed]
    if missing:
        raise ValueError(f"identity_columns must cover the natural key; missing {missing}")
    ident_cols = ", ".join(f"ii.{c}" for c in exposed)
    delta_cols = ", ".join(f"d.{col}::{cast} AS {col}" for col, cast in counters)
    out_cols = ", ".join([*natural_key, "sampled_at", *(c for c, _ in counters)])

    return f"""{name} AS (
        SELECT {out_cols}
        FROM (
            SELECT {ident_cols}, d.sampled_at, {delta_cols}
            FROM {delta_table} d
            JOIN {identity_table} ii ON ii.id = d.identity_id
            WHERE d.target_id = %(target_id)s
              AND d.sampled_at >= %(since)s
        ) {name}_dx
        WHERE TRUE {extra_where}
    )"""


STATEMENT_HOURLY_CUTOVER_MINUTES = 48 * 60


def use_hourly_statements(minutes: int, bucket_seconds: int | None = None) -> bool:
    """Hourly-aggregate reads require every output bucket to be assembled
    from whole hours; a series with a finer or misaligned bucket falls back
    to the raw deltas regardless of window length."""
    if minutes <= STATEMENT_HOURLY_CUTOVER_MINUTES:
        return False
    return bucket_seconds is None or bucket_seconds % 3600 == 0


def statement_source(
    name: str,
    *,
    counters: list[tuple[str, str]],
    extra_where: str = "",
    hourly: bool,
) -> str:
    """Return raw or hourly statement increments by fingerprint, database and user. The hourly
    source uses the bucket start as its sample time. Both sources omit zero increments.
    """
    if not hourly:
        return identity_delta_cte(
            name,
            delta_table="collection_statementdelta",
            identity_table="collection_statementidentity",
            natural_key=["fingerprint", "database", "username"],
            counters=counters,
            extra_where=extra_where,
        )
    hourly_cols = ", ".join(f"h.{col}::{cast} AS {col}" for col, cast in counters)
    out_cols = ", ".join(
        ["fingerprint", "database", "username", "sampled_at", *(c for c, _ in counters)]
    )
    return f"""{name} AS (
        SELECT {out_cols}
        FROM (
            SELECT ii.fingerprint, ii.database, ii.username,
                   h.bucket AS sampled_at, {hourly_cols}
            FROM statement_hourly h
            JOIN collection_statementidentity ii ON ii.id = h.identity_id
            WHERE h.target_id = %(target_id)s
              AND h.bucket >= %(since)s
        ) {name}_hx
        WHERE TRUE {extra_where}
    )"""


RELATION_STATE_COLUMNS = (
    "n_live_tup",
    "n_dead_tup",
    "n_mod_since_analyze",
    "last_vacuum",
    "last_autovacuum",
    "last_analyze",
    "last_autoanalyze",
)

RELATION_STATE_STALENESS_MINUTES = 2 * STATE_HEARTBEAT_MINUTES

LIVE_STATE_WHERE = (
    "AND sampled_at <= %(as_of)s AND sampled_at >= %(as_of)s::timestamptz"
    f" - make_interval(mins => {RELATION_STATE_STALENESS_MINUTES})"
)


INDEX_SIZE_COLUMNS = ("size_bytes", "is_unique", "is_primary", "is_valid", "build_in_progress")
RELATION_SIZE_COLUMNS = ("total_bytes", "heap_bytes", "toast_bytes", "indexes_bytes")


INDEX_USAGE_COVERAGE = (
    "COALESCE(uc.observed_since <= %(since)s AND uc.last_sampled_at >= "
    f"now() - make_interval(mins => {RELATION_STATE_STALENESS_MINUTES}), FALSE)"
)


def index_size_source(time_where: str = "") -> str:
    """FROM-clause source for point-in-time index size/validity gauges:
    write-on-change state rows joined to their identity. Exposes
    ``database, schema, relation, index_name, parent_schema,
    parent_relation, parent_index_name, sampled_at, <INDEX_SIZE_COLUMNS>``.
    Same contract as relation_state_source."""
    state_gauges = ", ".join(f"s.{c}" for c in INDEX_SIZE_COLUMNS)
    return f"""(
        SELECT s.identity_id, ii.database, ii.schema, ii.relation, ii.index_name,
               ii.parent_schema, ii.parent_relation, ii.parent_index_name,
               s.sampled_at, {state_gauges}
        FROM collection_indexsizestate s
        JOIN collection_indexidentity ii ON ii.id = s.identity_id
        WHERE s.target_id = %(target_id)s {time_where}
    )"""


def relation_size_source(time_where: str = "") -> str:
    """FROM-clause source for point-in-time relation size gauges:
    write-on-change state rows joined to their identity. Exposes
    ``database, schema, relation, parent_schema, parent_relation,
    sampled_at, <RELATION_SIZE_COLUMNS>``. Same contract as
    relation_state_source."""
    state_gauges = ", ".join(f"s.{c}" for c in RELATION_SIZE_COLUMNS)
    return f"""(
        SELECT s.identity_id, ii.database, ii.schema, ii.relation,
               ii.parent_schema, ii.parent_relation,
               s.sampled_at, {state_gauges}
        FROM collection_relationsizestate s
        JOIN collection_relationidentity ii ON ii.id = s.identity_id
        WHERE s.target_id = %(target_id)s {time_where}
    )"""


def relation_state_source(time_where: str = "") -> str:
    """Join relation state changes to their names and partition ancestry. For the latest state,
    look back at least one heartbeat interval because unchanged gauges are only written on
    the heartbeat.
    """
    state_gauges = ", ".join(f"s.{c}" for c in RELATION_STATE_COLUMNS)
    return f"""(
        SELECT s.identity_id, ii.database, ii.schema, ii.relation,
               ii.parent_schema, ii.parent_relation,
               s.sampled_at, {state_gauges}
        FROM collection_tablestatesample s
        JOIN collection_relationidentity ii ON ii.id = s.identity_id
        WHERE s.target_id = %(target_id)s {time_where}
    )"""


def decode_n_distinct(n_distinct: float, n_live_tup: int) -> tuple[float | None, float | None]:
    """Decode PostgreSQL's distinct-value estimate. Positive values are counts, negative values
    are fractions of the row count, and zero means the estimate is unknown.

    :returns: The estimated count and selectivity, or two nulls for an unknown estimate.
    """
    if n_distinct == 0:
        return None, None
    if n_distinct < 0:
        ratio = min(1.0, -n_distinct)
        return (ratio * n_live_tup if n_live_tup else None), ratio
    selectivity = n_distinct / n_live_tup if n_live_tup else None
    return n_distinct, min(1.0, selectivity) if selectivity is not None else None


def idle_counter_buckets(source: str, identity_table: str, predicate: str) -> str:
    """Find buckets with an idle read of a matching physical table or statement identity."""
    return f"""
        SELECT DISTINCT date_bin(make_interval(secs => %(bs)s), sampled_at, 'epoch') AS bucket,
               0::bigint AS zero
        FROM collection_idlecountersample
        WHERE target_id = %(target_id)s AND source = '{source}'
          AND sampled_at >= %(since)s AND sampled_at < %(until)s
          AND identities && (SELECT range_agg(int8range(id, id, '[]')) FROM {identity_table}
                             WHERE target_id = %(target_id)s AND {predicate})
    """


def state_history(
    source: Callable[[str], str],
    columns: Sequence[str],
    *,
    predicate: str = "TRUE",
    start: str = "%(since)s",
    end: str = "%(until)s",
    seconds: str = "%(bs)s",
) -> str:
    """Sum the state of live leaves at the end of each (possibly partial) bucket."""
    width = f"make_interval(secs => {seconds})"
    ttl = f"make_interval(mins => {RELATION_STATE_STALENESS_MINUTES})"
    until = f"({end})::timestamptz"
    bounded = source(f"AND sampled_at >= ({start}) - {ttl} AND sampled_at < {until}")
    keys = "database, schema, relation"
    if source is index_size_source:
        keys += ", index_name"
    sums = ", ".join(f"SUM(v.{col})::bigint AS {col}" for col in columns)
    return f"""
        SELECT bucket, {sums}
        FROM (
            SELECT src.*, LEAST(sampled_at + {ttl}, lead(sampled_at) OVER (
                PARTITION BY {keys} ORDER BY sampled_at
            )) AS expires
            FROM {bounded} src WHERE {predicate}
        ) v
        CROSS JOIN LATERAL generate_series(
            date_bin({width}, GREATEST(v.sampled_at, ({start})::timestamptz), 'epoch'),
            LEAST(v.expires, {until}) - interval '1 microsecond', {width}
        ) AS buckets(bucket)
        WHERE LEAST(bucket + {width} - interval '1 microsecond', {until}) < v.expires
        GROUP BY bucket
    """
