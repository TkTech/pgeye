-- Runs once on first Postgres container init (when the data volume is empty).
-- The shared_preload_libraries flag is set via `command:` in docker-compose.yml,
-- so by the time this runs the extensions can be created directly.
CREATE EXTENSION IF NOT EXISTS timescaledb;
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;
