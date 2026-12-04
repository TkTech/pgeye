use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;
use anyhow::Result;
use async_trait::async_trait;

pub struct Diagnostic {
    name: &'static str,
    scope: Scope,
    query: &'static str,
}

#[async_trait]
impl Collector for Diagnostic {
    fn name(&self) -> &'static str {
        self.name
    }
    fn scope(&self) -> Scope {
        self.scope
    }
    fn cadence(&self) -> Cadence {
        if self.scope == Scope::Cluster {
            Cadence::Metrics
        } else {
            Cadence::Full
        }
    }

    fn enabled_for(&self, caps: &crate::capabilities::Capabilities) -> bool {
        match self.name {
            "timescale_policies" | "timescale_dimensions" => caps.has("timescaledb"),
            "lock_waits" => caps.pg_at_least(14, 0),
            "maintenance_history" => caps.pg_at_least(13, 0),
            _ => true,
        }
    }

    /// Return up to 200 diagnostic records and flag a result that exceeds that limit.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let query = format!(
            "SELECT row_to_json(probe)::text FROM ({}) probe LIMIT 201",
            self.query
        );
        let rows = ctx.querier.query(&query, &[]).await?;
        let truncated = rows.len() > 200;
        let records: Vec<String> = rows.into_iter().take(200).map(|row| row.get(0)).collect();
        let count = records.len();
        ctx.envelope.diagnostics.push(proto::DiagnosticSnapshot {
            source: self.name.to_owned(),
            database: ctx.database.unwrap_or_default().to_owned(),
            sampled_at_unix_micros: ctx.sampled_micros(),
            truncated,
            records,
        });
        Ok(count)
    }
}

pub fn register() -> Vec<Box<dyn Collector>> {
    use Scope::{Cluster, PerDatabase};
    let probes = [
        ("prepared_transactions", Cluster, "SELECT transaction::text AS xid, database::text,
             extract(epoch FROM now()-prepared)::bigint AS age_seconds
             FROM pg_prepared_xacts ORDER BY prepared, transaction::text"),
        ("role_connections", Cluster, "SELECT r.rolname::text AS role, r.rolconnlimit AS capacity,
             count(a.pid) AS used FROM pg_roles r LEFT JOIN pg_stat_activity a ON a.usesysid=r.oid
             AND a.backend_type='client backend' WHERE r.rolcanlogin AND NOT r.rolsuper AND r.rolconnlimit>0
             GROUP BY r.oid,r.rolname,r.rolconnlimit ORDER BY count(a.pid)::numeric/r.rolconnlimit DESC, r.rolname"),
        ("archive_queue", Cluster, "SELECT count(*) AS ready,
             extract(epoch FROM now()-min(modification))::bigint AS oldest_seconds
             FROM pg_ls_archive_statusdir() WHERE name LIKE '%.ready'"),
        ("standby_replay", Cluster, "SELECT pg_wal_lsn_diff(pg_last_wal_receive_lsn(),pg_last_wal_replay_lsn())::bigint AS pending_bytes,
             pg_is_wal_replay_paused() AS paused WHERE pg_is_in_recovery()"),
        ("vacuum_workers", Cluster, "SELECT count(*) FILTER (WHERE backend_type='autovacuum worker') AS used,
             current_setting('autovacuum_max_workers')::int AS capacity FROM pg_stat_activity"),
        ("subscription_workers", PerDatabase, "SELECT s.subname::text AS subscription,
             EXISTS(SELECT FROM pg_stat_subscription w WHERE w.subid=s.oid AND w.relid IS NULL AND w.pid IS NOT NULL) AS running
             FROM pg_subscription s WHERE s.subenabled AND s.subdbid=(SELECT oid FROM pg_database WHERE datname=current_database())
             ORDER BY running, s.subname"),
        ("lock_waits", Cluster, "WITH RECURSIVE waits AS MATERIALIZED (
             SELECT pid, min(waitstart) AS since, pg_blocking_pids(pid) AS blockers FROM pg_locks
             WHERE NOT granted AND waitstart IS NOT NULL GROUP BY pid
             ), chain(waiter,pid) AS (
             SELECT pid, unnest(blockers) FROM waits UNION
             SELECT c.waiter, unnest(w.blockers) FROM chain c JOIN waits w ON c.pid=w.pid
             ) SELECT c.waiter, c.pid AS blocker, a.datname::text AS database,
             extract(epoch FROM w.since)::text AS wait_start, extract(epoch FROM now()-w.since)::bigint AS seconds
             FROM chain c JOIN waits w ON c.waiter=w.pid JOIN pg_stat_activity a ON a.pid=c.waiter
             WHERE NOT EXISTS(SELECT FROM waits b WHERE b.pid=c.pid AND cardinality(b.blockers)>0) ORDER BY seconds DESC,c.waiter,c.pid"),
        ("maintenance_history", PerDatabase, "SELECT s.schemaname::text AS schema,s.relname::text AS relation,
             s.n_live_tup AS live_rows,s.n_ins_since_vacuum AS inserts,s.last_analyze IS NULL AND s.last_autoanalyze IS NULL AS unanalyzed,
             s.last_vacuum IS NULL AND s.last_autovacuum IS NULL AS unvacuumed
             FROM pg_stat_user_tables s JOIN pg_class c ON c.oid=s.relid
             WHERE c.relkind='r' AND c.relpersistence<>'t' AND s.schemaname !~ '^(pg_|_timescaledb_)'
             AND ((s.last_analyze IS NULL AND s.last_autoanalyze IS NULL AND s.n_live_tup>0)
             OR (s.last_vacuum IS NULL AND s.last_autovacuum IS NULL AND s.n_ins_since_vacuum>0))
             ORDER BY greatest(s.n_live_tup,s.n_ins_since_vacuum) DESC,s.relid"),
        ("missing_primary_keys", PerDatabase, "SELECT n.nspname::text AS schema,c.relname::text AS relation,c.reltuples::bigint AS estimated_rows
             FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
             WHERE c.relkind IN ('r','p') AND c.relpersistence='p' AND NOT c.relispartition AND n.nspname !~ '^(pg_|_timescaledb_)'
             AND n.nspname<>'information_schema' AND NOT EXISTS(SELECT FROM pg_index i WHERE i.indrelid=c.oid AND i.indisprimary)
             ORDER BY c.reltuples DESC,c.oid"),
        ("timescale_dimensions", PerDatabase, "SELECT hypertable_schema::text AS schema,hypertable_name::text AS relation,
             jsonb_agg(jsonb_build_object('column',column_name,'type',column_type::text,'time_interval',time_interval::text,
                'integer_interval',integer_interval::text) ORDER BY dimension_number) AS dimensions
             FROM timescaledb_information.dimensions GROUP BY hypertable_schema,hypertable_name ORDER BY hypertable_schema,hypertable_name"),
        ("timescale_policies", PerDatabase, "SELECT j.job_id,j.proc_name::text AS policy,
             extract(epoch FROM now()-j.next_start)::bigint AS overdue_seconds,
             j.hypertable_schema::text AS schema,j.hypertable_name::text AS relation
             FROM timescaledb_information.jobs j JOIN timescaledb_information.job_stats s USING(job_id)
             WHERE j.scheduled AND isfinite(j.next_start) AND j.next_start<now() AND lower(s.job_status)<>'running'
             AND left(j.proc_name::text,7)='policy_' ORDER BY j.next_start,j.job_id"),
        ("duplicate_indexes", PerDatabase, "WITH comparable AS (
             SELECT i.indexrelid, i.indrelid, n.nspname::text AS schema, t.relname::text AS relation, c.relname::text AS name,
             jsonb_build_array(c.relam, i.indkey::text, i.indnkeyatts, i.indclass::text, i.indcollation::text,
                 (SELECT jsonb_agg(a.attoptions ORDER BY a.attnum) FROM pg_attribute a WHERE a.attrelid=i.indexrelid AND a.attnum>0),
                 i.indoption::text, i.indexprs::text, i.indpred::text, c.reloptions, c.reltablespace,
                 ARRAY(SELECT pg_get_indexdef(i.indexrelid,k,true) FROM generate_series(1,i.indnatts) k)) AS definition
             FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid JOIN pg_class t ON t.oid=i.indrelid
             JOIN pg_namespace n ON n.oid=t.relnamespace WHERE c.relkind='i' AND NOT c.relispartition
             AND NOT t.relispartition AND i.indisvalid AND i.indisready AND i.indislive AND NOT i.indisunique
             AND NOT i.indisreplident AND NOT i.indisclustered AND NOT i.indisexclusion
             AND n.nspname !~ '^(pg_|_timescaledb_)' AND n.nspname<>'information_schema'
             AND NOT EXISTS(SELECT FROM pg_constraint WHERE conindid=i.indexrelid)
             ) SELECT schema, relation, array_agg(name ORDER BY name) AS names FROM comparable
             GROUP BY indrelid,schema,relation,definition HAVING count(*)>1 ORDER BY schema,relation,min(name)"),
    ];
    probes
        .into_iter()
        .map(|(name, scope, query)| {
            Box::new(Diagnostic { name, scope, query }) as Box<dyn Collector>
        })
        .collect()
}
