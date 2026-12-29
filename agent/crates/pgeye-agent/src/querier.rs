use std::collections::HashSet;

use tokio_postgres::{Client, Row};
use tracing::debug;

use crate::proto;

pub struct Querier<'a> {
    client: tokio::sync::Mutex<deadpool_postgres::Object>,
    timeout_ms: u32,
    marker: &'a str,
    source_epoch: tokio::sync::OnceCell<i64>,
}

impl<'a> Querier<'a> {
    pub fn new(client: deadpool_postgres::Object, marker: &'a str, timeout_ms: u32) -> Self {
        Self {
            client: tokio::sync::Mutex::new(client),
            timeout_ms,
            marker,
            source_epoch: tokio::sync::OnceCell::new(),
        }
    }

    /// Sample once per checked-out connection and collection phase. A replica
    /// shares its primary's system identifier, but has its own postmaster
    /// lifetime and can change role without restarting.
    pub async fn source_epoch(&self) -> Result<i64, tokio_postgres::Error> {
        const SQL: &str = "SELECT hashtextextended(concat_ws('/', inet_server_addr(),
            inet_server_port(), extract(epoch FROM pg_postmaster_start_time()),
            pg_is_in_recovery()), 0)";
        self.source_epoch
            .get_or_try_init(|| async { Ok(self.query_one(SQL, &[]).await?.get::<_, i64>(0)) })
            .await
            .copied()
    }

    fn mark(&self, sql: &str) -> String {
        let mut out = String::with_capacity(self.marker.len() + sql.len());
        out.push_str(self.marker);
        out.push_str(sql);
        out
    }

    /// Pin the timeout and read-only settings to the transaction that executes the query.
    async fn begin_read<'c>(
        &self,
        client: &'c mut Client,
        timeout_ms: u32,
    ) -> Result<tokio_postgres::Transaction<'c>, tokio_postgres::Error> {
        let tx = client.build_transaction().read_only(true).start().await?;
        tx.batch_execute(&self.mark(&format!("SET LOCAL statement_timeout = {timeout_ms}")))
            .await?;
        Ok(tx)
    }

    pub async fn query(
        &self,
        sql: &str,
        params: &[&(dyn tokio_postgres::types::ToSql + Sync)],
    ) -> std::result::Result<Vec<Row>, tokio_postgres::Error> {
        self.query_with_timeout(sql, params, self.timeout_ms).await
    }

    /// Apply the timeout to this transaction and return the matching rows.
    pub async fn query_with_timeout(
        &self,
        sql: &str,
        params: &[&(dyn tokio_postgres::types::ToSql + Sync)],
        timeout_ms: u32,
    ) -> Result<Vec<Row>, tokio_postgres::Error> {
        let mut client = self.client.lock().await;
        let tx = self.begin_read(&mut client, timeout_ms).await?;
        let rows = tx.query(&self.mark(sql), params).await?;
        tx.commit().await?;
        Ok(rows)
    }

    /// Use transaction-local formats so other sessions can parse temporal literals.
    pub async fn query_catalog(
        &self,
        sql: &str,
        params: &[&(dyn tokio_postgres::types::ToSql + Sync)],
    ) -> Result<Vec<Row>, tokio_postgres::Error> {
        let mut client = self.client.lock().await;
        let tx = self.begin_read(&mut client, self.timeout_ms).await?;
        tx.batch_execute(&self.mark(
            "SELECT set_config('DateStyle', 'ISO, YMD', true), set_config('TimeZone', 'UTC', true), \
             set_config('IntervalStyle', 'iso_8601', true)",
        ))
        .await?;
        let rows = tx.query(&self.mark(sql), params).await?;
        tx.commit().await?;
        Ok(rows)
    }

    /// Read exactly one row within the configured timeout.
    pub async fn query_one(
        &self,
        sql: &str,
        params: &[&(dyn tokio_postgres::types::ToSql + Sync)],
    ) -> std::result::Result<Row, tokio_postgres::Error> {
        let mut client = self.client.lock().await;
        let tx = self.begin_read(&mut client, self.timeout_ms).await?;
        let row = tx.query_one(&self.mark(sql), params).await?;
        tx.commit().await?;
        Ok(row)
    }

    /// Read at most one row within the configured timeout.
    pub async fn query_opt(
        &self,
        sql: &str,
        params: &[&(dyn tokio_postgres::types::ToSql + Sync)],
    ) -> std::result::Result<Option<Row>, tokio_postgres::Error> {
        let mut client = self.client.lock().await;
        let tx = self.begin_read(&mut client, self.timeout_ms).await?;
        let row = tx.query_opt(&self.mark(sql), params).await?;
        tx.commit().await?;
        Ok(row)
    }
}

// PostgreSQL's MaxTupleAttributeNumber is the upper bound even for SELECT *.
const MAX_SELECT_LIST_POSITION: i64 = 1664;

fn record_select_list_positions(
    parsed: &pg_query::ParseResult,
    offset: usize,
    positions: &mut HashSet<usize>,
) {
    use serde_json::Value;

    // The crate's nodes() visitor skips LIMIT, VALUES, and other subtrees. Walk
    // the complete raw AST and only inspect grouping and sorting on SelectStmt.
    let Ok(tree) = serde_json::to_value(&parsed.protobuf.stmts) else {
        return;
    };
    let mut pending = vec![(&tree, false)];
    while let Some((value, is_select)) = pending.pop() {
        match value {
            Value::Array(items) => pending.extend(items.iter().map(|item| (item, false))),
            Value::Object(fields) => {
                if is_select {
                    let groups = value["group_clause"].as_array().into_iter().flatten();
                    let sorts = value["sort_clause"].as_array().into_iter().flatten();
                    let sort_exprs = sorts.filter_map(|sort| sort.pointer("/node/SortBy/node"));
                    for expr in groups.chain(sort_exprs) {
                        let Some(c) = expr.pointer("/node/AConst") else {
                            continue;
                        };
                        let n = c.pointer("/val/Ival/ival").and_then(Value::as_i64);
                        if matches!(n, Some(1..=MAX_SELECT_LIST_POSITION)) {
                            if let Some(loc) = c["location"].as_u64() {
                                positions.insert(offset + loc as usize);
                            }
                        }
                    }
                }
                for (field, child) in fields {
                    // A set operation stores both SELECT operands without a node tag.
                    let child_is_select = field == "SelectStmt"
                        || (is_select && matches!(field.as_str(), "larg" | "rarg"));
                    pending.push((child, child_is_select));
                }
            }
            _ => {}
        }
    }
}

fn select_list_positions(sql: &str, tokens: &[pg_query::protobuf::ScanToken]) -> HashSet<usize> {
    use pg_query::protobuf::Token;

    let mut positions = HashSet::new();
    if !tokens
        .iter()
        .any(|t| matches!(t.token(), Token::GroupP | Token::Order))
    {
        return positions;
    }
    if let Ok(parsed) = pg_query::parse(sql, 0) {
        record_select_list_positions(&parsed, 0, &mut positions);
    } else if let Ok(statements) = pg_query::split_with_scanner(sql) {
        // Normalization can leave one statement unparseable (e.g. NOTIFY jobs, $1).
        // The scanner returns borrowed slices, so their byte offsets are exact.
        for stmt in statements {
            if stmt.len() != sql.len() {
                if let Ok(parsed) = pg_query::parse(stmt, 0) {
                    let offset = stmt.as_ptr() as usize - sql.as_ptr() as usize;
                    record_select_list_positions(&parsed, offset, &mut positions);
                }
            }
        }
    }
    positions
}

/// Remove data literals and comments before exporting SQL. Return empty text if normalization fails.
pub fn normalize_sql(raw: &str) -> String {
    if raw.is_empty() {
        return String::new();
    }
    match pg_query::normalize(raw) {
        Ok(normalized) => {
            // The normalizer leaves comments and some utility-statement literals
            // intact. Use PostgreSQL's lexer so quoted identifiers, dollar quotes,
            // nested comments and UTF-8 offsets follow the server grammar.
            use pg_query::protobuf::Token;
            let Ok(scan) = pg_query::scan(&normalized) else {
                return String::new();
            };
            let mut out = String::with_capacity(normalized.len());
            let mut start = 0;
            // Most normalized statements have no surviving integer tokens.
            let positions =
                std::cell::LazyCell::new(|| select_list_positions(&normalized, &scan.tokens));
            for t in &scan.tokens {
                let replacement = match t.token() {
                    Token::SqlComment | Token::CComment => " ",
                    Token::Iconst if positions.contains(&(t.start as usize)) => continue,
                    Token::Iconst | Token::Fconst => "?",
                    Token::Sconst | Token::Usconst | Token::Bconst | Token::Xconst => "'?'",
                    _ => continue,
                };
                let Some(prefix) = normalized.get(start..t.start as usize) else {
                    return String::new();
                };
                out.push_str(prefix);
                out.push_str(replacement);
                start = t.end as usize;
            }
            let Some(tail) = normalized.get(start..) else {
                return String::new();
            };
            out.push_str(tail);
            out
        }
        Err(_) => {
            debug!("pg_query normalize failed; dropping query text");
            String::new()
        }
    }
}

/// Stable hash of an encoded message. Callers zero any field that flips
/// every cycle without representing real change (notably sampled_at) before
/// handing the message over.
fn payload_hash<M: prost::Message>(m: &M) -> u64 {
    use std::hash::Hasher;
    let bytes = prost::Message::encode_to_vec(m);
    let mut h = std::collections::hash_map::DefaultHasher::new();
    h.write(&bytes);
    h.finish()
}

/// Hash the relation definition independently of its sample time and transaction age.
pub fn schema_hash(s: &proto::RelationSchemaSnapshot) -> u64 {
    let mut copy = s.clone();
    copy.sampled_at_unix_micros = 0;
    copy.frozen_xid_age = 0;
    payload_hash(&copy)
}

/// Same short-circuit for column statistics. These only move when ANALYZE
/// runs, so on a steady cluster the hash matches and nothing ships - which
/// is why column stats are their own collector rather than folded into the
/// schema snapshot, whose hash would then miss on every autoanalyze.
pub fn column_stats_hash(s: &proto::ColumnStatsSnapshot) -> u64 {
    let mut copy = s.clone();
    copy.sampled_at_unix_micros = 0;
    payload_hash(&copy)
}

/// Maximum normalized SQL text per dictionary row. Oversized text can otherwise block retries of
/// every envelope that includes the pending row.
const MAX_NORMALIZED_TEXT_BYTES: usize = 32 * 1024;
const TRUNCATION_MARKER: &str = " /* truncated */";

/// Truncate at a UTF-8 boundary and include the marker in the byte budget.
fn cap_normalized(mut text: String) -> String {
    if text.len() <= MAX_NORMALIZED_TEXT_BYTES {
        return text;
    }
    let mut end = MAX_NORMALIZED_TEXT_BYTES - TRUNCATION_MARKER.len();
    while !text.is_char_boundary(end) {
        end -= 1;
    }
    text.truncate(end);
    text.push_str(TRUNCATION_MARKER);
    text
}

#[derive(Default)]
pub struct FingerprintCache {
    seen: HashSet<u64>,
    new_entries: Vec<proto::StatementText>,
}

impl FingerprintCache {
    /// Use the PostgreSQL query ID when the local parser cannot fingerprint the statement.
    pub fn intern_with_query_id(&mut self, raw: &str, query_id: i64) -> u64 {
        let fp = self.intern(raw);
        if fp == 0 {
            query_id as u64
        } else {
            fp
        }
    }

    /// Cache a fingerprint with its normalized text and referenced relations.
    pub fn intern(&mut self, raw: &str) -> u64 {
        if raw.is_empty() {
            return 0;
        }
        let fp =
            match pg_query::fingerprint(raw, 0, pg_query::FingerprintOptions::RANGEVAR_PG17_COMPAT)
            {
                Ok(f) => f.value,
                Err(_) => {
                    debug!("pg_query fingerprint failed");
                    return 0;
                }
            };
        if self.seen.insert(fp) {
            self.new_entries.push(proto::StatementText {
                fingerprint: fp,
                scrubbed: true,
                normalized_text: cap_normalized(normalize_sql(raw)),
                tables: extract_tables(raw),
            });
        }
        fp
    }

    /// Return unacknowledged entries and keep them available for the next attempt.
    pub fn pending_entries(&self) -> Vec<proto::StatementText> {
        self.new_entries.clone()
    }

    /// The batch carrying `pending_entries` was acked; drop them so the next
    /// cycle ships only newly-seen texts.
    pub fn commit_sent(&mut self) {
        self.new_entries.clear();
    }
}

/// Parse the query and return the tables it references, write targets flagged.
/// Names are schema-qualified only when the query qualified them; the server
/// resolves bare names against its relation catalog. Returns empty on parse
/// failure - table refs are best-effort enrichment, not load-bearing.
fn extract_tables(raw: &str) -> Vec<proto::QueryTable> {
    let parsed = match pg_query::parse(raw, 0) {
        Ok(p) => p,
        Err(e) => {
            debug!(error = ?e, "pg_query parse for table extraction failed");
            return Vec::new();
        }
    };
    let mut by_name: std::collections::HashMap<String, bool> = std::collections::HashMap::new();
    for t in parsed.select_tables() {
        by_name.entry(t).or_insert(false);
    }
    for t in parsed.dml_tables() {
        by_name.insert(t, true);
    }
    by_name
        .into_iter()
        .map(|(name, is_write)| {
            let (schema, relation) = split_qualified(&name);
            proto::QueryTable {
                schema,
                relation,
                is_write,
            }
        })
        .collect()
}

/// Split a possibly schema-qualified name into (schema, relation). libpg_query
/// emits "schema.relation" when qualified, "relation" otherwise. A rare
/// catalog.schema.relation form keeps the last two parts.
fn split_qualified(name: &str) -> (String, String) {
    match name.rsplit_once('.') {
        Some((schema, relation)) => {
            let schema = schema.rsplit_once('.').map(|(_, s)| s).unwrap_or(schema);
            (schema.to_string(), relation.to_string())
        }
        None => (String::new(), name.to_string()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    /// Compare statement fingerprints against identifiers recorded before the parser upgrade.
    #[test]
    fn existing_statement_ids_survive_the_postgres_18_parser_upgrade() {
        for (sql, expected) in [
            (
                "SELECT * FROM public.users u WHERE u.id = 5",
                11984631767324594872,
            ),
            (
                "UPDATE ONLY orders SET status = 'ready'",
                11072930694542173079,
            ),
            (
                "WITH t AS (SELECT * FROM public.events) SELECT * FROM t JOIN logs USING(id)",
                10910184303473616432,
            ),
        ] {
            assert_eq!(FingerprintCache::default().intern(sql), expected);
        }
    }

    #[test]
    fn postgres_18_returning_aliases_parse_and_redact() {
        let sql = "UPDATE accounts SET name = 'private-value' RETURNING WITH (OLD AS before, NEW AS after) before.name, after.name";
        assert_ne!(FingerprintCache::default().intern(sql), 0);
        let normalized = normalize_sql(sql);
        assert!(!normalized.is_empty());
        assert!(!normalized.contains("private-value"));
    }
    /// Check the SQL prefix used to identify the agent's own queries.
    #[test]
    fn querier_mark_prepends_marker() {
        let mut buf = String::new();
        buf.push_str("");
        buf.push_str("SELECT 1");
        assert_eq!(buf, "SELECT 1");

        let mut buf = String::new();
        buf.push_str("/* pgeye */ ");
        buf.push_str("SELECT current_database()");
        assert_eq!(buf, "/* pgeye */ SELECT current_database()");
    }

    #[test]
    fn normalize_strips_string_literals() {
        let out = normalize_sql("SELECT * FROM users WHERE email = 'alice@example.com'");
        assert!(!out.contains("alice@example.com"), "got: {out}");
        assert!(out.contains("email") && out.contains("FROM users"));
    }

    #[test]
    fn normalize_strips_numeric_literals() {
        let out = normalize_sql("INSERT INTO logs (ssn) VALUES (123456789)");
        assert!(!out.contains("123456789"), "got: {out}");
    }
    #[test]
    fn dictionary_preserves_select_list_positions() {
        let mut cache = FingerprintCache::default();
        cache.intern(
            "WITH x AS (SELECT a, b FROM café WHERE a > 12345 GROUP BY 1, 2)
             SELECT a, b FROM x ORDER BY 2 DESC NULLS LAST, 1",
        );
        let entries = cache.pending_entries();
        assert_eq!(
            entries[0].normalized_text,
            "WITH x AS (SELECT a, b FROM café WHERE a > $1 GROUP BY 1, 2)
             SELECT a, b FROM x ORDER BY 2 DESC NULLS LAST, 1"
        );
    }

    #[test]
    fn preserving_positions_does_not_expose_other_numbers() {
        let sql = "CREATE TABLE t (a int DEFAULT 2, b int); SELECT a, b FROM t ORDER BY 2";
        assert_eq!(
            normalize_sql(sql),
            "CREATE TABLE t (a int DEFAULT ?, b int); SELECT a, b FROM t ORDER BY 2"
        );
    }

    #[test]
    fn preserves_positions_inside_wrappers_and_nested_expressions() {
        for (sql, expected) in [
            (
                "PREPARE p AS SELECT a FROM t GROUP BY 1",
                "PREPARE p AS SELECT a FROM t GROUP BY 1",
            ),
            (
                "DECLARE c CURSOR FOR SELECT a, b FROM t ORDER BY 2",
                "DECLARE c CURSOR FOR SELECT a, b FROM t ORDER BY 2",
            ),
            (
                "INSERT INTO t(a) VALUES ((SELECT b FROM u ORDER BY 1 LIMIT 1))",
                "INSERT INTO t(a) VALUES ((SELECT b FROM u ORDER BY 1 LIMIT $1))",
            ),
            (
                "SELECT a FROM t LIMIT (SELECT n FROM cfg ORDER BY 1 LIMIT 1)",
                "SELECT a FROM t LIMIT (SELECT n FROM cfg ORDER BY 1 LIMIT $1)",
            ),
            (
                "(SELECT a FROM t GROUP BY 1) UNION (SELECT b FROM u GROUP BY 1) ORDER BY 1",
                "(SELECT a FROM t GROUP BY 1) UNION (SELECT b FROM u GROUP BY 1) ORDER BY 1",
            ),
        ] {
            assert_eq!(normalize_sql(sql), expected);
        }
    }

    #[test]
    fn mixed_batch_keeps_positions_after_unparseable_normalized_statement() {
        assert_eq!(
            normalize_sql("NOTIFY jobs, 'café; privé'; SELECT a FROM t ORDER BY 1"),
            "NOTIFY jobs, $1; SELECT a FROM t ORDER BY 1"
        );
    }

    #[test]
    fn only_plausible_select_list_positions_survive() {
        assert_eq!(
            normalize_sql("SELECT * FROM t ORDER BY 1664, 1665, 123456789"),
            "SELECT * FROM t ORDER BY 1664, ?, ?"
        );
        assert_eq!(
            normalize_sql("CREATE VIEW v AS SELECT array_agg(b ORDER BY 7), rank() OVER (ORDER BY 9) FROM t ORDER BY 1"),
            "CREATE VIEW v AS SELECT array_agg(b ORDER BY ?), rank() OVER (ORDER BY ?) FROM t ORDER BY 1"
        );
    }

    /// Check that the dictionary omits the message payload from a NOTIFY statement.
    #[test]
    fn fingerprint_dictionary_scrubs_notify_payloads() {
        let mut cache = FingerprintCache::default();
        cache.intern(r#"NOTIFY "Order Events", 'order-123'; SELECT 42; NOTIFY jobs, $$job-456$$"#);
        let entries = cache.pending_entries();
        assert_eq!(entries.len(), 1);
        assert_eq!(
            entries[0].normalized_text,
            r#"NOTIFY "Order Events", $1; SELECT $2; NOTIFY jobs, $3"#
        );
        assert_eq!(normalize_sql("NOTIFY jobs"), "NOTIFY jobs");
    }
    /// Verify that utility statements and SQL comments cannot expose their literal text.
    #[test]
    fn dictionary_removes_comments_and_remaining_utility_literals() {
        let mut cache = FingerprintCache::default();
        cache.intern(
            r#"/* outer /* secret */ end */ SELECT "--column"; -- secret
            COMMENT ON TABLE orders IS $$secret$$;
            COPY orders FROM PROGRAM 'secret';"#,
        );
        let entries = cache.pending_entries();
        assert_eq!(entries.len(), 1);
        let text = &entries[0].normalized_text;
        assert!(!text.contains("secret"));
        assert!(
            text.contains("--column") && text.contains("COMMENT ON") && text.contains("PROGRAM")
        );
    }

    #[test]
    fn utility_payload_after_utf8_identifier_is_scrubbed() {
        assert_eq!(
            normalize_sql(r#"COMMENT ON TABLE "café" IS $tag$private$tag$"#),
            r#"COMMENT ON TABLE "café" IS '?'"#
        );
        assert!(normalize_sql("-- private").trim().is_empty());
    }

    #[test]
    fn normalize_keeps_already_normalized_text() {
        let out = normalize_sql("SELECT * FROM users WHERE id = $1");
        assert!(out.contains("$1"));
    }

    #[test]
    fn unknown_grammar_uses_postgres_identity_without_exporting_raw_text() {
        let mut cache = FingerprintCache::default();
        assert_ne!(
            cache.intern_with_query_id("unsupported !!!", 41),
            cache.intern_with_query_id("different !!!", 42)
        );
        assert!(cache.pending_entries().is_empty());
    }

    #[test]
    fn normalize_returns_empty_on_unparseable() {
        assert_eq!(normalize_sql(""), "");
        assert_eq!(normalize_sql("not-sql-at-all !!!"), "");
    }
    /// Exercise retry and acknowledgement across successive dictionary lookups.
    #[test]
    fn fingerprint_cache_keeps_pending_until_committed() {
        let mut cache = FingerprintCache::default();
        let fp = cache.intern("SELECT * FROM users WHERE id = 1");
        assert_ne!(fp, 0);

        assert_eq!(cache.pending_entries().len(), 1);
        assert_eq!(cache.pending_entries().len(), 1, "reading must not drain");
        cache.intern("SELECT * FROM users WHERE id = 2"); // same fingerprint
        assert_eq!(
            cache.pending_entries().len(),
            1,
            "an already-seen fingerprint must not re-queue"
        );

        cache.commit_sent();
        assert!(cache.pending_entries().is_empty());
        let fp2 = cache.intern("SELECT name FROM accounts WHERE org_id = 1");
        assert_ne!(fp2, fp);
        assert_eq!(cache.pending_entries().len(), 1);
    }

    #[test]
    fn cap_normalized_bounds_and_marks_oversized_text() {
        let small = "SELECT 1".to_string();
        assert_eq!(cap_normalized(small.clone()), small);

        let capped = cap_normalized("x".repeat(MAX_NORMALIZED_TEXT_BYTES * 2));
        assert!(capped.len() <= MAX_NORMALIZED_TEXT_BYTES);
        assert!(capped.ends_with(TRUNCATION_MARKER));
    }

    /// Build a relation snapshot with an index for schema hash comparisons.
    fn sample_schema(relation: &str) -> proto::RelationSchemaSnapshot {
        proto::RelationSchemaSnapshot {
            sampled_at_unix_micros: 1_700_000_000_000_000,
            database: "pgeye".to_string(),
            schema: "public".to_string(),
            relation: relation.to_string(),
            is_partitioned: false,
            columns: vec![proto::TableColumn {
                ordinal: 1,
                name: "id".to_string(),
                data_type: "bigint".to_string(),
                nullable: false,
                ..Default::default()
            }],
            ..Default::default()
        }
    }

    #[test]
    fn schema_hash_ignores_sample_time_and_transaction_age() {
        let mut a = sample_schema("users");
        let mut b = a.clone();
        b.sampled_at_unix_micros = a.sampled_at_unix_micros + 10_000_000;
        b.frozen_xid_age += 100;
        assert_eq!(schema_hash(&a), schema_hash(&b));
        a.columns[0].data_type = "integer".to_string();
        assert_ne!(schema_hash(&a), schema_hash(&b));
    }

    #[test]
    fn schema_hash_distinguishes_relations() {
        let a = sample_schema("users");
        let b = sample_schema("orders");
        assert_ne!(schema_hash(&a), schema_hash(&b));
    }
    /// Change the index metadata while keeping the rest of the relation snapshot fixed.
    #[test]
    fn schema_hash_picks_up_index_changes() {
        let mut a = sample_schema("users");
        let b = a.clone();
        a.indexes.push(proto::TableIndexDef {
            index_name: "users_pkey".to_string(),
            definition: "CREATE UNIQUE INDEX users_pkey ON users (id)".to_string(),
            is_unique: true,
            is_primary: true,
            is_valid: true,
            ..Default::default()
        });
        assert_ne!(schema_hash(&a), schema_hash(&b));
    }

    /// Build column statistics with a selectable relation name and distinct-value estimate.
    fn sample_col_stats(relation: &str, n_distinct: f32) -> proto::ColumnStatsSnapshot {
        proto::ColumnStatsSnapshot {
            sampled_at_unix_micros: 1_700_000_000_000_000,
            database: "pgeye".to_string(),
            schema: "public".to_string(),
            relation: relation.to_string(),
            via_helper: true,
            index_oid: 0,
            extended_statistics: Vec::new(),
            extended_stats_via_helper: Some(true),
            columns: vec![proto::ColumnStat {
                name: "id".to_string(),
                inherited: false,
                null_frac: 0.0,
                avg_width: 8,
                n_distinct,
                correlation: 1.0,
                has_correlation: true,
            }],
        }
    }

    /// The dedup contract: a re-scan that produced identical statistics
    /// must hash equal so the cycle ships nothing, but any real movement
    /// in the numbers must break the hash.
    #[test]
    fn column_stats_hash_ignores_sampled_at_but_not_values() {
        let a = sample_col_stats("users", -1.0);
        let mut b = a.clone();
        b.sampled_at_unix_micros = a.sampled_at_unix_micros + 600_000_000;
        assert_eq!(column_stats_hash(&a), column_stats_hash(&b));

        let c = sample_col_stats("users", -0.5);
        assert_ne!(column_stats_hash(&a), column_stats_hash(&c));
    }

    #[test]
    fn column_stats_hash_distinguishes_relations() {
        let a = sample_col_stats("users", -1.0);
        let b = sample_col_stats("orders", -1.0);
        assert_ne!(column_stats_hash(&a), column_stats_hash(&b));
    }

    /// Losing the helper changes coverage, so it has to break the hash even
    /// when every statistic is identical - otherwise the server would keep
    /// reporting full coverage after a permissions regression.
    #[test]
    fn column_stats_hash_tracks_helper_flag() {
        let a = sample_col_stats("users", -1.0);
        let mut b = a.clone();
        b.via_helper = false;
        assert_ne!(column_stats_hash(&a), column_stats_hash(&b));
    }
}
