-- Represent a lock without a backend as zero, matching prepared blockers in pg_blocking_pids.
SELECT COALESCE(l.pid, 0)::int4,
       l.locktype::text,
       COALESCE(d.datname, '')::text,
       COALESCE(n.nspname, '')::text,
       COALESCE(c.relname, '')::text,
       l.mode::text,
       l.granted,
       COALESCE(l.virtualtransaction, '')::text,
       COALESCE(a.wait_event_type, '')::text,
       COALESCE(a.wait_event, '')::text,
       CASE
           WHEN NOT l.granted
            AND COALESCE(a.wait_event_type, '') = 'Lock'
           THEN pg_blocking_pids(l.pid)
           ELSE ARRAY[]::int4[]
       END AS blocking_pids
FROM pg_locks l
LEFT JOIN pg_database d ON d.oid = l.database
LEFT JOIN pg_class c ON c.oid = l.relation
                    AND (d.datname = current_database() OR (l.database = 0 AND c.relisshared))
LEFT JOIN pg_namespace n ON n.oid = c.relnamespace
LEFT JOIN pg_stat_activity a ON a.pid = l.pid
WHERE l.pid IS DISTINCT FROM pg_backend_pid()
ORDER BY l.granted  -- keep waiters first when a snapshot is truncated
