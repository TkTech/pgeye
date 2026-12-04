use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct TimescaleJobStatsCollector;

#[async_trait]
impl Collector for TimescaleJobStatsCollector {
    fn name(&self) -> &'static str {
        "ts_jobs"
    }
    fn scope(&self) -> Scope {
        Scope::PerDatabase
    }
    fn cadence(&self) -> Cadence {
        Cadence::Full
    }

    fn enabled_for(&self, caps: &crate::capabilities::Capabilities) -> bool {
        caps.has("timescaledb")
    }

    /// Record TimescaleDB job schedules and execution statistics.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let installed = ctx
            .querier
            .query_one(
                "SELECT to_regclass('timescaledb_information.jobs') IS NOT NULL",
                &[],
            )
            .await?
            .get::<_, bool>(0);
        if !installed {
            return Ok(0);
        }

        let dbname = ctx.database.unwrap_or("").to_string();
        let rows = ctx
            .querier
            .query(
                "SELECT j.job_id::int4,
                        COALESCE(j.application_name, '')::text,
                        COALESCE(j.proc_schema::text, ''),
                        COALESCE(j.proc_name::text, ''),
                        COALESCE(j.hypertable_schema::text, ''),
                        COALESCE(j.hypertable_name::text, ''),
                        COALESCE(j.scheduled, false),
                        COALESCE(j.schedule_interval::text, ''),
                        COALESCE(CASE WHEN isfinite(s.last_run_started_at)
                            THEN EXTRACT(EPOCH FROM s.last_run_started_at) * 1e6 END, 0)::int8,
                        COALESCE(CASE WHEN isfinite(s.last_successful_finish)
                            THEN EXTRACT(EPOCH FROM s.last_successful_finish) * 1e6 END, 0)::int8,
                        COALESCE(s.last_run_status::text, ''),
                        -- Deliberately blank, not s.last_run_error. Postgres
                        -- error text routinely embeds row values - a unique
                        -- violation names the conflicting key - so populating
                        -- this would ship customer data. The proto field stays
                        -- for wire compatibility.
                        ''::text AS last_run_error_message,
                        COALESCE(s.total_runs, 0)::int8,
                        COALESCE(s.total_successes, 0)::int8,
                        COALESCE(s.total_failures, 0)::int8,
                        COALESCE(CASE WHEN isfinite(j.next_start)
                            THEN EXTRACT(EPOCH FROM j.next_start) * 1e6 END, 0)::int8
                 FROM timescaledb_information.jobs j
                 LEFT JOIN timescaledb_information.job_stats s USING (job_id)",
                &[],
            )
            .await?;

        let ts = ctx.sampled_micros();
        if rows.is_empty() {
            ctx.record_empty_read("timescale_jobs");
        }
        let n = rows.len();
        for r in rows {
            ctx.envelope.timescale_jobs.push(proto::TimescaleJobStat {
                sampled_at_unix_micros: ts,
                database: dbname.clone(),
                job_id: r.get(0),
                application_name: r.get(1),
                proc_schema: r.get(2),
                proc_name: r.get(3),
                hypertable_schema: r.get(4),
                hypertable_name: r.get(5),
                scheduled: r.get(6),
                schedule_interval: r.get(7),
                last_run_started_unix_micros: r.get(8),
                last_run_finished_unix_micros: r.get(9),
                last_run_status: r.get(10),
                last_run_error_message: r.try_get(11).unwrap_or_default(),
                total_runs: r.get::<_, i64>(12).max(0) as u64,
                total_successes: r.get::<_, i64>(13).max(0) as u64,
                total_failures: r.get::<_, i64>(14).max(0) as u64,
                next_start_unix_micros: r.get(15),
            });
        }
        Ok(n)
    }
}
