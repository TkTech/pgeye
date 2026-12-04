use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct DatabaseSizesCollector;

#[async_trait]
impl Collector for DatabaseSizesCollector {
    fn name(&self) -> &'static str {
        "database_sizes"
    }
    fn scope(&self) -> Scope {
        Scope::PerDatabase
    }
    fn cadence(&self) -> Cadence {
        Cadence::Full
    }

    /// Measure the current database through its own connection.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let database = ctx.database.unwrap_or("").to_string();
        let row = ctx
            .querier
            .query_one("SELECT pg_database_size(current_database())::int8", &[])
            .await?;
        ctx.envelope
            .database_sizes
            .push(proto::DatabaseSizeSnapshot {
                sampled_at_unix_micros: ctx.sampled_micros(),
                database,
                size_bytes: row.get::<_, i64>(0).max(0) as u64,
            });
        Ok(1)
    }
}
