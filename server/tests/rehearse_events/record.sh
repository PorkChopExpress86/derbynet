#! /bin/bash
#
# Records what the two tools of tools/rehearse-events.sh print, for
# tests/test_rehearse_events.py's stand-in docker: migrate_from_php and
# import_derbynet on the database names.sql makes and on the one failed.sql
# makes of it, and event_parity.py's comparison of the first, with and
# without --control.  It runs the tools themselves, not rehearse-events.sh,
# so nothing here comes from a private folder.
#
# Usage: server/tests/rehearse_events/record.sh PHP_IMAGE DJANGO_IMAGE
#
# server/README.md, "Event parity against PHP", builds both images.  Every
# container and volume is named from DERBYNET_TEST_PREFIX and goes at exit.

set -e -E -o pipefail

[ $# = 2 ] || { echo "usage: record.sh PHP_IMAGE DJANGO_IMAGE" >&2; exit 2; }
PHP_IMAGE="$1" DJANGO_IMAGE="$2"
NAME="${DERBYNET_TEST_PREFIX:?names the containers and volumes}-record"
cd "$(dirname "$0")/../.."
OUT=tests/rehearse_events
WORK="var/$NAME"

cleanup() {
  docker rm -f -v "$NAME" >/dev/null 2>&1 || true
  docker volume rm -f "$NAME" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap 'trap "" TERM INT; cleanup' EXIT
trap 'exit 143' TERM INT
cleanup

BUILD='import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
for path in sys.argv[2:]:
    db.executescript(open(path).read())
db.commit()'

# tool NAME COMMAND...: records its output and, last, its exit code.
tool() {
  local status=0
  docker exec -u derbynet "$NAME" python manage.py "${@:2}" >"$OUT/$1.out" 2>"$OUT/$1.err" || status=$?
  echo "$1: exit $status"
}

for case in names failed; do
  data="$WORK/$case"
  mkdir -p "$data/event/racers" "$data/event/cars"
  sql=(transfer/tests/fixtures/legacy/v1.sql "$OUT/names.sql")
  [ "$case" = names ] || sql+=("$OUT/failed.sql")
  tools/dev.sh --network host uv run python -c "$BUILD" "$data/event/derbynet.sqlite3" "${sql[@]}" </dev/null
  docker volume create "$NAME" >/dev/null
  docker run -d --name "$NAME" -v "$NAME:/var/lib/derbynet" "$DJANGO_IMAGE" >/dev/null
  for _ in $(seq 120); do
    docker exec "$NAME" curl -m 10 -fsS -o /dev/null http://127.0.0.1/index.php 2>/dev/null && break
    sleep 1
  done
  docker cp -q "$data" "$NAME:/tmp/rehearsal"
  docker cp -q "$data/event" "$NAME:/tmp/parity"
  docker exec "$NAME" chown -R derbynet /tmp/rehearsal /tmp/parity
  tool "$case.migrate" migrate_from_php /tmp/rehearsal
  tool "$case.import" import_derbynet /tmp/parity/derbynet.sqlite3 --event parity
  docker rm -f -v "$NAME" >/dev/null
  docker volume rm "$NAME" >/dev/null
done

for control in "" --control; do
  status=0
  tools/event-parity.sh "$PHP_IMAGE" "$DJANGO_IMAGE" "$WORK/names/event/derbynet.sqlite3" $control \
    >"$WORK/parity.out" 2>"$WORK/parity.err" || status=$?
  # The comparison's lines come after the importer's counts.
  sed -n '/^racers: PHP/,$p' "$WORK/parity.out" >"$OUT/names.compare$control.out"
  echo "event-parity.sh $control: exit $status"
done
