use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct ReplicationCollector;

#[async_trait]
impl Collector for ReplicationCollector {
    fn name(&self) -> &'static str {
        "replication"
    }
    fn scope(&self) -> Scope {
        Scope::Cluster
    }
    fn cadence(&self) -> Cadence {
        Cadence::Metrics
    }

    /// Record the state and WAL positions of connected replicas.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let rows = ctx
            .querier
            .query(
                "SELECT pid::int4,
                        COALESCE(usename, '')::text,
                        COALESCE(application_name, '')::text,
                        COALESCE(client_addr::text, '')::text,
                        COALESCE(state, '')::text,
                        COALESCE(sync_state, '')::text,
                        COALESCE(pg_wal_lsn_diff(local_lsn, write_lsn), 0)::int8,
                        COALESCE(pg_wal_lsn_diff(local_lsn, flush_lsn), 0)::int8,
                        COALESCE(pg_wal_lsn_diff(local_lsn, replay_lsn), 0)::int8,
                        COALESCE(extract(epoch from write_lag) * 1000, 0)::float8,
                        COALESCE(extract(epoch from flush_lag) * 1000, 0)::float8,
                        COALESCE(extract(epoch from replay_lag) * 1000, 0)::float8,
                        COALESCE(sent_lsn::text, '')::text,
                        COALESCE(write_lsn::text, '')::text,
                        COALESCE(flush_lsn::text, '')::text,
                        COALESCE(replay_lsn::text, '')::text,
                        EXISTS (SELECT 1 FROM pg_replication_slots s
                                WHERE s.active_pid = r.pid AND s.slot_type = 'logical'),
                        COALESCE((SELECT slot_name::text FROM pg_replication_slots s WHERE s.active_pid=r.pid LIMIT 1),'')
                 FROM pg_stat_replication r
                 CROSS JOIN (SELECT CASE WHEN pg_is_in_recovery() THEN pg_last_wal_replay_lsn()
                                         ELSE pg_current_wal_lsn() END AS local_lsn) local_wal",
                &[],
            )
            .await?;
        let ts = ctx.sampled_micros();
        if rows.is_empty() {
            ctx.record_empty_read("replication");
        }
        let n = rows.len();
        for r in rows {
            ctx.envelope.replication.push(proto::ReplicationSample {
                sampled_at_unix_micros: ts,
                pid: r.get(0),
                usename: r.get(1),
                application_name: r.get(2),
                client_addr: r.get(3),
                state: r.get(4),
                sync_state: r.get(5),
                write_lag_bytes: r.get::<_, i64>(6).max(0) as u64,
                flush_lag_bytes: r.get::<_, i64>(7).max(0) as u64,
                replay_lag_bytes: r.get::<_, i64>(8).max(0) as u64,
                write_lag_ms: r.get(9),
                flush_lag_ms: r.get(10),
                replay_lag_ms: r.get(11),
                sent_lsn: r.get(12),
                write_lsn: r.get(13),
                flush_lsn: r.get(14),
                replay_lsn: r.get(15),
                logical_sender: Some(r.get(16)),
                slot_name: r.get(17),
            });
        }
        Ok(n)
    }
}
