WITH captured AS NOT MATERIALIZED (
    SELECT c.* FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE c.relkind IN ('r', 'p')
      AND n.nspname NOT IN ('pg_catalog', 'information_schema')
      AND n.nspname NOT LIKE 'pg_toast%'
      AND n.nspname NOT LIKE 'pg_temp%'
      AND {excl}
)
SELECT c.oid::int8,
       n.nspname::text,
       c.relname::text,
       c.relkind::text,
       COALESCE(obj_description(c.oid, 'pg_class'), '')::text,
       parent_n.nspname::text,
       parent_c.relname::text,
       COALESCE(pg_get_expr(c.relpartbound, c.oid), '')::text,
       pt.partstrat::text,
       COALESCE((
           SELECT array_agg(att.attname ORDER BY pk.ordinality)
           FROM unnest(pt.partattrs) WITH ORDINALITY AS pk(attnum, ordinality)
           JOIN pg_attribute att
             ON att.attrelid = c.oid AND att.attnum = pk.attnum
       ), ARRAY[]::name[])::text[],
       CASE
           WHEN c.relkind IN ('r', 'm') AND c.relfrozenxid <> 0
               THEN age(c.relfrozenxid)::int8
           ELSE 0::int8
       END,
       COALESCE(
           (SELECT option_value FROM pg_options_to_table(c.reloptions)
            WHERE option_name = 'autovacuum_enabled'), 'true'
       )::boolean,
       (SELECT option_value FROM pg_options_to_table(c.reloptions)
        WHERE option_name = 'autovacuum_vacuum_threshold')::text,
       (SELECT option_value FROM pg_options_to_table(c.reloptions)
        WHERE option_name = 'autovacuum_vacuum_scale_factor')::text,
       (SELECT option_value FROM pg_options_to_table(c.reloptions)
        WHERE option_name = 'autovacuum_analyze_threshold')::text,
       (SELECT option_value FROM pg_options_to_table(c.reloptions)
        WHERE option_name = 'autovacuum_analyze_scale_factor')::text,
       (SELECT option_value FROM pg_options_to_table(c.reloptions)
        WHERE option_name = 'autovacuum_freeze_max_age')::text,
       (SELECT option_value FROM pg_options_to_table(c.reloptions)
        WHERE option_name = 'autovacuum_vacuum_max_threshold')::text,
       array_remove(ARRAY[CASE WHEN c.relrowsecurity THEN 'row-level security' END], NULL) AS planner_limitations,
       (SELECT CASE WHEN COALESCE(to_jsonb(d)->>'datlocprovider', 'c') = 'c'
               AND d.datcollate IN ('C','POSIX') AND d.datctype IN ('C','POSIX')
           THEN 'C' ELSE format('%s:%s/%s', COALESCE(to_jsonb(d)->>'datlocprovider','c'),
               COALESCE(to_jsonb(d)->>'datlocale',to_jsonb(d)->>'daticulocale', d.datcollate::text), d.datctype) END
        FROM pg_database d WHERE d.datname = current_database()),
       (inh.inhparent IS NOT NULL AND NOT c.relispartition)
           OR (c.relkind = 'r' AND EXISTS (SELECT FROM pg_inherits i WHERE i.inhparent = c.oid)),
       ARRAY(SELECT option_name || '=' || option_value FROM pg_options_to_table(c.reloptions)
             WHERE option_name IN ('parallel_workers', 'fillfactor') ORDER BY option_name) AS relation_options,
       coalesce(am.amname::text, '') AS access_method,
       coalesce(pg_get_partkeydef(c.oid), '') AS partition_definition,
       ARRAY(SELECT DISTINCT CASE r.ev_type WHEN '2' THEN 'UPDATE' WHEN '3' THEN 'INSERT'
             WHEN '4' THEN 'DELETE' END FROM pg_rewrite r
             WHERE r.ev_class=c.oid AND r.ev_enabled <> 'D' AND r.ev_type IN ('2','3','4') ORDER BY 1) AS rewrite_rules,
       coalesce(ds.spcoptions, ARRAY[]::text[]) AS database_tablespace_options,
       coalesce(ts.spcoptions, ARRAY[]::text[]) AS tablespace_options,
       c.reltablespace <> 0 AS has_tablespace,
       ARRAY(SELECT ns.nspname::text FROM pg_class other JOIN pg_namespace ns ON ns.oid = other.relnamespace
               WHERE other.relname = c.relname AND other.relnamespace <> c.relnamespace
                 AND NOT EXISTS (SELECT FROM captured WHERE captured.oid = other.oid)
                 AND ns.nspname NOT LIKE 'pg_temp%'
                 AND ns.nspname NOT LIKE 'pg_toast%'
               ORDER BY ns.nspname) AS unmodeled_schemas
FROM captured c
JOIN pg_database db ON db.datname = current_database()
JOIN pg_tablespace ds ON ds.oid = db.dattablespace
LEFT JOIN pg_tablespace ts ON ts.oid = c.reltablespace
LEFT JOIN pg_am am ON am.oid = c.relam
JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_inherits inh ON inh.inhrelid = c.oid
LEFT JOIN pg_class parent_c ON parent_c.oid = inh.inhparent
LEFT JOIN pg_namespace parent_n ON parent_n.oid = parent_c.relnamespace
LEFT JOIN pg_partitioned_table pt ON pt.partrelid = c.oid
