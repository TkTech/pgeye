-- pg_stats hides tables the caller cannot read. Expose only scalar planner statistics
-- through this helper because histogram bounds and common values contain row data.

CREATE OR REPLACE FUNCTION pgeye.get_column_stats() RETURNS TABLE(
  schemaname name,
  tablename  name,
  attname    name,
  inherited  bool,
  null_frac  real,
  avg_width  int,
  n_distinct real,
  correlation real
) AS $$
  /* pgeye */
  SELECT schemaname, tablename, attname, inherited,
         null_frac, avg_width, n_distinct, correlation
  FROM pg_catalog.pg_stats
  WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
    AND schemaname NOT LIKE 'pg_toast%'
    AND schemaname NOT LIKE 'pg_temp%'
$$ LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog;
