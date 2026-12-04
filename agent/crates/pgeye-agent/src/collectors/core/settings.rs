use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;
use crate::redaction::redact_setting;

pub struct SettingsCollector;

#[async_trait]
impl Collector for SettingsCollector {
    fn name(&self) -> &'static str {
        "settings"
    }
    fn scope(&self) -> Scope {
        Scope::Cluster
    }
    fn cadence(&self) -> Cadence {
        Cadence::Full
    }

    /// Redact current and reset values before adding PostgreSQL settings to the snapshot.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let rows = ctx
            .querier
            .query(
                "SELECT DISTINCT ON (name)
                        name::text,
                        setting::text AS value,
                        COALESCE(unit, '')::text AS unit,
                        COALESCE(boot_val, '')::text AS boot_val,
                        COALESCE(reset_val, '')::text AS reset_val,
                        COALESCE(source, '')::text AS source,
                        COALESCE(short_desc, '')::text AS short_desc,
                        COALESCE(category, '')::text AS category,
                        COALESCE(vartype, '')::text AS vartype,
                        COALESCE(max_val, '')::text AS max_val,
                        COALESCE(min_val, '')::text AS min_val, pending_restart
                 FROM pg_settings
                 ORDER BY name, CASE source WHEN 'default' THEN 1 ELSE 0 END",
                &[],
            )
            .await?;
        let n = rows.len();
        ctx.envelope.settings = Some(proto::SettingsSnapshot {
            sampled_at_unix_micros: ctx.sampled_micros(),
            settings: rows
                .into_iter()
                .map(|r| {
                    let name: String = r.get(0);
                    let value: String = r.get(1);
                    let reset_val: String = r.get(4);
                    let redacted_value = redact_setting(&name, &value);
                    let redacted_reset = redact_setting(&name, &reset_val);
                    proto::Setting {
                        name,
                        value: redacted_value,
                        unit: r.get(2),
                        boot_val: r.get(3),
                        reset_val: redacted_reset,
                        source: r.get(5),
                        short_desc: r.get(6),
                        category: r.get(7),
                        vartype: r.get(8),
                        max_val: r.get(9),
                        min_val: r.get(10),
                        pending_restart: r.get(11),
                    }
                })
                .collect(),
        });
        Ok(n)
    }
}
