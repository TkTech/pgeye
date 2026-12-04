use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct VacuumProgressCollector;

#[async_trait]
impl Collector for VacuumProgressCollector {
    fn name(&self) -> &'static str {
        "vacuum_progress"
    }
    fn scope(&self) -> Scope {
        Scope::VacuumingDatabase
    }
    fn cadence(&self) -> Cadence {
        Cadence::Activity
    }

    /// Record active vacuums using the progress columns available on this server.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let (max_expr, num_col) = if ctx.caps.pg_at_least(17, 0) {
            ("0::int8", "num_dead_item_ids")
        } else {
            ("COALESCE(v.max_dead_tuples, 0)::int8", "num_dead_tuples")
        };
        let sql = format!(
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
             SELECT v.pid::int4,
                    COALESCE(d.datname, '')::text,
                    COALESCE(n.nspname, '')::text,
                    COALESCE(c.relname, '')::text,
                    COALESCE(v.phase, '')::text,
                    COALESCE(v.heap_blks_total, 0)::int8,
                    COALESCE(v.heap_blks_scanned, 0)::int8,
                    COALESCE(v.heap_blks_vacuumed, 0)::int8,
                    COALESCE(v.index_vacuum_count, 0)::int8,
                    {max_expr},
                    COALESCE(v.{num_col}, 0)::int8,
                    COALESCE(pn.nspname, '')::text AS parent_schema,
                    COALESCE(pc.relname, '')::text AS parent_relation,
                    COALESCE(
                        (extract(epoch FROM a.backend_start) * 1000000)::int8,
                        0
                    ) AS backend_start_micros,
                    COALESCE((extract(epoch FROM a.query_start)*1000000)::int8, 0)
             FROM pg_stat_progress_vacuum v
             LEFT JOIN pg_stat_activity a ON a.pid = v.pid
             LEFT JOIN pg_database d ON d.oid = v.datid
             LEFT JOIN pg_class c ON c.oid = v.relid
             LEFT JOIN pg_namespace n ON n.oid = c.relnamespace
             LEFT JOIN topmost t ON t.leaf = v.relid
             LEFT JOIN pg_class pc ON pc.oid = t.ancestor
             LEFT JOIN pg_namespace pn ON pn.oid = pc.relnamespace
             WHERE v.datid = (SELECT oid FROM pg_database WHERE datname = current_database())"
        );
        let rows = ctx.querier.query(&sql, &[]).await?;
        if rows.is_empty() {
            ctx.record_empty_read("vacuum_progress");
        }
        let n = rows.len();
        let ts = ctx.sampled_micros();
        for r in rows {
            ctx.envelope
                .vacuum_progress
                .push(proto::VacuumProgressSample {
                    sampled_at_unix_micros: ts,
                    pid: r.get(0),
                    query_start_unix_micros: r.get(14),
                    database: r.get(1),
                    schema: r.get(2),
                    relation: r.get(3),
                    phase: r.get(4),
                    heap_blks_total: r.get::<_, i64>(5).max(0) as u64,
                    heap_blks_scanned: r.get::<_, i64>(6).max(0) as u64,
                    heap_blks_vacuumed: r.get::<_, i64>(7).max(0) as u64,
                    index_vacuum_count: r.get::<_, i64>(8).max(0) as u64,
                    max_dead_tuples: r.get::<_, i64>(9).max(0) as u64,
                    num_dead_tuples: r.get::<_, i64>(10).max(0) as u64,
                    parent_schema: r.get(11),
                    parent_relation: r.get(12),
                    backend_start_unix_micros: r.get::<_, i64>(13).max(0),
                });
        }
        Ok(n)
    }
}
