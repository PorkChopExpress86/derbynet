#! /bin/bash
#
# Compares one past PHP event in the PHP image and in the Django image (#764,
# server/README.md, "Event parity against PHP"), with only docker and bash on
# the host (D146).
#
# Usage: server/tools/event-parity.sh PHP_IMAGE DJANGO_IMAGE DATABASE [--control]
#
# DATABASE is a PHP event's SQLite file at schema 1 to 10; the racers/ and
# cars/ folders beside it go with it.  The PHP side opens a copy with
# setup.nodata and connection_string, then update-schema.  The Django side
# imports a copy with import_derbynet, whose rows imported of rows read and
# count of findings of each kind are printed here, never a finding's detail,
# which can quote a racer's name.  tools/event_parity.py, in the dev image,
# opens both and compares them.  --control first swaps two cars' times and
# places in one heat of the Django side's copy (event_parity.py control).
#
# It exits 0 when nothing differs, 1 when anything does or a step fails (a
# failed import exits 1 after its counts), and 2 before starting a container
# when an image is missing, DATABASE is no file or DERBYNET_TEST_PREFIX is
# unset.  Each container and volume is named DERBYNET_TEST_PREFIX-parity-...,
# each server publishes its port 80 on a free 127.0.0.1 port Docker picks,
# and all of them go at exit (D115).

set -e -E -o pipefail

usage() {
  echo "usage: event-parity.sh PHP_IMAGE DJANGO_IMAGE DATABASE [--control]" >&2
  exit 2
}
[ $# = 3 ] || { [ $# = 4 ] && [ "$4" = --control ]; } || usage
PHP_IMAGE="$1" DJANGO_IMAGE="$2" DATABASE="$3" CONTROL="${4:-}"
[ -f "$DATABASE" ] || { echo "event-parity.sh: DATABASE '$DATABASE' is no file" >&2; exit 2; }
[ -n "${DERBYNET_TEST_PREFIX:-}" ] || {
  echo "event-parity.sh: export DERBYNET_TEST_PREFIX, which names the run's containers and volumes" >&2
  exit 2
}
for image in "$PHP_IMAGE" "$DJANGO_IMAGE"; do
  docker image inspect "$image" >/dev/null 2>&1 || {
    echo "event-parity.sh: no image '$image' on this host; server/README.md," \
      "\"Event parity against PHP\", says how to build both" >&2
    exit 2
  }
done

SERVER_DIR="$(cd "$(dirname "$0")/.." && pwd -P)"
SOURCE="$(cd "$(dirname "$DATABASE")" && pwd -P)"
DATABASE="$SOURCE/$(basename "$DATABASE")"
# Fixed names, so a run removes what a killed run left (D115); concurrent
# runs take a DERBYNET_TEST_PREFIX each, as CLAUDE.md says.
NAME="$DERBYNET_TEST_PREFIX-parity"
PHP="$NAME-php" DJANGO="$NAME-django"
WORK="$SERVER_DIR/var/$NAME"
EVENT=parity
PHP_DIR=/var/lib/derbynet/parity
DJANGO_DIR=/tmp/parity

cleanup() {
  # A second signal leaves the removal to finish.
  trap '' TERM INT
  docker rm -f -v "$PHP" "$DJANGO" >/dev/null 2>&1 || true
  docker volume rm -f "$PHP" "$DJANGO" >/dev/null 2>&1 || true
  rm -rf "$WORK"
}
trap cleanup EXIT
trap 'exit 1' ERR
# What a killed run left, before this run makes its own.
cleanup
trap 'exit 143' TERM
trap 'exit 130' INT
cd "$SERVER_DIR"

# copy_in <container> <folder> <database>: the database and the photo
# folders beside DATABASE.
copy_in() {
  docker exec "$1" mkdir -p "$2"
  docker cp -q "$3" "$1:$2/derbynet.sqlite3"
  for photos in racers cars; do
    [ ! -d "$SOURCE/$photos" ] || docker cp -q "$SOURCE/$photos" "$1:$2/$photos"
  done
}

start() { # start <name> <image>
  docker volume create "$1" >/dev/null
  docker run -d --name "$1" -p 127.0.0.1::80 -v "$1:/var/lib/derbynet" "$2" >/dev/null
}

DJANGO_COPY="$DATABASE"
if [ -n "$CONTROL" ]; then
  DJANGO_COPY="$WORK/derbynet.sqlite3"
  mkdir -p "$WORK"
  cp "$DATABASE" "$DJANGO_COPY"
  tools/dev.sh uv run python tools/event_parity.py control "$DJANGO_COPY" </dev/null
fi

start "$PHP" "$PHP_IMAGE"
copy_in "$PHP" "$PHP_DIR" "$DATABASE"
docker exec "$PHP" sh -c "chown -R www-data $PHP_DIR 2>/dev/null || chmod -R a+rwX $PHP_DIR"

start "$DJANGO" "$DJANGO_IMAGE"
for _ in $(seq 120); do
  docker exec "$DJANGO" curl -m 10 -fsS -o /dev/null http://127.0.0.1/index.php 2>/dev/null && break
  sleep 1
done
docker exec "$DJANGO" curl -m 10 -fsS -o /dev/null http://127.0.0.1/index.php || {
  echo "event-parity.sh: the Django server never answered" >&2
  exit 1
}
copy_in "$DJANGO" "$DJANGO_DIR" "$DJANGO_COPY"
docker exec "$DJANGO" chmod -R a+rX "$DJANGO_DIR"
status=0
out="$(docker exec -u derbynet "$DJANGO" python manage.py import_derbynet \
  "$DJANGO_DIR/derbynet.sqlite3" --event "$EVENT" 2>&1)" || status=$?
# The counts only: a finding's detail line, indented further, and any other
# line can quote a racer's name.
echo "import_derbynet:"
grep -E '^(rows imported of rows read:|items dropped or changed:|  [a-z_.]+: [0-9]+ of [0-9]+|  [a-z-]+: [0-9]+)$' <<<"$out" || true
if [ "$status" != 0 ]; then
  echo "event-parity.sh: import_derbynet failed with exit $status" >&2
  exit 1
fi

port() { docker port "$1" 80/tcp | sed -n 1p; }
status=0
tools/dev.sh --network host uv run python tools/event_parity.py compare \
  --php "http://$(port "$PHP")" --django "http://$(port "$DJANGO")" \
  --php-database "$PHP_DIR/derbynet.sqlite3" --event "$EVENT" </dev/null || status=$?
[ "$status" = 0 ] || exit 1
