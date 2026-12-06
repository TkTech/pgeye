use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct HypertableStatsCollector;

#[async_trait]
impl Collector for HypertableStatsCollector {
    fn name(&self) -> &'static str {
        "ts_hypertables"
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

    /// Collect sizes and compression statistics for hypertables in one query.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        // Per-DB sanity check - the cluster-level capabilities probe only
        // checks the agent's connect-DB. If timescaledb isn't installed
        // *here*, the catalog query below would error.
        //
        // Compare to NULL inside SQL: `to_regclass` returns the `regclass`
        // type, which tokio-postgres can't decode into a numeric Rust type.
        let installed = ctx
            .querier
            .query_one(
                "SELECT to_regclass('_timescaledb_catalog.hypertable') IS NOT NULL",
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
                "WITH hypers AS (
                   SELECT h.id AS htid,
                          h.schema_name AS schema,
                          h.table_name  AS hypertable,
                          h.num_dimensions
                   FROM _timescaledb_catalog.hypertable h
                   WHERE h.compression_state <> 2   -- skip internal compressed-chunk hypertables
                 ),
                 sizes AS (
                   SELECT h.htid, h.schema, h.hypertable, h.num_dimensions,
                          ds.table_bytes, ds.index_bytes,
                          ds.toast_bytes, ds.total_bytes
                   FROM hypers h
                   CROSS JOIN LATERAL hypertable_detailed_size(
                     to_regclass(format('%I.%I', h.schema, h.hypertable))
                   ) ds
                 ),
                 chunk_counts AS (
                   SELECT h.htid,
                          COUNT(c.id)::int4 AS num_chunks,
                          COUNT(c.id) FILTER (WHERE c.status & 1 = 1)::int4 AS num_compressed_chunks
                   FROM hypers h
                   LEFT JOIN _timescaledb_catalog.chunk c ON c.hypertable_id = h.htid
                   GROUP BY h.htid
                 ),
                 bounds AS (
                   SELECT hypertable_schema, hypertable_name,
                          (extract(epoch FROM min(range_start)) * 1000000)::bigint AS oldest,
                          (extract(epoch FROM max(range_end)) * 1000000)::bigint AS newest
                   FROM timescaledb_information.chunks
                   WHERE isfinite(range_start) AND isfinite(range_end)
                   GROUP BY hypertable_schema, hypertable_name
                 ),
                 comp AS (
                   -- compression_chunk_size has separate heap, toast and
                   -- index columns; total is their sum. The table only has
                   -- rows for chunks that have actually been compressed,
                   -- which is exactly what the before vs after numbers need.
                   SELECT h.htid,
                          EXISTS(
                            SELECT 1 FROM _timescaledb_catalog.compression_settings cset
                            WHERE cset.relid = to_regclass(format('%I.%I', h.schema, h.hypertable))
                          ) AS compression_enabled,
                          COALESCE(SUM(
                              cs.uncompressed_heap_size
                            + cs.uncompressed_toast_size
                            + cs.uncompressed_index_size
                          ), 0)::int8 AS before_bytes,
                          COALESCE(SUM(
                              cs.compressed_heap_size
                            + cs.compressed_toast_size
                            + cs.compressed_index_size
                          ), 0)::int8 AS after_bytes
                   FROM hypers h
                   LEFT JOIN _timescaledb_catalog.compression_chunk_size cs
                     ON cs.chunk_id IN (
                       SELECT id FROM _timescaledb_catalog.chunk
                       WHERE hypertable_id = h.htid
                     )
                   GROUP BY h.htid, h.schema, h.hypertable
                 )
                 SELECT s.schema, s.hypertable, s.num_dimensions::int4,
                        cc.num_chunks, cc.num_compressed_chunks,
                        s.table_bytes::int8, s.index_bytes::int8,
                        s.toast_bytes::int8, s.total_bytes::int8,
                        comp.compression_enabled,
                        comp.before_bytes, comp.after_bytes, b.oldest, b.newest
                 FROM sizes s
                 JOIN chunk_counts cc ON cc.htid = s.htid
                 JOIN comp ON comp.htid = s.htid
                 LEFT JOIN bounds b ON b.hypertable_schema = s.schema AND b.hypertable_name = s.hypertable",
                &[],
            )
            .await?;

        let ts = ctx.sampled_micros();
        if rows.is_empty() {
            ctx.record_empty_read("hypertables");
        }
        let n = rows.len();
        for r in rows {
            let schema: String = r.get(0);
            let hypertable: String = r.get(1);
            let num_dimensions: i32 = r.get(2);
            let num_chunks: i32 = r.get(3);
            let num_compressed_chunks: i32 = r.get(4);
            let table_bytes: i64 = r.get(5);
            let index_bytes: i64 = r.get(6);
            let toast_bytes: i64 = r.get(7);
            let total_bytes: i64 = r.get(8);
            let compression_enabled: bool = r.get(9);
            let before_bytes: i64 = r.get(10);
            let after_bytes: i64 = r.get(11);

            ctx.envelope.hypertables.push(proto::HypertableSnapshot {
                sampled_at_unix_micros: ts,
                database: dbname.clone(),
                schema,
                hypertable,
                num_dimensions: num_dimensions.max(0) as u32,
                num_chunks: num_chunks.max(0) as u32,
                table_bytes: table_bytes.max(0) as u64,
                index_bytes: index_bytes.max(0) as u64,
                toast_bytes: toast_bytes.max(0) as u64,
                total_bytes: total_bytes.max(0) as u64,
                compression_enabled,
                num_compressed_chunks: num_compressed_chunks.max(0) as u32,
                before_compression_total_bytes: before_bytes.max(0) as u64,
                after_compression_total_bytes: after_bytes.max(0) as u64,
                oldest_chunk_start_unix_micros: r.get::<_, Option<i64>>(12).unwrap_or(0),
                newest_chunk_end_unix_micros: r.get::<_, Option<i64>>(13).unwrap_or(0),
            });
        }
        Ok(n)
    }
}
