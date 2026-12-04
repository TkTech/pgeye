use anyhow::Context;
use clap::Parser;
use prost::Message;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;
use std::time::Duration;
use tokio::time;
use tracing::{error, info, warn};
use uuid::Uuid;

mod capabilities;
mod clock;
mod collectors;
mod config;
mod orchestrator;
mod pool;
mod proto;
mod querier;
mod redaction;
mod sender;
mod setup;

use collectors::Cadence;
use config::{Config, ServerConfig};
use orchestrator::Orchestrator;
use sender::Sender;

/// Must match IngestEnvelope.protocol_version in agent/proto/pgeye.proto.
const PROTOCOL_VERSION: u32 = 9;

/// Soft byte limit shared by all repeated fields in an envelope.
const CHUNK_MAX_BYTES: usize = 2 * 1024 * 1024;
const CHUNK_MAX_ROWS: usize = 20_000;

#[derive(Parser)]
#[command(
    name = "pgeye-agent",
    version,
    about = "Collects pg_stat_* telemetry and pushes it to pgeye."
)]
struct Cli {
    /// Path to the TOML configuration file.
    #[arg(
        short,
        long,
        default_value = "pgeye-agent.toml",
        env = "PGEYE_AGENT_CONFIG"
    )]
    config: PathBuf,
    /// Run one collection cycle and exit. Useful for ad-hoc testing.
    #[arg(long)]
    once: bool,
    /// Print the optional SQL a superuser installs for full column-statistics
    /// coverage, then exit. Connects only to enumerate the monitored
    /// databases; it never executes anything.
    #[arg(long)]
    print_setup_sql: bool,
}

#[tokio::main]
/// Start each configured server and supervise its collection tasks.
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "pgeye_agent=info".into()),
        )
        .init();

    rustls::crypto::ring::default_provider()
        .install_default()
        .map_err(|_| anyhow::anyhow!("failed to install rustls ring crypto provider"))?;

    let cli = Cli::parse();
    let cfg = Config::load(&cli.config)
        .with_context(|| format!("loading config from {}", cli.config.display()))?;

    if cli.print_setup_sql {
        return setup::print_setup_sql(&cfg).await;
    }

    let agent_version = env!("CARGO_PKG_VERSION").to_string();
    info!(
        servers = cfg.servers.len(),
        endpoint = %reqwest::Url::parse(&cfg.endpoint)?.origin().ascii_serialization(),
        %agent_version,
        "pgeye-agent starting"
    );

    let (shutdown_tx, shutdown) = tokio::sync::watch::channel(false);
    let endpoint = Arc::new(cfg.endpoint);
    let mut set = tokio::task::JoinSet::new();
    for server_cfg in cfg.servers {
        let endpoint = endpoint.clone();
        let agent_version = agent_version.clone();
        let once = cli.once;
        let shutdown = shutdown.clone();
        set.spawn(async move {
            let server_name = server_cfg.name.clone();
            run_server_loop(server_cfg, endpoint, agent_version, once, shutdown)
                .await
                .with_context(|| format!("collecting server {server_name}"))
        });
    }

    let mut failures = 0;
    let signal = shutdown_signal();
    tokio::pin!(signal);
    let mut deadline = None;
    while !set.is_empty() {
        let res = tokio::select! {
            res = set.join_next() => res.expect("server task exists"),
            signal = &mut signal, if deadline.is_none() => {
                signal?;
                shutdown_tx.send_replace(true);
                info!("shutting down after in-flight uploads");
                deadline = Some(time::Instant::now() + Duration::from_secs(20));
                continue;
            }
            _ = async { time::sleep_until(deadline.expect("guarded deadline")).await }, if deadline.is_some() => {
                anyhow::bail!("timed out waiting for in-flight collections to finish");
            }
        };
        match res {
            Ok(Ok(())) => continue,
            Ok(Err(e)) => error!(error = ?e, "server loop exited with error"),
            Err(e) => error!(error = ?e, "server task failed"),
        }
        failures += 1;
    }
    if cli.once && failures > 0 {
        anyhow::bail!("{failures} server collection task(s) failed");
    }
    Ok(())
}

/// Wait for an operating system shutdown signal.
async fn shutdown_signal() -> std::io::Result<()> {
    #[cfg(unix)]
    {
        use tokio::signal::unix::{signal, SignalKind};
        let mut term = signal(SignalKind::terminate())?;
        tokio::select! {
            _ = term.recv() => Ok(()),
            result = tokio::signal::ctrl_c() => result,
        }
    }
    #[cfg(not(unix))]
    tokio::signal::ctrl_c().await
}

/// Supervise one server and deliver samples on each configured collection cadence.
async fn run_server_loop(
    server_cfg: ServerConfig,
    endpoint: Arc<String>,
    agent_version: String,
    once: bool,
    mut shutdown: tokio::sync::watch::Receiver<bool>,
) -> anyhow::Result<()> {
    let agent_id = Uuid::new_v4();
    let sender = Sender::new(
        endpoint.as_str().to_string(),
        server_cfg.token.clone(),
        shutdown.clone(),
    )?;
    let sequence = AtomicU64::new(1);
    info!(server = %server_cfg.name, %agent_id, "spawning server collector");

    let mut orchestrator = {
        let mut backoff = Duration::from_secs(5);
        loop {
            let built = tokio::select! {
                biased;
                _ = shutdown.changed() => return Ok(()),
                result = Orchestrator::new(&server_cfg) => result,
            };
            match built {
                Ok(o) => break o,
                Err(e) if once => {
                    return Err(e).with_context(|| {
                        format!("constructing orchestrator for server {}", server_cfg.name)
                    });
                }
                Err(e) => {
                    error!(
                        server = %server_cfg.name, error = ?e,
                        "orchestrator construction failed; retrying in {backoff:?}",
                    );
                    // A startup failure may be a capability or configuration problem.
                    // Only label failed pool acquisition as a reachability observation.
                    if e.chain().any(|cause| {
                        cause.to_string() == "acquiring cluster connection for capability probe"
                    }) {
                        let report = proto::IngestEnvelope {
                            connection_probe: Some(proto::ConnectionProbe {
                                sampled_at_unix_micros: crate::clock::now_micros(),
                                reachable: false,
                            }),
                            ..Default::default()
                        };
                        if let Err(send_error) = send_envelope(
                            report,
                            &sender,
                            &agent_id,
                            &agent_version,
                            &sequence,
                            &server_cfg.name,
                        )
                        .await
                        {
                            warn!(error = %send_error, "could not deliver connection probe");
                        }
                    }
                    tokio::select! { _ = shutdown.changed() => return Ok(()), _ = time::sleep(backoff) => {} }
                    backoff = (backoff * 2).min(Duration::from_secs(60));
                }
            }
        }
    };

    let upload = Arc::new(Upload {
        sender,
        agent_id,
        agent_version,
        sequence,
    });
    if once {
        upload.collect(&mut orchestrator, &Cadence::ALL).await?;
        return Ok(());
    }

    let mut workers = tokio::task::JoinSet::new();
    for (cadence, mut worker) in [
        (Cadence::Activity, orchestrator.sibling(&server_cfg)),
        (Cadence::Metrics, orchestrator.sibling(&server_cfg)),
        (Cadence::Full, orchestrator),
    ] {
        let upload = upload.clone();
        let mut shutdown = shutdown.clone();
        workers.spawn(async move {
            let mut retry = Cadence::Activity.interval();
            while !*shutdown.borrow() {
                let started = time::Instant::now();
                let complete = match upload.collect(&mut worker, &[cadence]).await {
                    Ok(complete) => complete,
                    Err(e) => {
                        error!(server = %worker.name(), ?cadence, error = ?e, "upload failed");
                        false
                    }
                };
                let next = if complete {
                    retry = Cadence::Activity.interval();
                    started + cadence.interval()
                } else {
                    let next = time::Instant::now() + retry;
                    retry = (retry * 2).min(cadence.interval());
                    next
                };
                tokio::select! { _ = shutdown.changed() => break, _ = time::sleep_until(next) => {} }

            }
        });
    }
    while let Some(worker) = workers.join_next().await {
        worker?;
    }
    Ok(())
}

struct Upload {
    sender: Sender,
    agent_id: Uuid,
    agent_version: String,
    sequence: AtomicU64,
}

impl Upload {
    /// Commit staged collector state only after the scan reaches the server.
    async fn collect(
        &self,
        worker: &mut Orchestrator,
        cadences: &[Cadence],
    ) -> anyhow::Result<bool> {
        let (envelope, complete) = worker.run_cycle(cadences).await;
        let result = send_envelope(
            envelope,
            &self.sender,
            &self.agent_id,
            &self.agent_version,
            &self.sequence,
            worker.name(),
        )
        .await;
        match result {
            Ok(n) => {
                worker.commit_sent();
                info!(server = %worker.name(), envelopes = n, ?cadences, "cycle delivered");
                Ok(complete)
            }
            Err(error) => {
                worker.rollback_unsent();
                Err(error)
            }
        }
    }
}

/// Send the scan parts in sequence and propagate the first delivery error.
async fn send_envelope(
    template: proto::IngestEnvelope,
    sender: &Sender,
    agent_id: &Uuid,
    agent_version: &str,
    sequence: &AtomicU64,
    server_name: &str,
) -> anyhow::Result<usize> {
    let envelopes = prepare_scan(template, agent_id, agent_version, sequence)?;
    let total = envelopes.len();
    if total > 1 {
        info!(server = %server_name, envelopes = total, "sending envelopes");
    }
    for (i, env) in envelopes.into_iter().enumerate() {
        let ack = sender.send(&env).await?;
        info!(
            server = %server_name,
            progress = format!("{}/{}", i + 1, total),
            accepted = ack.accepted_sequence,
            "envelope acked"
        );
    }
    Ok(total)
}

/// Reserve a separate sequence number for every part before sending any part of the scan.
fn prepare_scan(
    template: proto::IngestEnvelope,
    agent_id: &Uuid,
    agent_version: &str,
    sequence: &AtomicU64,
) -> anyhow::Result<Vec<proto::IngestEnvelope>> {
    let mut parts = chunk_envelope(template);
    let count = u32::try_from(parts.len())?;
    let first = sequence.fetch_add(u64::from(count), Ordering::SeqCst);
    let sealed_at = crate::clock::now_micros();
    for (i, part) in parts.iter_mut().enumerate() {
        part.protocol_version = PROTOCOL_VERSION;
        part.agent_id = agent_id.to_string();
        part.agent_version = agent_version.to_string();
        part.sequence = first + i as u64;
        part.sent_at_unix_micros = sealed_at;
        part.scan_part_index = i as u32;
        part.scan_part_count = count;
    }
    Ok(parts)
}

/// Split repeated rows across requests. Keep the scalar header and singleton records in the first
/// part. A single oversized row stays intact.
fn chunk_envelope(mut env: proto::IngestEnvelope) -> Vec<proto::IngestEnvelope> {
    use std::mem::take;

    let diagnostics = take(&mut env.diagnostics);
    let empty_reads = take(&mut env.empty_reads);
    let statements = take(&mut env.statements);
    let activity = take(&mut env.activity);
    let databases = take(&mut env.databases);
    let tables = take(&mut env.tables);
    let database_sizes = take(&mut env.database_sizes);
    let relation_sizes = take(&mut env.relation_sizes);
    let index_sizes = take(&mut env.index_sizes);
    let relation_schemas = take(&mut env.relation_schemas);
    let index_usage = take(&mut env.index_usage);
    let vacuum_progress = take(&mut env.vacuum_progress);
    let bgwriter = take(&mut env.bgwriter);
    let replication = take(&mut env.replication);
    let io_stats = take(&mut env.io_stats);
    let locks = take(&mut env.locks);
    let table_io = take(&mut env.table_io);
    let replication_slots = take(&mut env.replication_slots);
    let extensions = take(&mut env.extensions);
    let statement_dictionary = take(&mut env.statement_dictionary);
    let hypertables = take(&mut env.hypertables);
    let timescale_jobs = take(&mut env.timescale_jobs);
    let continuous_aggregates = take(&mut env.continuous_aggregates);
    let backend_activity = take(&mut env.backend_activity);
    let logical_decoding = take(&mut env.logical_decoding);
    let publications = take(&mut env.publications);
    let column_stats = take(&mut env.column_stats);
    let sequences = take(&mut env.sequences);

    let mut packer = EnvelopePacker::new(env);
    packer.pack(diagnostics, |e, r| e.diagnostics.push(r));
    packer.pack(empty_reads, |e, r| e.empty_reads.push(r));
    packer.pack(statements, |e, r| e.statements.push(r));
    packer.pack(activity, |e, r| e.activity.push(r));
    packer.pack(databases, |e, r| e.databases.push(r));
    packer.pack(tables, |e, r| e.tables.push(r));
    packer.pack(database_sizes, |e, r| e.database_sizes.push(r));
    packer.pack(relation_sizes, |e, r| e.relation_sizes.push(r));
    packer.pack(index_sizes, |e, r| e.index_sizes.push(r));
    packer.pack(relation_schemas, |e, r| e.relation_schemas.push(r));
    packer.pack(index_usage, |e, r| e.index_usage.push(r));
    packer.pack(vacuum_progress, |e, r| e.vacuum_progress.push(r));
    packer.pack(bgwriter, |e, r| e.bgwriter.push(r));
    packer.pack(replication, |e, r| e.replication.push(r));
    packer.pack(io_stats, |e, r| e.io_stats.push(r));
    packer.pack(locks, |e, r| e.locks.push(r));
    packer.pack(table_io, |e, r| e.table_io.push(r));
    packer.pack(replication_slots, |e, r| e.replication_slots.push(r));
    packer.pack(extensions, |e, r| e.extensions.push(r));
    packer.pack(statement_dictionary, |e, r| e.statement_dictionary.push(r));
    packer.pack(hypertables, |e, r| e.hypertables.push(r));
    packer.pack(timescale_jobs, |e, r| e.timescale_jobs.push(r));
    packer.pack(continuous_aggregates, |e, r| {
        e.continuous_aggregates.push(r)
    });
    packer.pack(backend_activity, |e, r| e.backend_activity.push(r));
    packer.pack(logical_decoding, |e, r| e.logical_decoding.push(r));
    packer.pack(publications, |e, r| e.publications.push(r));
    packer.pack(column_stats, |e, r| e.column_stats.push(r));
    packer.pack(sequences, |e, r| e.sequences.push(r));
    packer.finish()
}

/// Track the shared byte and row budgets as successive fields are packed.
struct EnvelopePacker {
    out: Vec<proto::IngestEnvelope>,
    cur_bytes: usize,
    cur_rows: usize,
}

impl EnvelopePacker {
    fn new(head: proto::IngestEnvelope) -> Self {
        let cur_bytes = head.encoded_len();
        Self {
            out: vec![head],
            cur_bytes,
            cur_rows: 0,
        }
    }

    /// Start a new envelope at the row or byte limit. Keep a single oversized row intact.
    fn pack<T: prost::Message>(
        &mut self,
        rows: Vec<T>,
        push: impl Fn(&mut proto::IngestEnvelope, T),
    ) {
        for row in rows {
            let row_bytes = row.encoded_len();
            if self.cur_rows == CHUNK_MAX_ROWS
                || (self.cur_rows > 0 && self.cur_bytes + row_bytes > CHUNK_MAX_BYTES)
            {
                self.out.push(proto::IngestEnvelope::default());
                self.cur_bytes = 0;
                self.cur_rows = 0;
            }
            push(self.out.last_mut().expect("at least one envelope"), row);
            self.cur_bytes += row_bytes;
            self.cur_rows += 1;
        }
    }

    fn finish(self) -> Vec<proto::IngestEnvelope> {
        self.out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Pad the relation name to approximate the requested protobuf size.
    fn idx_usage_row_of_size(seq: usize, target_bytes: usize) -> proto::IndexUsageSample {
        let mut row = proto::IndexUsageSample {
            index_name: format!("idx_{seq}_"),
            ..Default::default()
        };
        let base = prost::Message::encoded_len(&row);
        let pad = target_bytes.saturating_sub(base);
        row.relation = "x".repeat(pad);
        row
    }

    fn schema_rows(n: usize) -> Vec<proto::RelationSchemaSnapshot> {
        (0..n)
            .map(|i| proto::RelationSchemaSnapshot {
                relation: format!("t_{i}"),
                ..Default::default()
            })
            .collect()
    }

    /// Pad a schema snapshot to exercise the byte limit independently of the row limit.
    fn schema_row_of_size(seq: usize, target_bytes: usize) -> proto::RelationSchemaSnapshot {
        let mut row = proto::RelationSchemaSnapshot {
            relation: format!("t_{seq}"),
            ..Default::default()
        };
        let base = prost::Message::encoded_len(&row);
        let pad = target_bytes.saturating_sub(base);
        row.relation = format!("t_{seq}{}", "x".repeat(pad));
        row
    }

    /// Build a dictionary entry large enough to exercise the byte budget.
    fn dict_row_of_size(fp: u64, target_bytes: usize) -> proto::StatementText {
        let mut row = proto::StatementText {
            fingerprint: fp,
            ..Default::default()
        };
        let base = prost::Message::encoded_len(&row);
        let pad = target_bytes.saturating_sub(base);
        row.normalized_text = "x".repeat(pad);
        row
    }
    /// Count sequence samples against the same budget as other sources.
    #[test]
    fn sequences_share_the_chunk_budget() {
        let sequences: Vec<_> = (0..12)
            .map(|i| proto::SequenceSample {
                sequence: format!("{i}_{}", "x".repeat(200_000)),
                ..Default::default()
            })
            .collect();
        let chunks = chunk_envelope(proto::IngestEnvelope {
            sequences: sequences.clone(),
            ..Default::default()
        });
        assert!(chunks.len() > 1);
        assert!(chunks
            .iter()
            .all(|chunk| chunk.encoded_len() <= CHUNK_MAX_BYTES));
        assert!(chunks
            .into_iter()
            .flat_map(|chunk| chunk.sequences)
            .eq(sequences));
    }
    /// Combine small records from several sources to reach the row limit before the byte limit.
    #[test]
    fn dense_sources_share_the_chunk_row_limit() {
        let env = proto::IngestEnvelope {
            tables: vec![Default::default(); CHUNK_MAX_ROWS - 1],
            sequences: vec![Default::default(); 2],
            ..Default::default()
        };
        let chunks = chunk_envelope(env);
        assert_eq!(chunks.len(), 2);
        assert_eq!(chunks[0].tables.len(), CHUNK_MAX_ROWS - 1);
        assert_eq!(chunks[0].sequences.len(), 1);
        assert_eq!(chunks[1].sequences.len(), 1);
    }
    /// Reserve sequence numbers for every part, even when the sender abandons a scan.
    #[test]
    fn abandoned_scan_keeps_its_sequence_range() {
        let agent = Uuid::new_v4();
        let sequence = AtomicU64::new(17);
        let env = proto::IngestEnvelope {
            tables: vec![Default::default(); CHUNK_MAX_ROWS + 1],
            ..Default::default()
        };
        let parts = prepare_scan(env, &agent, "test", &sequence).unwrap();
        assert_eq!(parts.len(), 2);
        for (i, part) in parts.iter().enumerate() {
            assert_eq!(part.sequence, 17 + i as u64);
            assert_eq!(part.scan_part_index, i as u32);
            assert_eq!(part.scan_part_count, 2);
            assert_eq!(part.sent_at_unix_micros, parts[0].sent_at_unix_micros);
            assert_eq!(part.protocol_version, PROTOCOL_VERSION);
        }
        let next = prepare_scan(Default::default(), &agent, "test", &sequence).unwrap();
        assert_eq!(next[0].sequence, 19);
        assert_eq!((next[0].scan_part_index, next[0].scan_part_count), (0, 1));
    }

    #[test]
    fn chunk_envelope_empty_yields_one() {
        let env = proto::IngestEnvelope::default();
        let out = chunk_envelope(env);
        assert_eq!(out.len(), 1);
        assert!(out[0].index_usage.is_empty());
    }

    #[test]
    fn chunk_envelope_under_cap_stays_one() {
        let env = proto::IngestEnvelope {
            relation_schemas: schema_rows(10),
            ..Default::default()
        };
        let out = chunk_envelope(env);
        assert_eq!(out.len(), 1);
        assert_eq!(out[0].relation_schemas.len(), 10);
    }
    /// Reassemble a split source and check that each original row appears in order.
    #[test]
    fn chunk_envelope_splits_oversized_source() {
        let row_bytes = 100 * 1024;
        let rows: Vec<_> = (0..30)
            .map(|i| idx_usage_row_of_size(i, row_bytes))
            .collect();
        let env = proto::IngestEnvelope {
            index_usage: rows,
            server_info: Some(proto::ServerInfo {
                server_version: "18.4".to_string(),
                ..Default::default()
            }),
            ..Default::default()
        };
        let out = chunk_envelope(env);
        assert!(
            out.len() >= 2,
            "expected split, got {} envelope(s)",
            out.len()
        );
        assert!(out[0].server_info.is_some());
        for env in &out[1..] {
            assert!(env.server_info.is_none());
        }
        for env in &out {
            let bytes: usize = env
                .index_usage
                .iter()
                .map(prost::Message::encoded_len)
                .sum();
            assert!(
                bytes <= CHUNK_MAX_BYTES + row_bytes,
                "chunk exceeded byte budget: {} > {}",
                bytes,
                CHUNK_MAX_BYTES
            );
        }
    }
    /// Fill part of an envelope with one source before adding rows from a second source.
    #[test]
    fn chunk_envelope_budget_is_global_across_fields() {
        let row_bytes = 300 * 1024;
        let n: usize = 5; // 1.5 MiB per field, 3 MiB combined, over the 2 MiB cap
        let env = proto::IngestEnvelope {
            index_usage: (0..n)
                .map(|i| idx_usage_row_of_size(i, row_bytes))
                .collect(),
            relation_schemas: (0..n).map(|i| schema_row_of_size(i, row_bytes)).collect(),
            ..Default::default()
        };
        let out = chunk_envelope(env);
        assert!(
            out.len() >= 2,
            "combined payload over the cap must split, got {}",
            out.len()
        );
        for e in &out {
            assert!(
                e.encoded_len() <= CHUNK_MAX_BYTES + row_bytes,
                "envelope of {} bytes exceeds the per-envelope budget",
                e.encoded_len()
            );
        }
        let idx: usize = out.iter().map(|e| e.index_usage.len()).sum();
        let schemas: usize = out.iter().map(|e| e.relation_schemas.len()).sum();
        assert_eq!(idx, n);
        assert_eq!(schemas, n);
    }
    /// Split repeated rows and check that the first part retains the singleton records.
    #[test]
    fn chunk_envelope_keeps_singletons_on_first() {
        let row_bytes = 100 * 1024;
        let env = proto::IngestEnvelope {
            index_usage: (0..30)
                .map(|i| idx_usage_row_of_size(i, row_bytes))
                .collect(),
            server_info: Some(proto::ServerInfo {
                server_version: "18.4".to_string(),
                ..Default::default()
            }),
            settings: Some(proto::SettingsSnapshot::default()),
            ..Default::default()
        };
        let out = chunk_envelope(env);
        assert!(out.len() >= 2, "payload should have split");
        assert!(out[0].server_info.is_some());
        assert!(out[0].settings.is_some());
        for env in &out[1..] {
            assert!(
                env.server_info.is_none() && env.settings.is_none(),
                "singletons must not ride overflow envelopes"
            );
        }
    }
    /// Pack an oversized row without dropping it or the rows that follow.
    #[test]
    fn chunk_envelope_huge_row_gets_its_own_envelope() {
        let huge = idx_usage_row_of_size(0, CHUNK_MAX_BYTES * 2);
        let small = idx_usage_row_of_size(1, 1024);
        let env = proto::IngestEnvelope {
            index_usage: vec![huge, small],
            ..Default::default()
        };
        let out = chunk_envelope(env);
        let total: usize = out.iter().map(|e| e.index_usage.len()).sum();
        assert_eq!(total, 2, "no row may be dropped");
        assert!(
            out.iter()
                .any(|e| e.index_usage.len() == 1
                    && e.index_usage[0].encoded_len() > CHUNK_MAX_BYTES),
            "the huge row should occupy an envelope by itself"
        );
    }
    /// Exercise the size limit with a source that once bypassed the packer.
    #[test]
    fn chunk_envelope_chunks_previously_unbounded_field() {
        let row_bytes = 400 * 1024;
        let n: usize = 8; // ~3.2 MiB, over the 2 MiB cap
        let env = proto::IngestEnvelope {
            statement_dictionary: (0..n)
                .map(|i| dict_row_of_size(i as u64, row_bytes))
                .collect(),
            ..Default::default()
        };
        let out = chunk_envelope(env);
        assert!(
            out.len() >= 2,
            "a 3 MiB dictionary must split, got {}",
            out.len()
        );
        for e in &out {
            assert!(
                e.encoded_len() <= CHUNK_MAX_BYTES + row_bytes,
                "envelope of {} bytes exceeds the budget",
                e.encoded_len()
            );
        }
        let total: usize = out.iter().map(|e| e.statement_dictionary.len()).sum();
        assert_eq!(total, n);
    }
}
