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
EVIDENCE="$REPO/.claude/verify-evidence/$RUN"
JAR="$EVIDENCE/cookies.txt"
# The django server's database, settings and pid; cleanup removes them.
DJANGO_STATE="$REPO/server/var/verify-$RUN"
PIDFILE="$DJANGO_STATE/runserver.pid"
# bin/restart writes it before it stops runserver, and bin/serve starts
# runserver again only then.
RESTART_FILE="$DJANGO_STATE/restart"
# The https origin bin/phone serves this run at; bin/serve trusts it.
ORIGIN_FILE="$DJANGO_STATE/phone-origin"
# Written once bin/phone has started tailscale serve; cleanup stops it then.
SERVE_FILE="$DJANGO_STATE/phone-serve"
# tailscale serve needs root: VERIFY_SUDO names the command that grants it.
SUDO="${VERIFY_SUDO:-sudo}"
# How long launch and restart wait for the django server to answer: a first
# launch syncs the run's venv from an empty cache.
WAIT="${VERIFY_WAIT:-300}"
mkdir -p "$EVIDENCE"

if [ "$KIND" = django ] && [ -n "${DERBYNET_DEV_TOOLS:-}" ]; then
  # In the dev image, on the run's network, the server is reached by name.
  BASE="http://$SERVER:8000"
else
  # VERIFY_PORT=0 lets Docker pick the port, which `docker port` then names.
  # Before launch has started the server there is none to name.
  if [ "$PORT" = 0 ]; then
    PORT=$(docker port "$SERVER" 8000/tcp 2>/dev/null | sed -n 's/^127\.0\.0\.1://p') || PORT=
  fi
  BASE="http://127.0.0.1:$PORT"
fi

# `in_image [DEV.SH OPTION]... COMMAND...` runs COMMAND in the dev image on
# the run's network, with this run's variables.
in_image() {
  (cd "$REPO" && "$REPO/server/tools/dev.sh" --network "$NETWORK" \
    -e "VERIFY_RUN=$RUN" -e "VERIFY_SERVER=$KIND" "$@")
}

# `answers PATH` prints the code and redirect the django server answers PATH
# with, asked inside its container.
answers() {
  docker exec "$SERVER" curl -s -o /dev/null -w '%{http_code} %{redirect_url}' \
    "http://127.0.0.1:8000/$1"
}
