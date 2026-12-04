use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct IoStatsCollector;

#[async_trait]
impl Collector for IoStatsCollector {
    fn name(&self) -> &'static str {
        "io_stats"
    }
    fn scope(&self) -> Scope {
        Scope::Cluster
    }
    fn cadence(&self) -> Cadence {
        Cadence::Metrics
    }

    fn enabled_for(&self, caps: &crate::capabilities::Capabilities) -> bool {
        caps.pg_at_least(16, 0)
    }

    /// Record I/O counters for each backend type, object and context.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let rows = ctx
            .querier
            .query(
                "SELECT backend_type::text, object::text, context::text,
                        COALESCE(reads, 0)::int8,
                        COALESCE(writes, 0)::int8,
                        COALESCE(writebacks, 0)::int8,
                        COALESCE(extends, 0)::int8,
                        COALESCE(hits, 0)::int8,
                        COALESCE(evictions, 0)::int8,
                        COALESCE(reuses, 0)::int8,
                        COALESCE(fsyncs, 0)::int8,
                        COALESCE(read_time, 0)::float8,
                        COALESCE(write_time, 0)::float8,
                        COALESCE(writeback_time, 0)::float8,
                        COALESCE(extend_time, 0)::float8,
                        COALESCE(fsync_time, 0)::float8
                 FROM pg_stat_io",
                &[],
            )
            .await?;

        let source_epoch = ctx.querier.source_epoch().await?;
        let sampled = ctx.sampled_micros();
        let mut emitted = 0usize;
        for row in rows {
            ctx.envelope.io_stats.push(proto::IoSample {
                sampled_at_unix_micros: sampled,
                source_epoch,
                backend_type: row.get(0),
                object: row.get(1),
                context: row.get(2),
                reads: row.get::<_, i64>(3).max(0) as u64,
                writes: row.get::<_, i64>(4).max(0) as u64,
                writebacks: row.get::<_, i64>(5).max(0) as u64,
                extends: row.get::<_, i64>(6).max(0) as u64,
                hits: row.get::<_, i64>(7).max(0) as u64,
                evictions: row.get::<_, i64>(8).max(0) as u64,
                reuses: row.get::<_, i64>(9).max(0) as u64,
                fsyncs: row.get::<_, i64>(10).max(0) as u64,
                read_time_ms: row.get(11),
                write_time_ms: row.get(12),
                writeback_time_ms: row.get(13),
                extend_time_ms: row.get(14),
                fsync_time_ms: row.get(15),
            });
            emitted += 1;
        }
        Ok(emitted)
    }
}
