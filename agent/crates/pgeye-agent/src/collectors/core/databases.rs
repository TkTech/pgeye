use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct DatabasesCollector;

#[async_trait]
impl Collector for DatabasesCollector {
    fn name(&self) -> &'static str {
        "databases"
    }
    fn scope(&self) -> Scope {
        Scope::Cluster
    }
    fn cadence(&self) -> Cadence {
        Cadence::Metrics
    }

    /// Record cumulative database counters with their reset times.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let source_epoch = ctx.querier.source_epoch().await?;
        let session_cols = if ctx.caps.pg_at_least(14, 0) {
            "COALESCE(sessions, 0)::int8,
             COALESCE(sessions_abandoned, 0)::int8,
             COALESCE(sessions_fatal, 0)::int8,
             COALESCE(sessions_killed, 0)::int8"
        } else {
            "0::int8, 0::int8, 0::int8, 0::int8"
        };
        let sql = format!(
            "SELECT COALESCE(datname, ''),
                        COALESCE(numbackends, 0),
                        COALESCE(xact_commit, 0)::int8,
                        COALESCE(xact_rollback, 0)::int8,
                        COALESCE(blks_read, 0)::int8,
                        COALESCE(blks_hit, 0)::int8,
                        COALESCE(tup_returned, 0)::int8,
                        COALESCE(tup_fetched, 0)::int8,
                        COALESCE(tup_inserted, 0)::int8,
                        COALESCE(tup_updated, 0)::int8,
                        COALESCE(tup_deleted, 0)::int8,
                        COALESCE(conflicts, 0)::int8,
                        COALESCE(temp_files, 0)::int8,
                        COALESCE(temp_bytes, 0)::int8,
                        COALESCE(deadlocks, 0)::int8,
                        COALESCE(blk_read_time, 0)::float8,
                        COALESCE(blk_write_time, 0)::float8,
                        COALESCE(EXTRACT(EPOCH FROM stats_reset) * 1e6, 0)::int8,
                        {session_cols}
                 FROM pg_stat_database
                 WHERE datname IS NOT NULL"
        );
        let rows = ctx.querier.query(&sql, &[]).await?;

        let sampled = ctx.sampled_micros();
        let mut emitted = 0usize;
        for row in rows {
            let database: String = row.get(0);
            let numbackends: i32 = row.get(1);
            ctx.envelope.databases.push(proto::DatabaseSample {
                source_epoch,
                sampled_at_unix_micros: sampled,
                stats_reset_unix_micros: row.get(17),
                database,
                numbackends: numbackends.max(0) as u32,
                xact_commit: row.get::<_, i64>(2).max(0) as u64,
                xact_rollback: row.get::<_, i64>(3).max(0) as u64,
                blks_read: row.get::<_, i64>(4).max(0) as u64,
                blks_hit: row.get::<_, i64>(5).max(0) as u64,
                tup_returned: row.get::<_, i64>(6).max(0) as u64,
                tup_fetched: row.get::<_, i64>(7).max(0) as u64,
                tup_inserted: row.get::<_, i64>(8).max(0) as u64,
                tup_updated: row.get::<_, i64>(9).max(0) as u64,
                tup_deleted: row.get::<_, i64>(10).max(0) as u64,
                conflicts: row.get::<_, i64>(11).max(0) as u64,
                temp_files: row.get::<_, i64>(12).max(0) as u64,
                temp_bytes: row.get::<_, i64>(13).max(0) as u64,
                deadlocks: row.get::<_, i64>(14).max(0) as u64,
                blk_read_time_ms: row.get(15),
                blk_write_time_ms: row.get(16),
                sessions: row.get::<_, i64>(18).max(0) as u64,
                sessions_abandoned: row.get::<_, i64>(19).max(0) as u64,
                sessions_fatal: row.get::<_, i64>(20).max(0) as u64,
                sessions_killed: row.get::<_, i64>(21).max(0) as u64,
            });
            emitted += 1;
        }
        Ok(emitted)
    }
}
