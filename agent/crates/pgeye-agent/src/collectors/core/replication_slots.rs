use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct ReplicationSlotsCollector;

#[async_trait]
impl Collector for ReplicationSlotsCollector {
    fn name(&self) -> &'static str {
        "replication_slots"
    }
    fn scope(&self) -> Scope {
        Scope::Cluster
    }
    fn cadence(&self) -> Cadence {
        Cadence::Metrics
    }

    /// Record slot state and estimate the WAL each slot retains.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        // wal_status / safe_wal_size are PG13+, conflicting is PG16+ (logical
        // slot on standby invalidated by recovery conflict), failover is
        // PG17+ (slot replicated to synchronized_standby_slots). Each gate
        // emits a literal default for older versions so the column order
        // stays stable across PG releases.
        let pg13 = ctx.caps.pg_at_least(13, 0);
        let pg16 = ctx.caps.pg_at_least(16, 0);
        let pg17 = ctx.caps.pg_at_least(17, 0);
        let wal_status_col = if pg13 {
            ", COALESCE(wal_status::text, '') AS wal_status, \
               safe_wal_size::int8 AS safe_wal_size"
        } else {
            ", ''::text AS wal_status, NULL::int8 AS safe_wal_size"
        };
        let conflicting_col = if pg16 {
            ", COALESCE(conflicting, false) AS conflicting"
        } else {
            ", false AS conflicting"
        };
        let failover_col = if pg17 {
            ", COALESCE(failover, false) AS failover"
        } else {
            ", false AS failover"
        };
        let reason = if pg17 {
            "invalidation_reason::text"
        } else {
            "NULL::text"
        };
        let sql = format!(
            "SELECT slot_name::text,
                    slot_type::text,
                    COALESCE(database, '')::text,
                    COALESCE(active, false),
                    COALESCE(restart_lsn::text, '')::text,
                    COALESCE(confirmed_flush_lsn::text, '')::text,
                    COALESCE(pg_wal_lsn_diff(
                        CASE WHEN pg_is_in_recovery()
                             THEN pg_last_wal_replay_lsn()
                             ELSE pg_current_wal_flush_lsn() END,
                        restart_lsn), 0)::int8
                        AS retained_wal_bytes
                    {wal_status_col}
                    {conflicting_col}
                    {failover_col}, {reason}
             FROM pg_replication_slots"
        );
        let rows = ctx.querier.query(&sql, &[]).await?;
        let ts = ctx.sampled_micros();
        if rows.is_empty() {
            ctx.record_empty_read("replication_slots");
        }
        let n = rows.len();
        for r in rows {
            ctx.envelope
                .replication_slots
                .push(proto::ReplicationSlotSample {
                    sampled_at_unix_micros: ts,
                    slot_name: r.get(0),
                    slot_type: r.get(1),
                    database: r.get(2),
                    active: r.get(3),
                    restart_lsn: r.get(4),
                    confirmed_flush_lsn: r.get(5),
                    retained_wal_bytes: r.get(6),
                    wal_status: r.get(7),
                    safe_wal_size_bytes: r.get(8),
                    conflicting: r.get(9),
                    failover: r.get(10),
                    invalidation_reason: r.get::<_, Option<String>>(11).unwrap_or_default(),
                });
        }
        Ok(n)
    }
}
