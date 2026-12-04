SELECT s.schemaname::text, s.sequencename::text,
       COALESCE(s.last_value, 0)::bigint, s.max_value, s.start_value, s.increment_by,
       s.min_value, s.last_value IS NOT NULL, COALESCE(a.atttypid::regtype::text, ''),
       count(*) OVER ()
FROM pg_sequences s
JOIN pg_namespace n ON n.nspname = s.schemaname
LEFT JOIN pg_class c ON c.relnamespace = n.oid AND c.relname = s.sequencename
LEFT JOIN pg_depend d ON d.classid = 'pg_class'::regclass AND d.objid = c.oid
    AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i') AND d.refobjsubid > 0
LEFT JOIN pg_attribute a ON a.attrelid = d.refobjid AND a.attnum = d.refobjsubid
WHERE NOT s.cycle
ORDER BY abs(s.last_value::numeric - s.start_value) /
    NULLIF(abs((CASE WHEN s.increment_by > 0 THEN
        least(s.max_value, CASE a.atttypid WHEN 'int4'::regtype THEN 2147483647 WHEN 'int2'::regtype THEN 32767 END)
        ELSE greatest(s.min_value, CASE a.atttypid WHEN 'int4'::regtype THEN -2147483648 WHEN 'int2'::regtype THEN -32768 END)
        END)::numeric - s.start_value), 0) DESC NULLS LAST, s.schemaname, s.sequencename
LIMIT 5000
