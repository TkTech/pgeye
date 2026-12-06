use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct RelationSizesCollector;

#[async_trait]
impl Collector for RelationSizesCollector {
    fn name(&self) -> &'static str {
        "relation_sizes"
    }
    fn scope(&self) -> Scope {
        Scope::PerDatabase
    }
    fn cadence(&self) -> Cadence {
        Cadence::Full
    }

    /// Measure relation sizes while skipping relations with conflicting locks.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let dbname = ctx.database.unwrap_or("").to_string();
        let ts = ctx.caps.has("timescaledb");
        let compressed_cte = if ts {
            ",
                 compressed AS (
                    SELECT s.chunk_schema, s.chunk_name,
                           s.after_compression_total_bytes AS c_total,
                           s.after_compression_table_bytes AS c_heap,
                           s.after_compression_toast_bytes AS c_toast,
                           s.after_compression_index_bytes AS c_indexes
                    FROM timescaledb_information.hypertables h,
                         LATERAL chunk_compression_stats(
                             to_regclass(format('%I.%I', h.hypertable_schema, h.hypertable_name))
                         ) s
                    WHERE s.after_compression_total_bytes IS NOT NULL
                 )"
        } else {
            ""
        };
        let compressed_join = if ts {
            "LEFT JOIN compressed cs
                        ON cs.chunk_schema = n.nspname AND cs.chunk_name = c.relname"
        } else {
            ""
        };
        let (c_total, c_heap, c_toast, c_indexes) = if ts {
            (
                " + COALESCE(cs.c_total, 0)",
                " + COALESCE(cs.c_heap, 0)",
                " + COALESCE(cs.c_toast, 0)",
                " + COALESCE(cs.c_indexes, 0)",
            )
        } else {
            ("", "", "", "")
        };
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
                      AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
                 ),
                 locked_heaps AS (
                    SELECT relid FROM locked_relids
                    UNION
                    SELECT i.indrelid FROM pg_index i
                    JOIN locked_relids l ON l.relid = i.indexrelid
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
                 ){compressed_cte}
                 SELECT n.nspname::text AS schema,
                        c.relname::text AS relation,
                        -- NULL if the relation is dropped mid-scan.
                        (COALESCE(pg_total_relation_size(c.oid), 0){c_total})::int8 AS total,
                        (COALESCE(pg_relation_size(c.oid, 'main'), 0){c_heap})::int8 AS heap,
                        (COALESCE(pg_total_relation_size(c.reltoastrelid), 0){c_toast})::int8 AS toast,
                        (COALESCE(pg_indexes_size(c.oid), 0){c_indexes})::int8 AS indexes,
                        COALESCE(pn.nspname, '')::text AS parent_schema,
                        COALESCE(pc.relname, '')::text AS parent_relation,
                        c.reltuples, c.relpages, c.relallvisible
                 FROM pg_class c
                 JOIN pg_namespace n ON n.oid = c.relnamespace
                 LEFT JOIN topmost t ON t.leaf = c.oid
                 LEFT JOIN pg_class pc ON pc.oid = t.ancestor
                 LEFT JOIN pg_namespace pn ON pn.oid = pc.relnamespace
                 {compressed_join}
                 WHERE c.relkind IN ('r', 'p')
                   AND n.nspname NOT IN ('pg_catalog', 'information_schema')
                   AND n.nspname NOT LIKE 'pg_toast%'
                   AND n.nspname NOT LIKE 'pg_temp%'
                   AND c.oid NOT IN (SELECT relid FROM locked_heaps)
                   AND c.reltoastrelid NOT IN (SELECT relid FROM locked_heaps)
                   AND {excl}",
                    excl = super::tsdb_internal_exclusion("n.nspname", "c.relname"),
                ),
                &[],
            )
            .await?;
        if rows.is_empty() {
            ctx.record_empty_read("relation_sizes");
        }
        let n = rows.len();
        let ts = ctx.sampled_micros();
        for row in rows {
            ctx.envelope
                .relation_sizes
                .push(proto::RelationSizeSnapshot {
                    sampled_at_unix_micros: ts,
                    database: dbname.clone(),
                    schema: row.get(0),
                    relation: row.get(1),
                    total_bytes: row.get::<_, i64>(2).max(0) as u64,
                    heap_bytes: row.get::<_, i64>(3).max(0) as u64,
                    toast_bytes: row.get::<_, i64>(4).max(0) as u64,
                    indexes_bytes: row.get::<_, i64>(5).max(0) as u64,
                    parent_schema: row.get(6),
                    parent_relation: row.get(7),
                    catalog_tuples: Some(row.get(8)),
                    catalog_pages: Some(row.get(9)),
                    all_visible_pages: Some(row.get(10)),
                });
        }
        Ok(n)
    }
}
