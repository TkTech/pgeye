use std::env;

/// Read the opt-in database URL for live collector tests.
fn maybe_dsn() -> Option<String> {
    match env::var("PGEYE_TEST_DSN") {
        Ok(d) => Some(d),
        Err(_) => {
            eprintln!(
                "PGEYE_TEST_DSN not set; skipping integration test. \
                 Set it to a Postgres DSN with pg_stat_statements enabled."
            );
            None
        }
    }
}
/// Run the server probe against PostgreSQL and validate its version metadata.
#[tokio::test]
/// Run the server probe against PostgreSQL and validate its version metadata.
async fn server_info_query_against_real_postgres() {
    let Some(dsn) = maybe_dsn() else { return };

    let (client, connection) = tokio_postgres::connect(&dsn, tokio_postgres::NoTls)
        .await
        .expect("connect");
    tokio::spawn(async move {
        let _ = connection.await;
    });

    let row = client
        .query_one(
            "SELECT current_setting('server_version'),
                    current_setting('server_version_num')::int,
                    EXISTS(SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements')",
            &[],
        )
        .await
        .expect("server info query");
    let server_version: String = row.get(0);
    let version_num: i32 = row.get(1);
    let pss_present: bool = row.get(2);
    assert!(!server_version.is_empty());
    assert!(
        version_num >= 140000,
        "pgeye requires Postgres 14+, got {version_num}"
    );
    // We don't assert pss_present - caller may run against a vanilla PG.
    let _ = pss_present;
}
/// Exercise the slot WAL calculation on the connected PostgreSQL version.
#[tokio::test]
/// Exercise the slot WAL calculation on the connected PostgreSQL version.
async fn replication_slot_wal_expr_runs_without_error() {
    let Some(dsn) = maybe_dsn() else { return };

    let (client, connection) = tokio_postgres::connect(&dsn, tokio_postgres::NoTls)
        .await
        .expect("connect");
    tokio::spawn(async move {
        let _ = connection.await;
    });

    let in_recovery: bool = client
        .query_one("SELECT pg_is_in_recovery()", &[])
        .await
        .expect("pg_is_in_recovery")
        .get(0);

    let dist: i64 = client
        .query_one(
            "SELECT pg_wal_lsn_diff(
                 CASE WHEN pg_is_in_recovery()
                      THEN pg_last_wal_replay_lsn()
                      ELSE pg_current_wal_flush_lsn() END,
                 '0/0'::pg_lsn)::int8",
            &[],
        )
        .await
        .expect("retained-WAL expression must run without error")
        .get(0);

    if !in_recovery {
        assert!(
            dist > 0,
            "on a primary the CASE takes the flush-LSN branch and yields a real WAL distance"
        );
    }
}
/// Check that the database statistics query returns a live database.
#[tokio::test]
/// Check that the database statistics query returns a live database.
async fn pg_stat_database_query_returns_rows() {
    let Some(dsn) = maybe_dsn() else { return };

    let (client, connection) = tokio_postgres::connect(&dsn, tokio_postgres::NoTls)
        .await
        .expect("connect");
    tokio::spawn(async move {
        let _ = connection.await;
    });

    let rows = client
        .query(
            "SELECT datname, xact_commit FROM pg_stat_database WHERE datname IS NOT NULL",
            &[],
        )
        .await
        .expect("pg_stat_database");
    assert!(
        !rows.is_empty(),
        "pg_stat_database should always return at least one row"
    );
}
/// Compress a chunk and compare the reported size with its physical storage.
#[tokio::test]
/// Compress a chunk and compare the reported size with its physical storage.
async fn compressed_chunk_bytes_fold_into_the_visible_chunk() {
    let Some(dsn) = maybe_dsn() else { return };

    let (client, connection) = tokio_postgres::connect(&dsn, tokio_postgres::NoTls)
        .await
        .expect("connect");
    tokio::spawn(async move {
        let _ = connection.await;
    });

    let has_ts: bool = client
        .query_one(
            "SELECT EXISTS(SELECT 1 FROM pg_extension WHERE extname = 'timescaledb')",
            &[],
        )
        .await
        .expect("extension check")
        .get(0);
    if !has_ts {
        eprintln!("timescaledb not installed; skipping compression-fold test.");
        return;
    }

    client
        .batch_execute(
            "DROP TABLE IF EXISTS _pgeye_it_comp;
             CREATE TABLE _pgeye_it_comp (ts timestamptz NOT NULL, v bigint);
             SELECT create_hypertable('_pgeye_it_comp', by_range('ts', INTERVAL '1 day'));
             INSERT INTO _pgeye_it_comp
                 SELECT now() - interval '2 days', g FROM generate_series(1, 5000) g;
             ALTER TABLE _pgeye_it_comp SET (timescaledb.compress);
             SELECT compress_chunk(ch) FROM show_chunks('_pgeye_it_comp') ch;",
        )
        .await
        .expect("build compressed hypertable");

    // The relation_sizes collector's Timescale-variant query, verbatim: the
    // compressed CTE folds compress_hyper_* bytes into the visible chunk and
    // the exclusion predicate keeps the internal objects out of the output.
    let rows = client
        .query(
            "WITH RECURSIVE ancestors AS (
                SELECT inhrelid AS leaf, inhparent AS ancestor, 1 AS depth
                FROM pg_inherits
              UNION ALL
                SELECT a.leaf, i.inhparent, a.depth + 1
                FROM ancestors a
                JOIN pg_inherits i ON i.inhrelid = a.ancestor
             ),
             topmost AS (
                SELECT DISTINCT ON (leaf) leaf, ancestor
                FROM ancestors
                ORDER BY leaf, depth DESC
             ),
             compressed AS (
                SELECT s.chunk_schema, s.chunk_name,
                       s.after_compression_total_bytes AS c_total
                FROM timescaledb_information.hypertables h,
                     LATERAL chunk_compression_stats(
                         to_regclass(format('%I.%I', h.hypertable_schema, h.hypertable_name))
                     ) s
                WHERE s.after_compression_total_bytes IS NOT NULL
             )
             SELECT c.relname::text,
                    (COALESCE(pg_total_relation_size(c.oid), 0)
                        + COALESCE(cs.c_total, 0))::int8 AS total,
                    COALESCE(cs.c_total, 0)::int8 AS folded,
                    COALESCE(pc.relname, '')::text AS parent_relation
             FROM pg_class c
             JOIN pg_namespace n ON n.oid = c.relnamespace
             LEFT JOIN topmost t ON t.leaf = c.oid
             LEFT JOIN pg_class pc ON pc.oid = t.ancestor
             LEFT JOIN compressed cs
                    ON cs.chunk_schema = n.nspname AND cs.chunk_name = c.relname
             WHERE c.relkind IN ('r', 'p')
               AND n.nspname NOT IN ('pg_catalog', 'information_schema')
               AND n.nspname NOT LIKE 'pg_toast%'
               AND n.nspname NOT LIKE 'pg_temp%'
               AND NOT (n.nspname = '_timescaledb_internal'
                        AND (c.relname ~ '^compress_hyper_[0-9]+_[0-9]+_chunk$'
                             OR c.relname ~ '^_compressed_hypertable_[0-9]+$'))",
            &[],
        )
        .await
        .expect("collector-shaped query");

    let mut chunk_folded: i64 = 0;
    for row in &rows {
        let name: String = row.get(0);
        assert!(
            !name.starts_with("compress_hyper_"),
            "internal compressed chunk leaked into output: {name}"
        );
        assert!(
            !name.starts_with("_compressed_hypertable_"),
            "internal compressed hypertable leaked into output: {name}"
        );
        let parent: String = row.get(3);
        if parent == "_pgeye_it_comp" {
            chunk_folded = row.get(2);
        }
    }
    assert!(
        chunk_folded > 0,
        "compressed bytes were not folded into the visible chunk"
    );

    let _ = client.batch_execute("DROP TABLE _pgeye_it_comp").await;
}
/// Prepare a transaction and check how the snapshot identifies its locks.
#[tokio::test]
/// Prepare a transaction and check how the snapshot identifies its locks.
async fn lock_snapshot_includes_prepared_holders_and_excludes_the_sampler() {
    let Some(dsn) = maybe_dsn() else { return };
    let (reader, connection) = tokio_postgres::connect(&dsn, tokio_postgres::NoTls)
        .await
        .unwrap();
    tokio::spawn(connection);
    let settings = reader
        .query_one(
            "SELECT pg_backend_pid(), current_setting('max_prepared_transactions')::int",
            &[],
        )
        .await
        .unwrap();
    if settings.get::<_, i32>(1) == 0 {
        eprintln!("prepared transactions disabled; skipping prepared lock test");
        return;
    }
    let sampler: i32 = settings.get(0);
    let name = format!("pgeye_lock_{}", uuid::Uuid::new_v4().simple());
    reader
        .batch_execute(&format!("CREATE TABLE {name} (id int)"))
        .await
        .unwrap();
    reader
        .batch_execute(&format!(
            "BEGIN; LOCK TABLE {name} IN ROW SHARE MODE; PREPARE TRANSACTION '{name}'"
        ))
        .await
        .unwrap();

    let rows = reader
        .query(include_str!("../src/collectors/core/locks.sql"), &[])
        .await;
    reader
        .batch_execute(&format!("ROLLBACK PREPARED '{name}'"))
        .await
        .unwrap();
    reader
        .batch_execute(&format!("DROP TABLE {name}"))
        .await
        .unwrap();
    let rows = rows.unwrap();
    assert!(rows.iter().all(|r| r.get::<_, i32>(0) != sampler));
    assert!(rows.iter().any(|r| r.get::<_, i32>(0) == 0
        && r.get::<_, &str>(4) == name
        && r.get::<_, &str>(5) == "RowShareLock"
        && r.get::<_, bool>(6)));
}
/// Check relation names across databases, including locks on shared catalogs.
#[tokio::test]
/// Check relation names across databases, including locks on shared catalogs.
async fn lock_names_are_scoped_to_the_database_that_owns_the_relation() {
    let Some(dsn) = maybe_dsn() else { return };
    let (reader, connection) = tokio_postgres::connect(&dsn, tokio_postgres::NoTls)
        .await
        .unwrap();
    tokio::spawn(connection);
    let here: String = reader
        .query_one("SELECT current_database()", &[])
        .await
        .unwrap()
        .get(0);
    let other = if here == "postgres" {
        "template1"
    } else {
        "postgres"
    };
    let mut config: tokio_postgres::Config = dsn.parse().unwrap();
    config.dbname(other);
    let (mut holder, connection) = config.connect(tokio_postgres::NoTls).await.unwrap();
    tokio::spawn(connection);
    let tx = holder.transaction().await.unwrap();
    // pg_class has the same OID in both databases but is database-local.
    // pg_database is shared, so its name can be resolved in either catalog.
    tx.batch_execute("LOCK TABLE pg_catalog.pg_class, pg_catalog.pg_database IN ACCESS SHARE MODE")
        .await
        .unwrap();
    let pid: i32 = tx
        .query_one("SELECT pg_backend_pid()", &[])
        .await
        .unwrap()
        .get(0);
    let rows = reader
        .query(include_str!("../src/collectors/core/locks.sql"), &[])
        .await
        .unwrap();
    let locks: Vec<_> = rows
        .iter()
        .filter(|r| r.get::<_, i32>(0) == pid && r.get::<_, &str>(1) == "relation")
        .collect();
    assert!(locks.iter().any(|r| r.get::<_, &str>(2) == other));
    assert!(locks
        .iter()
        .filter(|r| r.get::<_, &str>(2) == other)
        .all(|r| r.get::<_, &str>(3).is_empty() && r.get::<_, &str>(4).is_empty()));
    assert!(locks.iter().any(|r| r.get::<_, &str>(4) == "pg_database"));
}
/// Exceed the row cap and check that the sequence nearest exhaustion ranks first.
#[tokio::test]
/// Exceed the row cap and check that the sequence nearest exhaustion ranks first.
async fn sequence_cap_keeps_the_sequence_closest_to_exhaustion() {
    let Some(dsn) = maybe_dsn() else { return };
    let (client, connection) = tokio_postgres::connect(&dsn, tokio_postgres::NoTls)
        .await
        .unwrap();
    tokio::spawn(connection);
    // Shadow the catalog for this connection so the real cutoff is exercised
    // without creating 5,001 persistent sequences.
    client
        .batch_execute(
            "CREATE TEMP VIEW pg_sequences AS
         SELECT 'public' AS schemaname, 'early_' || n AS sequencename,
                5000::bigint AS last_value, 1000000::bigint AS max_value, false AS cycle,
                1::bigint AS start_value, 1::bigint AS increment_by, 1::bigint AS min_value
         FROM generate_series(1, 5000) n
         UNION ALL SELECT 'public', 'z_urgent', 99, 100, false, 1, 1, 1",
        )
        .await
        .unwrap();
    let rows = client
        .query(include_str!("../src/collectors/core/sequences.sql"), &[])
        .await
        .unwrap();
    assert_eq!(rows.len(), 5000);
    assert_eq!(rows[0].get::<_, &str>(1), "z_urgent");
}
