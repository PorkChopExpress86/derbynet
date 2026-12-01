#! /bin/bash
#
# Runs a command beside a Django server from this checkout, both in the dev
# image, so a shell suite or the load script reaches the server at
# 127.0.0.1 with only docker, bash, git and gh on the host (D146, #561).  No
# port is published: the command shares the server's network, and
# `tools.load_test --pid` reads the server's /proc there.
#
# Usage: server/tools/with-server.sh COMMAND [ARGUMENT ...]
#
#   server/tools/with-server.sh testing/reset-database.sh http://127.0.0.1:8000
#
# It migrates the database, creates an empty active event when there is
# none (`create_test_event`), starts `runserver 127.0.0.1:8000 --noreload`
# (DERBYNET_WITH_SERVER_PORT names another port, as its tests do)
# with its log in server/var/with-server.log, waits up to 120 s for
# /health/, then runs COMMAND in the current folder with SERVER_PID (the
# server's pid) and SERVER_URL set, stops the server, and exits with
# COMMAND's status.  It exits 2 when the server never answers.  The
# DERBYNET_ variables reach the server (DERBYNET_ENABLE_TEST_ENDPOINTS=1
# for a suite).  Where DERBYNET_DEV_TOOLS says uv is at hand it runs right
# there; elsewhere it runs itself in the dev image through tools/dev.sh.

set -e -o pipefail

SERVER_DIR="$(cd "$(dirname "$0")/.." && pwd -P)"
if [ -z "${DERBYNET_DEV_TOOLS:-}" ]; then
  exec "$SERVER_DIR/tools/dev.sh" "$SERVER_DIR/tools/with-server.sh" "$@"
fi
[ $# -gt 0 ] || { echo "with-server.sh: give a COMMAND to run" >&2; exit 2; }

(cd "$SERVER_DIR" && uv run python manage.py migrate --verbosity 0 &&
  uv run python manage.py create_test_event) >&2
mkdir -p "$SERVER_DIR/var"
LOG="$SERVER_DIR/var/with-server.log"
PORT="${DERBYNET_WITH_SERVER_PORT:-8000}"
(cd "$SERVER_DIR" && exec uv run python manage.py runserver "127.0.0.1:$PORT" --noreload) \
  >"$LOG" 2>&1 </dev/null &
SERVER_PID=$!
trap 'kill "$SERVER_PID" 2>/dev/null || true' EXIT
export SERVER_PID SERVER_URL="http://127.0.0.1:$PORT"

for _ in $(seq 120); do
  curl -sf -o /dev/null "$SERVER_URL/health/" && break
  kill -0 "$SERVER_PID" 2>/dev/null || break
  sleep 1
done
curl -sf -o /dev/null "$SERVER_URL/health/" || {
  echo "with-server.sh: the server never answered at $SERVER_URL; the end of $LOG:" >&2
  tail -n 20 "$LOG" >&2
  exit 2
}

status=0
"$@" || status=$?
exit "$status"
