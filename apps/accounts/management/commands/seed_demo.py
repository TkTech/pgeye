"""Build a day of synthetic shop telemetry using the agent's normal persistence path."""

from __future__ import annotations

import math
import os
import secrets
from collections import Counter
from datetime import timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING, override
from uuid import UUID

from allauth.account.models import EmailAddress
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import Membership, Organization, User
from apps.advisors.engine import evaluate_target, lock_evaluation
from apps.advisors.models import Finding
from apps.ingest.jobs import _persist_envelope
from apps.ingest.proto.pgeye_pb2 import IngestEnvelope
from apps.targets.models import Target, generate_ingest_token

if TYPE_CHECKING:
    from datetime import datetime

type CounterKey = str | tuple[str | int, ...]


USER_ID = UUID("d2249246-2094-42f6-8dd3-897e6da05137")
ORG_ID = UUID("f42250a0-116c-4dcd-b58a-96e6ca7bf73f")
TARGET_ID = UUID("506ab890-77c5-4fcc-a17a-1cf8295ab631")
EMAIL = "operator@storefront.example"
DB = "storefront"
QUERIES = (
    ("orders", "SELECT id, status FROM orders WHERE customer_id = $1 ORDER BY placed_at DESC"),
    ("shipments", "UPDATE shipments SET status = $1 WHERE id = $2"),
    ("inventory", "SELECT available FROM inventory WHERE sku = $1"),
    ("order_items", "SELECT sku, quantity FROM order_items WHERE order_id = $1"),
    ("customers", "SELECT id FROM customers WHERE email = $1"),
    ("payments", "INSERT INTO payments (order_id, amount) VALUES ($1, $2)"),
)
ROWS = (820_000, 390_000, 65_000, 2_600_000, 195_000, 740_000)
UPDATE_ORDER = 7
LOOKUPS = (
    ("shipments", "SELECT status FROM public.shipments WHERE tracking_number = $1"),
    ("payments", "SELECT amount FROM public.payments WHERE order_id = $1"),
)
UPDATE_ORDER_SQL = "UPDATE orders SET status = $1 WHERE id = $2"
FINE_FROM = 1080

TIMESTAMPTZ = "timestamp with time zone"
COLUMNS = {
    "orders": (
        ("id", "bigint", False, 0, 8, -1, 1.0),
        ("customer_id", "bigint", False, 0, 8, -0.18, 0.02),
        ("status", "text", False, 0, 8, 5, 0.41),
        ("total_cents", "bigint", False, 0, 8, 48_210, 0.01),
        ("placed_at", TIMESTAMPTZ, False, 0, 8, -0.97, 0.998),
        ("legacy_id", "integer", True, 0.62, 4, -0.38, 0.93),
    ),
    "shipments": (
        ("id", "bigint", False, 0, 8, -1, 1.0),
        ("order_id", "bigint", False, 0, 8, -0.98, 0.995),
        ("carrier", "text", False, 0, 4, 4, 0.27),
        ("tracking_number", "text", True, 0.07, 19, -0.93, 0.02),
        ("status", "text", False, 0, 9, 6, 0.33),
        ("shipped_at", TIMESTAMPTZ, True, 0.07, 8, -0.92, 0.99),
    ),
    "inventory": (
        ("id", "bigint", False, 0, 8, -1, 1.0),
        ("sku", "text", False, 0, 13, -1, 0.12),
        ("available", "integer", False, 0, 4, 812, -0.03),
        ("warehouse_id", "integer", False, 0, 4, 6, 0.18),
        ("updated_at", TIMESTAMPTZ, False, 0, 8, -0.64, 0.07),
    ),
    "order_items": (
        ("id", "bigint", False, 0, 8, -1, 1.0),
        ("order_id", "bigint", False, 0, 8, -0.31, 0.999),
        ("sku", "text", False, 0, 13, 41_250, 0.006),
        ("quantity", "integer", False, 0, 4, 24, 0.11),
        ("unit_price_cents", "bigint", False, 0, 8, 6_870, 0.004),
    ),
    "customers": (
        ("id", "bigint", False, 0, 8, -1, 1.0),
        ("email", "text", False, 0, 27, -1, 0.004),
        ("name", "text", False, 0, 14, -0.71, -0.01),
        ("created_at", TIMESTAMPTZ, False, 0, 8, -0.99, 0.999),
    ),
    "payments": (
        ("id", "bigint", False, 0, 8, -1, 1.0),
        ("order_id", "bigint", False, 0, 8, -0.99, 0.998),
        ("amount", "numeric(12,2)", False, 0, 7, 38_120, 0.002),
        ("method", "text", False, 0, 7, 4, 0.31),
        ("created_at", TIMESTAMPTZ, False, 0, 8, -0.98, 0.999),
    ),
}
FOREIGN_KEYS = (
    ("orders", "customer_id", "customers"),
    ("shipments", "order_id", "orders"),
    ("order_items", "order_id", "orders"),
    ("payments", "order_id", "orders"),
)
INDEXES = (
    ("orders", "orders_pkey", ("id",), True, 22, (6, 1.0), 3, 0.02),
    ("orders", "orders_customer_id_idx", ("customer_id",), False, 22, (1, 1.0), 4, 0.03),
    ("orders", "orders_placed_at_idx", ("placed_at",), False, 22, (1, 0.02), 40, 0.08),
    ("orders", "orders_status_idx", ("status",), False, 18, None, 0, 0),
    ("shipments", "shipments_pkey", ("id",), True, 22, (2, 1.0), 3, 0.02),
    ("shipments", "shipments_order_id_idx", ("order_id",), False, 22, (2, 0.3), 3, 0.03),
    ("inventory", "inventory_pkey", ("id",), True, 22, (3, 0.1), 2, 0.01),
    ("inventory", "inventory_sku_key", ("sku",), True, 30, (3, 1.0), 3, 0.01),
    ("order_items", "order_items_pkey", ("id",), True, 22, (4, 0.05), 3, 0.04),
    ("order_items", "order_items_order_id_idx", ("order_id",), False, 22, (4, 1.0), 4, 0.05),
    ("customers", "customers_pkey", ("id",), True, 22, (5, 0.4), 3, 0.01),
    ("customers", "customers_email_key", ("email",), True, 40, (5, 1.0), 3, 0.02),
    ("payments", "payments_pkey", ("id",), True, 22, (6, 0.02), 3, 0.02),
)
INDEX_OIDS = {ix[1]: oid for oid, ix in enumerate(INDEXES, start=16384)}
ANALYZE_EVERY = (310, 520, 260, 700, 900, 430)

CONN = "Connections and Authentication / Connection Settings"
MEMORY = "Resource Usage / Memory"
WAL = "Write-Ahead Log / Settings"
CHECKPOINTS = "Write-Ahead Log / Checkpoints"
ARCHIVING = "Write-Ahead Log / Archiving"
SENDING = "Replication / Sending Servers"
AUTOVACUUM = "Autovacuum"
STATEMENT = "Client Connection Defaults / Statement Behavior"
PLANNER = "Query Tuning / Planner Cost Constants"
PRESET = "Preset Options"
CUSTOM = "Customized Options"
IO = "Resource Usage / I/O"
OTHER_PLANNER = "Query Tuning / Other Planner Options"
PRIMARY = "Replication / Primary Server"
WHEN_TO_LOG = "Reporting and Logging / When to Log"
WHAT_TO_LOG = "Reporting and Logging / What to Log"
STATS = "Statistics / Cumulative Query and Index Statistics"
PRELOAD = "Client Connection Defaults / Shared Library Preloading"
ARCHIVE_COMMAND = "pgbackrest --stanza=storefront archive-push %p"
SETTINGS = (
    ("server_version_num", "180002", "", "180002", PRESET, "integer"),
    ("block_size", "8192", "", "8192", PRESET, "integer"),
    ("wal_segment_size", "16777216", "B", "16777216", PRESET, "integer"),
    ("max_connections", "200", "", "100", CONN, "integer"),
    ("superuser_reserved_connections", "3", "", "3", CONN, "integer"),
    ("reserved_connections", "0", "", "0", CONN, "integer"),
    ("shared_buffers", "1048576", "8kB", "16384", MEMORY, "integer"),
    ("work_mem", "16384", "kB", "4096", MEMORY, "integer"),
    ("maintenance_work_mem", "1048576", "kB", "65536", MEMORY, "integer"),
    ("huge_pages", "try", "", "try", MEMORY, "enum"),
    ("effective_cache_size", "3145728", "8kB", "524288", PLANNER, "integer"),
    ("random_page_cost", "1.1", "", "4", PLANNER, "real"),
    ("effective_io_concurrency", "200", "", "16", IO, "integer"),
    ("default_statistics_target", "100", "", "100", OTHER_PLANNER, "integer"),
    ("wal_level", "replica", "", "replica", WAL, "enum"),
    ("fsync", "on", "", "on", WAL, "bool"),
    ("full_page_writes", "on", "", "on", WAL, "bool"),
    ("synchronous_commit", "on", "", "on", WAL, "enum"),
    ("wal_compression", "lz4", "", "off", WAL, "enum"),
    ("checkpoint_timeout", "300", "s", "300", CHECKPOINTS, "integer"),
    ("checkpoint_completion_target", "0.9", "", "0.9", CHECKPOINTS, "real"),
    ("max_wal_size", "8192", "MB", "1024", CHECKPOINTS, "integer"),
    ("min_wal_size", "2048", "MB", "80", CHECKPOINTS, "integer"),
    ("archive_mode", "on", "", "off", ARCHIVING, "enum"),
    ("archive_command", ARCHIVE_COMMAND, "", "", ARCHIVING, "string"),
    ("max_wal_senders", "10", "", "10", SENDING, "integer"),
    ("max_replication_slots", "10", "", "10", SENDING, "integer"),
    ("wal_keep_size", "0", "MB", "0", SENDING, "integer"),
    ("max_slot_wal_keep_size", "-1", "MB", "-1", SENDING, "integer"),
    ("synchronous_standby_names", "FIRST 1 (standby_east)", "", "", PRIMARY, "string"),
    ("autovacuum", "on", "", "on", AUTOVACUUM, "bool"),
    ("autovacuum_max_workers", "3", "", "3", AUTOVACUUM, "integer"),
    ("autovacuum_naptime", "60", "s", "60", AUTOVACUUM, "integer"),
    ("autovacuum_vacuum_threshold", "50", "", "50", AUTOVACUUM, "integer"),
    ("autovacuum_vacuum_scale_factor", "0.2", "", "0.2", AUTOVACUUM, "real"),
    ("autovacuum_vacuum_max_threshold", "100000000", "", "100000000", AUTOVACUUM, "integer"),
    ("autovacuum_analyze_threshold", "50", "", "50", AUTOVACUUM, "integer"),
    ("autovacuum_analyze_scale_factor", "0.1", "", "0.1", AUTOVACUUM, "real"),
    ("autovacuum_vacuum_cost_delay", "2", "ms", "2", AUTOVACUUM, "real"),
    ("autovacuum_vacuum_cost_limit", "-1", "", "-1", AUTOVACUUM, "integer"),
    ("autovacuum_freeze_max_age", "200000000", "", "200000000", AUTOVACUUM, "integer"),
    ("statement_timeout", "40000", "ms", "0", STATEMENT, "integer"),
    ("lock_timeout", "0", "ms", "0", STATEMENT, "integer"),
    ("idle_in_transaction_session_timeout", "600000", "ms", "0", STATEMENT, "integer"),
    ("deadlock_timeout", "1000", "ms", "1000", "Lock Management", "integer"),
    ("log_min_duration_statement", "1000", "ms", "-1", WHEN_TO_LOG, "integer"),
    ("log_lock_waits", "on", "", "off", WHAT_TO_LOG, "bool"),
    ("track_io_timing", "on", "", "off", STATS, "bool"),
    ("shared_preload_libraries", "pg_stat_statements", "", "", PRELOAD, "string"),
    ("pg_stat_statements.max", "5000", "", "5000", CUSTOM, "integer"),
    ("pg_stat_statements.track", "top", "", "top", CUSTOM, "enum"),
)
SESSION_SETTINGS = {"statement_timeout"}

REPLICAS = (
    ("standby_east", "10.0.1.21", "sync", 4811),
    ("standby_west", "10.8.2.37", "async", 4812),
)
FULFILLMENT_PIDS = (7340, 7341)
CHAIN_FROM = 1436.35
RUSH_CHAIN = {
    7204: ("transactionid", 7340, 1436.9),
    7207: ("tuple", 7204, 1437.3),
    7214: ("transactionid", 7340, 1437.6),
    7211: ("tuple", 7204, 1438.5),
}
EPISODES = {
    415: ("orders", {7202: ("transactionid", 7340, 414.96)}),
    830: ("orders", {7202: ("transactionid", 7340, 829.95), 7205: ("tuple", 7202, 829.98)}),
    1352: ("shipments", {7203: ("transactionid", 7341, 1351.97)}),
    1353: ("shipments", {7206: ("transactionid", 7341, 1352.96)}),
}


def micros(stamp: int, minutes: float) -> int:
    return stamp + int(minutes * 60_000_000)


def lsn(position: int) -> str:
    return f"{position >> 32:X}/{position & 0xFFFFFFFF:08X}"


def add_catalog(batch: IngestEnvelope, stamp: int, *, baseline: bool = False) -> None:
    """Seed the server, relation and index definitions used by the Storefront workload."""
    batch.server_info.server_version = "18.2"
    batch.server_info.server_version_num = 180002
    batch.server_info.primary_or_replica = "primary"
    batch.server_info.pg_stat_statements_present = True
    batch.server_info.track_io_timing = True
    batch.server_info.log_min_duration_statement_ms = 1000
    batch.server_info.postgres_uptime_seconds = 28 * 86400
    batch.extensions.add(database=DB, name="pg_stat_statements", schema="public", version="1.12")
    batch.settings.sampled_at_unix_micros = stamp
    for name, value, unit, boot, category, vartype in SETTINGS:
        if baseline and name in {"work_mem", "random_page_cost"}:
            value = boot
        session = name in SESSION_SETTINGS
        batch.settings.settings.add(
            name=name,
            value=value,
            unit=unit,
            boot_val=boot,
            reset_val=boot if session else value,
            source="session" if session else "default" if value == boot else "configuration file",
            category=category,
            vartype=vartype,
        )
    statements = (
        *QUERIES,
        ("orders", UPDATE_ORDER_SQL),
        ("orders", "SELECT count(*) FROM public.orders WHERE status = $1"),
        *LOOKUPS,
    )
    for fingerprint, (table, sql) in enumerate(statements, 1):
        entry = batch.statement_dictionary.add(fingerprint=fingerprint, normalized_text=sql)
        entry.tables.add(schema="public", relation=table, is_write=not sql.startswith("SELECT"))
    for index, (table, _) in enumerate(QUERIES, 1):
        schema = batch.relation_schemas.add(
            database_collation="C",
            sampled_at_unix_micros=stamp,
            database=DB,
            schema="public",
            relation=table,
            autovacuum_enabled=True,
            frozen_xid_age=3_700_000 * index,
        )
        stats = batch.column_stats.add(
            sampled_at_unix_micros=micros(stamp, -7),
            database=DB,
            schema="public",
            relation=table,
            via_helper=True,
        )
        for ordinal, (name, kind, nullable, nulls, width, distinct, corr) in enumerate(
            COLUMNS[table], 1
        ):
            column = schema.columns.add(
                ordinal=ordinal, name=name, data_type=kind, nullable=nullable
            )
            if name == "legacy_id":
                column.default_expr = "nextval('orders_legacy_id_seq'::regclass)"
            stats.columns.add(
                name=name,
                null_frac=nulls,
                avg_width=width,
                n_distinct=distinct,
                correlation=corr,
                has_correlation=True,
            )
        for _, name, columns, unique, *_ in (ix for ix in INDEXES if ix[0] == table):
            if baseline and name == "orders_status_idx":
                continue
            schema.indexes.add(
                index_name=name,
                index_oid=INDEX_OIDS[name],
                columns=columns,
                key_columns=columns,
                method="btree",
                is_immediate=True,
                is_unique=unique,
                is_primary=name.endswith("_pkey"),
                constraint_backed=name.endswith("_pkey"),
                referenced_by_fk=name.endswith("_pkey")
                and any(fk[2] == table for fk in FOREIGN_KEYS),
                is_valid=True,
                definition=f"CREATE {'UNIQUE ' if unique else ''}INDEX {name} "
                f"ON public.{table} USING btree ({', '.join(columns)})",
            )
        for _, column, parent in (fk for fk in FOREIGN_KEYS if fk[0] == table):
            schema.foreign_keys.add(
                name=f"{table}_{column}_fkey",
                columns=[column],
                ref_schema="public",
                ref_relation=parent,
                ref_columns=["id"],
                ref_index=f"{parent}_pkey",
            )
    batch.sequences.add(
        sampled_at_unix_micros=stamp,
        database=DB,
        schema="public",
        sequence="orders_legacy_id_seq",
        last_value=2_005_007_960,
        increment_by=1,
        start_value=1,
        min_value=1,
        position_known=True,
        scan_size=1,
        max_value=2_147_483_647,
    )


def add_statements(
    batch: IngestEnvelope,
    stamp: int,
    totals: Counter[CounterKey],
    execution_ms: dict[int, float],
    volume: float,
    rush: float,
) -> dict[int, int]:
    """Advance query counters and return the calls attributed to each statement."""
    calls = {}
    for i in range(1, UPDATE_ORDER + 1):
        calls[i] = int(volume * (210 - 19 * i if i < UPDATE_ORDER else 14) * (1 + rush))
        reads = int(calls[i] * (3 + (23 * rush if i == 1 else i / 3)))
        totals[i, "calls"] += calls[i]
        totals[i, "reads"] += reads
        mean_ms = 15 + 190 * rush if i == 1 else 2 + i / 2
        execution_ms[i] = execution_ms.get(i, 0.0) + calls[i] * mean_ms
        count = totals[i, "calls"]
        batch.statements.add(
            sampled_at_unix_micros=stamp,
            database=DB,
            username="shop",
            fingerprint=i,
            calls=count,
            total_exec_time_ms=execution_ms[i],
            rows=count * 2,
            shared_blks_read=totals[i, "reads"],
            shared_blks_hit=count * 75,
            blk_read_time_ms=totals[i, "reads"] * 0.31,
        )
    for fingerprint, _ in enumerate(LOOKUPS, UPDATE_ORDER + 2):
        totals[fingerprint, "calls"] += max(1, int(volume * 4))
        count = totals[fingerprint, "calls"]
        batch.statements.add(
            sampled_at_unix_micros=stamp,
            database=DB,
            username="shop",
            fingerprint=fingerprint,
            calls=count,
            total_exec_time_ms=count * 18,
            rows=count,
        )
    return calls


def count_index_scans(totals: Counter[CounterKey], calls: dict[int, int], rush: float) -> None:
    """Accumulate index scans from the workload's statement counts."""
    for _, name, _, _, _, driver, per_scan, cold in INDEXES:
        if driver:
            fingerprint, ratio = driver
            scanned = int(calls[fingerprint] * ratio)
            if name in ("orders_pkey", "orders_customer_id_idx"):
                cold += 0.17 * rush
            else:
                cold *= 1 + rush
            read = int(scanned * per_scan * cold)
            totals[name, "scan"] += scanned
            totals[name, "read"] += read
            totals[name, "hit"] += scanned * per_scan - read


def add_tables(
    batch: IngestEnvelope, stamp: int, minute: int, totals: Counter[CounterKey], rush: float
) -> None:
    """Derive table activity, index usage and storage from the same workload counters."""
    scans: Counter[CounterKey] = Counter()
    for table, name, *_ in INDEXES:
        if minute < 1422 and name == "orders_status_idx":
            continue
        scans[table] += totals[name, "scan"]
        scans[table, "read"] += totals[name, "read"]
        scans[table, "hit"] += totals[name, "hit"]
        batch.index_usage.add(
            sampled_at_unix_micros=stamp,
            database=DB,
            schema="public",
            relation=table,
            index_name=name,
            idx_scan=totals[name, "scan"],
            idx_tup_read=totals[name, "scan"] * 2,
            idx_tup_fetch=totals[name, "scan"],
            idx_blks_read=totals[name, "read"],
            idx_blks_hit=totals[name, "hit"],
        )
    database_size = 0
    for i, ((table, _), rows) in enumerate(zip(QUERIES, ROWS, strict=True), 1):
        count = totals[i, "calls"]
        live = rows + count // 9
        dead = int(live * (0.14 + 0.16 * rush if i == 1 else 0.012 * i))
        analyzed = (minute + 37 * i) % ANALYZE_EVERY[i - 1]
        batch.tables.add(
            sampled_at_unix_micros=stamp,
            database=DB,
            schema="public",
            relation=table,
            n_live_tup=live,
            n_dead_tup=dead,
            idx_scan=scans[table],
            n_tup_ins=count // 9,
            n_tup_upd=count // 6,
            seq_scan=count // 90,
            last_autovacuum_unix_micros=micros(stamp, -((minute % 300) + 25)),
            last_autoanalyze_unix_micros=micros(stamp, -analyzed),
            n_mod_since_analyze=int((50 + live / 10) * analyzed / ANALYZE_EVERY[i - 1]),
        )
        batch.table_io.add(
            sampled_at_unix_micros=stamp,
            database=DB,
            schema="public",
            relation=table,
            heap_blks_read=totals[i, "reads"],
            heap_blks_hit=count * 64,
            idx_blks_read=scans[table, "read"],
            idx_blks_hit=scans[table, "hit"],
        )
        heap = (live + dead) * (240 + i * 40)
        index_bytes = 0
        for _, name, _, unique, width, *_ in (ix for ix in INDEXES if ix[0] == table):
            if minute < 1422 and name == "orders_status_idx":
                continue
            size = live * width // 8192 * 8192
            index_bytes += size
            batch.index_sizes.add(
                sampled_at_unix_micros=stamp,
                database=DB,
                schema="public",
                relation=table,
                index_name=name,
                index_oid=INDEX_OIDS[name],
                size_bytes=size,
                is_primary=name.endswith("_pkey"),
                is_valid=True,
                is_unique=unique,
            )
        database_size += heap + index_bytes
        batch.relation_sizes.add(
            sampled_at_unix_micros=stamp,
            database=DB,
            schema="public",
            relation=table,
            total_bytes=heap + index_bytes,
            heap_bytes=heap,
            indexes_bytes=index_bytes,
        )
    batch.database_sizes.add(sampled_at_unix_micros=stamp, database=DB, size_bytes=database_size)


def add_database(
    batch: IngestEnvelope,
    stamp: int,
    minute: int,
    totals: Counter[CounterKey],
    calls: dict[int, int],
    rush: float,
    volume: float,
    connected: int,
) -> None:
    """Accumulate database totals and record the current number of connections."""
    statements = sum(calls.values())
    reads = sum(int(n * (3 + (23 * rush if i == 1 else i / 3))) for i, n in calls.items())
    hit_ratio = 0.989 - 0.035 * rush
    totals["commit"] += int(statements * 0.92)
    totals["rollback"] += int(statements * (0.003 + 0.009 * rush))
    totals["blks_read"] += reads
    totals["blks_hit"] += int(reads * hit_ratio / (1 - hit_ratio))
    totals["returned"] += statements * 38
    totals["fetched"] += statements * 2
    totals["inserted"] += calls[6] + calls[1] // 9
    totals["updated"] += calls[2] + calls[UPDATE_ORDER]
    totals["sessions"] += int(volume * 2)
    if minute % 30 == 0:
        totals["temp_files"] += 1
        totals["temp_bytes"] += 18 * 2**20
    batch.databases.add(
        sampled_at_unix_micros=stamp,
        database=DB,
        numbackends=connected,
        xact_commit=totals["commit"],
        xact_rollback=totals["rollback"],
        blks_read=totals["blks_read"],
        blks_hit=totals["blks_hit"],
        tup_returned=totals["returned"],
        tup_fetched=totals["fetched"],
        tup_inserted=totals["inserted"],
        tup_updated=totals["updated"],
        tup_deleted=totals["inserted"] // 40,
        temp_files=totals["temp_files"],
        temp_bytes=totals["temp_bytes"],
        blk_read_time_ms=totals["blks_read"] * 0.31,
        blk_write_time_ms=totals["blks_read"] * 0.04,
        sessions=totals["sessions"],
    )


def add_replication(
    batch: IngestEnvelope,
    stamp: int,
    minute: int,
    totals: Counter[CounterKey],
    volume: float,
    rush: float,
) -> None:
    """Calculate replica WAL positions relative to the simulated primary."""
    rate = (17 + 55 * rush) * 2**20 / 60
    totals["wal"] += int(volume * rate * 60)
    head = 0x3A_1C000000 + totals["wal"]
    swing = abs(math.sin(minute / 7))
    for name, address, sync, pid in REPLICAS:
        if sync == "sync":
            replay_ms = 1.2 + 0.8 * swing + 6 * rush
        else:
            replay_ms = 90 + 120 * swing + 8500 * rush
        write, flush, replay = (int(rate * replay_ms * share / 1000) for share in (0.3, 0.55, 1))
        batch.replication.add(
            sampled_at_unix_micros=stamp,
            pid=pid,
            usename="replicator",
            application_name=name,
            client_addr=address,
            state="streaming",
            sync_state=sync,
            write_lag_bytes=write,
            flush_lag_bytes=flush,
            replay_lag_bytes=replay,
            write_lag_ms=replay_ms * 0.3,
            flush_lag_ms=replay_ms * 0.55,
            replay_lag_ms=replay_ms,
            sent_lsn=lsn(head),
            write_lsn=lsn(head - write),
            flush_lsn=lsn(head - flush),
            replay_lsn=lsn(head - replay),
        )
        batch.replication_slots.add(
            sampled_at_unix_micros=stamp,
            slot_name=name,
            slot_type="physical",
            active=True,
            wal_status="reserved",
            retained_wal_bytes=flush,
            restart_lsn=lsn(head - flush),
        )
    segment = head // 2**24 - 1
    batch.archiver.sampled_at_unix_micros = stamp
    batch.archiver.archived_count = 52_310 + totals["wal"] // 2**24
    batch.archiver.last_archived_wal = f"00000001{segment // 256:08X}{segment % 256:08X}"
    batch.archiver.last_archived_time_unix_micros = stamp - int(head % 2**24 / rate * 1e6)


def add_locks(
    batch: IngestEnvelope, stamp: int, relation: str, waits: dict[int, tuple[str, int, float]]
) -> None:
    """Emit waiting and granted locks for the simulated blocking chain."""
    lock = batch.locks.add(sampled_at_unix_micros=stamp)
    holders = {blocker for _, blocker, _ in waits.values()} - waits.keys()
    target = {"database": DB, "schema": "public", "relation": relation}
    for pid in sorted({*waits, *holders}):
        kind, blocker, _ = waits.get(pid, ("", 0, 0))
        waiting = {"wait_event_type": "Lock", "wait_event": kind} if kind else {}
        lock.entries.add(
            pid=pid,
            locktype="relation",
            mode="RowExclusiveLock",
            granted=True,
            **target,
            **waiting,
        )
        if not kind:
            lock.entries.add(pid=pid, locktype="transactionid", mode="ExclusiveLock", granted=True)
            continue
        lock.entries.add(
            pid=pid,
            locktype="tuple",
            mode="ExclusiveLock",
            granted=kind == "transactionid",
            blocking_pids=[blocker] if kind == "tuple" else [],
            **target,
            **waiting,
        )
        if kind == "transactionid":
            lock.entries.add(
                pid=pid,
                locktype="transactionid",
                mode="ShareLock",
                granted=False,
                blocking_pids=[blocker],
                **waiting,
            )


def add_activity(batch: IngestEnvelope, stamp: int, minute: int, rush: float, xid: int) -> int:
    """Generate backend states and lock waits for this minute of the scenario."""
    wave = math.sin(minute / 3) + 0.6 * math.sin(minute / 1.7)
    active = int(10 + 3 * wave + rush * 14)
    io_waits = int(1 + rush * 6 + abs(wave))
    relation, waits = EPISODES.get(minute, ("orders", {}))
    if minute >= CHAIN_FROM:
        waits = {pid: wait for pid, wait in RUSH_CHAIN.items() if wait[2] <= minute}
    backends = batch.backend_activity.add(sampled_at_unix_micros=stamp)
    for i in range(active + 16):
        pid = 7200 + i
        backend = backends.backends.add(
            pid=pid,
            database=DB,
            username="shop",
            application_name="checkout-api" if i % 3 else "fulfillment",
            client_addr=f"10.0.3.{20 + i % 6}",
            backend_type="client backend",
            state="active" if i < active or pid in waits else "idle",
            fingerprint=i % len(QUERIES) + 1,
            backend_start_unix_micros=micros(stamp, -60 - i),
        )
        if backend.state == "idle":
            backend.state_change_unix_micros = micros(stamp, -(i % 7 + 1) / 60)
            backend.wait_event_type, backend.wait_event = "Client", "ClientRead"
            continue
        start = stamp - (i + 1) * 180_000
        if pid in waits:
            kind, blocker, began = waits[pid]
            start = micros(stamp, began - minute)
            backend.fingerprint = UPDATE_ORDER if relation == "orders" else 2
            backend.wait_event_type, backend.wait_event = "Lock", kind
            backend.blocking_pids.append(blocker)
            backend.backend_xmin = xid - int((minute - began) * 600)
        elif 0 < i <= io_waits:
            backend.wait_event_type, backend.wait_event = "IO", "DataFileRead"
        backend.query_start_unix_micros = start
        backend.xact_start_unix_micros = start
        backend.state_change_unix_micros = start
    holding = {blocker for _, blocker, _ in waits.values()}
    for n, pid in enumerate(FULFILLMENT_PIDS):
        backend = backends.backends.add(
            pid=pid,
            database=DB,
            username="shop",
            application_name="fulfillment",
            client_addr=f"10.0.4.{11 + n}",
            backend_type="client backend",
            state="idle",
            fingerprint=UPDATE_ORDER if n == 0 else 2,
            backend_start_unix_micros=micros(stamp, -310 - n),
            state_change_unix_micros=micros(stamp, -0.4),
            wait_event_type="Client",
            wait_event="ClientRead",
        )
        if pid in holding and minute >= CHAIN_FROM:
            backend.state = "idle in transaction"
            backend.xact_start_unix_micros = micros(stamp, CHAIN_FROM - minute)
            backend.query_start_unix_micros = backend.xact_start_unix_micros + 400_000
            backend.state_change_unix_micros = backend.xact_start_unix_micros + 650_000
            backend.backend_xid = backend.backend_xmin = xid - int((minute - CHAIN_FROM) * 600)
        elif pid in holding:
            backend.state = "active"
            backend.wait_event_type = backend.wait_event = ""
            backend.xact_start_unix_micros = micros(stamp, -0.08)
            backend.query_start_unix_micros = micros(stamp, -0.06)
            backend.state_change_unix_micros = backend.query_start_unix_micros
    for name, address, _, pid in REPLICAS:
        backends.backends.add(
            pid=pid,
            username="replicator",
            application_name=name,
            client_addr=address,
            backend_type="walsender",
            state="active",
            wait_event_type="Activity",
            wait_event="WalSenderMain",
            backend_start_unix_micros=micros(stamp, -9 * 1440 - minute),
        )

    states: Counter[str] = Counter()
    events: Counter[tuple[str, str]] = Counter()
    oldest = None
    for backend in backends.backends:
        if backend.backend_type != "client backend":
            continue
        states[backend.state] += 1
        if backend.state != "active":
            continue
        if backend.wait_event_type:
            events[backend.wait_event_type, backend.wait_event] += 1
        if oldest is None or backend.query_start_unix_micros < oldest.query_start_unix_micros:
            oldest = backend
    activity = batch.activity.add(
        sampled_at_unix_micros=stamp,
        backends_active=states["active"],
        backends_idle=states["idle"],
        backends_idle_in_transaction=states["idle in transaction"],
        backends_waiting=sum(events.values()),
    )
    for (kind, event), count in sorted(events.items()):
        activity.wait_events.add(wait_event_type=kind, wait_event=event, count=count)
    if oldest is not None:
        activity.longest_running.query_start_unix_micros = oldest.query_start_unix_micros
        activity.longest_running.xact_start_unix_micros = oldest.xact_start_unix_micros
        activity.longest_running.state = oldest.state
        activity.longest_running.database = DB
        activity.longest_running.username = oldest.username
        activity.longest_running.application_name = oldest.application_name
        activity.longest_running.fingerprint = oldest.fingerprint
        activity.longest_running.wait_event_type = oldest.wait_event_type
        activity.longest_running.wait_event = oldest.wait_event
    if waits:
        add_locks(batch, stamp, relation, waits)
    return sum(states.values())


def add_xmin(batch: IngestEnvelope, stamp: int, minute: int, totals: Counter[CounterKey]) -> None:
    """Model the transaction horizons that hold back vacuum during the scenario."""
    horizon = batch.xmin_horizon
    horizon.sampled_at_unix_micros = stamp
    drift = 90 * math.sin(minute / 37) + 60 * math.sin(minute / 11.3)
    horizon.replication_slot_xmin_age = int(300 + drift + 35 * math.sin(minute / 4.1))
    horizon.backend_xmin_age = int(20 + 25 * abs(math.sin(minute / 5)))
    if minute >= CHAIN_FROM:
        horizon.backend_xmin_age = totals["xid"] - totals["xid", "chain"]
    horizon.oldest_xmin_age = max(horizon.backend_xmin_age, horizon.replication_slot_xmin_age)
    if horizon.backend_xmin_age > horizon.replication_slot_xmin_age:
        horizon.oldest_xmin_source, horizon.oldest_xmin_holder = "backend", "pid=7340"
    else:
        horizon.oldest_xmin_source, horizon.oldest_xmin_holder = "replication_slot", "standby_west"


def populate(target: Target, end: datetime) -> None:
    """Replay the demo workload with finer samples near the end of the time range."""
    totals: Counter[CounterKey] = Counter({"xid": 812_440_000})
    execution_ms: dict[int, float] = {}
    statement_baselines: dict[tuple[int, str], float | int] = {}
    reset_minute = 1410
    previous = -1
    for minute in [*range(0, FINE_FROM, 5), *range(FINE_FROM, 1441)]:
        at = end - timedelta(minutes=1440 - minute)
        stamp = int(at.timestamp() * 1_000_000)
        batch = IngestEnvelope(protocol_version=9, scan_part_count=1)
        rush = max(0, min(1, (minute - 1420) / 5))
        volume = (minute - previous) * (
            1.1 + 0.22 * math.sin(minute / 5) + 0.15 * math.cos(minute / 17)
        )
        previous = minute
        calls = add_statements(batch, stamp, totals, execution_ms, volume, rush)
        if minute >= reset_minute:
            reset_at = micros(stamp, reset_minute - minute - 0.5)
            batch.statements_info.sampled_at_unix_micros = stamp
            batch.statements_info.stats_reset_unix_micros = reset_at
            for sample in batch.statements:
                sample.stats_reset_unix_micros = reset_at
                for field in (
                    "calls",
                    "total_exec_time_ms",
                    "rows",
                    "shared_blks_read",
                    "shared_blks_hit",
                    "blk_read_time_ms",
                ):
                    value = getattr(sample, field)
                    baseline = statement_baselines.setdefault((sample.fingerprint, field), value)
                    setattr(sample, field, value - baseline)
        demo_calls = (
            10_000 - 5 * (reset_minute - 1 - minute)
            if minute < reset_minute
            else 50 + 30 * (minute - reset_minute)
        )
        batch.statements.add(
            sampled_at_unix_micros=stamp,
            database=DB,
            username="shop",
            fingerprint=UPDATE_ORDER + 1,
            calls=demo_calls,
            total_exec_time_ms=demo_calls * 3,
            stats_reset_unix_micros=batch.statements_info.stats_reset_unix_micros,
        )
        totals["xid"] += calls[2] + calls[6] + calls[UPDATE_ORDER]
        if minute < CHAIN_FROM:
            totals["xid", "chain"] = totals["xid"]
        count_index_scans(totals, calls, rush)
        if minute % 10 == 0:
            add_tables(batch, stamp, minute, totals, rush)
        for j, (backend, context) in enumerate(
            (
                ("client backend", "normal"),
                ("autovacuum worker", "vacuum"),
                ("background worker", "bulkread"),
            ),
            1,
        ):
            totals[j, "io"] += int(volume * (5800 / j) * (1 + rush * (5 - j)))
            ops = totals[j, "io"]
            batch.io_stats.add(
                sampled_at_unix_micros=stamp,
                backend_type=backend,
                context=context,
                object="relation",
                reads=ops,
                hits=ops * 85,
                writes=ops // 3,
                read_time_ms=ops * 0.45,
                write_time_ms=ops * 0.14,
                fsyncs=ops // 70,
            )
        totals["buffers"] += int(volume * (900 + rush * 1300))
        buffers = totals["buffers"]
        batch.bgwriter.add(
            sampled_at_unix_micros=stamp,
            checkpoints_timed=minute // 5,
            checkpoints_req=minute // 42,
            buffers_checkpoint=buffers,
            buffers_clean=buffers // 3,
            buffers_backend=buffers // 8,
            buffers_alloc=buffers * 2,
        )
        connected = add_activity(batch, stamp, minute, rush, totals["xid"])
        add_database(batch, stamp, minute, totals, calls, rush, volume, connected)
        add_replication(batch, stamp, minute, totals, volume, rush)
        add_xmin(batch, stamp, minute, totals)
        if minute >= 1435 or 1390 <= minute <= 1398:
            start = 1435 if minute >= 1435 else 1390
            started = micros(stamp, start - minute - 1)
            progress = int((stamp - started) / 1_000_000)
            batch.vacuum_progress.add(
                sampled_at_unix_micros=stamp,
                backend_start_unix_micros=started,
                database=DB,
                schema="public",
                relation="orders",
                pid=9100 + start,
                phase="scanning heap",
                heap_blks_total=60_000,
                heap_blks_scanned=progress * 96,
                heap_blks_vacuumed=progress * 52,
                num_dead_tuples=progress * 76,
            )
        else:
            batch.empty_reads.add(
                source="vacuum_progress", database=DB, sampled_at_unix_micros=stamp
            )
        if minute in (1418, 1422, 1440):
            add_catalog(batch, stamp, baseline=minute == 1418)
        _persist_envelope(target.pk, batch, at)


class Command(BaseCommand):
    help = "Create or refresh the local Storefront demo and print its login."

    @override
    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--password-file", type=Path, help="Keep the login across local runs.")

    @transaction.atomic
    @override
    def handle(self, *args: object, **options: object) -> None:
        """Create or refresh the Storefront demo only when Django debug mode is active."""
        if not settings.DEBUG:
            raise CommandError("The demo requires development settings.")
        user, _ = User.objects.select_for_update().get_or_create(pk=USER_ID, email=EMAIL)
        password = os.environ.get("PGEYE_DEMO_PASSWORD")
        password_file = options["password_file"]
        if password_file is not None and not isinstance(password_file, Path):
            raise TypeError("password_file must be a path")
        saved = None
        if password_file:
            try:
                saved = password_file.read_text()
            except FileNotFoundError:
                pass
        password = password or saved or secrets.token_urlsafe(16)
        if not user.check_password(password):
            user.set_password(password)
            user.save(update_fields=["password"])
        EmailAddress.objects.update_or_create(
            user=user, email=EMAIL, defaults={"verified": True, "primary": True}
        )
        org, _ = Organization.objects.get_or_create(
            pk=ORG_ID,
            slug="pgeye-storefront-demo",
            defaults={"name": "Storefront", "created_by": user, "plan_id": "team"},
        )
        Membership.objects.update_or_create(user=user, organization=org, defaults={"role": "owner"})
        Organization.objects.select_for_update().get(pk=org.pk)
        lock_evaluation(TARGET_ID, wait=True)
        Target.objects.filter(pk=TARGET_ID, organization=org).delete()
        end = timezone.now().replace(microsecond=0)
        target = Target.objects.create(
            pk=TARGET_ID,
            name="storefront-primary",
            organization=org,
            created_by=user,
            created_at=end - timedelta(days=1),
            last_seen_at=end,
            status=Target.Status.ACTIVE,
            ingest_token_hash=generate_ingest_token()[1],
        )
        populate(target, end)
        target.refresh_from_db()
        evaluate_target(target, now=end, notify=False)
        if not Finding.objects.filter(
            target=target, rule_key="storage.sequence_exhaustion", status=Finding.Status.OPEN
        ).exists():
            raise CommandError(
                "Storefront demo is missing the expected sequence exhaustion finding."
            )
        if password_file and saved != password:
            password_file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", dir=password_file.parent, delete=False) as tmp:
                tmp.write(password)
            os.replace(tmp.name, password_file)
        transaction.on_commit(
            lambda: self.stdout.write(
                f"Sign in to the Storefront demo as {EMAIL}\nPassword: {password}\n"
                "If you are signed in to another account, open the link in a private window.\n"
                f"http://localhost:5173/app/t/{target.pk}/queries"
            )
        )
