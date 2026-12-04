use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct ContinuousAggregateCollector;

#[async_trait]
impl Collector for ContinuousAggregateCollector {
    fn name(&self) -> &'static str {
        "ts_caggs"
    }
    fn scope(&self) -> Scope {
        Scope::PerDatabase
    }
    fn cadence(&self) -> Cadence {
        Cadence::Full
    }

    fn enabled_for(&self, caps: &crate::capabilities::Capabilities) -> bool {
        caps.has("timescaledb")
    }

    /// Record continuous aggregates in the current database.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let installed = ctx
            .querier
            .query_one(
                "SELECT to_regclass('timescaledb_information.continuous_aggregates') IS NOT NULL",
                &[],
            )
            .await?
            .get::<_, bool>(0);
        if !installed {
            return Ok(0);
        }

        let dbname = ctx.database.unwrap_or("").to_string();
        let rows = ctx
            .querier
            .query(
                "SELECT view_schema::text, view_name::text,
                        COALESCE(materialization_hypertable_schema::text, ''),
                        COALESCE(materialization_hypertable_name::text, ''),
                        COALESCE(materialized_only, false),
                        COALESCE(compression_enabled, false)
                 FROM timescaledb_information.continuous_aggregates",
                &[],
            )
            .await?;

        let ts = ctx.sampled_micros();
        if rows.is_empty() {
            ctx.record_empty_read("continuous_aggregates");
        }
        let n = rows.len();
        for r in rows {
            ctx.envelope
                .continuous_aggregates
                .push(proto::ContinuousAggregateSnapshot {
                    sampled_at_unix_micros: ts,
                    database: dbname.clone(),
                    view_schema: r.get(0),
                    view_name: r.get(1),
                    materialization_hypertable_schema: r.get(2),
                    materialization_hypertable_name: r.get(3),
                    materialized_only: r.get(4),
                    finalized: true,
                    compression_enabled: r.get(5),
                    refresh_lag_micros: 0,
                });
        }
        Ok(n)
    }
}
