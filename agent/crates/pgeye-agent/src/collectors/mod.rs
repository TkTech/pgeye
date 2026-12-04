use std::time::{Duration, SystemTime};

use anyhow::Result;
use async_trait::async_trait;

use crate::capabilities::Capabilities;
use crate::proto;
use crate::querier::{FingerprintCache, Querier};

pub mod core;
pub mod extensions;

/// Where the collector connects - cluster-wide (single shared connection
/// against the DSN-targeted DB) or per-database (one call per monitored DB).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Scope {
    Cluster,
    PerDatabase,
    /// Resolve relation OIDs locally, only while a vacuum is active there.
    VacuumingDatabase,
}

/// Which fixed schedule runs this collector. Three cadences, not
/// configurable: the read-side bucket widths, retention, and UI granularities
/// are all derived from these intervals, so they are a fixed contract rather
/// than a per-server knob.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Cadence {
    /// 10s. Ephemeral state that is gone if you blink: the activity sample
    /// (connections, wait events, an opportunistic lock snapshot) and
    /// in-progress vacuums. Every probe here reads a handful of in-memory
    /// rows.
    Activity,
    /// 60s. Cheap cluster-wide stats whose value is freshness:
    /// pg_stat_statements, bgwriter, archiver, replication + slots, logical
    /// decoding, per-database stats, pg_stat_io, and the xmin horizon.
    /// Replication lag and archiver failures surface within a minute.
    Metrics,
    /// 600s (10 min). The heavy catalog scans: per-table / per-index stats
    /// and sizes, schema snapshots, settings, extensions, publications,
    /// hypertable stats. These touch every relation's fork on the cluster,
    /// so frequency directly translates to that cluster's load.
    Full,
}

impl Cadence {
    /// Every cadence, fastest first.
    pub const ALL: [Cadence; 3] = [Cadence::Activity, Cadence::Metrics, Cadence::Full];

    /// The fixed collection interval for this cadence.
    pub fn interval(self) -> Duration {
        match self {
            Cadence::Activity => Duration::from_secs(10),
            Cadence::Metrics => Duration::from_secs(60),
            Cadence::Full => Duration::from_secs(600),
        }
    }
}

/// Collectors append rows to the shared envelope and return their row counts. Per-database
/// collectors receive a database name. Statement and activity collectors share the fingerprint
/// cache.
pub struct CollectCtx<'a> {
    pub server_name: &'a str,
    pub querier: &'a Querier<'a>,
    pub caps: &'a Capabilities,
    pub database: Option<&'a str>,
    /// Instant the orchestrator stamped on this cycle. Every Sample row this
    /// cycle emits carries it as `sampled_at`.
    pub sampled_at: SystemTime,
    pub fingerprints: &'a mut FingerprintCache,
    pub envelope: &'a mut proto::IngestEnvelope,
    /// Lift for the pg_stat_statements query specifically (it can outrun
    /// the per-connection statement_timeout on huge clusters).
    pub statements_timeout_ms: u32,
}

impl<'a> CollectCtx<'a> {
    /// Record a successful read with no rows so the receiver can distinguish it from a failed
    /// probe.
    pub fn record_empty_read(&mut self, source: &str) {
        self.envelope.empty_reads.push(proto::EmptyRead {
            source: source.to_owned(),
            database: self.database.unwrap_or_default().to_owned(),
            sampled_at_unix_micros: self.sampled_micros(),
        });
    }

    pub fn sampled_micros(&self) -> i64 {
        crate::clock::unix_micros(self.sampled_at)
    }
}

/// All collectors implement the same trait. `Scope` and `Cadence` are
/// instance-level metadata so the orchestrator can filter the list to the
/// subset relevant to the current cycle.
#[async_trait]
pub trait Collector: Send {
    /// Stable label used for logging / future metrics.
    fn name(&self) -> &'static str;

    fn scope(&self) -> Scope;
    fn cadence(&self) -> Cadence;

    /// Skip the collector when the server lacks a required capability.
    fn enabled_for(&self, _caps: &Capabilities) -> bool {
        true
    }

    /// Append samples to the envelope and return the row count for this collector.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize>;

    /// Hook for collectors with per-database state to clean up entries
    /// for databases that no longer exist. Called once per cycle from the
    /// orchestrator after the database list is refreshed.
    fn prune_databases(&mut self, _live: &std::collections::HashSet<&str>) {}

    /// The batch built this cycle was acknowledged by the server. Collectors
    /// that defer dedup state until delivery (schema/column-stats hashing)
    /// commit it here. Default = nothing deferred.
    fn commit_sent(&mut self) {}

    /// The batch built this cycle was not delivered. Discard any dedup state
    /// staged this cycle so its rows re-emit next time. Default = no-op.
    fn rollback_unsent(&mut self) {}
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cadence_intervals_are_the_fixed_contract() {
        assert_eq!(Cadence::Activity.interval().as_secs(), 10);
        assert_eq!(Cadence::Metrics.interval().as_secs(), 60);
        assert_eq!(Cadence::Full.interval().as_secs(), 600);
        assert_eq!(Cadence::ALL.len(), 3);
    }
}
