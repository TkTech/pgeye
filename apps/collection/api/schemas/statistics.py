from __future__ import annotations

import datetime as dt

from ninja import Schema

from apps.api.pagination import Page
from apps.ingest.coverage import ExtendedStatsSource


class StatsRelationRowWas(Schema):
    """The row's windowed counters over the comparison window."""

    seq_scan: int
    idx_scan: int


class StatsRelationRow(Schema):
    database: str
    schema_name: str
    relation: str
    n_live_tup: int
    seq_scan: int
    idx_scan: int
    analyzed_columns: int
    total_columns: int
    last_analyze: dt.datetime | None
    n_mod_since_analyze: int
    stats_sampled_at: dt.datetime | None
    via_helper: bool
    was: StatsRelationRowWas | None = None


StatsRelationsPage = Page[StatsRelationRow]


class StatsCoverageOut(Schema):
    """Coverage of planner statistics across relations with columns. Permissions can limit the
    rows visible through pg_stats when the helper function is unavailable.
    """

    relations_total: int
    relations_with_stats: int
    relations_never_analyzed: int
    relations_stale: int
    columns_total: int
    columns_analyzed: int
    via_helper: bool
    extended_stats_sources: dict[str, ExtendedStatsSource]
    stats_sampled_at: dt.datetime | None
