use anyhow::Result;
use async_trait::async_trait;
use tokio_postgres::Row;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct TablesCollector;

#[async_trait]
impl Collector for TablesCollector {
    fn name(&self) -> &'static str {
        "tables"
    }
    fn scope(&self) -> Scope {
        Scope::PerDatabase
    }
    fn cadence(&self) -> Cadence {
        Cadence::Full
    }

    /// Record cumulative table activity and maintenance counters for each relation.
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
                 SELECT s.schemaname::text,
                        s.relname::text,
                        COALESCE(s.seq_scan, 0)::int8,
                        COALESCE(s.seq_tup_read, 0)::int8,
                        COALESCE(s.idx_scan, 0)::int8,
                        COALESCE(s.idx_tup_fetch, 0)::int8,
                        COALESCE(s.n_tup_ins, 0)::int8,
                        COALESCE(s.n_tup_upd, 0)::int8,
                        COALESCE(s.n_tup_del, 0)::int8,
                        COALESCE(s.n_tup_hot_upd, 0)::int8,
                        COALESCE(s.n_live_tup, 0)::int8,
                        COALESCE(s.n_dead_tup, 0)::int8,
                        EXTRACT(EPOCH FROM s.last_vacuum)::float8,
                        EXTRACT(EPOCH FROM s.last_autovacuum)::float8,
                        EXTRACT(EPOCH FROM s.last_analyze)::float8,
                        EXTRACT(EPOCH FROM s.last_autoanalyze)::float8,
                        COALESCE(s.vacuum_count, 0)::int8,
                        COALESCE(s.autovacuum_count, 0)::int8,
                        COALESCE(s.analyze_count, 0)::int8,
                        COALESCE(s.autoanalyze_count, 0)::int8,
                        COALESCE(s.n_mod_since_analyze, 0)::int8,
                        COALESCE(pn.nspname, '')::text AS parent_schema,
                        COALESCE(pc.relname, '')::text AS parent_relation,
                        CASE WHEN c.relfrozenxid <> 0 THEN age(c.relfrozenxid) ELSE 0 END
                 FROM pg_stat_user_tables s
                 JOIN pg_class c ON c.oid = s.relid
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
        if rows.is_empty() {
            ctx.record_empty_read("tables");
        }
        for row in rows {
            let schema: String = row.get(0);
            let relation: String = row.get(1);
            let parent_schema: String = row.get(21);
            let parent_relation: String = row.get(22);
            ctx.envelope.tables.push(proto::TableSample {
                sampled_at_unix_micros: sampled,
                source_epoch,
                database: dbname.clone(),
                schema,
                relation,
                parent_schema,
                parent_relation,
                frozen_xid_age: Some(row.get::<_, i32>(23).max(0) as u32),
                seq_scan: row.get::<_, i64>(2).max(0) as u64,
                seq_tup_read: row.get::<_, i64>(3).max(0) as u64,
                idx_scan: row.get::<_, i64>(4).max(0) as u64,
                idx_tup_fetch: row.get::<_, i64>(5).max(0) as u64,
                n_tup_ins: row.get::<_, i64>(6).max(0) as u64,
                n_tup_upd: row.get::<_, i64>(7).max(0) as u64,
                n_tup_del: row.get::<_, i64>(8).max(0) as u64,
                n_tup_hot_upd: row.get::<_, i64>(9).max(0) as u64,
                n_live_tup: row.get::<_, i64>(10).max(0) as u64,
                n_dead_tup: row.get::<_, i64>(11).max(0) as u64,
                last_vacuum_unix_micros: epoch_to_micros(&row, 12),
                last_autovacuum_unix_micros: epoch_to_micros(&row, 13),
                last_analyze_unix_micros: epoch_to_micros(&row, 14),
                last_autoanalyze_unix_micros: epoch_to_micros(&row, 15),
                vacuum_count: row.get::<_, i64>(16).max(0) as u64,
                autovacuum_count: row.get::<_, i64>(17).max(0) as u64,
                analyze_count: row.get::<_, i64>(18).max(0) as u64,
                autoanalyze_count: row.get::<_, i64>(19).max(0) as u64,
                n_mod_since_analyze: row.get::<_, i64>(20).max(0) as u64,
            });
            emitted += 1;
        }
        Ok(emitted)
    }
}

fn epoch_to_micros(row: &Row, idx: usize) -> i64 {
    row.try_get::<_, f64>(idx)
        .map(|e| (e * 1_000_000.0) as i64)
        .unwrap_or(0)
}
