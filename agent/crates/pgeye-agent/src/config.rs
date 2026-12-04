use serde::Deserialize;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config {
    /// Telemetry endpoint, e.g. https://app.pgeye.io/api/ingest/v1/snapshots
    pub endpoint: String,
    /// Explicit opt-in for plaintext delivery outside loopback.
    #[serde(default)]
    pub allow_insecure_http: bool,
    /// One block per Postgres server this collector watches.
    #[serde(rename = "server", default)]
    pub servers: Vec<ServerConfig>,
}

#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ServerConfig {
    /// Stable label used in logs and shipped to the server as
    /// `ServerInfo.hostname_hint`. Must be unique within the config.
    pub name: String,
    /// Postgres DSN. The role needs `pg_monitor` + CONNECT on every database
    /// the agent is supposed to monitor.
    pub dsn: String,
    /// Ingest token issued by pgeye for this server (`pgeye_a_...`).
    pub token: String,
    /// Explicit allow-list of databases to monitor. When set, only these are
    /// scanned. When unset, the agent discovers every non-template database
    /// with `datallowconn=true` and filters by `databases_exclude`. An explicitly
    /// included database that disallows connections appears as unreachable.
    #[serde(default)]
    pub databases: Option<Vec<String>>,
    /// Databases to omit from auto-discovery. Ignored if `databases` is set.
    #[serde(default)]
    pub databases_exclude: Vec<String>,
    /// Per-query timeout, applied inside each read-only transaction (default 40s).
    #[serde(default = "default_statement_timeout_ms")]
    pub statement_timeout_ms: u32,
    /// Timeout in milliseconds for the pg_stat_statements transaction. Zero disables the timeout.
    #[serde(default = "default_statements_timeout_ms")]
    pub statements_timeout_ms: u32,
    /// SQL-comment prefix prepended to every query the agent issues.
    /// Shows up in `pg_stat_activity.query` / `pg_stat_statements.query` so
    /// a DBA can identify the agent's traffic at a glance. The trailing
    /// space is intentional - the marker concatenates directly with each
    /// SQL string. Customize if a different label is preferred.
    #[serde(default = "default_query_marker")]
    pub query_marker: String,
    /// Path to a PEM bundle of additional CA certificates to trust. Use this
    /// for managed Postgres providers (AWS RDS, Cloud SQL, etc.) whose roots
    /// aren't in the bundled Mozilla CA store.
    #[serde(default)]
    pub tls_ca_file: Option<PathBuf>,
    /// Last-resort escape hatch: when true, the agent accepts any TLS cert,
    /// including self-signed and expired. Pointing `tls_ca_file` at the right
    /// bundle is strictly preferable. Logged loudly on startup.
    #[serde(default)]
    pub tls_accept_invalid_certs: bool,
    /// Collect planner column statistics (null_frac, avg_width, n_distinct,
    /// correlation) from pg_stats. These four scalars carry no row values -
    /// see the safety contract on ColumnStatsSnapshot in the proto - but the
    /// knob exists for deployments that want zero column-level introspection.
    #[serde(default = "default_true")]
    pub collect_column_stats: bool,
}

fn default_true() -> bool {
    true
}

fn default_statement_timeout_ms() -> u32 {
    40_000
}

fn default_statements_timeout_ms() -> u32 {
    120_000
}

fn default_query_marker() -> String {
    "/* pgeye */ ".to_string()
}

impl Config {
    /// Require HTTPS outside loopback unless the operator explicitly allows HTTP.
    fn validate_endpoint(&self) -> anyhow::Result<()> {
        let url = reqwest::Url::parse(&self.endpoint)
            .map_err(|_| anyhow::anyhow!("invalid ingest endpoint URL"))?;
        let host = url
            .host_str()
            .ok_or_else(|| anyhow::anyhow!("missing ingest endpoint host"))?;
        anyhow::ensure!(
            url.username().is_empty() && url.password().is_none(),
            "ingest endpoint must not contain credentials"
        );
        let loopback = host.trim_end_matches('.') == "localhost"
            || host
                .trim_start_matches('[')
                .trim_end_matches(']')
                .parse::<std::net::IpAddr>()
                .is_ok_and(|ip| ip.is_loopback());
        anyhow::ensure!(url.scheme() == "https" ||
            (url.scheme() == "http" && (loopback || self.allow_insecure_http)),
            "use HTTPS for ingest or explicitly set allow_insecure_http for a private HTTP endpoint");
        Ok(())
    }

    /// Validate server names and endpoint settings without exposing credentials in parse errors.
    pub fn load(path: &Path) -> anyhow::Result<Self> {
        let raw = std::fs::read_to_string(path)?;
        let cfg: Self = toml::from_str(&raw).map_err(|err: toml::de::Error| {
            if let Some(span) = err.span() {
                let line = raw.as_bytes()[..span.start]
                    .iter()
                    .filter(|&&b| b == b'\n')
                    .count()
                    + 1;
                anyhow::anyhow!("invalid TOML configuration at line {line}")
            } else {
                anyhow::anyhow!("invalid TOML configuration")
            }
        })?;
        cfg.validate_endpoint()?;
        if cfg.servers.is_empty() {
            anyhow::bail!("config must declare at least one [[server]] block");
        }
        let mut seen = std::collections::HashSet::new();
        for s in &cfg.servers {
            if !seen.insert(&s.name) {
                anyhow::bail!("duplicate server name in config: {}", s.name);
            }
        }
        Ok(cfg)
    }
}

#[cfg(test)]
mod tests {
    use super::Config;
    /// Check the parse error for a location and for disclosure of the configuration secret.
    #[test]
    fn invalid_config_reports_location_without_source_text() {
        let path = std::env::temp_dir().join(format!("pgeye-{}.toml", uuid::Uuid::new_v4()));
        std::fs::write(
            &path,
            "endpoint = 'local'\n[[server]]\ntoken = 'synthetic-secret\n",
        )
        .unwrap();
        let err = Config::load(&path).unwrap_err();
        std::fs::remove_file(path).unwrap();
        let rendered = format!("{err:#}");
        assert!(!rendered.contains("synthetic-secret"));
        assert!(rendered.contains("line 3"));
    }
}

#[cfg(test)]
mod endpoint_tests {
    use super::Config;
    /// Exercise the loopback exception and reject unrecognized configuration fields.
    #[test]
    fn endpoints_require_tls_outside_loopback_and_unknown_fields_fail() {
        toml::from_str::<Config>(include_str!("../../../pgeye-agent.example.toml")).unwrap();
        for (url, allowed) in [
            ("https://pgeye.example/api", true),
            ("http://localhost/api", true),
            ("http://[::1]/api", true),
            ("http://127.1.2.3/api", true),
            ("http://remote.example/api", false),
            ("ftp://localhost/api", false),
            ("https://secret@remote.example/api", false),
        ] {
            let cfg: Config = toml::from_str(&format!("endpoint='{url}'")).unwrap();
            assert_eq!(cfg.validate_endpoint().is_ok(), allowed);
        }
        let cfg: Config =
            toml::from_str("endpoint='http://collector/api'\nallow_insecure_http=true").unwrap();
        assert!(cfg.validate_endpoint().is_ok());
        for bad in [
            "typo=true",
            "[[server]]\nname='x'\ndsn=''\ntoken=''\ntyop=true",
        ] {
            assert!(toml::from_str::<Config>(&format!("endpoint='https://x'\n{bad}")).is_err());
        }
    }
}
