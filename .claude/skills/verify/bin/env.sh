# Sourced by the verify helpers.  One verification instance per RUN.
# VERIFY_SERVER picks the server: php (default, a Docker image built from this
# checkout) or django (server/ in a container of the dev image, #552).
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../../.." && pwd -P)"
BIN="$REPO/.claude/skills/verify/bin"
RUN="${VERIFY_RUN:-v1}"
PORT="${VERIFY_PORT:-8090}"
KIND="${VERIFY_SERVER:-php}"
case "$KIND" in php|django) ;; *) echo "VERIFY_SERVER must be php or django" >&2; exit 2;; esac
# The run's name names its containers, and Django refuses a Host header with
# a `_` in it, as the server's name on the run's network is.
[[ $RUN =~ ^[a-z0-9][a-z0-9-]*$ ]] \
  || { echo "VERIFY_RUN takes lower-case letters, digits and -, not '$RUN'" >&2; exit 2; }
if [ "$PORT" = 0 ] && [ "$KIND" = php ]; then
  echo "VERIFY_PORT=0 applies to VERIFY_SERVER=django" >&2; exit 2
fi
export DERBYNET_TEST_PREFIX="verify-$RUN"
export DERBYNET_TEST_PORT="$PORT"
SERVER="$DERBYNET_TEST_PREFIX-server"
# The django server's network; its seed and driver join it (dev.sh --network).
NETWORK="$DERBYNET_TEST_PREFIX-net"
# Every container, network and volume of a django run carries it, and
# cleanup removes by it: a name prefix also matches run `v1-2`'s objects
# when this run is `v1` (PR #562 review, H1).
LABEL="derbynet.verify.run=$RUN"
EVIDENCE="$REPO/.claude/verify-evidence/$RUN"
JAR="$EVIDENCE/cookies.txt"
# The django server's database, settings and pid; cleanup removes them.
DJANGO_STATE="$REPO/server/var/verify-$RUN"
PIDFILE="$DJANGO_STATE/runserver.pid"
# bin/restart writes it before it stops runserver, and bin/serve starts
# runserver again only then.
RESTART_FILE="$DJANGO_STATE/restart"
# The origins bin/phone serves this run at, comma-separated: its https origin,
# and its http origin with VERIFY_PHONE_HTTP=1.  bin/serve trusts them.
ORIGIN_FILE="$DJANGO_STATE/phone-origin"
# Written just before bin/phone starts tailscale serve on https, and on plain
# http: the address and the $BASE it proxies to, on a line.  cleanup turns each
# off then.
SERVE_FILE="$DJANGO_STATE/phone-serve"
HTTP_SERVE_FILE="$DJANGO_STATE/phone-serve-http"
# tailscale serve needs root: VERIFY_SUDO is the command that grants it, with
# its options, such as "sudo -A".
read -ra SUDO <<<"${VERIFY_SUDO:-sudo}"
# How long launch and restart wait for the django server to answer: a first
# launch syncs the run's venv from an empty cache.
WAIT="${VERIFY_WAIT:-300}"
mkdir -p "$EVIDENCE"

# Sets PORT and BASE on the host.  VERIFY_PORT=0 lets Docker pick the port,
# which `docker port` then names; before launch has started the server there
# is none to name.
find_port() {
  if [ "${VERIFY_PORT:-8090}" = 0 ]; then
    PORT=$(docker port "$SERVER" 8000/tcp 2>/dev/null | sed -n 's/^127\.0\.0\.1://p') || true
  fi
  BASE="http://127.0.0.1:$PORT"
}

if [ "$KIND" = django ] && [ -n "${DERBYNET_DEV_TOOLS:-}" ]; then
  # In the dev image, on the run's network, the server is reached by name.
  BASE="http://$SERVER:8000"
else
  find_port
fi

# `in_image [DEV.SH OPTION]... COMMAND...` runs COMMAND in the dev image on
# the run's network, with this run's variables.
in_image() {
  (cd "$REPO" && "$REPO/server/tools/dev.sh" --network "$NETWORK" --label "$LABEL" \
    -e "VERIFY_RUN=$RUN" -e "VERIFY_SERVER=$KIND" "$@")
}

# `answers PATH` prints the code and redirect the django server answers PATH
# with, asked inside its container.
answers() {
  docker exec "$SERVER" curl -s -o /dev/null -w '%{http_code} %{redirect_url}' \
    "http://127.0.0.1:8000/$1"
}
