#! /bin/bash
#
# Runs the standings differential test (tools/standings_differential/,
# server/README.md) with only docker and bash on the host (D146, #561): its
# Python runs in the dev image through tools/dev.sh, which has no docker,
# and the PHP containers run here, between its two stages.
#
# Usage: server/tools/standings-differential.sh [IMAGE] [option ...]
#
# The options are the module's (`--help`).  The events and PHP's answers go
# to a folder under server/var/, removed at the end, or to --keep's folder,
# which stays: it is made here, and one outside the checkout is mounted at
# its resolved path in the dev image (`tools/dev.sh -v`).  It exits 1 when
# the comparison does, or when a PHP container fails, and 2 before PHP
# runs on an empty --keep, a --jobs that is no whole number, or an IMAGE
# this host does not have.

set -e -o pipefail

SERVER_DIR="$(cd "$(dirname "$0")/.." && pwd -P)"

# --keep's folder, `--keep DIR` or `--keep=DIR`.  Of the host, the dev image
# has only the checkout, which dev.sh mounts at its resolved path, and what
# -v mounts, so the module gets the folder with its symlinks resolved, as a
# last --keep, the one argparse takes, and one outside the checkout is
# mounted at that same path.
MOUNT=() KEEP=() keep= given= prev=
for arg in "$@"; do
  case "$prev,$arg" in
    --keep,*) keep="$arg" given=1 ;;
    *,--keep=*) keep="${arg#--keep=}" given=1 ;;
  esac
  prev="$arg"
done
# An empty one would name server/ itself, where the run would leave its
# events and php.tsv (#578).
if [ -n "$given" ] && [ -z "$keep" ]; then
  echo "standings-differential.sh: --keep takes a folder, not ''" >&2
  exit 2
fi

HARNESS="$SERVER_DIR/tools/standings_differential"
cd "$SERVER_DIR"
mkdir -p var
WORK="$(mktemp -d "$SERVER_DIR/var/standings-differential.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

if [ -n "$keep" ]; then
  mkdir -p "$keep"
  real="$(cd -P "$keep" && pwd)"
  KEEP=(--keep "$real")
  case "$real/" in
    "$(cd "$SERVER_DIR/.." && pwd -P)"/*) ;;
    *) MOUNT=(-v "$real:$real") ;;
  esac
fi

module() {
  tools/dev.sh "${MOUNT[@]}" uv run python -m tools.standings_differential "$@" "${KEEP[@]}" </dev/null
}

case " $* " in
  *" -h "* | *" --help "*) module --help; exit 0 ;;
esac
DIR="$(module "$@" --stage generate --work "$WORK")"

run_php() { # run_php IMAGE NAME CHUNK
  docker run --rm --name "$2-$$" --user "$(id -u):$(id -g)" \
    -v "$HARNESS:/harness:ro" -v "$DIR:/work" -w /var/www/html \
    --entrypoint php84 "$1" /harness/harness.php "/work/$3.in.jsonl" "/work/$3.out.jsonl"
}

IMAGE= JOBS= failed=0 running=0
while IFS=$'\t' read -r kind a b; do
  case "$kind" in
    image)
      IMAGE="$a"
      # #578's host had no derbynet-local, and nothing said how to build one.
      if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
        echo "standings-differential.sh: no image '$IMAGE' on this host; build one from server/ in a regular clone with" \
          "'DERBYNET_TEST_PREFIX=P ../testing/docker/run-suite.sh harness assets server'," \
          "then 'DERBYNET_TEST_PREFIX=P ../testing/docker/run-suite.sh clean', and pass P-server" >&2
        exit 2
      fi ;;
    jobs)
      JOBS="$a"
      case "$JOBS" in
        '' | *[!0-9]* | 0?*) echo "standings-differential.sh: --jobs takes a whole number, not '$JOBS'" >&2; exit 2 ;;
      esac
      [ "$JOBS" -gt 0 ] || JOBS="$(nproc)" ;;
    chunk)
      if [ "$running" -ge "$JOBS" ]; then
        wait -n || failed=1
        running=$((running - 1))
      fi
      run_php "$IMAGE" "$a" "$b" &
      running=$((running + 1)) ;;
  esac
done <"$DIR/php.tsv"
while [ "$running" -gt 0 ]; do
  wait -n || failed=1
  running=$((running - 1))
done
[ "$failed" = 0 ] || { echo "standings-differential.sh: a PHP container failed" >&2; exit 1; }

module "$@" --stage compare --work "$WORK"
