use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct SequencesCollector;

#[async_trait]
impl Collector for SequencesCollector {
    fn name(&self) -> &'static str {
        "sequences"
    }
    fn scope(&self) -> Scope {
        Scope::PerDatabase
    }
    fn cadence(&self) -> Cadence {
        Cadence::Full
    }

    /// Sample noncycling sequences in order of proximity to exhaustion.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let dbname = ctx.database.unwrap_or("").to_string();
        let rows = ctx
            .querier
            .query(include_str!("sequences.sql"), &[])
            .await?;
        if rows.is_empty() {
            ctx.record_empty_read("sequences");
        }
        let n = rows.len();
        let ts = ctx.sampled_micros();
        for row in rows {
            ctx.envelope.sequences.push(proto::SequenceSample {
                sampled_at_unix_micros: ts,
                database: dbname.clone(),
                schema: row.get(0),
                sequence: row.get(1),
                last_value: row.get(2),
                max_value: row.get(3),
                start_value: Some(row.get(4)),
                increment_by: Some(row.get(5)),
                min_value: Some(row.get(6)),
                position_known: Some(row.get(7)),
                owned_column_type: row.get(8),
                scan_size: Some(row.get(9)),
            });
        }
        Ok(n)
    }
}
