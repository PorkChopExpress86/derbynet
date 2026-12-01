#! /bin/bash
#
# Starts a Django server from this checkout the way .github/workflows/server.yml
# does (runserver, test endpoints on, a fresh database and no event), and runs
# the parity gate's Django leg against it: testing/docker/run-suite.sh parity,
# from the harness image, with DERBYNET_BACKEND=django.  The parity gate (#37)
# runs it; see server/tools/parity_gate.py.
#
# Usage: server/tools/parity-django.sh <leg-dir> [port]
#
# DATABASE_URL picks Postgres; unset, the server uses SQLite in its data folder.
# The data folder is <leg-dir>/data, or DERBYNET_PARITY_DATA_DIR, which CI sets to
# /var/lib/derbynet, where the PHP image keeps its data, so that the folder
# settings of the two servers differ only as D57 says.  The gate compares that
# folder, so a leg on <leg-dir>/data differs from PHP's wherever a reply names
# it; testing/README.md says how to run the legs locally.
# The harness image must be built (run-suite.sh harness), with the same
# DERBYNET_TEST_PREFIX.  The server's log is <leg-dir>/server.log.
#
# Where DERBYNET_DEV_TOOLS says uv is at hand (parity.yml sets it), uv runs
# the server right here.  Elsewhere it runs in the dev image through
# tools/dev.sh, on the host's network so the harness reaches it at
# 127.0.0.1, with the leg and data folders mounted at their host paths when
# they lie outside the checkout, so the host needs no uv (D146, #561).

set -e -o pipefail

LEG="${1:?usage: parity-django.sh <leg-dir> [port]}"
PORT="${2:-8080}"
SERVER_DIR="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p "$LEG"
LEG="$(cd "$LEG" && pwd)"

export DERBYNET_ENABLE_TEST_ENDPOINTS=1
export DERBYNET_DATA_DIR="${DERBYNET_PARITY_DATA_DIR:-$LEG/data}"
export DERBYNET_CONFIG_DIR="$LEG/config"
# Emptied, not removed: CI's /var/lib/derbynet sits in a folder it can't write.
mkdir -p "$DERBYNET_DATA_DIR" "$DERBYNET_CONFIG_DIR"
find "$DERBYNET_DATA_DIR" "$DERBYNET_CONFIG_DIR" -mindepth 1 -delete

cd "$SERVER_DIR"
SERVE=(bash -c 'uv run python manage.py migrate --verbosity 0 &&
    exec uv run python manage.py runserver "127.0.0.1:$1" --noreload' serve "$PORT")
if [ -z "${DERBYNET_DEV_TOOLS:-}" ]; then
    ROOT="$(cd "$SERVER_DIR/.." && pwd -P)"
    MOUNTS=() MOUNTED=("$ROOT")
    for dir in "$LEG" "$DERBYNET_DATA_DIR"; do
        real="$(cd "$dir" && pwd -P)"
        inside=
        for top in "${MOUNTED[@]}"; do
            [[ "$real/" != "$top"/* ]] || inside=1
        done
        [ -n "$inside" ] || { MOUNTS+=(-v "$real:$dir"); MOUNTED+=("$real"); }
    done
    SERVE=(tools/dev.sh --network host "${MOUNTS[@]}" "${SERVE[@]}")
fi
"${SERVE[@]}" </dev/null > "$LEG/server.log" 2>&1 &
SERVER_PID=$!
trap 'kill $SERVER_PID 2>/dev/null || true' EXIT

# Up to 10 minutes, the dev image's first build included, or until the
# server's command ends.
for _ in $(seq 600); do
    curl -sf -o /dev/null "http://127.0.0.1:$PORT/health/" && break
    kill -0 "$SERVER_PID" 2>/dev/null || break
    sleep 1
done
curl -sf -o /dev/null "http://127.0.0.1:$PORT/health/" || {
    echo "parity-django.sh: the server never answered on port $PORT; the end of $LEG/server.log:" >&2
    tail -n 20 "$LEG/server.log" >&2
    exit 1
}

# run-suite.sh parity replaces the leg's steps and copy of testing/ only.
DERBYNET_BACKEND=django DERBYNET_PARITY_DIR="$LEG/suite" \
    DERBYNET_PARITY_URL="http://127.0.0.1:$PORT" \
    "$SERVER_DIR/../testing/docker/run-suite.sh" parity
