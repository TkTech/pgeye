#!/bin/sh
set -eu

# Keep in sync with the Python protobuf runtime (7.35.x uses protoc 35.x).
version=35.1
# protoc runs on the build host, including when compiling the agent for ARM.
case "$(uname -m)" in
    x86_64) arch=x86_64 ;;
    aarch64|arm64) arch=aarch_64 ;;
    *) echo "Unsupported protoc host architecture: $(uname -m)" >&2; exit 1 ;;
esac

if ! command -v curl >/dev/null || ! command -v unzip >/dev/null; then
    apt-get update
    apt-get install -y --no-install-recommends ca-certificates curl unzip
fi

archive=$(mktemp)
trap 'rm -f "$archive"' EXIT
url="https://github.com/protocolbuffers/protobuf/releases/download/v${version}/protoc-${version}-linux-${arch}.zip"
retry_query=
for attempt in 1 2 3 4; do
    # GitHub release downloads redirect to signed URLs. Get a fresh redirect
    # on retry, including for HTTP 618 which curl --retry skips.
    if curl -fsSL -o "$archive" "$url$retry_query"; then
        break
    else
        status=$?
        [ "$attempt" -lt 4 ] || exit "$status"
    fi
    sleep "$attempt"
    retry_query="?retry=$(date +%s)-$attempt"
done
unzip -oq "$archive" bin/protoc -d /usr/local
/usr/local/bin/protoc --version
