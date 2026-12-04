use std::collections::HashMap;

use anyhow::Result;
use async_trait::async_trait;
use tracing::warn;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;
use crate::querier::Querier;

#[derive(Default)]
pub struct StatementsCollector {
    // Older pg_stat_statements versions lack per-entry stats_since. An exhaustive
    // survey establishes that a subsequently appearing key was absent at that time.
    previous: HashMap<EntryKey, i64>,
    fingerprints: HashMap<EntryKey, u64>,
    complete_at: i64,
    epoch: i64,
}

type EntryKey = (u32, u32, i64);

fn entry_key(row: &tokio_postgres::Row) -> EntryKey {
    (row.get(3), row.get(20), row.get(0))
}

/// Fetch query text for statement identities missing from the local cache.
async fn missing_texts(
    q: &Querier<'_>,
    rows: &[tokio_postgres::Row],
    known: &HashMap<EntryKey, u64>,
    timeout_ms: u32,
) -> Result<HashMap<EntryKey, String>, tokio_postgres::Error> {
    let missing: std::collections::HashSet<_> = rows
        .iter()
        .map(entry_key)
        .filter(|k| k.2 != 0 && !known.contains_key(k))
        .collect();
    if missing.is_empty() {
        return Ok(HashMap::new());
    }
    let mut dbs = Vec::new();
    let mut users = Vec::new();
    let mut ids = Vec::new();
    for (db, user, id) in missing {
        dbs.push(db);
        users.push(user);
        ids.push(id);
    }
    let text_rows = q
        .query_with_timeout(
            "SELECT s.dbid, s.userid, s.queryid, s.query FROM pg_stat_statements(true) s
         JOIN unnest($1::oid[], $2::oid[], $3::bigint[]) k(dbid, userid, queryid)
         USING (dbid, userid, queryid) WHERE s.query IS NOT NULL",
            &[&dbs, &users, &ids],
            timeout_ms,
        )
        .await?;
    Ok(text_rows
        .into_iter()
        .map(|r| ((r.get(0), r.get(1), r.get(2)), r.get(3)))
        .collect())
}

const STATEMENTS_QUERY_V9_V10: &str = "
    SELECT COALESCE(pss.queryid, 0)::int8,
           COALESCE(d.datname, ''),
           COALESCE(r.rolname, ''),
           pss.dbid,
           pss.calls::int8,
           pss.total_exec_time::float8,
           pss.total_plan_time::float8,
           pss.rows::float8,
           pss.shared_blks_hit::int8,
           pss.shared_blks_read::int8,
           pss.shared_blks_dirtied::int8,
           pss.shared_blks_written::int8,
           COALESCE(pss.blk_read_time, 0)::float8,
           COALESCE(pss.blk_write_time, 0)::float8,
           pss.wal_records::int8,
           pss.wal_fpi::int8,
           pss.wal_bytes::text,
           pss.temp_blks_read::int8,
           pss.temp_blks_written::int8,
           NULL::int8 AS counter_age, pss.userid
    FROM pg_stat_statements(false) pss
    LEFT JOIN pg_database d ON d.oid = pss.dbid
    LEFT JOIN pg_roles r ON r.oid = pss.userid
    ORDER BY pss.total_exec_time DESC, pss.queryid
    LIMIT 5000";

const STATEMENTS_QUERY_V11: &str = "
    SELECT COALESCE(pss.queryid, 0)::int8,
           COALESCE(d.datname, ''),
           COALESCE(r.rolname, ''),
           pss.dbid,
           pss.calls::int8,
           pss.total_exec_time::float8,
           pss.total_plan_time::float8,
           pss.rows::float8,
           pss.shared_blks_hit::int8,
           pss.shared_blks_read::int8,
           pss.shared_blks_dirtied::int8,
           pss.shared_blks_written::int8,
           COALESCE(pss.shared_blk_read_time + pss.local_blk_read_time
                  + pss.temp_blk_read_time, 0)::float8,
           COALESCE(pss.shared_blk_write_time + pss.local_blk_write_time
                  + pss.temp_blk_write_time, 0)::float8,
           pss.wal_records::int8,
           pss.wal_fpi::int8,
           pss.wal_bytes::text,
           pss.temp_blks_read::int8,
           pss.temp_blks_written::int8,
           (extract(epoch FROM (clock_timestamp() - pss.stats_since)) * 1000000)::int8, pss.userid
    FROM pg_stat_statements(false) pss
    LEFT JOIN pg_database d ON d.oid = pss.dbid
    LEFT JOIN pg_roles r ON r.oid = pss.userid
    ORDER BY pss.total_exec_time DESC, pss.queryid
    LIMIT 5000";

/// Read the installed extension minor version to select compatible counters.
async fn ext_minor_version(
    client: &Querier<'_>,
) -> std::result::Result<Option<i32>, tokio_postgres::Error> {
    let row = client
        .query_opt(
            "SELECT split_part(extversion, '.', 2)::int4
             FROM pg_extension WHERE extname = 'pg_stat_statements'",
            &[],
        )
        .await?;
    Ok(row.map(|r| r.get::<_, i32>(0)))
}

#[async_trait]
impl Collector for StatementsCollector {
    fn name(&self) -> &'static str {
        "statements"
    }
    fn scope(&self) -> Scope {
        Scope::Cluster
    }
    fn cadence(&self) -> Cadence {
        Cadence::Metrics
    }

    fn enabled_for(&self, caps: &crate::capabilities::Capabilities) -> bool {
        caps.has("pg_stat_statements")
    }

    /// Group cumulative statement counters by fingerprint, database and user.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let minor = match ext_minor_version(ctx.querier).await {
            Ok(Some(m)) => m,
            Ok(None) => {
                warn!(
                    "pg_stat_statements extension not installed in this database - \
                     Statements page will be empty until you run \
                     `CREATE EXTENSION pg_stat_statements` in the agent's connect database."
                );
                return Ok(0);
            }
            Err(e) => {
                warn!(error = ?e, "pg_stat_statements version probe failed");
                return Err(e.into());
            }
        };
        if minor < 8 {
            warn!(
                minor_version = minor,
                "pg_stat_statements extension is too old (1.{minor}; need 1.8+). \
                 Run `ALTER EXTENSION pg_stat_statements UPDATE` in the connect \
                 database to refresh it. pg_upgrade does not do this automatically."
            );
            return Ok(0);
        }
        let sql = if minor >= 11 {
            STATEMENTS_QUERY_V11
        } else {
            STATEMENTS_QUERY_V9_V10
        };

        // pg_stat_statements has a single cluster-wide reset timestamp in
        // pg_stat_statements_info (extension 1.9+). Stamp it on every row so the
        // server can split the series on a reset that didn't happen to drop a
        // counter. Older extensions have no _info view - ship 0 (unknown).
        // The same view carries `dealloc`, the eviction counter.
        let stats_info = if minor >= 9 {
            ctx.querier
                .query_opt(
                    "SELECT COALESCE(EXTRACT(EPOCH FROM stats_reset) * 1e6, 0)::int8, \
                            COALESCE(dealloc, 0)::int8 \
                     FROM pg_stat_statements_info",
                    &[],
                )
                .await
                .ok()
                .flatten()
                .map(|r| (r.get::<_, i64>(0), r.get::<_, i64>(1)))
        } else {
            None
        };
        let source_epoch = ctx.querier.source_epoch().await?;
        let stats_reset_micros = stats_info.map_or(0, |(reset, _)| reset);
        if let Some((_, dealloc)) = stats_info {
            ctx.envelope.statements_info = Some(proto::StatementsInfoSample {
                source_epoch,
                sampled_at_unix_micros: ctx.sampled_micros(),
                stats_reset_unix_micros: stats_reset_micros,
                dealloc: dealloc.max(0) as u64,
            });
        }

        if source_epoch == 0 || self.epoch != source_epoch {
            self.fingerprints.clear();
        }
        let rows_result = async {
            let rows = ctx
                .querier
                .query_with_timeout(sql, &[], ctx.statements_timeout_ms)
                .await?;
            let texts = missing_texts(
                ctx.querier,
                &rows,
                &self.fingerprints,
                ctx.statements_timeout_ms,
            )
            .await?;
            Ok::<_, tokio_postgres::Error>((rows, texts))
        }
        .await;

        let (rows, texts) = match rows_result {
            Ok(rows) => rows,
            Err(e) => {
                let code = e
                    .code()
                    .map(|c| c.code().to_string())
                    .unwrap_or_else(|| "?".to_string());
                warn!(
                    sqlstate = %code,
                    error = ?e,
                    ext_minor_version = minor,
                    "pg_stat_statements query failed - Statements page will be \
                     empty until this resolves. SqlState 42501 = missing \
                     privilege; 57014 = even the elevated statements_timeout \
                     fired (raise statements_timeout_ms or shrink \
                     pg_stat_statements.max)."
                );
                return Err(e.into());
            }
        };

        let sampled = ctx.sampled_micros();
        if rows.is_empty() {
            ctx.record_empty_read("statements");
        }
        let mut complete = rows.len() < 5000;
        let mut samples: Vec<proto::StatementSample> = Vec::with_capacity(rows.len());
        let mut current = std::collections::HashMap::new();
        let mut fingerprints = HashMap::new();
        for row in rows {
            let key = entry_key(&row);
            if key.2 == 0 {
                // PostgreSQL hides other roles' query IDs from unprivileged
                // users. Their counters cannot be attributed to a statement.
                complete = false;
                continue;
            }
            let fingerprint = match self.fingerprints.get(&key) {
                Some(&fp) => fp,
                None => ctx
                    .fingerprints
                    .intern_with_query_id(texts.get(&key).map_or("", String::as_str), key.2),
            };
            if self.fingerprints.contains_key(&key) || texts.contains_key(&key) {
                fingerprints.insert(key, fingerprint);
            }
            let database: String = row.get(1);
            let username: String = row.get(2);
            let calls: i64 = row.get(4);
            let total_exec_time_ms: f64 = row.get(5);
            let total_plan_time_ms: f64 = row.get(6);
            let rows_returned: f64 = row.get(7);
            let shared_blks_hit: i64 = row.get(8);
            let shared_blks_read: i64 = row.get(9);
            let shared_blks_dirtied: i64 = row.get(10);
            let shared_blks_written: i64 = row.get(11);
            let blk_read_time_ms: f64 = row.get(12);
            let blk_write_time_ms: f64 = row.get(13);
            let wal_records: i64 = row.get(14);
            let wal_fpi: i64 = row.get(15);
            let wal_bytes: i64 = row.get::<_, String>(16).parse::<i64>().unwrap_or(0);
            let temp_blks_read: i64 = row.get(17);
            let temp_blks_written: i64 = row.get(18);

            let counters_since = if minor >= 11 {
                row.get::<_, Option<i64>>(19)
                    .filter(|age| *age >= 0)
                    .map_or(0, |age| sampled.saturating_sub(age.max(1)))
            } else {
                // Names can change while PostgreSQL keeps the same counters.
                let since = if source_epoch != 0 && self.epoch == source_epoch {
                    self.previous.get(&key).copied().unwrap_or(self.complete_at)
                } else {
                    0
                };
                current.insert(key, since);
                since
            };
            samples.push(proto::StatementSample {
                sampled_at_unix_micros: sampled,
                source_epoch,
                stats_reset_unix_micros: stats_reset_micros,
                counters_since_unix_micros: counters_since,
                fingerprint,
                database,
                username,
                calls: calls.max(0) as u64,
                total_exec_time_ms,
                total_plan_time_ms,
                rows: rows_returned,
                shared_blks_hit: shared_blks_hit.max(0) as u64,
                shared_blks_read: shared_blks_read.max(0) as u64,
                shared_blks_dirtied: shared_blks_dirtied.max(0) as u64,
                shared_blks_written: shared_blks_written.max(0) as u64,
                blk_read_time_ms,
                blk_write_time_ms,
                wal_records: wal_records.max(0) as u64,
                wal_fpi: wal_fpi.max(0) as u64,
                wal_bytes: wal_bytes.max(0) as u64,
                temp_blks_read: temp_blks_read.max(0) as u64,
                temp_blks_written: temp_blks_written.max(0) as u64,
            });
        }

        if minor < 11 {
            self.previous = current;
            self.complete_at = if complete { sampled } else { 0 };
        }
        self.epoch = source_epoch;
        self.fingerprints = fingerprints;
        let aggregated = aggregate_by_fingerprint(samples);
        let emitted = aggregated.len();
        ctx.envelope.statements.extend(aggregated);
        Ok(emitted)
    }
}

/// Sum counters for each fingerprint, database and user in first-seen order.
fn aggregate_by_fingerprint(samples: Vec<proto::StatementSample>) -> Vec<proto::StatementSample> {
    use std::collections::HashMap;

    let mut out: Vec<proto::StatementSample> = Vec::with_capacity(samples.len());
    let mut index: HashMap<(u64, String, String), usize> = HashMap::with_capacity(samples.len());
    for s in samples {
        let key = (s.fingerprint, s.database.clone(), s.username.clone());
        match index.get(&key) {
            Some(&i) => merge_counters(&mut out[i], &s),
            None => {
                index.insert(key, out.len());
                out.push(s);
            }
        }
    }
    out
}

/// Add cumulative counters from a second row with the same statement identity.
fn merge_counters(dst: &mut proto::StatementSample, src: &proto::StatementSample) {
    dst.counters_since_unix_micros = dst
        .counters_since_unix_micros
        .min(src.counters_since_unix_micros);
    dst.calls = dst.calls.saturating_add(src.calls);
    dst.total_exec_time_ms += src.total_exec_time_ms;
    dst.total_plan_time_ms += src.total_plan_time_ms;
    dst.rows += src.rows;
    dst.shared_blks_hit = dst.shared_blks_hit.saturating_add(src.shared_blks_hit);
    dst.shared_blks_read = dst.shared_blks_read.saturating_add(src.shared_blks_read);
    dst.shared_blks_dirtied = dst
        .shared_blks_dirtied
        .saturating_add(src.shared_blks_dirtied);
    dst.shared_blks_written = dst
        .shared_blks_written
        .saturating_add(src.shared_blks_written);
    dst.blk_read_time_ms += src.blk_read_time_ms;
    dst.blk_write_time_ms += src.blk_write_time_ms;
    dst.wal_records = dst.wal_records.saturating_add(src.wal_records);
    dst.wal_fpi = dst.wal_fpi.saturating_add(src.wal_fpi);
    dst.wal_bytes = dst.wal_bytes.saturating_add(src.wal_bytes);
    dst.temp_blks_read = dst.temp_blks_read.saturating_add(src.temp_blks_read);
    dst.temp_blks_written = dst.temp_blks_written.saturating_add(src.temp_blks_written);
}

#[cfg(test)]
mod tests {
    use super::aggregate_by_fingerprint;
    use crate::proto::StatementSample;

    fn sample(fp: u64, db: &str, user: &str, calls: u64, exec_ms: f64) -> StatementSample {
        StatementSample {
            sampled_at_unix_micros: 1_000,
            fingerprint: fp,
            database: db.to_string(),
            username: user.to_string(),
            calls,
            total_exec_time_ms: exec_ms,
            ..Default::default()
        }
    }

    #[test]
    fn collapses_same_fingerprint_db_user() {
        let out = aggregate_by_fingerprint(vec![
            sample(42, "app", "svc", 100, 10.0),
            sample(42, "app", "svc", 5, 0.5),
        ]);
        assert_eq!(out.len(), 1, "colliding rows must merge, not multiply");
        assert_eq!(out[0].calls, 105);
        assert!((out[0].total_exec_time_ms - 10.5).abs() < 1e-9);
    }

    #[test]
    fn keeps_distinct_keys_separate() {
        let out = aggregate_by_fingerprint(vec![
            sample(1, "app", "svc", 10, 1.0),
            sample(2, "app", "svc", 20, 2.0), // different fingerprint
            sample(1, "other", "svc", 30, 3.0), // different database
            sample(1, "app", "other", 40, 4.0), // different username
        ]);
        assert_eq!(out.len(), 4);
    }
    /// Combine two samples and compare each accumulated counter and timing field.
    #[test]
    fn sums_every_counter_field() {
        let mut a = sample(7, "d", "u", 1, 1.0);
        a.temp_blks_read = 5;
        a.temp_blks_written = 2;
        a.shared_blks_hit = 3;
        a.shared_blks_read = 10;
        a.wal_bytes = 100;
        a.wal_records = 2;
        a.rows = 2.0;
        a.blk_read_time_ms = 1.5;
        let mut b = sample(7, "d", "u", 4, 9.0);
        b.temp_blks_read = 6;
        b.temp_blks_written = 1;
        b.shared_blks_hit = 4;
        b.shared_blks_read = 20;
        b.wal_bytes = 50;
        b.wal_records = 3;
        b.rows = 8.0;
        b.blk_read_time_ms = 0.5;
        let out = aggregate_by_fingerprint(vec![a, b]);
        assert_eq!(out.len(), 1);
        let r = &out[0];
        assert_eq!(r.calls, 5);
        assert_eq!(r.temp_blks_read, 11);
        assert_eq!(r.temp_blks_written, 3);
        assert_eq!(r.shared_blks_hit, 7);
        assert_eq!(r.shared_blks_read, 30);
        assert_eq!(r.wal_bytes, 150);
        assert_eq!(r.wal_records, 5);
        assert!((r.rows - 10.0).abs() < 1e-9);
        assert!((r.total_exec_time_ms - 10.0).abs() < 1e-9);
        assert!((r.blk_read_time_ms - 2.0).abs() < 1e-9);
    }

    #[test]
    fn preserves_first_seen_order() {
        let out = aggregate_by_fingerprint(vec![
            sample(3, "d", "u", 1, 0.0),
            sample(1, "d", "u", 1, 0.0),
            sample(3, "d", "u", 1, 0.0), // merges into the first entry
        ]);
        assert_eq!(out.len(), 2);
        assert_eq!(out[0].fingerprint, 3);
        assert_eq!(out[0].calls, 2);
        assert_eq!(out[1].fingerprint, 1);
    }

    #[test]
    fn empty_input_yields_empty() {
        assert!(aggregate_by_fingerprint(vec![]).is_empty());
    }
}
