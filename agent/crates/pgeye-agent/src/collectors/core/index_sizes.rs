use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct IndexSizesCollector;

#[async_trait]
impl Collector for IndexSizesCollector {
    fn name(&self) -> &'static str {
        "index_sizes"
    }
    fn scope(&self) -> Scope {
        Scope::PerDatabase
    }
    fn cadence(&self) -> Cadence {
        Cadence::Full
    }

    /// Measure index sizes while skipping relations with conflicting locks.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let dbname = ctx.database.unwrap_or("").to_string();
        let rows = ctx
            .querier
            .query(
                &format!(
                    "WITH RECURSIVE locked_relids AS (
                    SELECT DISTINCT relation::oid AS relid
                    FROM pg_locks
                    WHERE mode = 'AccessExclusiveLock'
                      AND relation IS NOT NULL
                      AND locktype = 'relation'
                 ),
                 ancestors AS (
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
                 ),
                 {chunk_index_map}
                 SELECT n.nspname::text AS schema,
                        t.relname::text AS relation,
                        i.relname::text AS index_name,
                        -- NULL if the index is dropped between scan and call.
                        COALESCE(pg_relation_size(i.oid), 0)::int8 AS size,
                        x.indisunique,
                        x.indisprimary,
                        x.indisvalid,
                        COALESCE(tpn.nspname, '')::text AS parent_schema,
                        COALESCE(tpc.relname, '')::text AS parent_relation,
                        -- pg_inherits first (declarative PG), then the
                        -- Timescale definition match.
                        COALESCE(ipc.relname, tsipc.relname, '')::text AS parent_index_name,
                        CASE WHEN pg_has_role(current_user, 'pg_read_all_stats', 'USAGE')
                          THEN EXISTS (SELECT FROM pg_stat_progress_create_index b
                            WHERE b.datid = (SELECT oid FROM pg_database WHERE datname=current_database())
                              AND (b.index_relid=i.oid OR b.relid=t.oid)) END,
                        i.oid
                 FROM pg_index x
                 JOIN pg_class i  ON i.oid = x.indexrelid
                 JOIN pg_class t  ON t.oid = x.indrelid
                 JOIN pg_namespace n ON n.oid = t.relnamespace
                 LEFT JOIN topmost tt   ON tt.leaf = t.oid
                 LEFT JOIN pg_class tpc ON tpc.oid = tt.ancestor
                 LEFT JOIN pg_namespace tpn ON tpn.oid = tpc.relnamespace
                 LEFT JOIN topmost it   ON it.leaf = i.oid
                 LEFT JOIN pg_class ipc ON ipc.oid = it.ancestor
                 LEFT JOIN ts_idx_map tsim ON tsim.chunk_idx_oid = i.oid
                 LEFT JOIN pg_class tsipc ON tsipc.oid = tsim.parent_idx_oid
                 WHERE t.relkind IN ('r', 'p')
                   AND n.nspname NOT IN ('pg_catalog', 'information_schema')
                   AND n.nspname NOT LIKE 'pg_toast%'
                   AND n.nspname NOT LIKE 'pg_temp%'
                   AND t.oid NOT IN (SELECT relid FROM locked_relids)
                   AND i.oid NOT IN (SELECT relid FROM locked_relids)
                   AND {excl}",
                    chunk_index_map = super::CHUNK_INDEX_MAP,
                    excl = super::tsdb_internal_exclusion("n.nspname", "t.relname"),
                ),
                &[],
            )
            .await?;
        if rows.is_empty() {
            ctx.record_empty_read("index_sizes");
        }
        let n = rows.len();
        let ts = ctx.sampled_micros();
        for row in rows {
            ctx.envelope.index_sizes.push(proto::IndexSizeSnapshot {
                sampled_at_unix_micros: ts,
                database: dbname.clone(),
                schema: row.get(0),
                relation: row.get(1),
                index_name: row.get(2),
                size_bytes: row.get::<_, i64>(3).max(0) as u64,
                is_unique: row.get(4),
                is_primary: row.get(5),
                is_valid: row.get(6),
                build_in_progress: row.get(10),
                index_oid: row.get(11),
                parent_schema: row.get(7),
                parent_relation: row.get(8),
                parent_index_name: row.get(9),
            });
        }
        Ok(n)
    }
}
