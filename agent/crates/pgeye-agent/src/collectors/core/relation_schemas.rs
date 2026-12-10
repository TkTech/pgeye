use std::collections::{HashMap, HashSet};

use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;
use crate::querier::schema_hash;

#[derive(Default)]
pub struct RelationSchemasCollector {
    /// Per (database, schema, relation) hash of the last schema we shipped.
    /// A single map across all databases - keyed by tuple so per-DB calls
    /// share the same dedup state.
    hashes: HashMap<(String, String, String), u64>,
    /// Hashes emitted this cycle, not yet folded into `hashes`: applied only
    /// once the batch is acked (`commit_sent`). A failed send clears them
    /// (`rollback_unsent`) so the schema re-ships instead of being orphaned -
    /// the server would otherwise never learn of the change.
    pending: HashMap<(String, String, String), u64>,
}

#[async_trait]
impl Collector for RelationSchemasCollector {
    fn name(&self) -> &'static str {
        "relation_schemas"
    }
    fn scope(&self) -> Scope {
        Scope::PerDatabase
    }
    fn cadence(&self) -> Cadence {
        Cadence::Full
    }

    fn prune_databases(&mut self, live: &std::collections::HashSet<&str>) {
        self.hashes
            .retain(|(db, _, _), _| live.contains(db.as_str()));
    }

    /// Stage changed relation definitions until the server acknowledges delivery.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let dbname = ctx.database.unwrap_or("").to_string();
        let snapshots = scan_schemas(ctx, &dbname).await?;
        let mut emitted = 0usize;
        for snap in snapshots {
            let key = (
                snap.database.clone(),
                snap.schema.clone(),
                snap.relation.clone(),
            );
            let h = schema_hash(&snap);
            if self.hashes.get(&key) == Some(&h) {
                continue;
            }
            self.pending.insert(key, h);
            ctx.envelope.relation_schemas.push(snap);
            emitted += 1;
        }
        if emitted == 0 {
            ctx.record_empty_read("relation_schemas");
        }
        Ok(emitted)
    }

    fn commit_sent(&mut self) {
        self.hashes.extend(self.pending.drain());
    }

    fn rollback_unsent(&mut self) {
        self.pending.clear();
    }
}

/// Returns the set of (schema, relation) tuples that are user-facing
/// hypertables in the currently-connected database. Empty when timescaledb
/// isn't installed here, when the catalog probe fails, or when there are
/// no hypertables yet. Failure is silent - hypertables don't get marked,
/// which falls back to "regular table" rendering on the frontend.
async fn fetch_hypertable_names(ctx: &CollectCtx<'_>) -> HashSet<(String, String)> {
    // Probe with a bool - `to_regclass` returns the `regclass` type which
    // tokio-postgres cannot decode into a numeric Rust type. Comparing to
    // NULL inside SQL sidesteps the decoder.
    let exists = ctx
        .querier
        .query_one(
            "SELECT to_regclass('_timescaledb_catalog.hypertable') IS NOT NULL",
            &[],
        )
        .await;
    match exists {
        Ok(row) if row.get::<_, bool>(0) => {}
        _ => return HashSet::new(),
    }
    let rows = ctx
        .querier
        .query(
            "SELECT schema_name::text, table_name::text
             FROM _timescaledb_catalog.hypertable",
            &[],
        )
        .await;
    match rows {
        Ok(rs) => rs.into_iter().map(|r| (r.get(0), r.get(1))).collect(),
        Err(_) => HashSet::new(),
    }
}

fn parse_int_opt(s: Option<String>) -> Option<i64> {
    s.and_then(|v| v.trim().parse::<i64>().ok())
}

fn parse_float_opt(s: Option<String>) -> Option<f64> {
    s.and_then(|v| v.trim().parse::<f64>().ok())
}

// Keep schema-only checks and common zero/one bounds. A literal can identify a
// customer. Omitting its value would change exclusion decisions during replay.
fn exportable_check(expression: &str) -> bool {
    use pg_query::protobuf::Token;
    pg_query::scan(expression).is_ok_and(|scan| {
        scan.tokens.iter().all(|token| match token.token() {
            Token::SqlComment
            | Token::CComment
            | Token::Fconst
            | Token::Sconst
            | Token::Usconst
            | Token::Bconst
            | Token::Xconst => false,
            Token::Iconst => matches!(
                expression.get(token.start as usize..token.end as usize),
                Some("0" | "1")
            ),
            _ => true,
        })
    })
}

/// Assemble relation definitions from the catalogs and index them by relation.
async fn scan_schemas(
    ctx: &CollectCtx<'_>,
    dbname: &str,
) -> Result<Vec<proto::RelationSchemaSnapshot>> {
    let sampled_micros = ctx.sampled_micros();
    let hypertable_names = fetch_hypertable_names(ctx).await;
    let rels = ctx
        .querier
        .query(
            &format!(
                "SELECT c.oid::int8,
                    n.nspname::text,
                    c.relname::text,
                    c.relkind::text,
                    COALESCE(obj_description(c.oid, 'pg_class'), '')::text,
                    parent_n.nspname::text,
                    parent_c.relname::text,
                    COALESCE(pg_get_expr(c.relpartbound, c.oid), '')::text,
                    pt.partstrat::text,
                    COALESCE((
                        SELECT array_agg(att.attname ORDER BY pk.ordinality)
                        FROM unnest(pt.partattrs) WITH ORDINALITY AS pk(attnum, ordinality)
                        JOIN pg_attribute att
                          ON att.attrelid = c.oid AND att.attnum = pk.attnum
                    ), ARRAY[]::name[])::text[],
                    CASE
                        WHEN c.relkind IN ('r', 'm') AND c.relfrozenxid <> 0
                            THEN age(c.relfrozenxid)::int8
                        ELSE 0::int8
                    END,
                    COALESCE(
                        (SELECT option_value FROM pg_options_to_table(c.reloptions)
                         WHERE option_name = 'autovacuum_enabled'), 'true'
                    )::boolean,
                    (SELECT option_value FROM pg_options_to_table(c.reloptions)
                     WHERE option_name = 'autovacuum_vacuum_threshold')::text,
                    (SELECT option_value FROM pg_options_to_table(c.reloptions)
                     WHERE option_name = 'autovacuum_vacuum_scale_factor')::text,
                    (SELECT option_value FROM pg_options_to_table(c.reloptions)
                     WHERE option_name = 'autovacuum_analyze_threshold')::text,
                    (SELECT option_value FROM pg_options_to_table(c.reloptions)
                     WHERE option_name = 'autovacuum_analyze_scale_factor')::text,
                    (SELECT option_value FROM pg_options_to_table(c.reloptions)
                     WHERE option_name = 'autovacuum_freeze_max_age')::text,
                    (SELECT option_value FROM pg_options_to_table(c.reloptions)
                     WHERE option_name = 'autovacuum_vacuum_max_threshold')::text,
                    array_remove(ARRAY[
                        CASE WHEN c.relrowsecurity THEN 'row-level security' END,
                        CASE WHEN pt.partexprs IS NOT NULL THEN 'partition key expression' END,
                        CASE WHEN EXISTS (SELECT FROM unnest(pt.partclass) k
                            JOIN pg_opclass opc ON opc.oid = k WHERE NOT opc.opcdefault)
                            THEN 'partition key operator class' END,
                        CASE WHEN EXISTS (SELECT FROM unnest(pt.partattrs,pt.partcollation) k(att,coll)
                            JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = k.att
                            WHERE a.attcollation <> k.coll) THEN 'partition key collation' END
                    ], NULL),
                    (SELECT CASE WHEN COALESCE(to_jsonb(d)->>'datlocprovider', 'c') = 'c'
                            AND d.datcollate IN ('C','POSIX') AND d.datctype IN ('C','POSIX')
                        THEN 'C' ELSE format('%s:%s/%s', COALESCE(to_jsonb(d)->>'datlocprovider','c'),
                            COALESCE(to_jsonb(d)->>'datlocale',to_jsonb(d)->>'daticulocale', d.datcollate::text), d.datctype) END
                     FROM pg_database d WHERE d.datname = current_database()),
                    (inh.inhparent IS NOT NULL AND NOT c.relispartition)
                        OR (c.relkind = 'r' AND EXISTS (SELECT FROM pg_inherits i WHERE i.inhparent = c.oid))
             FROM pg_class c
             JOIN pg_namespace n ON n.oid = c.relnamespace
             LEFT JOIN pg_inherits inh ON inh.inhrelid = c.oid
             LEFT JOIN pg_class parent_c ON parent_c.oid = inh.inhparent
             LEFT JOIN pg_namespace parent_n ON parent_n.oid = parent_c.relnamespace
             LEFT JOIN pg_partitioned_table pt ON pt.partrelid = c.oid
             WHERE c.relkind IN ('r', 'p')
               AND n.nspname NOT IN ('pg_catalog', 'information_schema')
               AND n.nspname NOT LIKE 'pg_toast%'
               AND n.nspname NOT LIKE 'pg_temp%'
               AND {excl}",
                excl = super::tsdb_internal_exclusion("n.nspname", "c.relname"),
            ),
            &[],
        )
        .await?;

    let mut by_oid: HashMap<i64, proto::RelationSchemaSnapshot> = HashMap::new();
    for row in rels {
        let oid: i64 = row.get(0);
        let schema: String = row.get(1);
        let relation: String = row.get(2);
        let relkind: String = row.get(3);
        let table_comment: String = row.get(4);
        let parent_schema: Option<String> = row.try_get(5).ok();
        let parent_relation: Option<String> = row.try_get(6).ok();
        let partition_bounds: String = row.try_get(7).unwrap_or_default();
        let partstrat: Option<String> = row.try_get(8).ok();
        let partition_key: Vec<String> = row.try_get(9).unwrap_or_default();
        let frozen_xid_age: i64 = row.try_get(10).unwrap_or(0);
        let autovacuum_enabled: bool = row.get(11);
        let av_vac_thresh = parse_int_opt(row.try_get::<_, Option<String>>(12).ok().flatten());
        let av_vac_scale = parse_float_opt(row.try_get::<_, Option<String>>(13).ok().flatten());
        let av_ana_thresh = parse_int_opt(row.try_get::<_, Option<String>>(14).ok().flatten());
        let av_ana_scale = parse_float_opt(row.try_get::<_, Option<String>>(15).ok().flatten());
        let av_freeze_max = parse_int_opt(row.try_get::<_, Option<String>>(16).ok().flatten());

        let partition_strategy = partstrat
            .map(|s| match s.as_str() {
                "r" => "range".to_string(),
                "l" => "list".to_string(),
                "h" => "hash".to_string(),
                _ => s,
            })
            .unwrap_or_default();

        let is_hypertable = hypertable_names.contains(&(schema.clone(), relation.clone()));
        let mut planner_limitations: Vec<String> = row.get(18);
        // Hypertable chunk inheritance is represented by the aggregated heap model.
        if !is_hypertable && row.get::<_, bool>(20) {
            planner_limitations.push("ordinary inheritance".into());
        }
        by_oid.insert(
            oid,
            proto::RelationSchemaSnapshot {
                sampled_at_unix_micros: sampled_micros,
                database: dbname.to_string(),
                schema,
                relation,
                table_comment,
                is_partitioned: relkind == "p",
                partition_strategy,
                partition_key,
                partition_of_schema: parent_schema.unwrap_or_default(),
                partition_of_relation: parent_relation.unwrap_or_default(),
                partition_bounds,
                planner_limitations,
                database_collation: row.get(19),
                checks: Vec::new(),
                checks_incomplete: false,
                columns: Vec::new(),
                indexes: Vec::new(),
                partitions: Vec::new(),
                foreign_keys: Vec::new(),
                frozen_xid_age: frozen_xid_age.max(0) as u64,
                autovacuum_vacuum_threshold: av_vac_thresh,
                autovacuum_vacuum_scale_factor: av_vac_scale,
                autovacuum_analyze_threshold: av_ana_thresh,
                autovacuum_analyze_scale_factor: av_ana_scale,
                autovacuum_freeze_max_age: av_freeze_max,
                autovacuum_vacuum_max_threshold: parse_int_opt(row.get(17)),
                autovacuum_enabled,
                is_hypertable,
            },
        );
    }

    if by_oid.is_empty() {
        return Ok(Vec::new());
    }

    let cols = ctx
        .querier
        .query(
            "SELECT a.attrelid::int8,
                    a.attnum::int4,
                    a.attname::text,
                    format_type(a.atttypid, a.atttypmod)::text,
                    NOT a.attnotnull,
                    COALESCE(pg_get_expr(ad.adbin, ad.adrelid), '')::text,
                    COALESCE(col_description(a.attrelid, a.attnum), '')::text,
                    invalid_nn.oid IS NOT NULL,
                    a.attidentity::text, a.attgenerated::text,
                    CASE WHEN a.attcollation <> typ.typcollation THEN
                        CASE WHEN cn.nspname = 'pg_catalog' THEN coll.collname::text
                        ELSE format('%I.%I', cn.nspname, coll.collname) END ELSE '' END
             FROM pg_attribute a
             JOIN pg_type typ ON typ.oid = a.atttypid
             LEFT JOIN pg_collation coll ON coll.oid = a.attcollation
             LEFT JOIN pg_namespace cn ON cn.oid = coll.collnamespace
             LEFT JOIN pg_attrdef ad
               ON ad.adrelid = a.attrelid AND ad.adnum = a.attnum
             LEFT JOIN pg_constraint invalid_nn
               ON invalid_nn.conrelid = a.attrelid AND invalid_nn.contype = 'n'
              AND NOT invalid_nn.convalidated AND invalid_nn.conkey = ARRAY[a.attnum]
             WHERE a.attrelid::int8 = ANY($1::int8[])
               AND a.attnum > 0
               AND NOT a.attisdropped
             ORDER BY a.attrelid, a.attnum",
            &[&by_oid.keys().copied().collect::<Vec<_>>()],
        )
        .await?;
    for row in cols {
        let oid: i64 = row.get(0);
        if let Some(rel) = by_oid.get_mut(&oid) {
            rel.columns.push(proto::TableColumn {
                ordinal: row.get(1),
                name: row.get(2),
                data_type: row.get(3),
                nullable: row.get(4),
                default_expr: row.get(5),
                comment: row.get(6),
                not_null_unvalidated: row.get(7),
                identity: row.get(8),
                generated: row.get(9),
                collation: row.get(10),
            });
        }
    }

    let enforced = if ctx.caps.pg_version.0 >= 18 {
        "con.conenforced"
    } else {
        "true"
    };
    let checks = ctx.querier.query(
        &format!("SELECT conrelid::int8, conname::text, pg_get_expr(conbin, conrelid), convalidated, connoinherit
         FROM pg_constraint con WHERE contype = 'c' AND conrelid::int8 = ANY($1::int8[])
           AND {enforced}
         ORDER BY conrelid, conname"), &[&by_oid.keys().copied().collect::<Vec<_>>()],
    ).await?;
    for row in checks {
        let Some(rel) = by_oid.get_mut(&row.get::<_, i64>(0)) else {
            continue;
        };
        let expression: String = row.get(2);
        let validated = row.get(3);
        if exportable_check(&expression) {
            rel.checks.push(proto::TableCheckDef {
                name: row.get(1),
                expression,
                validated,
                no_inherit: row.get(4),
            });
        } else if validated {
            rel.checks_incomplete = true;
        }
    }

    let idxs = ctx
        .querier
        .query(INDEX_QUERY, &[&by_oid.keys().copied().collect::<Vec<_>>()])
        .await?;
    for row in idxs {
        let oid: i64 = row.get(0);
        if let Some(rel) = by_oid.get_mut(&oid) {
            if let Some(index) = decode_index(&row) {
                rel.indexes.push(index);
            }
        }
    }

    let fks = ctx
        .querier
        .query(
            &format!(
                "SELECT con.conrelid::int8,
                    con.conname::text,
                    COALESCE((
                        SELECT array_agg(att.attname ORDER BY k.ordinality)
                        FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum, ordinality)
                        JOIN pg_attribute att
                          ON att.attrelid = con.conrelid AND att.attnum = k.attnum
                    ), ARRAY[]::name[])::text[],
                    fns.nspname::text,
                    fc.relname::text, con.conparentid <> 0,
                    ARRAY(SELECT a.attname::text
                          FROM unnest(con.confkey) WITH ORDINALITY AS k(attnum, pos)
                          JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.attnum
                          ORDER BY k.pos), NOT {enforced}, COALESCE(backing.relname::text,'')
             FROM pg_constraint con
             LEFT JOIN pg_class backing ON backing.oid = con.conindid
             JOIN pg_class fc ON fc.oid = con.confrelid
             JOIN pg_namespace fns ON fns.oid = fc.relnamespace
             WHERE con.contype = 'f' AND con.conrelid::int8 = ANY($1::int8[])
             ORDER BY con.conrelid, con.oid"
            ),
            &[&by_oid.keys().copied().collect::<Vec<_>>()],
        )
        .await?;
    for row in fks {
        let oid: i64 = row.get(0);
        if let Some(rel) = by_oid.get_mut(&oid) {
            rel.foreign_keys.push(proto::ForeignKeyDef {
                name: row.get(1),
                columns: row.try_get(2).unwrap_or_default(),
                ref_schema: row.get(3),
                ref_relation: row.get(4),
                inherited: row.get(5),
                ref_columns: row.get(6),
                not_enforced: row.get(7),
                ref_index: row.get(8),
            });
        }
    }

    let parents: Vec<i64> = by_oid
        .iter()
        .filter(|(_, v)| v.is_partitioned || v.is_hypertable)
        .map(|(k, _)| *k)
        .collect();
    if !parents.is_empty() {
        let parts = ctx
            .querier
            .query(
                "SELECT inh.inhparent::int8,
                        n.nspname::text,
                        c.relname::text,
                        COALESCE(pg_get_expr(c.relpartbound, c.oid), '')::text
                 FROM pg_inherits inh
                 JOIN pg_class c ON c.oid = inh.inhrelid
                 JOIN pg_namespace n ON n.oid = c.relnamespace
                 WHERE inh.inhparent::int8 = ANY($1::int8[])
                 ORDER BY inh.inhparent, inh.inhrelid",
                &[&parents],
            )
            .await?;
        for row in parts {
            let parent_oid: i64 = row.get(0);
            if let Some(rel) = by_oid.get_mut(&parent_oid) {
                rel.partitions.push(proto::TablePartitionChild {
                    schema: row.get(1),
                    relation: row.get(2),
                    bounds: row.get(3),
                });
            }
        }
    }

    Ok(by_oid.into_values().collect())
}

const INDEX_QUERY: &str = "SELECT x.indrelid::int8,
        ic.relname::text,
        pg_get_indexdef(x.indexrelid)::text,
        x.indisunique,
        x.indisprimary,
        x.indisvalid,
        am.amname::text,
        COALESCE((
            SELECT array_agg(att.attname ORDER BY k.ordinality)
            FROM unnest(x.indkey) WITH ORDINALITY AS k(attnum, ordinality)
            JOIN pg_attribute att
              ON att.attrelid = x.indrelid AND att.attnum = k.attnum
            WHERE k.attnum <> 0
        ), ARRAY[]::name[])::text[],
        COALESCE((
            SELECT array_agg(COALESCE(att.attname::text, '') ORDER BY k.ordinality)
            FROM unnest(x.indkey) WITH ORDINALITY AS k(attnum, ordinality)
            LEFT JOIN pg_attribute att
              ON att.attrelid = x.indrelid AND att.attnum = k.attnum AND k.attnum <> 0
            WHERE k.ordinality <= x.indnkeyatts
        ), ARRAY[]::text[])::text[],
        x.indisexclusion, x.indimmediate,
        EXISTS (SELECT FROM pg_constraint c WHERE c.conindid = ic.oid AND c.contype IN ('p','u','x')),
        COALESCE(pn.nspname::text,''), COALESCE(pi.relname::text,''),
        EXISTS (SELECT FROM pg_constraint c WHERE c.conindid = ic.oid AND c.contype = 'f')
 FROM pg_index x
 JOIN pg_class ic ON ic.oid = x.indexrelid
 JOIN pg_am am ON am.oid = ic.relam
 LEFT JOIN pg_inherits inh ON inh.inhrelid = ic.oid
 LEFT JOIN pg_class pi ON pi.oid = inh.inhparent
 LEFT JOIN pg_namespace pn ON pn.oid = pi.relnamespace
 WHERE x.indrelid::int8 = ANY($1::int8[])
 ORDER BY x.indrelid, x.indexrelid";

/// Skip indexes whose definition disappears during concurrent DDL.
fn decode_index(row: &tokio_postgres::Row) -> Option<proto::TableIndexDef> {
    Some(proto::TableIndexDef {
        index_name: row.get(1),
        definition: row.get::<_, Option<String>>(2)?,
        is_unique: row.get(3),
        is_primary: row.get(4),
        is_valid: row.get(5),
        method: row.get(6),
        columns: row.try_get(7).unwrap_or_default(),
        key_columns: row.try_get(8).unwrap_or_default(),
        is_exclusion: row.try_get(9).unwrap_or(false),
        is_immediate: Some(row.get(10)),
        constraint_backed: Some(row.get(11)),
        parent_schema: row.get(12),
        parent_index: row.get(13),
        referenced_by_fk: row.get(14),
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn check_expressions_with_private_literals_are_withheld() {
        assert!(exportable_check(
            "status IS NOT NULL AND count BETWEEN 0 AND 1"
        ));
        for expression in [
            "id = 123456",
            "amount < 1.5",
            "name = 'private'",
            "flags = B'1'",
        ] {
            assert!(!exportable_check(expression), "{expression}");
        }
    }

    #[tokio::test]
    async fn missing_index_definition_is_skipped() {
        let Ok(dsn) = std::env::var("PGEYE_TEST_DSN") else {
            return;
        };
        let (client, connection) = tokio_postgres::connect(&dsn, tokio_postgres::NoTls)
            .await
            .unwrap();
        tokio::spawn(connection);
        let row = client.query_one(
            "SELECT 0::bigint, 'gone'::text, pg_get_indexdef(0::oid), false, false, false, 'btree'::text, ARRAY[]::text[], ARRAY[]::text[], false, true",
            &[],
        ).await.unwrap();
        assert!(decode_index(&row).is_none());
    }

    #[test]
    fn reloption_absent_is_none_and_zero_is_kept() {
        assert_eq!(parse_int_opt(None), None);
        assert_eq!(parse_int_opt(Some("0".to_string())), Some(0));
        assert_eq!(parse_int_opt(Some("1000".to_string())), Some(1000));
        assert_eq!(parse_int_opt(Some("bogus".to_string())), None);
        assert_eq!(parse_float_opt(None), None);
        assert_eq!(parse_float_opt(Some("0".to_string())), Some(0.0));
        assert_eq!(parse_float_opt(Some("0.01".to_string())), Some(0.01));
    }
    /// Check how index metadata distinguishes key columns, included columns and exclusion indexes.
    #[tokio::test]
    async fn index_key_columns_and_exclusion() {
        let Ok(dsn) = std::env::var("PGEYE_TEST_DSN") else {
            return;
        };
        let (client, connection) = tokio_postgres::connect(&dsn, tokio_postgres::NoTls)
            .await
            .unwrap();
        tokio::spawn(connection);
        client
            .batch_execute(
                "CREATE TEMP TABLE pgeye_keycols (a int, b text, c int, r int4range);
                 CREATE INDEX pgeye_keycols_expr ON pgeye_keycols (a, lower(b)) INCLUDE (c);
                 ALTER TABLE pgeye_keycols ADD CONSTRAINT pgeye_keycols_excl
                     EXCLUDE USING gist (r WITH &&);
                 ALTER TABLE pgeye_keycols ADD CONSTRAINT pgeye_keycols_pkey
                     PRIMARY KEY (a) DEFERRABLE;
                 CREATE UNIQUE INDEX pgeye_keycols_u ON pgeye_keycols(c);
                 CREATE TEMP TABLE pgeye_refs (c int REFERENCES pgeye_keycols(c));
                 CREATE UNIQUE INDEX pgeye_keycols_unused ON pgeye_keycols(c);",
            )
            .await
            .unwrap();
        let oid: i64 = client
            .query_one("SELECT 'pgeye_keycols'::regclass::oid::int8", &[])
            .await
            .unwrap()
            .get(0);
        let rows = client.query(INDEX_QUERY, &[&vec![oid]]).await.unwrap();
        let mut indexes: Vec<_> = rows.iter().filter_map(decode_index).collect();
        indexes.sort_by(|a, b| a.index_name.cmp(&b.index_name));
        let excl = &indexes[0];
        assert_eq!(excl.index_name, "pgeye_keycols_excl");
        assert!(excl.is_exclusion);
        assert_eq!(excl.key_columns, vec!["r".to_string()]);
        let expr = &indexes[1];
        assert!(!expr.is_exclusion);
        assert_eq!(expr.key_columns, vec!["a".to_string(), String::new()]);
        assert_eq!(expr.columns, vec!["a".to_string(), "c".to_string()]);
        assert_eq!(expr.is_immediate, Some(true));
        assert!(indexes[2].is_primary);
        assert_eq!(indexes[2].is_immediate, Some(false));
        assert!(indexes[3].referenced_by_fk);
        assert!(!indexes[4].referenced_by_fk);
    }
}
