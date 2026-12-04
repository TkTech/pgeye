use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct TableIoCollector;

#[async_trait]
impl Collector for TableIoCollector {
    fn name(&self) -> &'static str {
        "table_io"
    }
    fn scope(&self) -> Scope {
        Scope::PerDatabase
    }
    fn cadence(&self) -> Cadence {
        Cadence::Full
    }

    /// Record cumulative heap and index I/O counters for each monitored relation.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let dbname = ctx.database.unwrap_or("").to_string();
        let rows = ctx
            .querier
            .query(
                &format!(
                    "WITH RECURSIVE ancestors AS (
                    SELECT inhrelid AS leaf, inhparent AS ancestor, 1 AS depth
                    FROM pg_inherits
                  UNION ALL
                    SELECT a.leaf, i.inhparent, a.depth + 1
                    FROM ancestors a
                    JOIN pg_inherits i ON i.inhrelid = a.ancestor
                 ),
                 topmost AS (
                    SELECT DISTINCT ON (leaf) leaf, ancestor
                    FROM ancestors
                    ORDER BY leaf, depth DESC
                 )
                 SELECT s.schemaname::text, s.relname::text,
                        COALESCE(s.heap_blks_read, 0)::int8,
                        COALESCE(s.heap_blks_hit, 0)::int8,
                        COALESCE(s.idx_blks_read, 0)::int8,
                        COALESCE(s.idx_blks_hit, 0)::int8,
                        COALESCE(s.toast_blks_read, 0)::int8,
                        COALESCE(s.toast_blks_hit, 0)::int8,
                        COALESCE(s.tidx_blks_read, 0)::int8,
                        COALESCE(s.tidx_blks_hit, 0)::int8,
                        COALESCE(pn.nspname, '')::text AS parent_schema,
                        COALESCE(pc.relname, '')::text AS parent_relation
                 FROM pg_statio_user_tables s
                 LEFT JOIN topmost t ON t.leaf = s.relid
                 LEFT JOIN pg_class pc ON pc.oid = t.ancestor
                 LEFT JOIN pg_namespace pn ON pn.oid = pc.relnamespace
                 WHERE NOT starts_with(s.schemaname, 'pg_temp_') AND {excl}",
                    excl = super::tsdb_internal_exclusion("s.schemaname", "s.relname"),
                ),
                &[],
            )
            .await?;

        let source_epoch = ctx.querier.source_epoch().await?;
        let sampled = ctx.sampled_micros();
        let mut emitted = 0usize;
        for row in rows {
            let schema: String = row.get(0);
            let relation: String = row.get(1);
            let parent_schema: String = row.get(10);
            let parent_relation: String = row.get(11);
            ctx.envelope.table_io.push(proto::TableIoSample {
                sampled_at_unix_micros: sampled,
                source_epoch,
                database: dbname.clone(),
                schema,
                relation,
                parent_schema,
                parent_relation,
                heap_blks_read: row.get::<_, i64>(2).max(0) as u64,
                heap_blks_hit: row.get::<_, i64>(3).max(0) as u64,
                idx_blks_read: row.get::<_, i64>(4).max(0) as u64,
                idx_blks_hit: row.get::<_, i64>(5).max(0) as u64,
                toast_blks_read: row.get::<_, i64>(6).max(0) as u64,
                toast_blks_hit: row.get::<_, i64>(7).max(0) as u64,
                tidx_blks_read: row.get::<_, i64>(8).max(0) as u64,
                tidx_blks_hit: row.get::<_, i64>(9).max(0) as u64,
            });
            emitted += 1;
        }
        Ok(emitted)
    }
}
