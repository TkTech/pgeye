use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct LogicalDecodingCollector;

#[async_trait]
impl Collector for LogicalDecodingCollector {
    fn name(&self) -> &'static str {
        "logical_decoding"
    }
    fn scope(&self) -> Scope {
        Scope::Cluster
    }
    fn cadence(&self) -> Cadence {
        Cadence::Metrics
    }

    /// Record cumulative spill and stream counters for each logical replication slot.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let source_epoch = ctx.querier.source_epoch().await?;
        if !ctx.caps.pg_at_least(14, 0) {
            return Ok(0);
        }
        let rows = ctx
            .querier
            .query(
                "SELECT slot_name::text,
                        COALESCE(spill_txns, 0)::int8,
                        COALESCE(spill_count, 0)::int8,
                        COALESCE(spill_bytes, 0)::int8,
                        COALESCE(stream_txns, 0)::int8,
                        COALESCE(stream_count, 0)::int8,
                        COALESCE(stream_bytes, 0)::int8,
                        COALESCE(total_txns, 0)::int8,
                        COALESCE(total_bytes, 0)::int8,
                        COALESCE(EXTRACT(EPOCH FROM stats_reset) * 1000000, 0)::int8
                 FROM pg_stat_replication_slots",
                &[],
            )
            .await?;
        let ts = ctx.sampled_micros();
        if rows.is_empty() {
            ctx.record_empty_read("logical_decoding");
        }
        let n = rows.len();
        for r in rows {
            ctx.envelope
                .logical_decoding
                .push(proto::LogicalDecodingSample {
                    source_epoch,
                    sampled_at_unix_micros: ts,
                    slot_name: r.get(0),
                    spill_txns: r.get(1),
                    spill_count: r.get(2),
                    spill_bytes: r.get(3),
                    stream_txns: r.get(4),
                    stream_count: r.get(5),
                    stream_bytes: r.get(6),
                    total_txns: r.get(7),
                    total_bytes: r.get(8),
                    stats_reset_unix_micros: r.get(9),
                });
        }
        Ok(n)
    }
}
