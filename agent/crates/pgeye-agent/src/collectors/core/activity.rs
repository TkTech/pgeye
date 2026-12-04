use std::collections::HashMap;

use anyhow::Result;
use async_trait::async_trait;
use tracing::warn;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;
use crate::querier::Querier;

pub struct ActivityCollector;

#[async_trait]
impl Collector for ActivityCollector {
    fn name(&self) -> &'static str {
        "activity"
    }
    fn scope(&self) -> Scope {
        Scope::Cluster
    }
    fn cadence(&self) -> Cadence {
        Cadence::Activity
    }

    /// Sample all backends and inspect locks only when a backend waits on a lock.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let (sample, backends) = sample_activity(ctx.querier, ctx).await?;
        let lock_waiters = sample
            .wait_events
            .iter()
            .filter(|b| b.wait_event_type == "Lock")
            .map(|b| b.count)
            .sum::<u32>();
        ctx.envelope.activity.push(sample);
        let mut emitted = 1usize;

        if !backends.is_empty() {
            ctx.envelope
                .backend_activity
                .push(proto::BackendActivityBatch {
                    sampled_at_unix_micros: ctx.sampled_micros(),
                    backends,
                });
            emitted += 1;
        } else {
            ctx.record_empty_read("backend_activity");
        }

        if lock_waiters > 0 {
            match sample_locks(ctx).await {
                Ok(Some(snap)) => {
                    ctx.envelope.locks.push(snap);
                    emitted += 1;
                }
                Ok(None) => {}
                Err(e) => warn!(error = ?e, "pg_locks sample failed"),
            }
        }
        Ok(emitted)
    }
}

/// application_name can be set to arbitrary text by clients. Cap it so a
/// pathological value can't bloat the per-backend batch. Matches the
/// `left(application_name, 100)` cap we also apply in SQL - belt and braces.
const MAX_APP_NAME: usize = 100;

/// Count client backends for cluster totals and fingerprint queries for individual backend
/// records.
async fn sample_activity(
    client: &Querier<'_>,
    ctx: &mut CollectCtx<'_>,
) -> Result<(proto::ActivitySample, Vec<proto::BackendActivity>)> {
    let rows = client
        .query(
            "SELECT pid::int4,
                    COALESCE(backend_type, ''),
                    COALESCE(state, ''),
                    COALESCE(wait_event_type, ''),
                    COALESCE(wait_event, ''),
                    COALESCE(datname, ''),
                    COALESCE(usename, ''),
                    left(COALESCE(application_name, ''), 100),
                    COALESCE(client_addr::text, ''),
                    COALESCE(query, ''),
                    EXTRACT(EPOCH FROM query_start)::float8,
                    EXTRACT(EPOCH FROM xact_start)::float8,
                    EXTRACT(EPOCH FROM backend_start)::float8,
                    EXTRACT(EPOCH FROM state_change)::float8,
                    COALESCE(backend_xid::text::int8, 0),
                    COALESCE(backend_xmin::text::int8, 0),
                    CASE
                        WHEN COALESCE(wait_event_type, '') = 'Lock'
                        THEN pg_blocking_pids(pid)
                        ELSE ARRAY[]::int4[]
                    END
             FROM pg_stat_activity
             WHERE pid <> pg_backend_pid()
               AND backend_type IS NOT NULL",
            &[],
        )
        .await?;

    let mut active = 0u32;
    let mut idle = 0u32;
    let mut idle_in_tx = 0u32;
    let mut waiting = 0u32;
    let mut wait_event_counts: HashMap<(String, String), u32> = HashMap::new();
    let mut longest: Option<proto::LongQuery> = None;
    let mut longest_query_start_micros: i64 = i64::MAX;
    let mut backends: Vec<proto::BackendActivity> = Vec::with_capacity(rows.len());

    let to_micros = |epoch: Option<f64>| epoch.map(|e| (e * 1_000_000.0) as i64).unwrap_or(0);

    for row in rows {
        let pid: i32 = row.get(0);
        let backend_type: String = row.get(1);
        let state: String = row.get(2);
        let wait_type: String = row.get(3);
        let wait_event: String = row.get(4);
        let database: String = row.get(5);
        let username: String = row.get(6);
        let mut app: String = row.get(7);
        let client_addr: String = row.get(8);
        let query_text: String = row.get(9);
        let query_start_epoch: Option<f64> = row.try_get(10).ok().flatten();
        let xact_start_epoch: Option<f64> = row.try_get(11).ok().flatten();
        let backend_start_epoch: Option<f64> = row.try_get(12).ok().flatten();
        let state_change_epoch: Option<f64> = row.try_get(13).ok().flatten();
        let backend_xid: i64 = row.get(14);
        let backend_xmin: i64 = row.get(15);
        let blocking_pids: Vec<i32> = row.get(16);

        if app.len() > MAX_APP_NAME {
            app.truncate(MAX_APP_NAME);
        }

        let is_client = backend_type == "client backend";

        if is_client {
            match state.as_str() {
                "active" => active += 1,
                "idle" => idle += 1,
                s if s.starts_with("idle in transaction") => idle_in_tx += 1,
                _ => {}
            }
            // Only an active backend blocked on a wait event is "waiting". An
            // idle or idle-in-transaction backend reports a Client/ClientRead
            // wait (it's parked waiting for the client), which since PG10 would
            // otherwise inflate "waiting" toward the total connection count.
            if state == "active" && (!wait_type.is_empty() || !wait_event.is_empty()) {
                waiting += 1;
                *wait_event_counts
                    .entry((wait_type.clone(), wait_event.clone()))
                    .or_insert(0) += 1;
            }
        }

        let fingerprint = ctx.fingerprints.intern(&query_text);

        if is_client && state == "active" {
            if let Some(epoch) = query_start_epoch {
                let micros = (epoch * 1_000_000.0) as i64;
                if micros < longest_query_start_micros {
                    longest_query_start_micros = micros;
                    longest = Some(proto::LongQuery {
                        query_start_unix_micros: micros,
                        xact_start_unix_micros: to_micros(xact_start_epoch),
                        state: state.clone(),
                        database: database.clone(),
                        username: username.clone(),
                        application_name: app.clone(),
                        fingerprint,
                        wait_event_type: wait_type.clone(),
                        wait_event: wait_event.clone(),
                    });
                }
            }
        }

        backends.push(proto::BackendActivity {
            pid,
            database,
            username,
            application_name: app,
            client_addr,
            backend_type,
            state,
            wait_event_type: wait_type,
            wait_event,
            fingerprint,
            backend_start_unix_micros: to_micros(backend_start_epoch),
            xact_start_unix_micros: to_micros(xact_start_epoch),
            query_start_unix_micros: to_micros(query_start_epoch),
            state_change_unix_micros: to_micros(state_change_epoch),
            backend_xid: backend_xid.max(0) as u64,
            backend_xmin: backend_xmin.max(0) as u64,
            blocking_pids,
        });
    }

    let sample = proto::ActivitySample {
        sampled_at_unix_micros: ctx.sampled_micros(),
        backends_active: active,
        backends_idle: idle,
        backends_idle_in_transaction: idle_in_tx,
        backends_waiting: waiting,
        wait_events: wait_event_counts
            .into_iter()
            .map(|((t, e), c)| proto::WaitEventBucket {
                wait_event_type: t,
                wait_event: e,
                count: c,
            })
            .collect(),
        longest_running: longest,
    };
    Ok((sample, backends))
}

/// Read the lock graph for the activity sample.
async fn sample_locks(ctx: &mut CollectCtx<'_>) -> Result<Option<proto::LockSnapshot>> {
    let rows = ctx.querier.query(include_str!("locks.sql"), &[]).await?;
    if rows.is_empty() {
        return Ok(None);
    }
    let entries: Vec<proto::LockEntry> = rows
        .into_iter()
        .map(|r| proto::LockEntry {
            pid: r.get(0),
            locktype: r.get(1),
            database: r.get(2),
            schema: r.get(3),
            relation: r.get(4),
            mode: r.get(5),
            granted: r.get(6),
            virtual_transaction: r.get(7),
            wait_event_type: r.get(8),
            wait_event: r.get(9),
            blocking_pids: r.get::<_, Vec<i32>>(10),
        })
        .collect();
    if entries.is_empty() {
        return Ok(None);
    }
    Ok(Some(proto::LockSnapshot {
        sampled_at_unix_micros: ctx.sampled_micros(),
        entries,
    }))
}
