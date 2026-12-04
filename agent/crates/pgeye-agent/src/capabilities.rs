use std::collections::HashSet;

use anyhow::{Context, Result};
use tracing::warn;

use crate::querier::Querier;

/// Postgres major/minor as parsed from `server_version_num` (e.g. 170004
/// becomes `(17, 4)`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct PgVersion(pub u32, pub u32);

impl PgVersion {
    /// PG14 → (14, 0), PG14.3 → (14, 3).
    pub fn from_num(n: u32) -> Self {
        Self(n / 10_000, n % 10_000)
    }
}

/// Where the cluster is hosted. Drives vendor-specific collectors (Aurora's
/// `aurora_*()` functions, RDS's CloudWatch metrics, etc.) without
/// changing the core collection path.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Vendor {
    Vanilla,
    Rds,
    Aurora,
    CloudSql,
    AzurePg,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Role {
    Primary,
    Replica,
}

#[derive(Clone, Debug)]
pub struct Capabilities {
    pub pg_version: PgVersion,
    pub vendor: Vendor,
    pub role: Role,
    pub extensions: HashSet<String>,
}

impl Capabilities {
    /// Read the PostgreSQL version, recovery state and installed extensions, then probe the
    /// hosting vendor.
    pub async fn detect(client: &Querier<'_>) -> Result<Self> {
        let row = client
            .query_one(
                "SELECT current_setting('server_version_num')::int4 AS pgnum,
                        pg_is_in_recovery() AS is_replica,
                        COALESCE(
                          (SELECT array_agg(extname::text)
                           FROM pg_extension),
                          ARRAY[]::text[]
                        ) AS ext_list",
                &[],
            )
            .await
            .context("running capability probe")?;
        let pg_num: i32 = row.get(0);
        let is_replica: bool = row.get(1);
        let ext_list: Vec<String> = row.get(2);

        let vendor = detect_vendor(client).await;

        Ok(Self {
            pg_version: PgVersion::from_num(pg_num as u32),
            vendor,
            role: if is_replica {
                Role::Replica
            } else {
                Role::Primary
            },
            extensions: ext_list.into_iter().collect(),
        })
    }

    /// Extension catalogs are local to each database on a server.
    pub async fn for_database(&self, q: &Querier<'_>) -> Result<Self> {
        let mut caps = Self {
            extensions: HashSet::new(),
            ..self.clone()
        };
        for row in q
            .query("SELECT extname::text FROM pg_extension", &[])
            .await?
        {
            caps.extensions.insert(row.try_get(0)?);
        }
        Ok(caps)
    }

    pub fn has(&self, ext: &str) -> bool {
        self.extensions.contains(ext)
    }

    pub fn pg_at_least(&self, major: u32, minor: u32) -> bool {
        self.pg_version >= PgVersion(major, minor)
    }
}

/// Identify the hosting vendor from catalog markers. Treat failed probes as inconclusive.
async fn detect_vendor(client: &Querier<'_>) -> Vendor {
    let aurora = client
        .query_opt(
            "SELECT 1 FROM pg_proc WHERE proname = 'aurora_version' LIMIT 1",
            &[],
        )
        .await;
    if matches!(aurora, Ok(Some(_))) {
        return Vendor::Aurora;
    }
    let rds = client
        .query_opt(
            "SELECT 1 FROM pg_roles WHERE rolname = 'rds_superuser' LIMIT 1",
            &[],
        )
        .await;
    if matches!(rds, Ok(Some(_))) {
        return Vendor::Rds;
    }
    let csql = client
        .query_opt(
            "SELECT 1 FROM pg_roles WHERE rolname = 'cloudsqlsuperuser' LIMIT 1",
            &[],
        )
        .await;
    if matches!(csql, Ok(Some(_))) {
        return Vendor::CloudSql;
    }
    let azure = client
        .query_opt(
            "SELECT 1 FROM pg_namespace WHERE nspname = 'azure_sys' LIMIT 1",
            &[],
        )
        .await;
    if matches!(azure, Ok(Some(_))) {
        return Vendor::AzurePg;
    }
    if let Err(e) = aurora
        .as_ref()
        .err()
        .or(rds.as_ref().err())
        .map_or(Ok(()), Err)
    {
        warn!(error = ?e, "vendor probe failed (treating as vanilla Postgres)");
    }
    Vendor::Vanilla
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pg_version_parses_server_version_num() {
        let v = PgVersion::from_num(170004);
        assert_eq!(v, PgVersion(17, 4));
    }

    #[test]
    fn pg_version_compares() {
        assert!(PgVersion(17, 0) > PgVersion(16, 4));
        assert!(PgVersion(16, 4) > PgVersion(16, 3));
        assert!(PgVersion(17, 0) >= PgVersion(17, 0));
    }
    #[test]
    fn pg_at_least_gates_correctly() {
        let c = Capabilities {
            pg_version: PgVersion(17, 4),
            vendor: Vendor::Vanilla,
            role: Role::Primary,
            extensions: HashSet::new(),
        };
        assert!(c.pg_at_least(16, 0));
        assert!(c.pg_at_least(17, 0));
        assert!(c.pg_at_least(17, 4));
        assert!(!c.pg_at_least(17, 5));
        assert!(!c.pg_at_least(18, 0));
    }
}
