use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct ArchiverCollector;

#[async_trait]
impl Collector for ArchiverCollector {
    fn name(&self) -> &'static str {
        "archiver"
    }
    fn scope(&self) -> Scope {
        Scope::Cluster
    }
    fn cadence(&self) -> Cadence {
        Cadence::Metrics
    }

    /// Record the last successful and failed archive attempts with their cumulative counts.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let row_opt = ctx
            .querier
            .query_opt(
                "SELECT archived_count::int8,
                        failed_count::int8,
                        COALESCE(last_archived_wal, '')::text,
                        COALESCE(EXTRACT(EPOCH FROM last_archived_time) * 1e6, 0)::int8,
                        COALESCE(last_failed_wal, '')::text,
                        COALESCE(EXTRACT(EPOCH FROM last_failed_time) * 1e6, 0)::int8,
                        COALESCE(EXTRACT(EPOCH FROM stats_reset) * 1e6, 0)::int8
                 FROM pg_stat_archiver",
                &[],
            )
            .await?;
        let Some(r) = row_opt else { return Ok(0) };
        ctx.envelope.archiver = Some(proto::ArchiverSample {
            source_epoch: ctx.querier.source_epoch().await?,
            sampled_at_unix_micros: ctx.sampled_micros(),
            archived_count: r.get(0),
            failed_count: r.get(1),
            last_archived_wal: r.get(2),
            last_archived_time_unix_micros: r.get(3),
            last_failed_wal: r.get(4),
            last_failed_time_unix_micros: r.get(5),
            stats_reset_unix_micros: r.get(6),
        });
        Ok(1)
    }
}
