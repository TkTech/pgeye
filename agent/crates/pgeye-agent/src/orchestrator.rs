use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime};

use anyhow::{Context, Result};
use deadpool_postgres::Pool;
use tokio_postgres_rustls::MakeRustlsConnect;
use tracing::{info, warn};

use crate::capabilities::Capabilities;
use crate::collectors::{core, extensions, Cadence, CollectCtx, Collector, Scope};
use crate::config::ServerConfig;
use crate::pool::{build_pool, build_tls, DbFilter};
use crate::proto;
use crate::querier::{FingerprintCache, Querier};

/// Back off this long before retrying a database whose connection just
/// failed (permission, pg_hba, dropped, etc.). Keeps the cycle from hanging
/// 30s per cycle on something like AWS RDS's `rdsadmin`.
const FAILED_DB_BACKOFF: Duration = Duration::from_secs(300);

// Each cadence rechecks capabilities at the start of its next due scan.
const CAPABILITY_REFRESH_INTERVAL: Duration = Duration::from_secs(100);

type ClusterOutcomes = Arc<Mutex<HashMap<&'static str, (Instant, bool)>>>;

/// Cap on how many per-DB pools (each one standing connection) we hold at
/// once. A cluster with thousands of databases would otherwise open one
/// connection per database and never let go; past this we evict the
/// least-recently-scanned pool to make room. Most clusters sit well under it.
const MAX_PER_DB_POOLS: usize = 64;

/// A per-DB pool plus the monotonic tick of its last use, for LRU eviction.
struct PoolEntry {
    pool: Pool,
    last_used: u64,
}

pub struct Orchestrator {
    name: String,
    base_cfg: tokio_postgres::Config,
    tls: MakeRustlsConnect,
    statement_timeout_ms: u32,
    statements_timeout_ms: u32,
    marker: String,
    cluster_pool: Pool,
    per_db_pools: HashMap<String, PoolEntry>,
    per_db_clock: u64,
    failed_dbs: HashMap<String, Instant>,
    db_filter: DbFilter,
    collect_column_stats: bool,
    collectors: Vec<Box<dyn Collector>>,
    caps: Capabilities,
    fingerprints: FingerprintCache,
    last_capability_check: Instant,
    last_catalog_refresh: Instant,
    cluster_outcomes: ClusterOutcomes,
}

/// Select the core and extension collectors allowed by the server configuration.
fn build_collectors(caps: &Capabilities, collect_column_stats: bool) -> Vec<Box<dyn Collector>> {
    let mut all: Vec<Box<dyn Collector>> = core::register(caps);
    all.extend(extensions::register());
    if !collect_column_stats {
        all.retain(|c| c.name() != "column_stats");
    }
    all.into_iter()
        .filter(|c| c.scope() != Scope::Cluster || c.enabled_for(caps))
        .collect()
}

impl Orchestrator {
    /// Probe the server through the cluster pool before selecting its collectors.
    pub async fn new(cfg: &ServerConfig) -> Result<Self> {
        let pg_cfg: tokio_postgres::Config = cfg
            .dsn
            .parse()
            .with_context(|| format!("parsing DSN for server {}", cfg.name))?;
        let tls = build_tls(cfg)
            .with_context(|| format!("building TLS connector for server {}", cfg.name))?;
        let cluster_pool = build_pool(&pg_cfg, None, &tls)
            .with_context(|| format!("building cluster pool for server {}", cfg.name))?;

        let conn = cluster_pool
            .get()
            .await
            .context("acquiring cluster connection for capability probe")?;
        let querier = Querier::new(conn, &cfg.query_marker, cfg.statement_timeout_ms);
        let caps = Capabilities::detect(&querier)
            .await
            .with_context(|| format!("capability probe for server {}", cfg.name))?;

        info!(
            server = %cfg.name,
            pg_version = ?caps.pg_version,
            vendor = ?caps.vendor,
            role = ?caps.role,
            extensions = caps.extensions.len(),
            "detected capabilities"
        );

        Ok(Self::from_cluster(
            cfg,
            pg_cfg,
            tls,
            cluster_pool,
            caps,
            ClusterOutcomes::default(),
        ))
    }

    /// Each cadence owns its pending dictionaries, collector caches and per-DB connections.
    /// Cluster connections are checked out independently from the shared four-slot pool.
    pub fn sibling(&self, cfg: &ServerConfig) -> Self {
        Self::from_cluster(
            cfg,
            self.base_cfg.clone(),
            self.tls.clone(),
            self.cluster_pool.clone(),
            self.caps.clone(),
            self.cluster_outcomes.clone(),
        )
    }

    /// Initialize per-cadence collector state around an existing cluster pool.
    fn from_cluster(
        cfg: &ServerConfig,
        pg_cfg: tokio_postgres::Config,
        tls: MakeRustlsConnect,
        cluster_pool: Pool,
        caps: Capabilities,
        cluster_outcomes: ClusterOutcomes,
    ) -> Self {
        let collectors = build_collectors(&caps, cfg.collect_column_stats);
        info!(
            server = %cfg.name,
            collectors = collectors.iter().map(|c| c.name()).collect::<Vec<_>>().join(","),
            "registered collectors"
        );

        Self {
            name: cfg.name.clone(),
            base_cfg: pg_cfg,
            tls,
            statement_timeout_ms: cfg.statement_timeout_ms,
            statements_timeout_ms: cfg.statements_timeout_ms,
            marker: cfg.query_marker.clone(),
            cluster_pool,
            per_db_pools: HashMap::new(),
            per_db_clock: 0,
            failed_dbs: HashMap::new(),
            db_filter: DbFilter::from(cfg),
            collect_column_stats: cfg.collect_column_stats,
            collectors,
            caps,
            fingerprints: FingerprintCache::default(),
            last_capability_check: Instant::now(),
            last_catalog_refresh: Instant::now(),
            cluster_outcomes,
        }
    }

    pub fn name(&self) -> &str {
        &self.name
    }

    /// Run one cycle, executing each cadence phase in the order given.
    /// Returns a single fully-populated envelope ready for the chunker -
    /// callers pick which cadences are due, the orchestrator does the work.
    /// Per-collector errors are isolated.
    pub async fn run_cycle(&mut self, cadences: &[Cadence]) -> (proto::IngestEnvelope, bool) {
        let started = Instant::now();
        if self.last_catalog_refresh.elapsed() >= Duration::from_secs(7 * 86400) {
            self.last_catalog_refresh = Instant::now();
            self.collectors = build_collectors(&self.caps, self.collect_column_stats);
            self.fingerprints = FingerprintCache::default();
        }
        let mut complete = true;
        let mut envelope = proto::IngestEnvelope::default();

        if self.last_capability_check.elapsed() >= CAPABILITY_REFRESH_INTERVAL {
            self.last_capability_check = Instant::now();
            if let Err(e) = self.refresh_capabilities().await {
                warn!(server = %self.name, error = ?e, "capability refresh failed");
            }
        }

        for &cadence in cadences {
            // A phase failing (e.g. the cluster connection dropped mid-cycle)
            // must not discard the data other phases already collected into the
            // envelope; log it and ship what we have.
            if let Err(e) = self.run_phase(&mut envelope, cadence).await {
                complete = false;
                warn!(server = %self.name, ?cadence, error = ?e, "collection phase failed");
            }
        }

        envelope.statement_dictionary = self.fingerprints.pending_entries();
        if cadences.contains(&Cadence::Full)
            && envelope
                .connection_probe
                .as_ref()
                .is_some_and(|probe| probe.reachable)
        {
            let outcomes = self.cluster_outcomes.lock().unwrap();
            let records = self
                .collectors
                .iter()
                .filter(|c| c.scope() == Scope::Cluster)
                .map(|c| {
                    let ok = outcomes.get(c.name()).and_then(|(at, ok)| {
                        (at.elapsed() <= c.cadence().interval() * 3).then_some(*ok)
                    });
                    serde_json::json!({"collector": c.name(), "ok": ok}).to_string()
                })
                .collect();
            envelope.diagnostics.push(proto::DiagnosticSnapshot {
                source: "cluster_collectors".to_string(),
                sampled_at_unix_micros: crate::clock::now_micros(),
                records,
                ..Default::default()
            });
        }

        info!(
            server = %self.name,
            cadences = ?cadences,
            elapsed_ms = started.elapsed().as_millis() as u64,
            statements = envelope.statements.len(),
            activity = envelope.activity.len(),
            databases = envelope.databases.len(),
            tables = envelope.tables.len(),
            index_usage = envelope.index_usage.len(),
            bgwriter = envelope.bgwriter.len(),
            replication = envelope.replication.len(),
            io = envelope.io_stats.len(),
            locks = envelope.locks.len(),
            database_sizes = envelope.database_sizes.len(),
            relation_sizes = envelope.relation_sizes.len(),
            index_sizes = envelope.index_sizes.len(),
            relation_schemas = envelope.relation_schemas.len(),
            column_stats = envelope.column_stats.len(),
            extensions = envelope.extensions.len(),
            vacuum_progress = envelope.vacuum_progress.len(),
            hypertables = envelope.hypertables.len(),
            timescale_jobs = envelope.timescale_jobs.len(),
            continuous_aggregates = envelope.continuous_aggregates.len(),
            "cycle done"
        );
        (envelope, complete)
    }

    /// Fold in the dedup state deferred during the cycle whose batch the
    /// server just acked: interned query texts and changed schema/column-stats
    /// hashes become permanent, so they aren't re-shipped next cycle.
    pub fn commit_sent(&mut self) {
        self.fingerprints.commit_sent();
        for c in &mut self.collectors {
            c.commit_sent();
        }
    }

    /// Discard the dedup state staged during a cycle whose batch never
    /// landed, so its rows re-emit next cycle. The fingerprint cache keeps its
    /// pending texts until an ack, so only the collectors roll back here.
    pub fn rollback_unsent(&mut self) {
        for c in &mut self.collectors {
            c.rollback_unsent();
        }
    }

    /// Runs every collector matching `cadence` against a freshly-acquired
    /// cluster connection (for Scope::Cluster collectors) and a fan-out of
    /// per-DB connections (for Scope::PerDatabase). Mutates the shared
    /// envelope in place - every due cadence appends into the same envelope,
    /// removing the need for a downstream merge step.
    async fn run_phase(
        &mut self,
        envelope: &mut proto::IngestEnvelope,
        cadence: Cadence,
    ) -> Result<()> {
        let connection = self.cluster_pool.get().await;
        envelope.connection_probe = Some(proto::ConnectionProbe {
            sampled_at_unix_micros: crate::clock::now_micros(),
            reachable: connection.is_ok(),
        });
        let cluster = connection.context("acquiring cluster connection")?;
        let q = Querier::new(cluster, &self.marker, self.statement_timeout_ms);

        for c in &mut self.collectors {
            if c.scope() != Scope::Cluster || c.cadence() != cadence {
                continue;
            }
            let mut ctx = CollectCtx {
                server_name: &self.name,
                querier: &q,
                caps: &self.caps,
                database: None,
                sampled_at: SystemTime::now(),
                fingerprints: &mut self.fingerprints,
                envelope,
                statements_timeout_ms: self.statements_timeout_ms,
            };
            let outcome = c.collect(&mut ctx).await;
            self.cluster_outcomes
                .lock()
                .unwrap()
                .insert(c.name(), (Instant::now(), outcome.is_ok()));
            if let Err(e) = outcome {
                warn!(
                    server = %self.name,
                    collector = c.name(),
                    error = ?e,
                    "cluster collector failed"
                );
            }
        }

        let vacuum_only = {
            let mut due = self
                .collectors
                .iter()
                .filter(|c| c.scope() != Scope::Cluster && c.cadence() == cadence)
                .peekable();
            if due.peek().is_none() {
                return Ok(());
            }
            due.all(|c| c.scope() == Scope::VacuumingDatabase)
        };
        let dbs = if vacuum_only {
            let at = crate::clock::now_micros();
            // Visibility is cluster-wide, but pg_class and pg_inherits are local.
            let rows = q
                .query(
                    "SELECT datname::text, oid IN (SELECT datid FROM pg_stat_progress_vacuum WHERE datid IS NOT NULL)
                 FROM pg_database WHERE NOT datistemplate AND datallowconn ORDER BY datname",
                    &[],
                )
                .await?;
            let mut active = Vec::new();
            for row in rows {
                let db: String = row.get(0);
                if self.db_filter.keep(&db) {
                    if row.get::<_, bool>(1) {
                        active.push(db);
                    } else {
                        envelope.empty_reads.push(proto::EmptyRead {
                            source: "vacuum_progress".into(),
                            database: db,
                            sampled_at_unix_micros: at,
                        });
                    }
                }
            }
            self.failed_dbs
                .retain(|_, when| when.elapsed() < FAILED_DB_BACKOFF);
            active
        } else {
            let at = crate::clock::now_micros();
            let rows = q
                .query(
                    "SELECT datname::text, oid, datallowconn, age(datfrozenxid)::int8,
                       mxid_age(datminmxid)::int8, datconnlimit FROM pg_database
                       WHERE NOT datistemplate ORDER BY datname",
                    &[],
                )
                .await?;
            let mut dbs = Vec::new();
            let mut databases = Vec::new();
            for row in rows {
                let name: String = row.get(0);
                if !self.db_filter.keep(&name)
                    || (!row.get::<_, bool>(2) && matches!(self.db_filter, DbFilter::AutoExcept(_)))
                {
                    continue;
                }
                if row.get::<_, bool>(2) {
                    dbs.push(name.clone());
                }
                databases.push(proto::MonitoredDatabase {
                    name,
                    oid: row.get(1),
                    xid_age: row.get(3),
                    multixact_age: row.get(4),
                    connection_limit: row.get(5),
                    ..Default::default()
                });
            }
            envelope.database_inventory = Some(proto::DatabaseInventory {
                sampled_at_unix_micros: at,
                databases,
            });
            // Only an exhaustive scan is authoritative for cache eviction.
            let live: HashSet<&str> = dbs.iter().map(String::as_str).collect();
            self.per_db_pools.retain(|db, _| live.contains(db.as_str()));
            self.failed_dbs.retain(|db, when| {
                when.elapsed() < FAILED_DB_BACKOFF && live.contains(db.as_str())
            });
            for c in &mut self.collectors {
                c.prune_databases(&live);
            }
            dbs
        };

        let inventory_indices: HashMap<String, usize> = envelope
            .database_inventory
            .iter()
            .flat_map(|inventory| inventory.databases.iter().enumerate())
            .map(|(index, db)| (db.name.clone(), index))
            .collect();
        let total_dbs = dbs.len();
        info!(server = %self.name, databases = total_dbs, ?cadence, "scanning per-DB collectors");

        for (i, db) in dbs.iter().enumerate() {
            let db_started = Instant::now();
            let client = self.per_db_client(db).await;
            if vacuum_only {
                // Only Full keeps a standing connection per database. The Activity
                // worker needs this connection for the current vacuum probe alone.
                self.per_db_pools.remove(db);
            }
            let Some(client) = client else {
                continue;
            };
            let member_index = inventory_indices.get(db).copied();
            if let (Some(inventory), Some(index)) = (&mut envelope.database_inventory, member_index)
            {
                inventory.databases[index].reachable = true;
            }
            let dq = Querier::new(client, &self.marker, self.statement_timeout_ms);
            let local_caps;
            let caps = if cadence == Cadence::Full {
                local_caps = match self.caps.for_database(&dq).await {
                    Ok(caps) => caps,
                    Err(error) => {
                        if let (Some(inventory), Some(index)) =
                            (&mut envelope.database_inventory, member_index)
                        {
                            inventory.databases[index]
                                .failed_collectors
                                .push("capabilities".into());
                        }
                        warn!(database = %db, %error, "database capability probe failed");
                        continue;
                    }
                };
                if let (Some(inventory), Some(index)) =
                    (&mut envelope.database_inventory, member_index)
                {
                    inventory.databases[index].timescale_installed =
                        Some(local_caps.has("timescaledb"));
                }
                &local_caps
            } else {
                &self.caps
            };
            let mut totals: Vec<(&'static str, usize)> = Vec::new();
            for c in &mut self.collectors {
                if c.scope() == Scope::Cluster || c.cadence() != cadence || !c.enabled_for(caps) {
                    continue;
                }
                let mut ctx = CollectCtx {
                    server_name: &self.name,
                    querier: &dq,
                    caps,
                    database: Some(db.as_str()),
                    sampled_at: SystemTime::now(),
                    fingerprints: &mut self.fingerprints,
                    envelope,
                    statements_timeout_ms: self.statements_timeout_ms,
                };
                match c.collect(&mut ctx).await {
                    Ok(n) => totals.push((c.name(), n)),
                    Err(e) => {
                        if let (Some(inventory), Some(index)) =
                            (&mut envelope.database_inventory, member_index)
                        {
                            inventory.databases[index]
                                .failed_collectors
                                .push(c.name().to_owned());
                        }
                        warn!(server = %self.name, database = %db, collector = c.name(), error = ?e, "per-DB collector failed");
                    }
                }
            }
            info!(
                server = %self.name, database = %db,
                progress = format!("{}/{}", i + 1, total_dbs),
                ?cadence,
                rows = ?totals,
                elapsed_ms = db_started.elapsed().as_millis() as u64,
                "per-DB collectors done"
            );
        }
        Ok(())
    }

    /// Probe the server again and update the collectors when its capabilities change.
    async fn refresh_capabilities(&mut self) -> Result<()> {
        let conn = self.cluster_pool.get().await?;
        let q = Querier::new(conn, &self.marker, self.statement_timeout_ms);
        let fresh = Capabilities::detect(&q).await?;
        let added: Vec<_> = fresh.extensions.difference(&self.caps.extensions).collect();
        let removed: Vec<_> = self.caps.extensions.difference(&fresh.extensions).collect();
        let changed = !added.is_empty() || !removed.is_empty();
        if changed {
            info!(server = %self.name, ?added, ?removed, "capabilities refreshed");
        }
        self.caps = fresh;
        if changed {
            self.collectors = build_collectors(&self.caps, self.collect_column_stats);
        }
        Ok(())
    }

    /// Lazy-init a pool for the given database and return a checked-out
    /// client. Returns `None` on connection failure - the database goes
    /// into the negative cache for `FAILED_DB_BACKOFF` and is silently
    /// skipped on subsequent cycles until the window expires.
    async fn per_db_client(&mut self, db: &str) -> Option<deadpool_postgres::Object> {
        if let Some(failed_at) = self.failed_dbs.get(db) {
            if failed_at.elapsed() < FAILED_DB_BACKOFF {
                return None;
            }
            self.failed_dbs.remove(db);
        }
        let tick = self.per_db_clock;
        self.per_db_clock += 1;
        let pool = match self.per_db_pools.get_mut(db) {
            Some(entry) => {
                entry.last_used = tick;
                entry.pool.clone()
            }
            None => {
                if self.per_db_pools.len() >= MAX_PER_DB_POOLS {
                    if let Some(lru) = self
                        .per_db_pools
                        .iter()
                        .min_by_key(|(_, e)| e.last_used)
                        .map(|(k, _)| k.clone())
                    {
                        self.per_db_pools.remove(&lru);
                    }
                }
                match build_pool(&self.base_cfg, Some(db), &self.tls) {
                    Ok(p) => {
                        self.per_db_pools.insert(
                            db.to_string(),
                            PoolEntry {
                                pool: p.clone(),
                                last_used: tick,
                            },
                        );
                        p
                    }
                    Err(e) => {
                        warn!(
                            server = %self.name, database = %db, error = ?e,
                            "failed to build per-DB pool; backing off 5m"
                        );
                        self.failed_dbs.insert(db.to_string(), Instant::now());
                        return None;
                    }
                }
            }
        };
        match pool.get().await {
            Ok(c) => {
                self.failed_dbs.remove(db);
                Some(c)
            }
            Err(e) => {
                warn!(
                    server = %self.name, database = %db, error = %e,
                    "cannot connect to database (missing CONNECT, pg_hba rejection, or recently dropped); backing off 5m"
                );
                self.failed_dbs.insert(db.to_string(), Instant::now());
                None
            }
        }
    }
}

/// List databases that match the configured database filter.
pub async fn target_databases(cluster: &Querier<'_>, filter: &DbFilter) -> Result<Vec<String>> {
    let rows = cluster
        .query(
            "SELECT datname::text FROM pg_database
             WHERE datistemplate = false AND datallowconn = true
             ORDER BY datname",
            &[],
        )
        .await
        .context("listing databases")?;
    Ok(rows
        .into_iter()
        .map(|r| r.get::<_, String>(0))
        .filter(|n| filter.keep(n))
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio_postgres::NoTls;

    async fn database_name(dsn: &str) -> String {
        let (client, connection) = tokio_postgres::connect(dsn, NoTls).await.unwrap();
        tokio::spawn(connection);
        client
            .query_one("SELECT current_database()", &[])
            .await
            .unwrap()
            .get(0)
    }

    async fn test_agent(dsn: &str, databases: Vec<String>) -> Orchestrator {
        let mut cfg: ServerConfig = toml::from_str("name='test'\ndsn=''\ntoken='test'").unwrap();
        cfg.dsn = dsn.to_owned();
        cfg.databases = Some(databases);
        let _ = rustls::crypto::ring::default_provider().install_default();
        Orchestrator::new(&cfg).await.unwrap()
    }
    #[tokio::test]
    async fn failing_extended_helper_still_delivers_scalar_statistics() -> anyhow::Result<()> {
        let Ok(dsn) = std::env::var("PGEYE_TEST_DSN") else {
            return Ok(());
        };
        let (owner, connection) = tokio_postgres::connect(&dsn, NoTls).await?;
        tokio::spawn(connection);
        let db = format!("pgeye_stats_{}", uuid::Uuid::new_v4().simple());
        owner
            .batch_execute(&format!("CREATE DATABASE {db}"))
            .await?;
        let result = async {
            let mut config: tokio_postgres::Config = dsn.parse()?;
            let (fixture, conn) = config.dbname(&db).connect(NoTls).await?;
            tokio::spawn(conn);
            fixture
                .batch_execute(
                    "CREATE TABLE pairs (a int, b int);
                 INSERT INTO pairs VALUES (1, 1), (2, 2);
                 ANALYZE pairs;
                 CREATE SCHEMA pgeye;
                 CREATE FUNCTION pgeye.get_extended_stats() RETURNS int
                     LANGUAGE sql SECURITY DEFINER AS 'SELECT 1';",
                )
                .await?;
            let mut agent = test_agent(&dsn, vec![db.clone()]).await;
            let (envelope, _) = agent.run_cycle(&[Cadence::Full]).await;
            Ok::<_, anyhow::Error>(envelope)
        }
        .await;
        owner
            .batch_execute(&format!("DROP DATABASE {db} WITH (FORCE)"))
            .await?;
        let envelope = result?;
        let member = &envelope.database_inventory.unwrap().databases[0];
        assert!(member
            .failed_collectors
            .iter()
            .any(|name| name == "extended_stats"));
        assert_eq!(member.extended_stats_via_helper, None);
        let snapshot = envelope
            .column_stats
            .iter()
            .find(|s| s.relation == "pairs")
            .unwrap();
        assert_eq!(snapshot.columns.len(), 2);
        assert_eq!(snapshot.extended_stats_via_helper, None);
        Ok(())
    }

    /// Drop a publication between full scans and check the resulting catalog evidence.
    #[tokio::test]
    async fn full_scan_reports_the_catalog_after_dropping_a_publication() {
        let Ok(dsn) = std::env::var("PGEYE_TEST_PLAIN_DSN") else {
            return;
        };
        let database = database_name(&dsn).await;
        let mut agent = test_agent(&dsn, vec![database.clone()]).await;
        let (owner, connection) = tokio_postgres::connect(&dsn, NoTls).await.unwrap();
        tokio::spawn(connection);
        let name = format!("pgeye_pub_{}", uuid::Uuid::new_v4().simple());
        owner
            .batch_execute(&format!("CREATE PUBLICATION {name}"))
            .await
            .unwrap();
        let (before, _) = agent.run_cycle(&[Cadence::Full]).await;
        owner
            .batch_execute(&format!("DROP PUBLICATION {name}"))
            .await
            .unwrap();
        let empty: bool = owner
            .query_one("SELECT NOT EXISTS (SELECT FROM pg_publication)", &[])
            .await
            .unwrap()
            .get(0);
        let (after, _) = agent.run_cycle(&[Cadence::Full]).await;
        let has_test_pub = |env: &proto::IngestEnvelope| {
            env.publications
                .iter()
                .any(|p| p.database == database && p.pubname == name)
        };
        let reported_empty = |env: &proto::IngestEnvelope| {
            env.empty_reads.iter().any(|r| {
                r.source == "publications" && r.database == database && r.sampled_at_unix_micros > 0
            })
        };
        assert!(has_test_pub(&before));
        assert!(!reported_empty(&before));
        assert!(!has_test_pub(&after));
        assert_eq!(reported_empty(&after), empty);
    }
    /// Run a short collection cycle and inspect which database pools it opens.
    #[tokio::test]
    async fn short_cadences_do_not_open_idle_database_pools() {
        let Ok(dsn) = std::env::var("PGEYE_TEST_PLAIN_DSN") else {
            return;
        };
        let database = database_name(&dsn).await;
        let mut agent = test_agent(&dsn, vec![database.clone()]).await;
        agent.run_cycle(&[Cadence::Metrics]).await;
        assert!(agent.per_db_pools.is_empty());
        let (envelope, _) = agent.run_cycle(&[Cadence::Activity]).await;
        assert!(agent.per_db_pools.is_empty());
        assert!(envelope
            .empty_reads
            .iter()
            .any(|read| read.source == "vacuum_progress" && read.database == database));
    }
    /// Compare collection results for permanent and temporary relations.
    #[tokio::test]
    async fn table_collectors_only_emit_the_permanent_relation() {
        let Ok(dsn) = std::env::var("PGEYE_TEST_DSN") else {
            return;
        };
        let (owner, connection) = tokio_postgres::connect(&dsn, NoTls).await.unwrap();
        tokio::spawn(connection);
        let name = format!("pgeye_scope_{}", uuid::Uuid::new_v4().simple());
        owner
            .batch_execute(&format!(
                "CREATE TABLE public.{name} (id integer PRIMARY KEY);
             CREATE TEMP TABLE {name} (id integer PRIMARY KEY)"
            ))
            .await
            .unwrap();
        let mut agent = test_agent(&dsn, vec![database_name(&dsn).await]).await;
        let (env, _) = agent.run_cycle(&[Cadence::Full]).await;
        owner
            .batch_execute(&format!("DROP TABLE public.{name}"))
            .await
            .unwrap();
        let source_epoch = env
            .tables
            .iter()
            .find(|row| row.relation == name)
            .unwrap()
            .source_epoch;
        assert_ne!(source_epoch, 0);
        assert!(env
            .table_io
            .iter()
            .all(|row| row.source_epoch == source_epoch));
        assert!(env
            .index_usage
            .iter()
            .all(|row| row.source_epoch == source_epoch));
        let tables: Vec<_> = env
            .tables
            .iter()
            .filter(|r| r.relation == name)
            .map(|r| &r.schema)
            .collect();
        let io: Vec<_> = env
            .table_io
            .iter()
            .filter(|r| r.relation == name)
            .map(|r| &r.schema)
            .collect();
        let indexes: Vec<_> = env
            .index_usage
            .iter()
            .filter(|r| r.relation == name)
            .map(|r| &r.schema)
            .collect();
        for (source, schemas) in [
            ("tables", tables),
            ("table_io", io),
            ("index_usage", indexes),
        ] {
            assert_eq!(schemas, ["public"], "{source}");
        }
    }
    #[tokio::test]
    async fn captures_planner_schema_metadata() {
        let Ok(dsn) = std::env::var("PGEYE_TEST_PLAIN_DSN") else {
            return;
        };
        let (owner, connection) = tokio_postgres::connect(&dsn, NoTls).await.unwrap();
        tokio::spawn(connection);
        // Isolate the scan from concurrent DDL in other collector tests.
        let db = format!("fidelity_{}", uuid::Uuid::new_v4().simple());
        owner
            .batch_execute(&format!("CREATE DATABASE {db} TEMPLATE template0"))
            .await
            .unwrap();
        owner
            .batch_execute(&format!("ALTER DATABASE {db} SET DateStyle = 'SQL, DMY'"))
            .await
            .unwrap();
        let mut config: tokio_postgres::Config = dsn.parse().unwrap();
        let (fixture, connection) = config.dbname(&db).connect(NoTls).await.unwrap();
        tokio::spawn(connection);
        let version: i32 = owner
            .query_one("SELECT current_setting('server_version_num')::integer", &[])
            .await
            .unwrap()
            .get(0);
        let virtual_col = if version >= 180000 {
            ", v int GENERATED ALWAYS AS (n+1) VIRTUAL"
        } else {
            ""
        };
        fixture
            .batch_execute(&format!(
                r#"
            CREATE TABLE public.items (
                id int GENERATED ALWAYS AS IDENTITY, n int DEFAULT 41 CHECK (n >= 0),
                total int GENERATED ALWAYS AS (n+1) STORED, label text COLLATE "C"
                CHECK (label <> 'private-fixture') {virtual_col}, starts_on date DEFAULT DATE '2026-04-03'
            );
            ALTER TABLE public.items ENABLE ROW LEVEL SECURITY;
            CREATE TABLE public.events (k int, v int) PARTITION BY HASH(k, abs(v));
            CREATE TABLE public.tenants (k int, tenant text)
                PARTITION BY HASH(k, (tenant = 'private-fixture'));
            CREATE TABLE public.words (k text) PARTITION BY RANGE(k COLLATE "C" text_pattern_ops);
            CREATE TABLE public.words_parent(k int);
            CREATE TABLE public.child () INHERITS (public.words_parent);
        "#
            ))
            .await
            .unwrap();
        let mut agent = test_agent(&dsn, vec![db.clone()]).await;
        let (batch, _) = agent.run_cycle(&[Cadence::Full]).await;
        drop(fixture);
        drop(agent);
        owner
            .batch_execute(&format!("DROP DATABASE {db} WITH (FORCE)"))
            .await
            .unwrap();
        let table = |name: &str| {
            batch
                .relation_schemas
                .iter()
                .find(|r| r.database == db && r.relation == name)
                .unwrap()
        };
        let items = table("items");
        assert_eq!(items.columns[0].identity, "a");
        assert_eq!(items.columns[1].default_expr, "41");
        assert_eq!(items.columns[2].generated, "s");
        assert_eq!(items.columns[3].collation, "C");
        if version >= 180000 {
            assert_eq!(items.columns[4].generated, "v");
        }
        assert_eq!(
            items.columns.last().unwrap().default_expr,
            "'2026-04-03'::date"
        );
        assert_eq!(items.checks.len(), 1);
        assert!(items.checks[0].expression.contains("n >= 0"));
        assert!(items.checks_incomplete);
        assert!(!format!("{items:?}").contains("private-fixture"));
        let tenants = table("tenants");
        assert!(tenants.partition_definition.is_empty());
        assert!(!tenants.planner_limitations.is_empty());
        assert!(!format!("{tenants:?}").contains("private-fixture"));
        for (name, definition) in [("events", "abs(v)"), ("words", "text_pattern_ops")] {
            let rel = table(name);
            assert!(rel.planner_limitations.is_empty(), "{name}");
            assert!(rel.partition_definition.contains(definition), "{name}");
        }
        for (name, limitation) in [
            ("items", "row-level security"),
            ("words_parent", "ordinary inheritance"),
            ("child", "ordinary inheritance"),
        ] {
            assert_eq!(table(name).planner_limitations, [limitation], "{name}");
        }
    }

    /// Advance the transaction clock between two scans of an unchanged table.
    #[tokio::test]
    async fn transaction_age_advances_without_resending_the_schema() {
        let Ok(dsn) = std::env::var("PGEYE_TEST_PLAIN_DSN") else {
            return;
        };
        let (owner, connection) = tokio_postgres::connect(&dsn, NoTls).await.unwrap();
        tokio::spawn(connection);
        let name = format!("pgeye_age_{}", uuid::Uuid::new_v4().simple());
        owner
            .batch_execute(&format!("CREATE TABLE public.{name} (id integer)"))
            .await
            .unwrap();
        let mut agent = test_agent(&dsn, vec![database_name(&dsn).await]).await;
        let (first, _) = agent.run_cycle(&[Cadence::Full]).await;
        agent.commit_sent();
        owner
            .batch_execute("SELECT pg_current_xact_id()")
            .await
            .unwrap();
        let (second, _) = agent.run_cycle(&[Cadence::Full]).await;
        owner
            .batch_execute(&format!("DROP TABLE public.{name}"))
            .await
            .unwrap();

        let age = |env: &proto::IngestEnvelope| {
            env.tables
                .iter()
                .find(|t| t.relation == name)
                .unwrap()
                .frozen_xid_age
                .unwrap()
        };
        assert!(age(&second) > age(&first));
        assert!(first.relation_schemas.iter().any(|s| s.relation == name));
        assert!(!second.relation_schemas.iter().any(|s| s.relation == name));
    }

    /// Start with a plain connection and inspect the timeout and read-only state inside a read.
    #[tokio::test]
    async fn each_read_enforces_its_settings_on_an_unconfigured_session() {
        let Ok(dsn) = std::env::var("PGEYE_TEST_PLAIN_DSN") else {
            return;
        };
        let agent = test_agent(&dsn, vec![]).await;
        let conn = agent.cluster_pool.get().await.unwrap();
        conn.batch_execute("SET default_transaction_read_only = off; SET statement_timeout = 0")
            .await
            .unwrap();
        let q = Querier::new(conn, "/* test */ ", 1300);
        let sql =
            "SELECT current_setting('transaction_read_only'), current_setting('statement_timeout')";
        let row = q.query_one(sql, &[]).await.unwrap();
        assert_eq!(row.get::<_, String>(0), "on");
        assert_eq!(row.get::<_, String>(1), "1300ms");
        let row = q
            .query_with_timeout(sql, &[], 2200)
            .await
            .unwrap()
            .remove(0);
        assert_eq!(row.get::<_, String>(1), "2200ms");
        let err = q
            .query("CREATE TABLE pgeye_read_only_probe (n int)", &[])
            .await
            .unwrap_err();
        assert_eq!(
            err.code(),
            Some(&tokio_postgres::error::SqlState::READ_ONLY_SQL_TRANSACTION)
        );
        let row = q.query_opt(sql, &[]).await.unwrap().unwrap();
        assert_eq!(row.get::<_, String>(1), "1300ms");
    }
    /// Collect twice and compare statement samples with their dictionary entries.
    #[tokio::test]
    async fn metrics_keep_counting_known_statements_without_resending_text() {
        let Ok(dsn) = std::env::var("PGEYE_TEST_DSN") else {
            return;
        };
        let (owner, connection) = tokio_postgres::connect(&dsn, NoTls).await.unwrap();
        tokio::spawn(connection);
        owner
            .batch_execute("CREATE EXTENSION IF NOT EXISTS pg_stat_statements")
            .await
            .unwrap();
        let sql = "SELECT array_dims(ARRAY[37, 84]) AS pgeye_fingerprint_cache_test";
        owner.query_one(sql, &[]).await.unwrap();
        let database = database_name(&dsn).await;
        let mut agent = test_agent(&dsn, vec![database.clone()]).await;
        let (first, _) = agent.run_cycle(&[Cadence::Metrics]).await;
        let fp = first
            .statement_dictionary
            .iter()
            .find(|s| {
                s.normalized_text
                    .contains("AS pgeye_fingerprint_cache_test")
            })
            .unwrap()
            .fingerprint;
        let calls = |env: &proto::IngestEnvelope| {
            env.statements
                .iter()
                .find(|s| s.database == database && s.fingerprint == fp)
                .unwrap()
                .calls
        };
        agent.commit_sent();
        owner.query_one(sql, &[]).await.unwrap();
        let (second, _) = agent.run_cycle(&[Cadence::Metrics]).await;
        assert!(calls(&second) > calls(&first));
        assert!(second
            .statement_dictionary
            .iter()
            .all(|s| s.fingerprint != fp));
    }
    /// Lock one index and check which table sizes the collector can still report.
    #[tokio::test]
    async fn sizes_skip_heaps_with_locked_indexes_and_keep_other_tables() {
        let Ok(dsn) = std::env::var("PGEYE_TEST_PLAIN_DSN") else {
            return;
        };
        let mut agent = test_agent(&dsn, vec![database_name(&dsn).await]).await;
        agent.collectors.retain(|c| c.name() == "relation_sizes");
        agent.statement_timeout_ms = 1500;
        let (owner, conn) = tokio_postgres::connect(&dsn, NoTls).await.unwrap();
        tokio::spawn(conn);
        let name = format!("pgeye_size_{}", uuid::Uuid::new_v4().simple());
        let neighbor = format!("{name}_ok");
        let toasted = format!("{name}_text");
        owner
            .batch_execute(&format!(
                "CREATE TABLE {name} (id int PRIMARY KEY); CREATE TABLE {neighbor} (id int); CREATE TABLE {toasted} (v text)"
            ))
            .await
            .unwrap();
        let toast: String = owner
            .query_one(
                "SELECT indexrelid::regclass::text FROM pg_index JOIN pg_class ON indrelid = reltoastrelid WHERE oid = to_regclass($1)",
                &[&toasted],
            )
            .await
            .unwrap()
            .get(0);
        owner
            .batch_execute(&format!(
                "BEGIN; REINDEX INDEX {name}_pkey; REINDEX INDEX {toast}"
            ))
            .await
            .unwrap();
        let (env, _) = agent.run_cycle(&[Cadence::Full]).await;
        owner
            .batch_execute(&format!(
                "ROLLBACK; DROP TABLE {name}, {neighbor}, {toasted}"
            ))
            .await
            .unwrap();
        assert!(env.relation_sizes.iter().any(|r| r.relation == neighbor));
        assert!(!env
            .relation_sizes
            .iter()
            .any(|r| r.relation == name || r.relation == toasted));
    }
    /// Check how chunk indexes map to parent indexes with distinct predicates and expressions.
    #[tokio::test]
    async fn chunk_indexes_match_parent_predicates_and_expressions() {
        let Ok(dsn) = std::env::var("PGEYE_TEST_DSN") else {
            return;
        };
        let mut agent = test_agent(&dsn, vec![database_name(&dsn).await]).await;
        agent
            .collectors
            .retain(|c| matches!(c.name(), "index_usage" | "index_sizes"));
        let (owner, conn) = tokio_postgres::connect(&dsn, NoTls).await.unwrap();
        tokio::spawn(conn);
        let name = format!("ix{}", &uuid::Uuid::new_v4().simple().to_string()[..8]);
        owner
            .batch_execute(&format!(
                "CREATE TABLE {name}(ts timestamptz, v int);
             SELECT create_hypertable('{name}', 'ts');
             CREATE INDEX {name}_a ON {name}((v + 1)) WHERE v > 0;
             CREATE INDEX {name}_b ON {name}((v + 1)) WHERE v < 0;
             CREATE INDEX {name}_c ON {name}((v - 1)) WHERE v > 0;
             INSERT INTO {name} VALUES (now(), 8)"
            ))
            .await
            .unwrap();
        let (env, _) = agent.run_cycle(&[Cadence::Full]).await;
        owner
            .batch_execute(&format!("DROP TABLE {name}"))
            .await
            .unwrap();
        for suffix in ["a", "b", "c"] {
            let parent = format!("{name}_{suffix}");
            let sizes: Vec<_> = env
                .index_sizes
                .iter()
                .filter(|r| r.parent_relation == name && r.index_name.ends_with(&parent))
                .collect();
            let usage: Vec<_> = env
                .index_usage
                .iter()
                .filter(|r| r.parent_relation == name && r.index_name.ends_with(&parent))
                .collect();
            assert_eq!(sizes.len(), 1);
            assert_eq!(usage.len(), 1);
            assert_eq!(sizes[0].parent_index_name, parent);
            assert_eq!(usage[0].parent_index_name, parent);
        }
    }
    /// Run from each database and check that only the TimescaleDB database reports hypertables.
    #[tokio::test]
    async fn mixed_database_extensions() {
        let (Ok(ts), Ok(plain)) = (
            std::env::var("PGEYE_TEST_DSN"),
            std::env::var("PGEYE_TEST_PLAIN_DSN"),
        ) else {
            return;
        };
        let ts_db = database_name(&ts).await;
        let plain_db = database_name(&plain).await;
        for entry in [&ts, &plain] {
            let mut agent = test_agent(entry, vec![ts_db.clone(), plain_db.clone()]).await;
            let (env, _) = agent.run_cycle(&[Cadence::Full]).await;
            let hypertables: HashSet<_> = env
                .hypertables
                .iter()
                .map(|r| &r.database)
                .chain(
                    env.empty_reads
                        .iter()
                        .filter(|r| r.source == "hypertables")
                        .map(|r| &r.database),
                )
                .collect();
            assert_eq!(hypertables, HashSet::from([&ts_db]));
            let sizes: HashSet<_> = env
                .relation_sizes
                .iter()
                .map(|r| &r.database)
                .chain(
                    env.empty_reads
                        .iter()
                        .filter(|r| r.source == "relation_sizes")
                        .map(|r| &r.database),
                )
                .collect();
            assert_eq!(sizes, HashSet::from([&ts_db, &plain_db]));
        }
    }
}
