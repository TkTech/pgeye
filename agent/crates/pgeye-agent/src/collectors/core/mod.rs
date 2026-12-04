use crate::capabilities::Capabilities;

use super::Collector;

/// Exclude TimescaleDB's internal compression relations from per-relation statistics.
/// The size collector attributes their storage to the visible chunk.
pub(crate) fn tsdb_internal_exclusion(schema_col: &str, rel_col: &str) -> String {
    format!(
        "NOT ({schema_col} = '_timescaledb_internal' \
         AND ({rel_col} ~ '^compress_hyper_[0-9]+_[0-9]+_chunk$' \
              OR {rel_col} ~ '^_compressed_hypertable_[0-9]+$'))"
    )
}

pub mod activity;
pub mod archiver;
pub mod bgwriter;
pub mod column_stats;
pub mod database_sizes;
pub mod databases;
pub mod diagnostics;
pub mod extensions;
pub mod index_sizes;
pub mod index_usage;
pub mod io_stats;
pub mod logical_decoding;
pub mod publications;
pub mod relation_schemas;
pub mod relation_sizes;
pub mod replication;
pub mod replication_slots;
pub mod sequences;
pub mod server_info;
pub mod settings;
pub mod statements;
pub mod table_io;
pub mod tables;
pub mod vacuum_progress;
pub mod xmin_horizon;

/// The full set of core collectors. Filtering by capability and cadence
/// is the orchestrator's job - this just constructs the instances.
pub fn register(_caps: &Capabilities) -> Vec<Box<dyn Collector>> {
    let mut collectors: Vec<Box<dyn Collector>> = vec![
        Box::new(activity::ActivityCollector),
        Box::new(vacuum_progress::VacuumProgressCollector),
        Box::new(statements::StatementsCollector::default()),
        Box::new(databases::DatabasesCollector),
        Box::new(bgwriter::BgwriterCollector),
        Box::new(replication::ReplicationCollector),
        Box::new(replication_slots::ReplicationSlotsCollector),
        Box::new(logical_decoding::LogicalDecodingCollector),
        Box::new(archiver::ArchiverCollector),
        Box::new(xmin_horizon::XminHorizonCollector),
        Box::new(io_stats::IoStatsCollector),
        Box::new(server_info::ServerInfoCollector),
        Box::new(settings::SettingsCollector),
        Box::new(table_io::TableIoCollector),
        Box::new(database_sizes::DatabaseSizesCollector),
        Box::new(tables::TablesCollector),
        Box::new(index_usage::IndexUsageCollector::default()),
        Box::new(relation_sizes::RelationSizesCollector),
        Box::new(index_sizes::IndexSizesCollector),
        Box::new(relation_schemas::RelationSchemasCollector::default()),
        Box::new(column_stats::ColumnStatsCollector::default()),
        Box::new(extensions::ExtensionsCollector),
        Box::new(sequences::SequencesCollector),
        Box::new(publications::PublicationsCollector),
    ];
    collectors.extend(diagnostics::register());
    collectors
}

/// Ordinary inheritance (including Timescale chunks) does not record index
/// ancestry. Attribute only a unique matching definition on the root heap.
/// Declarative partitions use their native index inheritance separately.
const CHUNK_INDEX_MAP: &str = "chunk_tables AS (
        SELECT t.leaf AS child, t.ancestor AS parent
          FROM topmost t
          JOIN pg_class parent ON parent.oid = t.ancestor AND parent.relkind = 'r'
     ), index_defs AS MATERIALIZED (
        SELECT x.indexrelid, x.indrelid,
               ROW(i.relam, x.indisunique, x.indisprimary, x.indisexclusion, x.indimmediate, i.reloptions,
                   x.indnkeyatts, x.indclass, x.indcollation, x.indoption,
                   to_jsonb(x)->>'indnullsnotdistinct',
                   ARRAY(SELECT pg_get_indexdef(x.indexrelid, k, false)
                         FROM generate_series(1, x.indnatts) k),
                   pg_get_expr(x.indpred, x.indrelid)) AS definition
          FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid
         WHERE x.indrelid IN (SELECT child FROM chunk_tables UNION SELECT parent FROM chunk_tables)
     ), ts_idx_map AS (
        SELECT c.indexrelid AS chunk_idx_oid, min(p.indexrelid) AS parent_idx_oid
          FROM chunk_tables t
          JOIN index_defs c ON c.indrelid = t.child
          JOIN index_defs p ON p.indrelid = t.parent AND p.definition = c.definition
         GROUP BY c.indexrelid HAVING count(*) = 1
     )";
