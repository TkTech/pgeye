from __future__ import annotations

import pytest
from django.db import connection

HYPERTABLES = [
    ("collection_statementdelta", "sampled_at"),
    ("collection_activitysample", "sampled_at"),
    ("collection_databasesample", "sampled_at"),
    ("collection_databasesizesnapshot", "sampled_at"),
    ("collection_indexusagedelta", "sampled_at"),
    ("collection_tableiodelta", "sampled_at"),
    ("collection_tableactivitydelta", "sampled_at"),
    ("collection_tablestatesample", "sampled_at"),
    ("collection_indexsizestate", "sampled_at"),
    ("collection_relationsizestate", "sampled_at"),
    ("collection_replicationslotsample", "sampled_at"),
    ("collection_archiversample", "sampled_at"),
    ("collection_xminhorizonsample", "sampled_at"),
    ("collection_vacuumprogresssample", "sampled_at"),
    ("collection_bgwritersample", "sampled_at"),
    ("collection_replicationsample", "sampled_at"),
    ("collection_iodelta", "sampled_at"),
    ("collection_locksnapshot", "sampled_at"),
    ("collection_hypertablesnapshot", "sampled_at"),
    ("collection_timescalejobstat", "sampled_at"),
    ("collection_continuousaggregatesnapshot", "sampled_at"),
    ("ingest_ingestbatch", "received_at"),
]

COMPRESSED_TABLES = [t for t, _ in HYPERTABLES if t != "ingest_ingestbatch"]


def _is_hypertable(table: str) -> bool:
    """Look up the table in the TimescaleDB hypertable catalog."""
    with connection.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM timescaledb_information.hypertables WHERE hypertable_name = %s",
            [table],
        )
        return cur.fetchone() is not None


def _has_job(table: str, proc_name: str) -> bool:
    """Check policy jobs for the specified hypertable."""
    with connection.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM timescaledb_information.jobs "
            "WHERE hypertable_name = %s AND proc_name = %s",
            [table, proc_name],
        )
        return cur.fetchone() is not None


@pytest.mark.django_db(transaction=True)
def test_all_timeseries_tables_are_hypertables() -> None:
    """Look up every expected telemetry table in the TimescaleDB catalog."""
    for table, _time_col in HYPERTABLES:
        assert _is_hypertable(table), f"{table} should be a hypertable"


@pytest.mark.django_db(transaction=True)
def test_compression_policy_exists_where_expected() -> None:
    """Match the compression policy inventory to the tables that should compress."""
    for table in COMPRESSED_TABLES:
        assert _has_job(table, "policy_compression"), f"{table} missing compression policy"


@pytest.mark.django_db(transaction=True)
def test_retention_policy_exists_on_every_hypertable() -> None:
    """Check the retention job on each hypertable individually."""
    for table, _time_col in HYPERTABLES:
        # ingest_ingestbatch is pruned by a status-aware job
        # (prune_processed_ingest_batches), not a drop_chunks retention policy, so
        # a still-PENDING batch survives a multi-day worker outage rather than
        # being dropped mid-flight.
        if table == "ingest_ingestbatch":
            continue
        assert _has_job(table, "policy_retention"), f"{table} missing retention policy"


@pytest.mark.django_db(transaction=True)
def test_hypertable_time_column_is_in_primary_key() -> None:
    """Timescale requires the partition column live in any UNIQUE/PRIMARY
    index. The migration adds a composite PK (id, <time>) to satisfy this -
    if a future schema change drops the time column from the PK, inserts
    will start failing."""
    for table, time_col in HYPERTABLES:
        with connection.cursor() as cur:
            cur.execute(
                "SELECT a.attname FROM pg_index i "
                "JOIN pg_attribute a ON a.attrelid = i.indrelid "
                "  AND a.attnum = ANY(i.indkey) "
                "WHERE i.indrelid = %s::regclass AND i.indisprimary",
                [table],
            )
            pk_cols = {row[0] for row in cur.fetchall()}
            assert time_col in pk_cols, f"{table}: primary key {pk_cols} must include {time_col}"
