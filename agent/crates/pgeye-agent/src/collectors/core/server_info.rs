use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct ServerInfoCollector;

#[async_trait]
impl Collector for ServerInfoCollector {
    fn name(&self) -> &'static str {
        "server_info"
    }
    fn scope(&self) -> Scope {
        Scope::Cluster
    }
    fn cadence(&self) -> Cadence {
        Cadence::Full
    }

    /// Record the server version, recovery state and settings used to interpret telemetry.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let row = ctx
            .querier
            .query_one(
                "SELECT current_setting('server_version'),
                        current_setting('server_version_num')::int,
                        EXISTS(SELECT 1 FROM pg_extension WHERE extname = 'pg_stat_statements'),
                        current_setting('track_io_timing') = 'on',
                        COALESCE(NULLIF(current_setting('log_min_duration_statement'), ''), '-1'),
                        CASE WHEN pg_is_in_recovery() THEN 'replica' ELSE 'primary' END,
                        EXTRACT(EPOCH FROM (NOW() - pg_postmaster_start_time()))::int,
                        pg_has_role(current_user, 'pg_read_all_stats', 'USAGE')",
                &[],
            )
            .await?;
        let server_version: String = row.get(0);
        let server_version_num: i32 = row.get(1);
        let pg_stat_statements_present: bool = row.get(2);
        let track_io_timing: bool = row.get(3);
        let log_min_duration_raw: String = row.get(4);
        let role: String = row.get(5);
        let uptime_seconds: i32 = row.get(6);

        ctx.envelope.server_info = Some(proto::ServerInfo {
            server_version,
            server_version_num: server_version_num as u32,
            refreshes_catalogs: true,
            all_session_stats_visible: Some(row.get(7)),
            hostname_hint: ctx.server_name.to_string(),
            pg_stat_statements_present,
            track_io_timing,
            log_min_duration_statement_ms: parse_duration_ms(&log_min_duration_raw).unwrap_or(-1),
            primary_or_replica: role,
            postgres_uptime_seconds: uptime_seconds.max(0) as u32,
        });
        Ok(1)
    }
}

/// Convert PostgreSQL time settings to whole milliseconds.
fn parse_duration_ms(s: &str) -> Option<i32> {
    let trimmed = s.trim();
    let (rest, mult) = if let Some(r) = trimmed.strip_suffix("ms") {
        (r, 1)
    } else if let Some(r) = trimmed.strip_suffix("min") {
        (r, 60_000)
    } else if let Some(r) = trimmed.strip_suffix('h') {
        (r, 3_600_000)
    } else if let Some(r) = trimmed.strip_suffix('d') {
        (r, 86_400_000)
    } else if let Some(r) = trimmed.strip_suffix('s') {
        (r, 1_000)
    } else {
        (trimmed, 1)
    };
    rest.trim()
        .parse::<i32>()
        .ok()
        .map(|v| v.saturating_mul(mult))
}

#[cfg(test)]
mod tests {
    use super::parse_duration_ms;

    #[test]
    fn parse_duration_ms_handles_ms_suffix() {
        assert_eq!(parse_duration_ms("500ms"), Some(500));
        assert_eq!(parse_duration_ms(" 1500ms "), Some(1500));
    }
    #[test]
    fn parse_duration_ms_handles_seconds_suffix() {
        assert_eq!(parse_duration_ms("2s"), Some(2000));
        assert_eq!(parse_duration_ms("10s"), Some(10000));
    }
    #[test]
    fn parse_duration_ms_handles_bare_integer() {
        assert_eq!(parse_duration_ms("0"), Some(0));
        assert_eq!(parse_duration_ms("-1"), Some(-1));
    }
    #[test]
    fn parse_duration_ms_handles_minutes_hours_days() {
        assert_eq!(parse_duration_ms("5min"), Some(300_000));
        assert_eq!(parse_duration_ms("1h"), Some(3_600_000));
        assert_eq!(parse_duration_ms("2d"), Some(172_800_000));
    }
    #[test]
    fn parse_duration_ms_returns_none_on_garbage() {
        assert_eq!(parse_duration_ms("foo"), None);
        assert_eq!(parse_duration_ms(""), None);
    }
}
