//! Multicolumn distinct counts and functional dependencies from ANALYZE.
use crate::collectors::CollectCtx;
use crate::proto;
use anyhow::Result;
use std::collections::btree_map::{BTreeMap, Entry};

fn query(major: u32) -> String {
    // PG19 switched both output types from keyed objects to arrays of records.
    let items = if major >= 19 {
        "SELECT ARRAY(SELECT jsonb_array_elements_text(
            record->'attributes' || COALESCE(record->'dependency', '[]'::jsonb)
         )::smallint) AS attnums,
         COALESCE(record->>'ndistinct', record->>'degree')::float8 AS estimate, x.item_order
         FROM jsonb_array_elements(metric.estimates::jsonb) WITH ORDINALITY AS x(record, item_order)"
    } else {
        "SELECT regexp_split_to_array(key, '[ ,=>]+')::smallint[] AS attnums,
                value::float8 AS estimate, x.item_order
         FROM json_each_text(metric.estimates::json) WITH ORDINALITY AS x(key, value, item_order)"
    };
    include_str!("../../../../sql/extended_stats.sql")
        .replace(
            "{inherited}",
            if major >= 15 {
                "v.inherited"
            } else {
                "(SELECT c.relkind = 'p' FROM pg_catalog.pg_class c WHERE c.oid = s.stxrelid)"
            },
        )
        .replace("{items}", items)
}

/// Select the catalog layout at call time so an installed helper survives pg_upgrade.
pub(crate) fn helper_sql() -> String {
    format!(
        "CREATE OR REPLACE FUNCTION pgeye.get_extended_stats() RETURNS TABLE(
             schemaname text, tablename text, stat_id oid, inherited boolean,
             columns text[], dependency boolean, item_order bigint, item_columns text[],
             estimate double precision
         ) LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
         BEGIN
             IF current_setting('server_version_num')::integer >= 190000 THEN
                 RETURN QUERY {pg19};
             ELSIF current_setting('server_version_num')::integer >= 150000 THEN
                 RETURN QUERY {pg15};
             ELSE
                 RETURN QUERY {pg14};
             END IF;
         END $$;",
        pg19 = query(19),
        pg15 = query(15),
        pg14 = query(14),
    )
}

/// Sort objects by OID to preserve PostgreSQL's tie-breaking order.
type Objects = BTreeMap<(String, String, u32, bool), proto::ExtendedStatistics>;

pub(super) async fn collect(ctx: &CollectCtx<'_>, extended_helper: bool) -> Result<Objects> {
    let query = if extended_helper {
        "SELECT schemaname, tablename, stat_id, inherited, columns, dependency, item_order,
                item_columns, estimate FROM pgeye.get_extended_stats()"
            .to_owned()
    } else {
        query(ctx.caps.pg_version.0)
    };
    let rows = ctx
        .querier
        .query(
            &format!("{query} ORDER BY stat_id, inherited, dependency, item_order"),
            &[],
        )
        .await?;
    let mut objects = Objects::new();
    for row in rows {
        let inherited = row.try_get("inherited")?;
        let key = (
            row.try_get("schemaname")?,
            row.try_get("tablename")?,
            row.try_get("stat_id")?,
            inherited,
        );
        let stat = match objects.entry(key) {
            Entry::Occupied(entry) => entry.into_mut(),
            Entry::Vacant(entry) => entry.insert(proto::ExtendedStatistics {
                columns: row.try_get("columns")?,
                inherited,
                ..Default::default()
            }),
        };
        let mut columns: Vec<String> = row.try_get("item_columns")?;
        let estimate = row.try_get("estimate")?;
        if row.try_get::<_, bool>("dependency")? {
            let dependent = columns
                .pop()
                .ok_or_else(|| anyhow::anyhow!("missing dependent column"))?;
            stat.dependencies.push(proto::FunctionalDependency {
                determinants: columns,
                dependent,
                degree: estimate,
            });
        } else {
            stat.ndistinct.push(proto::DistinctCount {
                columns,
                count: estimate,
            });
        }
    }
    objects.retain(|(schema, table, oid, _), stat| {
        if discard_invalid_counts(stat) {
            tracing::warn!(
                database = ctx.database,
                schema,
                table,
                oid,
                "omitted multicolumn distinct counts outside PostgreSQL's reliable text range"
            );
        }
        !stat.ndistinct.is_empty() || !stat.dependencies.is_empty()
    });
    Ok(objects)
}

// pg_ndistinct_out narrows a double to a signed C int. INT_MAX can itself
// be a saturated overflow. The planner needs a count for every key subset.
fn discard_invalid_counts(stat: &mut proto::ExtendedStatistics) -> bool {
    let invalid = stat
        .ndistinct
        .iter()
        .any(|v| !(1.0..f64::from(i32::MAX)).contains(&v.count));
    if invalid {
        stat.ndistinct.clear();
    }
    invalid
}

#[cfg(test)]
mod tests {
    #[test]
    fn invalid_count_drops_all_subsets_but_preserves_dependencies() {
        use crate::proto::{DistinctCount, ExtendedStatistics, FunctionalDependency};

        for count in [0.0, f64::from(i32::MIN), f64::from(i32::MAX), f64::NAN] {
            let mut stat = ExtendedStatistics {
                ndistinct: vec![DistinctCount {
                    count: f64::from(i32::MAX - 1),
                    ..Default::default()
                }],
                dependencies: vec![FunctionalDependency::default()],
                ..Default::default()
            };
            assert!(!super::discard_invalid_counts(&mut stat));
            stat.ndistinct.push(DistinctCount {
                count,
                ..Default::default()
            });
            assert!(super::discard_invalid_counts(&mut stat));
            assert!(stat.ndistinct.is_empty());
            assert_eq!(stat.dependencies.len(), 1);
        }
    }

    /// Exercise direct collection and the installed SECURITY DEFINER helper.
    #[tokio::test]
    async fn extended_stats_resolve_attribute_numbers_and_skip_expressions() -> anyhow::Result<()> {
        let Ok(dsn) = std::env::var("PGEYE_TEST_DSN") else {
            return Ok(());
        };
        let (mut client, connection) = tokio_postgres::connect(&dsn, tokio_postgres::NoTls).await?;
        tokio::spawn(connection);
        let tx = client.transaction().await?;
        tx.batch_execute(
            "CREATE SCHEMA pgeye_extended_stats_test;
             SET LOCAL search_path = pgeye_extended_stats_test, pg_catalog;
             CREATE TABLE pairs (a int, obsolete int, b int);
             ALTER TABLE pairs DROP COLUMN obsolete;
             INSERT INTO pairs SELECT i % 10, i % 10 FROM generate_series(1, 1000) i;
             CREATE STATISTICS pairs_plain (ndistinct, dependencies, mcv) ON a, b FROM pairs;
             CREATE STATISTICS pairs_expression ON a, (b + 1) FROM pairs;
             ANALYZE pairs;
             CREATE TABLE parent (a int, b int) PARTITION BY RANGE (a);
             CREATE TABLE leaf PARTITION OF parent DEFAULT;
             INSERT INTO parent SELECT a,b FROM pairs;
             CREATE STATISTICS parent_groups (ndistinct) ON a,b FROM parent;
             ANALYZE parent;",
        )
        .await?;
        let version: i32 = tx
            .query_one("SELECT current_setting('server_version_num')::int", &[])
            .await?
            .get(0);
        let helper = super::helper_sql().replacen(
            "pgeye.get_extended_stats",
            "pgeye_extended_stats_test.get_extended_stats",
            1,
        );
        tx.batch_execute(&helper).await?;
        for query in [
            super::query((version / 10000) as u32),
            "SELECT * FROM pgeye_extended_stats_test.get_extended_stats()".to_owned(),
        ] {
            let rows = tx
                .query(
                    &format!(
                "SELECT * FROM ({query}) stats WHERE schemaname = 'pgeye_extended_stats_test'
                 AND tablename = 'pairs' ORDER BY dependency, item_order"),
                    &[],
                )
                .await?;
            let tree = tx.query_one(
                &format!("SELECT inherited FROM ({query}) s WHERE schemaname = 'pgeye_extended_stats_test' AND tablename = 'parent'"),
                &[],
            ).await?;
            assert!(tree.get::<_, bool>(0));
            assert_eq!(rows.len(), 3);
            for (i, row) in rows.iter().enumerate() {
                assert!(!row.get::<_, bool>("inherited"));
                assert_eq!(row.get::<_, Vec<String>>("columns"), ["a", "b"]);
                assert_eq!(
                    row.get::<_, Vec<String>>("item_columns"),
                    if i == 2 { ["b", "a"] } else { ["a", "b"] }
                );
                assert_eq!(
                    row.get::<_, f64>("estimate"),
                    if i == 0 { 10.0 } else { 1.0 }
                );
            }
        }
        tx.rollback().await?;
        Ok(())
    }
}
