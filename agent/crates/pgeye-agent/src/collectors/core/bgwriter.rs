use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct BgwriterCollector;

#[async_trait]
impl Collector for BgwriterCollector {
    fn name(&self) -> &'static str {
        "bgwriter"
    }
    fn scope(&self) -> Scope {
        Scope::Cluster
    }
    fn cadence(&self) -> Cadence {
        Cadence::Metrics
    }

    /// Read checkpointer counters from their separate view on PostgreSQL 17 and later.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let source_epoch = ctx.querier.source_epoch().await?;
        let sample = if ctx.caps.pg_at_least(17, 0) {
            let cp = ctx
                .querier
                .query_one(
                    "SELECT num_timed::int8, num_requested::int8,
                            write_time::float8, sync_time::float8, buffers_written::int8,
                            COALESCE(EXTRACT(EPOCH FROM stats_reset) * 1e6, 0)::int8
                     FROM pg_stat_checkpointer",
                    &[],
                )
                .await?;
            let bg = ctx
                .querier
                .query_one(
                    "SELECT buffers_clean::int8, maxwritten_clean::int8, buffers_alloc::int8
                     FROM pg_stat_bgwriter",
                    &[],
                )
                .await?;
            proto::BgwriterSample {
                source_epoch,
                sampled_at_unix_micros: ctx.sampled_micros(),
                stats_reset_unix_micros: cp.get(5),
                checkpoints_timed: cp.get::<_, i64>(0).max(0) as u64,
                checkpoints_req: cp.get::<_, i64>(1).max(0) as u64,
                checkpoint_write_time_ms: cp.get(2),
                checkpoint_sync_time_ms: cp.get(3),
                buffers_checkpoint: cp.get::<_, i64>(4).max(0) as u64,
                buffers_clean: bg.get::<_, i64>(0).max(0) as u64,
                maxwritten_clean: bg.get::<_, i64>(1).max(0) as u64,
                buffers_backend: 0,
                buffers_backend_fsync: 0,
                buffers_alloc: bg.get::<_, i64>(2).max(0) as u64,
            }
        } else {
            let row = ctx
                .querier
                .query_one(
                    "SELECT checkpoints_timed::int8, checkpoints_req::int8,
                            checkpoint_write_time::float8, checkpoint_sync_time::float8,
                            buffers_checkpoint::int8, buffers_clean::int8,
                            maxwritten_clean::int8, buffers_backend::int8,
                            buffers_backend_fsync::int8, buffers_alloc::int8,
                            COALESCE(EXTRACT(EPOCH FROM stats_reset) * 1e6, 0)::int8
                     FROM pg_stat_bgwriter",
                    &[],
                )
                .await?;
            proto::BgwriterSample {
                source_epoch,
                sampled_at_unix_micros: ctx.sampled_micros(),
                stats_reset_unix_micros: row.get(10),
                checkpoints_timed: row.get::<_, i64>(0).max(0) as u64,
                checkpoints_req: row.get::<_, i64>(1).max(0) as u64,
                checkpoint_write_time_ms: row.get(2),
                checkpoint_sync_time_ms: row.get(3),
                buffers_checkpoint: row.get::<_, i64>(4).max(0) as u64,
                buffers_clean: row.get::<_, i64>(5).max(0) as u64,
                maxwritten_clean: row.get::<_, i64>(6).max(0) as u64,
                buffers_backend: row.get::<_, i64>(7).max(0) as u64,
                buffers_backend_fsync: row.get::<_, i64>(8).max(0) as u64,
                buffers_alloc: row.get::<_, i64>(9).max(0) as u64,
            }
        };

        ctx.envelope.bgwriter.push(sample);
        Ok(1)
    }
}
