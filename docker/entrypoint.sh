#!/bin/sh
set -e

# Wait for Postgres briefly. docker-compose's `depends_on: healthy` should
# already gate this, but the loop makes pgeye resilient to slightly slow
# Postgres startups in other environments.
echo "[pgeye] waiting for Postgres..."
python - <<'PY'
import os, time, sys
from urllib.parse import urlparse
import psycopg

dsn = os.environ.get("DATABASE_URL", "postgres://pgeye:pgeye@postgres:5432/pgeye")
deadline = time.time() + 30
while time.time() < deadline:
    try:
        with psycopg.connect(dsn, connect_timeout=2) as c:
            c.execute("SELECT 1")
        sys.exit(0)
    except Exception:
        time.sleep(1)
print("[pgeye] Postgres did not become available", file=sys.stderr)
sys.exit(1)
PY

# Migrations run once, from the web role only, so two containers can't apply the
# same non-idempotent (TimescaleDB) DDL concurrently. The worker waits for the
# schema to be ready rather than applying it. No advisory lock: those break under
# transaction poolers and are unsupported on several Postgres-compatible engines.
case "$*" in
  *config.worker*)
    echo "[pgeye] worker: waiting for migrations to be applied..."
    i=0
    until diagnostic=$(python manage.py migrate --check 2>&1); do
      i=$((i + 1))
      if [ "$i" -ge 60 ]; then
        echo "[pgeye] worker: migration check failed after 60 attempts" >&2
        if [ -n "$diagnostic" ]; then
          printf '%s\n' "$diagnostic" >&2
        fi
        exit 1
      fi
      sleep 2
    done
    ;;
  *)
    echo "[pgeye] web: applying Django migrations..."
    python manage.py migrate --noinput
    python manage.py createcachetable
    ;;
esac

exec "$@"
