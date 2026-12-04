use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct ExtensionsCollector;

#[async_trait]
impl Collector for ExtensionsCollector {
    fn name(&self) -> &'static str {
        "extensions"
    }
    fn scope(&self) -> Scope {
        Scope::PerDatabase
    }
    fn cadence(&self) -> Cadence {
        Cadence::Full
    }

    /// Record the extensions and versions installed in the current database.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let dbname = ctx.database.unwrap_or("").to_string();
        let rows = ctx
            .querier
            .query(
                "SELECT e.extname::text,
                        n.nspname::text,
                        e.extversion::text,
                        COALESCE(obj_description(e.oid, 'pg_extension'), '')::text
                 FROM pg_extension e
                 JOIN pg_namespace n ON n.oid = e.extnamespace
                 ORDER BY e.extname",
                &[],
            )
            .await?;
        let n = rows.len();
        for r in rows {
            ctx.envelope.extensions.push(proto::ExtensionRow {
                database: dbname.clone(),
                name: r.get(0),
                schema: r.get(1),
                version: r.get(2),
                description: r.get(3),
            });
        }
        Ok(n)
    }
}
