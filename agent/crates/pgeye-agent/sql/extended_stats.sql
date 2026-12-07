-- Project only numeric estimates for statistics defined entirely on plain columns.
-- PostgreSQL prints attribute numbers in the keys of both JSON objects. Resolve
-- them against pg_attribute, since dropped columns leave holes in the numbering.
SELECT v.schemaname::text, v.tablename::text, s.oid AS stat_id, {inherited} AS inherited,
       v.attnames::text[] AS columns, metric.dependency, item.item_order,
       ARRAY(SELECT a.attname::text
             FROM unnest(item.attnums)
                  WITH ORDINALITY AS key(attnum, item_order)
             JOIN pg_catalog.pg_attribute a ON a.attrelid = s.stxrelid AND a.attnum = key.attnum
             ORDER BY key.item_order) AS item_columns,
       item.estimate
FROM pg_catalog.pg_stats_ext v
JOIN pg_catalog.pg_namespace n ON n.nspname = v.statistics_schemaname
JOIN pg_catalog.pg_statistic_ext s ON s.stxnamespace = n.oid AND s.stxname = v.statistics_name
CROSS JOIN LATERAL (VALUES (false, v.n_distinct::text), (true, v.dependencies::text))
                   AS metric(dependency, estimates)
CROSS JOIN LATERAL ({items}) AS item
WHERE s.stxexprs IS NULL AND v.schemaname NOT IN ('pg_catalog', 'information_schema')
  AND v.schemaname NOT LIKE 'pg_toast%' AND v.schemaname NOT LIKE 'pg_temp%'
