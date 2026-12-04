#!/bin/sh
set -eu

# Pass the password on stdin so it stays out of the process list.
case "${REDISCLI_AUTH:-}" in
    ''|*[!A-Za-z0-9_-]*) echo "Redis requires a URL-safe password" >&2; exit 1 ;;
esac
exec /usr/local/bin/docker-entrypoint.sh redis-server - <<EOF
requirepass "$REDISCLI_AUTH"
save ""
appendonly no
EOF
