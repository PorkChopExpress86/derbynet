#!/bin/bash
#
# Measures polling against push on the DerbyNet Docker image (#830, #56).
# Needs only docker, bash, and git on the host.
#
# Usage:
#   server/tools/push-report.sh [--image TAG] [--port PORT] [--block-push-stream] [--dev] [--out FILE] [MINUTES]
#
# Default MINUTES is 15. Uses DERBYNET_TEST_PREFIX if set, otherwise a prefix
# of its own (never plain `derbynet`) so it never touches a running server.

set -euo pipefail

usage() {
  sed -n 's/^# \(Usage:.*\)/\1/p; s/^# \(  server\/tools\/push-report\.sh.*\)/\1/p' "$0"
}

die() {
  echo "push-report.sh: $*" >&2
  exit 2
}

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
IMAGE=""
PORT=""
BLOCK_PUSH_STREAM=0
DEV_FLAG=""
OUT_FILE=""

while [ $# -gt 0 ]; do
  case "$1" in
    --image)
      [ -n "${2:-}" ] || die "--image requires a tag"
      IMAGE="$2"; shift 2 ;;
    --port)
      [[ "${2:-}" =~ ^[1-9][0-9]*$ ]] || die "--port must be a port number, not '${2:-}'"
      PORT="$2"; shift 2 ;;
    --block-push-stream)
      BLOCK_PUSH_STREAM=1; shift ;;
    --dev)
      DEV_FLAG="--dev"; shift ;;
    --out)
      [ -n "${2:-}" ] || die "--out requires a path"
      OUT_FILE="$2"; shift 2 ;;
    -h|--help)
      usage; exit 0 ;;
    --)
      shift; break ;;
    -*)
      die "unknown option: $1" ;;
    *)
      break ;;
  esac
done

MINUTES="${1:-15}"
[[ "$MINUTES" =~ ^[1-9][0-9]*$ ]] || die "MINUTES must be a whole number, not '$MINUTES'"
[ $# -le 1 ] || die "unexpected extra argument: $2"
DURATION=$((MINUTES * 60))

for cmd in docker bash git; do
  command -v "$cmd" >/dev/null || die "$cmd is required on the host"
done

PREFIX="${DERBYNET_TEST_PREFIX:-pushrep-$$}"
[ "$PREFIX" != "derbynet" ] || PREFIX="derbynet-pushrep-$$"
export DERBYNET_TEST_PREFIX="$PREFIX"
LABEL="derbynet.push_report=$PREFIX-$$"

port_in_use() {
  local p="$1"
  (exec 3<>"/dev/tcp/127.0.0.1/$p") 2>/dev/null && { exec 3>&-; return 0; }
  return 1
}

if [ -n "$PORT" ]; then
  port_in_use "$PORT" && die "port $PORT is already in use"
else
  for candidate in $(seq 8740 8799); do
    if ! port_in_use "$candidate"; then
      PORT="$candidate"
      break
    fi
  done
  [ -n "$PORT" ] || die "could not find a free port in 8740-8799"
fi

HOST_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
[ -n "$HOST_IP" ] || HOST_IP="127.0.0.1"

if [ -z "$IMAGE" ]; then
  IMAGE="$PREFIX-server:local"
  echo "push-report.sh: building $IMAGE from $ROOT" >&2
  docker build -t "$IMAGE" -f "$ROOT/server/docker/Dockerfile" "$ROOT" >&2
fi

STAMP="$(date +%Y%m%d-%H%M%S)"
WORK_DIR="$ROOT/server/var/push-report-$STAMP"
mkdir -p "$WORK_DIR"
[ -n "$OUT_FILE" ] || OUT_FILE="$WORK_DIR/push-report.md"

NET="$PREFIX-net-$$"

cleanup() {
  local ids
  ids="$(docker ps -aq --filter "label=$LABEL" 2>/dev/null || true)"
  if [ -n "$ids" ]; then
    docker rm -f $ids >/dev/null 2>&1 || true
  fi
  ids="$(docker volume ls -q --filter "label=$LABEL" 2>/dev/null || true)"
  if [ -n "$ids" ]; then
    docker volume rm -f $ids >/dev/null 2>&1 || true
  fi
  ids="$(docker network ls -q --filter "label=$LABEL" 2>/dev/null || true)"
  if [ -n "$ids" ]; then
    docker network rm $ids >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT INT TERM HUP

docker network create --label "$LABEL" "$NET" >/dev/null

run_leg() {
  local mode="$1"
  local cname="$PREFIX-$mode-$$"
  local vol="$PREFIX-vol-$mode-$$"
  local json_out="$WORK_DIR/$mode.json"
  local log_out="$WORK_DIR/$mode-nginx.log"
  local push_args=()
  if [ "$mode" = "push" ]; then
    push_args+=(--push)
    [ "$BLOCK_PUSH_STREAM" = 1 ] && push_args+=(--block-push-stream)
  fi

  docker volume create --label "$LABEL" "$vol" >/dev/null
  docker run -d --name "$cname" --network "$NET" --label "$LABEL" \
    -p "0.0.0.0:$PORT:80" \
    -e "DERBYNET_UID=$(id -u)" -e "DERBYNET_GID=$(id -g)" \
    -v "$vol:/var/lib/derbynet" \
    "$IMAGE" >/dev/null

  # Wait for entrypoint migrations, nginx, and gunicorn to answer HTTP.
  local ready=0
  for _ in $(seq 60); do
    if docker exec "$cname" curl -sf "http://127.0.0.1/action.php?query=role.list" >/dev/null 2>&1; then
      ready=1
      break
    fi
    sleep 1
  done
  [ "$ready" = 1 ] || die "$cname did not become ready on port $PORT"

  docker exec -u derbynet "$cname" python manage.py create_test_event >/dev/null

  if [ "$mode" = "push" ]; then
    echo "========================================================================"
    echo "PUSH RUN STARTING ($MINUTES min): open on any kiosk laptop now:"
    echo "  http://$HOST_IP:$PORT/kiosk.php?address=laptop-1"
    echo "========================================================================"
  else
    echo "push-report.sh: starting polling run ($MINUTES min)..." >&2
  fi

  (
    cd "$ROOT/server"
    tools/dev.sh --network "$NET" --pid "container:$cname" --label "$LABEL" \
      uv run python -m tools.push_report run \
        --url "http://$cname" \
        --duration "$DURATION" \
        --pid 1 \
        "${push_args[@]}" \
        --out "$json_out"
  )

  docker logs "$cname" >"$log_out" 2>&1 || true
  docker rm -f "$cname" >/dev/null 2>&1 || true
  docker volume rm -f "$vol" >/dev/null 2>&1 || true
}

run_leg polling
run_leg push

RENDER_OUT="$WORK_DIR/push-report.md"
RENDER_STATUS=0
(
  cd "$ROOT/server"
  tools/dev.sh --label "$LABEL" \
    uv run python -m tools.push_report render \
      --poll-json "$WORK_DIR/polling.json" \
      --push-json "$WORK_DIR/push.json" \
      --poll-log "$WORK_DIR/polling-nginx.log" \
      --push-log "$WORK_DIR/push-nginx.log" \
      --image "$IMAGE" \
      $DEV_FLAG \
      --out "$RENDER_OUT"
) || RENDER_STATUS=$?

if [ "$OUT_FILE" != "$RENDER_OUT" ] && [ -f "$RENDER_OUT" ]; then
  mkdir -p "$(dirname "$OUT_FILE")"
  cp "$RENDER_OUT" "$OUT_FILE"
fi
echo "Report written to: $OUT_FILE" >&2
exit "$RENDER_STATUS"
