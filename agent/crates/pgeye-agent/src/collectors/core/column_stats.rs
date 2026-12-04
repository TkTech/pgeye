use std::collections::HashMap;

use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;
use crate::querier::column_stats_hash;

/// Column allowlist. Shared by both source variants so the helper and the
/// direct read can never drift apart.
const STATS_COLUMNS: &str = "schemaname::text, tablename::text, attname::text, inherited, \
                             null_frac::float4, avg_width::int4, n_distinct::float4, \
                             correlation::float4";

/// Every pg_stats column that carries values sampled out of customer rows,
/// plus the raw catalog behind the view. The single source of truth for the
/// guard tests here and in `setup.rs` - two lists drifted apart once, and
/// `most_common_elem_freqs` went unguarded because no other entry contains
/// it as a substring.
#[cfg(test)]
pub(crate) const VALUE_BEARING_COLUMNS: [&str; 7] = [
    "most_common_vals",
    "most_common_freqs",
    "most_common_elems",
    "most_common_elem_freqs",
    "elem_count_histogram",
    "histogram_bounds",
    "pg_statistic",
];

/// Use the same column allowlist for both the privileged helper and the local statistics view.
fn build_sql(via_helper: bool) -> String {
    if via_helper {
        format!("SELECT {STATS_COLUMNS} FROM pgeye.get_column_stats()")
    } else {
        format!(
            "SELECT {STATS_COLUMNS} FROM pg_catalog.pg_stats
             WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
               AND schemaname NOT LIKE 'pg_toast%'
               AND schemaname NOT LIKE 'pg_temp%'"
        )
    }
}

#[derive(Default)]
pub struct ColumnStatsCollector {
    /// Per (database, schema, relation) hash of the last payload shipped.
    hashes: HashMap<(String, String, String), u64>,
    /// Hashes emitted this cycle, folded into `hashes` only once the batch is
    /// acked (`commit_sent`). A failed send clears them (`rollback_unsent`)
    /// so the stats re-ship next cycle instead of being orphaned.
    pending: HashMap<(String, String, String), u64>,
}

#[async_trait]
impl Collector for ColumnStatsCollector {
    fn name(&self) -> &'static str {
        "column_stats"
    }
    fn scope(&self) -> Scope {
        Scope::PerDatabase
    }
    fn cadence(&self) -> Cadence {
        Cadence::Full
    }

    fn prune_databases(&mut self, live: &std::collections::HashSet<&str>) {
        self.hashes
            .retain(|(db, _, _), _| live.contains(db.as_str()));
    }

    /// Stage changed planner statistics for delivery without reading sampled column values.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let dbname = ctx.database.unwrap_or("").to_string();
        let snapshots = scan_column_stats(ctx, &dbname).await?;
        let mut emitted = 0usize;
        for snap in snapshots {
            let key = (
                snap.database.clone(),
                snap.schema.clone(),
                snap.relation.clone(),
            );
            let h = column_stats_hash(&snap);
            if self.hashes.get(&key) == Some(&h) {
                continue;
            }
            self.pending.insert(key, h);
            ctx.envelope.column_stats.push(snap);
            emitted += 1;
        }
        Ok(emitted)
    }

    fn commit_sent(&mut self) {
        self.hashes.extend(self.pending.drain());
    }

    fn rollback_unsent(&mut self) {
        self.pending.clear();
    }
}

/// Report full visibility only when a superuser owns the SECURITY DEFINER statistics helper.
async fn helper_available(ctx: &CollectCtx<'_>) -> bool {
    let row = ctx
        .querier
        .query_opt(
            "SELECT p.prosecdef AND r.rolsuper
             FROM pg_proc p
             JOIN pg_namespace n ON n.oid = p.pronamespace
             JOIN pg_roles r ON r.oid = p.proowner
             WHERE n.nspname = 'pgeye'
               AND p.proname = 'get_column_stats'
               AND p.pronargs = 0",
            &[],
        )
        .await;
    matches!(row, Ok(Some(r)) if r.get::<_, Option<bool>>(0).unwrap_or(false))
}

/// Group planner statistics by relation and hash columns in a stable order.
async fn scan_column_stats(
    ctx: &CollectCtx<'_>,
    dbname: &str,
) -> Result<Vec<proto::ColumnStatsSnapshot>> {
    let sampled_micros = ctx.sampled_micros();
    let via_helper = helper_available(ctx).await;

    let rows = ctx.querier.query(&build_sql(via_helper), &[]).await?;

    let mut by_rel: HashMap<(String, String), proto::ColumnStatsSnapshot> = HashMap::new();
    for row in rows {
        let (schema, relation, name) = match (
            row.try_get::<_, Option<String>>(0),
            row.try_get::<_, Option<String>>(1),
            row.try_get::<_, Option<String>>(2),
        ) {
            (Ok(Some(s)), Ok(Some(r)), Ok(Some(n))) => (s, r, n),
            _ => continue,
        };
        // pg_stats.inherited is nullable on some versions when the relation
        // is not part of an inheritance tree; absent means "own stats".
        let inherited: bool = row
            .try_get::<_, Option<bool>>(3)
            .ok()
            .flatten()
            .unwrap_or(false);
        let null_frac: f32 = row
            .try_get::<_, Option<f32>>(4)
            .ok()
            .flatten()
            .unwrap_or(0.0);
        let avg_width: i32 = row.try_get::<_, Option<i32>>(5).ok().flatten().unwrap_or(0);
        // 0 is Postgres' own "never analyzed" encoding, so it doubles as the
        // default here without inventing a sentinel.
        let n_distinct: f32 = row
            .try_get::<_, Option<f32>>(6)
            .ok()
            .flatten()
            .unwrap_or(0.0);
        let correlation: Option<f32> = row.try_get::<_, Option<f32>>(7).ok().flatten();

        let entry = by_rel
            .entry((schema.clone(), relation.clone()))
            .or_insert_with(|| proto::ColumnStatsSnapshot {
                sampled_at_unix_micros: sampled_micros,
                database: dbname.to_string(),
                schema,
                relation,
                columns: Vec::new(),
                via_helper,
            });
        entry.columns.push(proto::ColumnStat {
            name,
            inherited,
            null_frac,
            avg_width,
            n_distinct,
            correlation: correlation.unwrap_or(0.0),
            has_correlation: correlation.is_some(),
        });
    }

    let mut out: Vec<proto::ColumnStatsSnapshot> = by_rel.into_values().collect();
    for snap in &mut out {
        snap.columns
            .sort_by(|a, b| (&a.name, a.inherited).cmp(&(&b.name, b.inherited)));
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::{build_sql, VALUE_BEARING_COLUMNS};

    /// The SQL that actually runs is the safety boundary, so assert against
    /// it rather than against the constant it is built from - widening the
    /// query directly would otherwise slip past.
    #[test]
    fn emitted_sql_never_selects_value_bearing_columns() {
        for via_helper in [true, false] {
            let sql = build_sql(via_helper);
            for dangerous in VALUE_BEARING_COLUMNS {
                assert!(
                    !sql.contains(dangerous),
                    "query (via_helper={via_helper}) must never reference {dangerous}: {sql}"
                );
            }
            assert!(!sql.to_uppercase().contains("SELECT *"));
        }
    }

    /// Both branches must project the same columns; a divergence would mean
    /// coverage silently changes shape depending on whether the helper is
    /// installed.
    #[test]
    fn both_branches_project_the_same_columns() {
        let helper = build_sql(true);
        let direct = build_sql(false);
        for col in [
            "schemaname",
            "tablename",
            "attname",
            "inherited",
            "null_frac",
            "avg_width",
            "n_distinct",
            "correlation",
        ] {
            assert!(helper.contains(col), "helper query missing {col}");
            assert!(direct.contains(col), "direct query missing {col}");
        }
    }
}
