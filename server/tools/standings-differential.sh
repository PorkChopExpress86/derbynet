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
# which stays: one outside the checkout is made here and mounted at its host
# path in the dev image (`tools/dev.sh -v`).  It exits 1 when the comparison
# does, or when a PHP container fails.

set -e -o pipefail

SERVER_DIR="$(cd "$(dirname "$0")/.." && pwd -P)"
HARNESS="$SERVER_DIR/tools/standings_differential"
cd "$SERVER_DIR"
mkdir -p var
WORK="$(mktemp -d "$SERVER_DIR/var/standings-differential.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

# --keep's folder, `--keep DIR` or `--keep=DIR`, mounted when it lies
# outside the checkout, which is all dev.sh mounts besides.
MOUNT=() keep= prev=
for arg in "$@"; do
  case "$prev,$arg" in
    --keep,*) keep="$arg" ;;
    *,--keep=*) keep="${arg#--keep=}" ;;
  esac
  prev="$arg"
done
if [ -n "$keep" ]; then
  mkdir -p "$keep"
  real="$(cd "$keep" && pwd -P)"
  case "$real/" in
    "$(cd "$SERVER_DIR/.." && pwd -P)"/*) ;;
    *) MOUNT=(-v "$real:$(cd "$keep" && pwd)") ;;
  esac
fi

module() {
  tools/dev.sh "${MOUNT[@]}" uv run python -m tools.standings_differential "$@" </dev/null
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
    image) IMAGE="$a" ;;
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
