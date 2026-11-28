#! /bin/bash
#
# Runs pytest against a throwaway Postgres 17, the database CI's second matrix
# entry uses, and removes it afterwards.  Some tests pass on SQLite and fail
# only here, such as one that depends on the key order of a jsonb column.
#
# Usage: server/tools/pytest-postgres.sh [pytest argument ...]
#
# Run it from anywhere in the checkout.  It runs itself in the dev image
# through `tools/dev.sh --pg` (D146, #551), whose postgres:17 sibling on the
# run's network has the image, credentials and database of the `server` job
# in .github/workflows/server.yml, waits DERBYNET_PG_WAIT seconds (default
# 120) for it, prints its last log lines when it never answers, and removes
# it when the run ends.  There, where DERBYNET_DEV_TOOLS says uv is at hand,
# it runs `uv run pytest` in server/ with its arguments on the DATABASE_URL
# dev.sh sets, so tools/pytest-under-load.sh --postgres runs it in the image
# under `tools/dev.sh --pg`; a CI runner with a Postgres service sets both,
# and runs it with no image.  A DATABASE_URL that names another database is
# refused there; outside, the host's DATABASE_URL never reaches the image.

set -e -o pipefail

SERVER_DIR="$(cd "$(dirname "$0")/.." && pwd)"
if [ -n "${DERBYNET_DEV_TOOLS:-}" ]; then
  case "${DATABASE_URL:-}" in
    postgres://* | postgresql://*)
      # tools/pytest-under-load.sh starts its busy loops once this file exists.
      if [ -n "${DERBYNET_PG_READY_FILE:-}" ]; then touch "$DERBYNET_PG_READY_FILE"; fi
      cd "$SERVER_DIR"
      exec uv run pytest "$@" ;;
    '')
      echo "pytest-postgres.sh: no DATABASE_URL: in the dev image, run it under" \
           "tools/dev.sh --pg, which sets it" >&2 ;;
    *)
      echo "pytest-postgres.sh: DATABASE_URL names no Postgres ('${DATABASE_URL%%:*}:...');" \
           "run it under tools/dev.sh --pg, which sets its own" >&2 ;;
  esac
  exit 2
fi
if ! command -v docker >/dev/null; then
  echo "pytest-postgres.sh: no docker here: outside the dev image it runs there" \
       "through tools/dev.sh --pg, which needs docker" >&2
  exit 2
fi
cd "$SERVER_DIR"
exec tools/dev.sh --pg tools/pytest-postgres.sh "$@"
