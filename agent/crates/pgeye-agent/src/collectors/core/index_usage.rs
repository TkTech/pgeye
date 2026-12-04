use std::collections::{HashMap, HashSet};

use anyhow::Result;
use async_trait::async_trait;
use tracing::warn;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

#[derive(Default, Clone)]
struct Parents {
    schema: String,
    relation: String,
    index_name: String,
}

/// Refresh the (static) parent-attribution map this many full-snapshot
/// cycles apart. At the 600s cadence that's ~200 minutes - still far finer
/// than parentage changes (chunks are created ~daily on the heavy tables),
/// so a brand-new chunk's indexes go unattributed for at most one refresh.
const ATTRIBUTION_REFRESH_CYCLES: u32 = 20;

#[derive(Default)]
pub struct IndexUsageCollector {
    attribution: HashMap<String, HashMap<(String, String, String), Parents>>,
    cycles_until_refresh: HashMap<String, u32>,
}

#[async_trait]
impl Collector for IndexUsageCollector {
    fn name(&self) -> &'static str {
        "index_usage"
    }
    fn scope(&self) -> Scope {
        Scope::PerDatabase
    }
    fn cadence(&self) -> Cadence {
        Cadence::Full
    }

    fn prune_databases(&mut self, live: &HashSet<&str>) {
        self.attribution.retain(|db, _| live.contains(db.as_str()));
        self.cycles_until_refresh
            .retain(|db, _| live.contains(db.as_str()));
    }

    /// Attach cached parent identities to cumulative index usage counters.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let dbname = ctx.database.unwrap_or("").to_string();

        let due = !self.attribution.contains_key(&dbname)
            || self.cycles_until_refresh.get(&dbname).copied().unwrap_or(0) == 0;
        if due {
            match fetch_attribution(ctx).await {
                Ok(map) => {
                    self.attribution.insert(dbname.clone(), map);
                    self.cycles_until_refresh
                        .insert(dbname.clone(), ATTRIBUTION_REFRESH_CYCLES);
                }
                Err(e) => {
                    warn!(
                        error = ?e, database = %dbname,
                        "index parent-attribution refresh failed; using cached/empty map",
                    );
                    self.attribution.entry(dbname.clone()).or_default();
                    self.cycles_until_refresh.insert(dbname.clone(), 1);
                }
            }
        } else if let Some(n) = self.cycles_until_refresh.get_mut(&dbname) {
            *n = n.saturating_sub(1);
        }
        let attribution = self.attribution.get(&dbname).cloned().unwrap_or_default();

        let rows = ctx
            .querier
            .query(
                &format!(
                    "SELECT s.schemaname::text, s.relname::text, s.indexrelname::text,
                        COALESCE(s.idx_scan, 0)::int8,
                        COALESCE(s.idx_tup_read, 0)::int8,
                        COALESCE(s.idx_tup_fetch, 0)::int8,
                        COALESCE(io.idx_blks_read, 0)::int8,
                        COALESCE(io.idx_blks_hit, 0)::int8
                 FROM pg_stat_user_indexes s
                 JOIN pg_statio_user_indexes io ON io.indexrelid = s.indexrelid
                 WHERE NOT starts_with(s.schemaname, 'pg_temp_') AND {excl}",
                    excl = super::tsdb_internal_exclusion("s.schemaname", "s.relname"),
                ),
                &[],
            )
            .await?;

        let source_epoch = ctx.querier.source_epoch().await?;
        let sampled = ctx.sampled_micros();
        if rows.is_empty() {
            ctx.record_empty_read("index_usage");
        }
        let mut emitted = 0usize;
        for row in rows {
            let schema: String = row.get(0);
            let relation: String = row.get(1);
            let index_name: String = row.get(2);
            let parents = attribution
                .get(&(schema.clone(), relation.clone(), index_name.clone()))
                .cloned()
                .unwrap_or_default();
            ctx.envelope.index_usage.push(proto::IndexUsageSample {
                sampled_at_unix_micros: sampled,
                source_epoch,
                database: dbname.clone(),
                schema,
                relation,
                index_name,
                parent_schema: parents.schema,
                parent_relation: parents.relation,
                parent_index_name: parents.index_name,
                idx_scan: row.get::<_, i64>(3).max(0) as u64,
                idx_tup_read: row.get::<_, i64>(4).max(0) as u64,
                idx_tup_fetch: row.get::<_, i64>(5).max(0) as u64,
                idx_blks_read: row.get::<_, i64>(6).max(0) as u64,
                idx_blks_hit: row.get::<_, i64>(7).max(0) as u64,
            });
            emitted += 1;
        }
        Ok(emitted)
    }
}

/// The expensive part, now run rarely and under the elevated timeout: build
/// the (schema, relation, index_name) → parent triple map. Two parent paths:
/// pg_inherits ancestry (declarative partitioning) and index-definition match
/// (Timescale chunk index → hypertable index). Only rows that resolve to a
/// parent are kept, so the cached map stays small.
async fn fetch_attribution(
    ctx: &CollectCtx<'_>,
) -> Result<HashMap<(String, String, String), Parents>> {
    let rows = ctx
        .querier
        .query_with_timeout(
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
             ),
             {chunk_index_map}
                 SELECT s.schemaname::text, s.relname::text, s.indexrelname::text,
                    COALESCE(tpn.nspname, '')::text AS parent_schema,
                    COALESCE(tpc.relname, '')::text AS parent_relation,
                    COALESCE(ipc.relname, tsipc.relname, '')::text AS parent_index_name
             FROM pg_stat_user_indexes s
             LEFT JOIN topmost tt   ON tt.leaf = s.relid
             LEFT JOIN pg_class tpc ON tpc.oid = tt.ancestor
             LEFT JOIN pg_namespace tpn ON tpn.oid = tpc.relnamespace
             LEFT JOIN topmost it   ON it.leaf = s.indexrelid
             LEFT JOIN pg_class ipc ON ipc.oid = it.ancestor
             LEFT JOIN ts_idx_map tsim ON tsim.chunk_idx_oid = s.indexrelid
             LEFT JOIN pg_class tsipc ON tsipc.oid = tsim.parent_idx_oid
             WHERE NOT starts_with(s.schemaname, 'pg_temp_')
               AND COALESCE(tpc.relname, ipc.relname, tsipc.relname) IS NOT NULL",
                chunk_index_map = super::CHUNK_INDEX_MAP
            ),
            &[],
            ctx.statements_timeout_ms,
        )
        .await?;
    let mut map: HashMap<(String, String, String), Parents> = HashMap::new();
    for row in rows {
        let schema: String = row.get(0);
        let relation: String = row.get(1);
        let index_name: String = row.get(2);
        map.insert(
            (schema, relation, index_name),
            Parents {
                schema: row.get(3),
                relation: row.get(4),
                index_name: row.get(5),
            },
        );
    }
    Ok(map)
}
