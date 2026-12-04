use anyhow::Result;
use async_trait::async_trait;
use std::collections::HashMap;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct PublicationsCollector;

#[async_trait]
impl Collector for PublicationsCollector {
    fn name(&self) -> &'static str {
        "publications"
    }
    fn scope(&self) -> Scope {
        Scope::PerDatabase
    }
    fn cadence(&self) -> Cadence {
        Cadence::Full
    }

    /// Record publications and the relations they publish in the current database.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let dbname = ctx.database.unwrap_or("").to_string();
        let pubs = ctx
            .querier
            .query(
                "SELECT p.pubname::text,
                        COALESCE(r.rolname, '')::text AS pubowner,
                        p.puballtables, p.pubinsert, p.pubupdate,
                        p.pubdelete, p.pubtruncate, p.pubviaroot
                 FROM pg_publication p
                 LEFT JOIN pg_roles r ON r.oid = p.pubowner
                 ORDER BY p.pubname",
                &[],
            )
            .await?;
        if pubs.is_empty() {
            ctx.record_empty_read(self.name());
            return Ok(0);
        }
        let table_rows = ctx
            .querier
            .query(
                "SELECT pubname::text, schemaname::text, tablename::text
                 FROM pg_publication_tables
                 ORDER BY pubname, schemaname, tablename",
                &[],
            )
            .await?;
        let mut tables_by_pub: HashMap<String, Vec<proto::PublicationTableRef>> = HashMap::new();
        for r in table_rows {
            tables_by_pub
                .entry(r.get(0))
                .or_default()
                .push(proto::PublicationTableRef {
                    schema_name: r.get(1),
                    relation: r.get(2),
                });
        }
        let ts = ctx.sampled_micros();
        let n = pubs.len();
        for r in pubs {
            let pubname: String = r.get(0);
            let tables = tables_by_pub.remove(&pubname).unwrap_or_default();
            ctx.envelope.publications.push(proto::PublicationSnapshot {
                sampled_at_unix_micros: ts,
                database: dbname.clone(),
                pubname,
                pubowner: r.get(1),
                puballtables: r.get(2),
                pubinsert: r.get(3),
                pubupdate: r.get(4),
                pubdelete: r.get(5),
                pubtruncate: r.get(6),
                pubviaroot: r.get(7),
                tables,
            });
        }
        Ok(n)
    }
}
