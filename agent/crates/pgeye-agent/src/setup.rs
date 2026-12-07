use anyhow::{Context, Result};

use crate::collectors::core::column_stats::extended;
use crate::config::Config;
use crate::orchestrator::target_databases;
use crate::pool::{build_pool, build_tls, DbFilter};
use crate::querier::Querier;

const COLUMN_STATS_FN: &str = include_str!("../sql/get_column_stats.sql");

/// Quote a Postgres identifier: wrap in double quotes and double any that
/// appear inside. Role and database names reach us from a DSN and a
/// catalog, so neither is guaranteed to be a bare lowercase word.
fn quote_ident(raw: &str) -> String {
    format!("\"{}\"", raw.replace('"', "\"\""))
}

/// Encode only the database path of a libpq URI. Explicit reuse retains the
/// operator's host, role, port and TLS settings across the psql reconnect.
fn connect_args(raw: &str) -> Result<String> {
    if raw.chars().any(char::is_control) {
        anyhow::bail!("database name {raw:?} has a control character; refusing to emit setup SQL");
    }
    let name = percent_encoding::utf8_percent_encode(raw, percent_encoding::NON_ALPHANUMERIC);
    Ok(format!("-reuse-previous=on postgresql:///{name}"))
}

/// Print the helper installation and grants for the configured monitoring roles.
pub async fn print_setup_sql(cfg: &Config) -> Result<()> {
    println!("-- pgeye agent setup SQL");
    println!("-- Run as a superuser. Review before executing.");

    for server in &cfg.servers {
        let pg_cfg: tokio_postgres::Config = server
            .dsn
            .parse()
            .with_context(|| format!("parsing DSN for server {}", server.name))?;
        let role = pg_cfg.get_user().unwrap_or("").to_string();
        if role.is_empty() {
            anyhow::bail!(
                "server {}: DSN has no user, cannot generate GRANT statements",
                server.name
            );
        }

        let tls = build_tls(server)?;
        let pool = build_pool(&pg_cfg, None, &tls)?;
        let conn = pool
            .get()
            .await
            .with_context(|| format!("connecting to server {}", server.name))?;
        let querier = Querier::new(conn, &server.query_marker, server.statement_timeout_ms);
        let databases = target_databases(&querier, &DbFilter::from(server)).await?;

        let quoted_role = quote_ident(&role);
        println!("\n-- ===== server: {} =====", server.name);
        if !server.collect_column_stats {
            println!("-- collect_column_stats = false for this server; nothing to install.");
            continue;
        }
        for db in &databases {
            println!("\n\\connect {}", connect_args(db)?);
            println!("CREATE SCHEMA IF NOT EXISTS pgeye;");
            println!("GRANT USAGE ON SCHEMA pgeye TO {quoted_role};");
            println!("BEGIN;");
            println!("{COLUMN_STATS_FN}");
            // Default EXECUTE on a new function is PUBLIC. Left as-is, any
            // local role could call a SECURITY DEFINER function and read
            // statistics for tables it cannot otherwise see.
            println!("REVOKE ALL ON FUNCTION pgeye.get_column_stats() FROM PUBLIC;");
            println!("GRANT EXECUTE ON FUNCTION pgeye.get_column_stats() TO {quoted_role};");
            println!("{}", extended::helper_sql());
            println!("REVOKE ALL ON FUNCTION pgeye.get_extended_stats() FROM PUBLIC;");
            println!("GRANT EXECUTE ON FUNCTION pgeye.get_extended_stats() TO {quoted_role};");
            println!("COMMIT;");
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quotes_and_escapes_identifiers() {
        assert_eq!(quote_ident("pgeye"), "\"pgeye\"");
        assert_eq!(quote_ident("we\"ird"), "\"we\"\"ird\"");
    }

    #[test]
    fn connect_args_rejects_control_characters() {
        assert!(connect_args("evil\n\\connect postgres").is_err());
        assert!(connect_args("tab\there").is_err());
    }

    #[test]
    fn connects_to_literal_database_name() {
        assert_eq!(
            connect_args("Sales=FY/25").unwrap(),
            "-reuse-previous=on postgresql:///Sales%3DFY%2F25"
        );
    }
    /// Exercise the supported PostgreSQL TLS modes and reject unsupported values.
    #[test]
    fn agent_accepts_only_core_sslmodes() {
        for ok in ["disable", "prefer", "require"] {
            let dsn = format!("postgres://u:p@h/db?sslmode={ok}");
            assert!(
                dsn.parse::<tokio_postgres::Config>().is_ok(),
                "{ok} should parse"
            );
        }
        for bad in ["verify-ca", "verify-full"] {
            let dsn = format!("postgres://u:p@h/db?sslmode={bad}");
            assert!(
                dsn.parse::<tokio_postgres::Config>().is_err(),
                "{bad} must fail"
            );
        }
    }

    /// The embedded definition is the third restatement of the allowlist
    /// (proto message, collector SELECT, this signature). Guard it here too.
    /// Comments are stripped first: they name the excluded columns on
    /// purpose, to explain why they are excluded.
    #[test]
    fn helper_definition_excludes_value_bearing_columns() {
        let body: String = COLUMN_STATS_FN
            .lines()
            .filter(|l| !l.trim_start().starts_with("--"))
            .collect::<Vec<_>>()
            .join("\n");
        for dangerous in crate::collectors::core::column_stats::VALUE_BEARING_COLUMNS {
            assert!(
                !body.contains(dangerous),
                "helper must never select {dangerous}"
            );
        }
        assert!(!body.to_uppercase().contains("SELECT *"));
        assert!(body.contains("SECURITY DEFINER"));
        assert!(body.contains("SET search_path = pg_catalog"));
    }
}
