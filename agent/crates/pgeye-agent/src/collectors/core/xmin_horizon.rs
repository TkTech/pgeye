use anyhow::Result;
use async_trait::async_trait;

use crate::collectors::{Cadence, CollectCtx, Collector, Scope};
use crate::proto;

pub struct XminHorizonCollector;

#[async_trait]
impl Collector for XminHorizonCollector {
    fn name(&self) -> &'static str {
        "xmin_horizon"
    }
    fn scope(&self) -> Scope {
        Scope::Cluster
    }
    fn cadence(&self) -> Cadence {
        Cadence::Metrics
    }

    /// Find transaction horizons held by backends, replication slots and prepared transactions.
    async fn collect(&mut self, ctx: &mut CollectCtx<'_>) -> Result<usize> {
        let row = ctx
            .querier
            .query_one(
                "WITH candidates AS (
                    SELECT GREATEST(age(backend_xid), age(backend_xmin))::int8 AS xmin_age,
                           'backend'::text AS source,
                           ('pid=' || pid)::text AS holder
                    FROM pg_stat_activity
                    WHERE backend_xmin IS NOT NULL OR backend_xid IS NOT NULL
                    UNION ALL
                    SELECT GREATEST(COALESCE(age(xmin)::int8, 0),
                                    COALESCE(age(catalog_xmin)::int8, 0))::int8
                               AS xmin_age,
                           'replication_slot'::text AS source,
                           slot_name::text AS holder
                    FROM pg_replication_slots
                    WHERE xmin IS NOT NULL OR catalog_xmin IS NOT NULL
                    UNION ALL
                    SELECT age(transaction)::int8 AS xmin_age,
                           'prepared_xact'::text AS source,
                           gid::text AS holder
                    FROM pg_prepared_xacts
                )
                SELECT
                    COALESCE(MAX(xmin_age) FILTER (WHERE source = 'backend'),
                             0)::int8 AS backend_xmin_age,
                    COALESCE(MAX(xmin_age) FILTER (WHERE source = 'replication_slot'),
                             0)::int8 AS slot_xmin_age,
                    COALESCE(MAX(xmin_age) FILTER (WHERE source = 'prepared_xact'),
                             0)::int8 AS prepared_xmin_age,
                    COALESCE(MAX(xmin_age), 0)::int8 AS oldest_age,
                    COALESCE((SELECT source FROM candidates
                              ORDER BY xmin_age DESC NULLS LAST LIMIT 1),
                             '')::text AS oldest_source,
                    COALESCE((SELECT holder FROM candidates
                              ORDER BY xmin_age DESC NULLS LAST LIMIT 1),
                             '')::text AS oldest_holder
                FROM candidates",
                &[],
            )
            .await?;
        ctx.envelope.xmin_horizon = Some(proto::XminHorizonSample {
            sampled_at_unix_micros: ctx.sampled_micros(),
            backend_xmin_age: row.get(0),
            replication_slot_xmin_age: row.get(1),
            prepared_xact_xmin_age: row.get(2),
            oldest_xmin_age: row.get(3),
            oldest_xmin_source: row.get(4),
            oldest_xmin_holder: row.get(5),
        });
        Ok(1)
    }
}
