#!/bin/sh

set -eu

: "${PGEYE_ENDPOINT:?PGEYE_ENDPOINT must be set}"
: "${PGEYE_DSN:?PGEYE_DSN must be set}"
PGEYE_SERVER_NAME="${PGEYE_SERVER_NAME:-self-monitor}"

if [ -z "${PGEYE_TOKEN:-}" ]; then
    echo "Set PGEYE_TOKEN to the ingest token for this target to enable collection." >&2
    exec sleep infinity
fi

umask 077
cat > /home/pgeye/pgeye-agent.toml <<EOF
endpoint = "${PGEYE_ENDPOINT}"

[[server]]
name = "${PGEYE_SERVER_NAME}"
dsn = "${PGEYE_DSN}"
token = "${PGEYE_TOKEN}"
EOF

exec "$@"
