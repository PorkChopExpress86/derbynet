#! /bin/bash
#
# Runs a command in the dev image (server/docker/dev/, #549), so every
# Django check runs with only docker, bash, git and gh on the host and each
# test gets the outcome CI gets at the same head (D146).
#
# Usage: server/tools/dev.sh [--pg] [--lock] [--gh] [--git-write] [--network NET [--detach NAME]] [-p SPEC]... [-v HOST:PATH[:ro]]... [--label KEY=VALUE]... [-e VAR=VALUE]... [--] COMMAND [ARGUMENT ...]
#
#   cd server && tools/dev.sh uv run pytest -n auto
#   cd server && tools/dev.sh --pg uv run pytest -n auto
#
# It builds the image when its tag is missing.  The tag is a hash of the
# Dockerfile, the entrypoint, server/ui/css_build.py, whose pinned Tailwind
# CLI the build ships (D149), and the playwright version server/uv.lock pins,
# which the build installs the browsers of, so a lock that moves playwright
# or a new Tailwind pin builds a new image.  COMMAND runs as the host's uid
# and gid in the current folder, which must be inside this checkout: the
# checkout is mounted at its host path, and so is a worktree's main .git,
# which its `.git` file names by absolute path.  That .git is read-only unless --git-write is given, for
# a command that writes it, such as `git commit` or tools/mutate.py, whose
# lock lives there.  The venv (UV_PROJECT_ENVIRONMENT) and the cache folder
# (XDG_CACHE_HOME, uv's cache in it) are the volumes PREFIX-dev-venv and
# PREFIX-dev-cache, PREFIX being DERBYNET_TEST_PREFIX or derbynet; the run
# takes its network and container names from PREFIX and this script's pid,
# and removes both when it exits (D115); when every docker address pool is
# taken, a run with no --pg and no -p joins the host network instead.
# Every DERBYNET_ variable of the host is passed on, except
# DERBYNET_LOAD_LOCK, which names a host path.
# The drafts folder, ${XDG_CACHE_HOME:-~/.cache}/derbynet-drafts, is
# mounted read-only at its host path when it exists, so a tool reads a PR
# body or an issue body drafted there (`plan/bin/pr-evidence N --check`,
# `plan/lint-issues.py --file`, #551), and at ~/.cache/derbynet-drafts in
# the image, where a tool finds a `~/.cache/derbynet-drafts/` path a body
# cites, as on the host.
#
#   --pg         a sibling postgres:17 on the run's network, with the image,
#                credentials and database of server.yml's pytest job, and
#                DATABASE_URL naming it; removed when the run exits.
#   --lock       mounts the load lock's folder (DERBYNET_LOAD_LOCK, or
#                ~/.cache/derbynet) at its host path, so the lock of
#                tools/hold-load-lock.sh and tools/pytest-under-load.sh is
#                shared with the host and other containers.
#   --gh         gh gets the host's login: `gh auth token` is written to a
#                hosts.yml in a 0700 folder under XDG_RUNTIME_DIR (else
#                TMPDIR, else /tmp), mounted read-only as GH_CONFIG_DIR and
#                removed when the run exits, so no token is in the
#                container's environment.  It needs gh 2.81.0 or newer,
#                the first with `gh auth status --json` (Ubuntu's 2.45 lacks
#                it), and refuses an older one.
#   --git-write  mounts a worktree's main .git writable.
#   --network NET  joins the network NET, which the caller made and
#                removes, instead of making one, so the command reaches a
#                container of the caller's by name, as the verify skill's
#                helpers reach its server (#552).  --pg refuses `host`,
#                `bridge` and `none`, which resolve no container name.
#   --detach NAME  needs --network and takes no --pg: runs COMMAND in the
#                background as the container NAME, with no --rm, and exits 0
#                once docker has started it, leaving it to the caller to
#                remove.  A container this call made but docker could not
#                start is removed by its id; one already named NAME is left.
#   -p SPEC      publishes a port of the container as `docker run -p` does.
#   -v HOST:PATH[:ro]  mounts the host folder HOST, an absolute path, at
#                PATH, as parity-django.sh mounts a data folder outside the
#                checkout (#561).  It takes no named volume, whose name
#                would carry no prefix (D115).
#   --label KEY=VALUE  labels the containers, the network dev.sh makes, and
#                the venv and cache volumes, which it then creates with the
#                label when they are new, so a caller removes its own
#                objects by label, not by a name another prefix may share.
#   -e VAR=VALUE passes one more variable to COMMAND.
#
# It exits with COMMAND's status, or 2 with a message when it cannot start
# it.  It refuses a linked worktree on a branch with no DERBYNET_TEST_PREFIX,
# whose run would share the derbynet-dev image, volumes and names with every
# other unprefixed run (D115): #554's and #555's first runs did (#554
# retro).  A SIGTERM, SIGINT or SIGHUP stops the foreground container as
# `docker stop -t STOP_WAIT` does, so COMMAND gets a TERM and that long to
# clean up (tools/mutate.py puts its file back: a bare `docker rm -f` left
# #554's mutant in drive.py, twice), then removes the run's containers and
# network and exits 143, 130 or 129.  A SIGKILL removes nothing: the run's container
# goes on to COMMAND's end, and the Postgres container, the network and
# --gh's folder stay until they are removed by name (PREFIX-dev-PID,
# PREFIX-dev-pg-PID, PREFIX-dev-gh.*); while the container runs, it can
# still read that token.

set -e -E -o pipefail

usage() {
  sed -n 's/^# \(Usage: .*\)/\1/p' "$0"
}
die() {
  echo "dev.sh: $*" >&2
  exit 2
}

# The first gh with `gh auth status --json`, which --gh reads (its 2.81.0
# release notes).
GH_MIN=2.81.0
PG_WANTED= LOCK_WANTED= GH_WANTED= GIT_MODE=:ro EXTRA=() JOIN= DETACH= PUBLISH=() BINDS=() LABELS=()
# `takes OPTION VALUE`: VALUE is a word, not missing or the next option.
takes() {
  [[ -n "${2:-}" && "$2" != -* ]] || die "$1 takes a value, not '${2:-}'"
}
while [ $# -gt 0 ]; do
  case "$1" in
    --pg) PG_WANTED=1; shift ;;
    --lock) LOCK_WANTED=1; shift ;;
    --gh) GH_WANTED=1; shift ;;
    --git-write) GIT_MODE=; shift ;;
    --network) takes "$1" "${2:-}"; JOIN="$2"; shift 2 ;;
    --detach) takes "$1" "${2:-}"; DETACH="$2"; shift 2 ;;
    -p) takes "$1" "${2:-}"; PUBLISH+=(-p "$2"); shift 2 ;;
    -v)
      [[ "${2:-}" =~ ^/[^:]*:/[^:]*(:ro)?$ ]] ||
        die "-v takes HOST:PATH or HOST:PATH:ro, both absolute, not '${2:-}'"
      BINDS+=(-v "$2"); shift 2 ;;
    --label)
      [[ "${2:-}" == [A-Za-z0-9]*=* ]] || die "--label takes KEY=VALUE, not '${2:-}'"
      LABELS+=(--label "$2"); shift 2 ;;
    -e)
      [[ "${2:-}" == [A-Za-z_]*=* ]] || die "-e takes VAR=VALUE, not '${2:-}'"
      EXTRA+=(-e "$2"); shift 2 ;;
    -h|--help)
      usage
      echo "--gh needs gh $GH_MIN or newer, the first with \`gh auth status --json\`."
      echo "The comment at the top of $0 says more."
      exit 0 ;;
    --) shift; break ;;
    -*) usage >&2; die "no such option: $1" ;;
    *) break ;;
  esac
done
[ $# -gt 0 ] || { usage >&2; die "give a COMMAND to run"; }
# What dev.sh makes goes when it exits, and a detached container outlives it.
if [ -n "$DETACH" ] && { [ -z "$JOIN" ] || [ -n "$PG_WANTED" ]; }; then
  die "--detach needs --network and takes no --pg: what dev.sh makes goes when it exits"
fi
# Docker's own networks resolve no container name, so DATABASE_URL's host
# would not resolve: #577's load run on `host` errored on all 4900 tests
# (#577 retro).
if [ -n "$PG_WANTED" ]; then
  case "$JOIN" in
    host|bridge|none)
      die "--pg takes no --network $JOIN: Docker's host, bridge and none networks resolve no container name, so no test reaches Postgres" ;;
  esac
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
CONTEXT="$ROOT/server/docker/dev"
WORKDIR="$(pwd -P)"
case "$WORKDIR/" in
  "$ROOT"/*) ;;
  *) die "run it from inside the checkout $ROOT, not $WORKDIR" ;;
esac

# A detached worktree is a tool's copy, the pre-push hook's or pr-merge's,
# which an older caller may run with no prefix.
if [ -z "${DERBYNET_TEST_PREFIX:-}" ] && git -C "$ROOT" symbolic-ref -q HEAD >/dev/null &&
  [ "$(git -C "$ROOT" rev-parse --absolute-git-dir 2>/dev/null)" != \
    "$(git -C "$ROOT" rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" ]; then
  die "$ROOT is a linked worktree and DERBYNET_TEST_PREFIX is unset, so this run" \
      "would share the derbynet-dev image, volumes and names with every other" \
      "unprefixed run (D115, #554 retro): export DERBYNET_TEST_PREFIX=<a name of" \
      "this worktree's own> and run it again"
fi
PREFIX="${DERBYNET_TEST_PREFIX:-derbynet}"
NAME="${DETACH:-$PREFIX-dev-$$}"
NETWORK="${JOIN:-$NAME}"
PG="$PREFIX-dev-pg-$$"
GH_DIR=
# Set once the detached container has started, which cleanup then leaves.
STARTED=
# Where docker writes the id of the container a --detach call makes, so
# cleanup removes only that one, never another container named NAME.
CIDFILE="$(mktemp -u "${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}/$PREFIX-dev-cid.XXXXXX")"

# Set by a signal's trap, so cleanup stops the command before removing it.
SIGNALLED=
# Under the default KILL_WAIT of the pre-push hook and pr-merge, 10 s, after
# which they KILL this script and its cleanup with it
# (tests/test_dev_wrapper.py::test_the_stop_ends_inside_the_callers_kill_wait).
STOP_WAIT=5

# Removes what the run made, by name, whatever exists of it; a second
# signal during it is ignored.
cleanup() {
  trap '' TERM INT HUP
  local gone=("$NAME" "$PG")
  if [ -n "$SIGNALLED" ] && [ -z "$DETACH" ]; then
    docker stop -t "$STOP_WAIT" "$NAME" >/dev/null 2>&1 || true
  fi
  if [ -n "$DETACH" ]; then
    gone=("$PG")
    [ -n "$STARTED" ] || [ ! -s "$CIDFILE" ] || gone+=("$(cat "$CIDFILE")")
  fi
  docker rm -f -v "${gone[@]}" >/dev/null 2>&1 || true
  [ -n "$JOIN" ] || docker network rm "$NETWORK" >/dev/null 2>&1 || true
  rm -rf -- "$GH_DIR" "$CIDFILE"
}
trap cleanup EXIT
trap 'SIGNALLED=1; exit 143' TERM
trap 'SIGNALLED=1; exit 130' INT
trap 'SIGNALLED=1; exit 129' HUP

PLAYWRIGHT="$(awk '/^name = "playwright"$/ {f = 1; next}
  f && /^version = / {gsub(/"/, "", $3); print $3; exit}' "$ROOT/server/uv.lock")"
[ -n "$PLAYWRIGHT" ] || die "server/uv.lock pins no playwright version"
UI="$ROOT/server/ui"
TAG="$({ cat "$CONTEXT/Dockerfile" "$CONTEXT/entrypoint.sh" "$UI/css_build.py"
  echo "$PLAYWRIGHT"; } | git hash-object --stdin | cut -c1-12)"
IMAGE="$PREFIX-dev:$TAG"
if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "dev.sh: building $IMAGE (playwright $PLAYWRIGHT)" >&2
  docker build --build-arg "PLAYWRIGHT_VERSION=$PLAYWRIGHT" --build-context "ui=$UI" \
    -t "$IMAGE" "$CONTEXT" >&2 ||
    die "the build of $IMAGE failed"
fi

MOUNTS=(-v "$ROOT:$ROOT" -v "$PREFIX-dev-venv:/venv" -v "$PREFIX-dev-cache:/home/dev/.cache")
DRAFTS="${XDG_CACHE_HOME:-$HOME/.cache}/derbynet-drafts"
if [ -d "$DRAFTS" ]; then
  DRAFTS="$(cd "$DRAFTS" && pwd -P)"
  MOUNTS+=(-v "$DRAFTS:$DRAFTS:ro" -v "$DRAFTS:/home/dev/.cache/derbynet-drafts:ro")
fi
GIT_COMMON="$(git -C "$ROOT" rev-parse --path-format=absolute --git-common-dir)" ||
  die "$ROOT is not a git checkout"
case "$GIT_COMMON/" in
  "$ROOT"/*) ;;
  *) MOUNTS+=(-v "$GIT_COMMON:$GIT_COMMON$GIT_MODE") ;;
esac

ENV=(-e "DEV_UID=$(id -u)" -e "DEV_GID=$(id -g)" -e "DERBYNET_TEST_PREFIX=$PREFIX")
for var in $(compgen -e); do
  case "$var" in
    DERBYNET_LOAD_LOCK|DERBYNET_TEST_PREFIX) ;;
    DERBYNET_*) ENV+=(-e "$var") ;;
  esac
done
# In the image the command's stdout is docker's pipe and its parents are the
# container's, so tools/pytest-under-load.sh reads here whether the host's
# stdout is a pipe and whether a `timeout` runs the wrapper (#551).
if [ -p /dev/stdout ]; then ENV+=(-e DEV_HOST_STDOUT=pipe); else ENV+=(-e DEV_HOST_STDOUT=file); fi
pid=$PPID
# Up to init, whose parent, 0, is no process, and ps names none once a
# parent is gone.
while [[ $pid =~ ^[1-9][0-9]*$ ]]; do
  if [ "$(ps -o comm= -p "$pid" || true)" = timeout ]; then
    ENV+=(-e DEV_HOST_TIMEOUT=1)
    break
  fi
  pid=$(ps -o ppid= -p "$pid" | tr -d ' ' || true)
done

if [ -n "$LOCK_WANTED" ]; then
  LOCK="${DERBYNET_LOAD_LOCK:-${XDG_CACHE_HOME:-$HOME/.cache}/derbynet/load-run.lock}"
  LOCK_DIR="$(dirname "$LOCK")"
  mkdir -p "$LOCK_DIR" || die "cannot make the load lock's folder $LOCK_DIR"
  LOCK_DIR="$(cd "$LOCK_DIR" && pwd -P)"
  MOUNTS+=(-v "$LOCK_DIR:$LOCK_DIR")
  ENV+=(-e "DERBYNET_LOAD_LOCK=$LOCK_DIR/$(basename "$LOCK")")
fi

if [ -n "$GH_WANTED" ]; then
  command -v gh >/dev/null || die "--gh needs gh on the host"
  GH_VERSION="$(gh --version | sed -n '1s/^gh version \([0-9][0-9.]*\).*/\1/p')" || true
  LOWEST="$(printf '%s\n' "$GH_MIN" "$GH_VERSION" | sort -V)"
  # A gh that names no version sorts first, and is refused too.
  [ "${LOWEST%%$'\n'*}" = "$GH_MIN" ] ||
    die "--gh needs gh $GH_MIN or newer, the first with \`gh auth status --json\`; this is gh ${GH_VERSION:-of no version it names} ($(command -v gh))"
  GH_DIR="$(mktemp -d "${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}/$PREFIX-dev-gh.XXXXXX")"
  TOKEN="$(gh auth token --hostname github.com)" ||
    die "--gh: the host's gh is not logged in to github.com (gh auth login)"
  LOGIN="$(gh auth status --hostname github.com --active --json hosts \
    --jq '.hosts["github.com"][0].login')" || die "--gh: gh auth status failed"
  (umask 077 && printf 'github.com:\n    users:\n        %s:\n            oauth_token: %s\n    oauth_token: %s\n    user: %s\n    git_protocol: https\n' \
    "$LOGIN" "$TOKEN" "$TOKEN" "$LOGIN" >"$GH_DIR/hosts.yml")
  unset TOKEN
  MOUNTS+=(-v "$GH_DIR:/run/dev-gh:ro")
  ENV+=(-e GH_CONFIG_DIR=/run/dev-gh)
fi

if [ -z "$JOIN" ] && ! made="$(docker network create "${LABELS[@]}" "$NETWORK" 2>&1 >/dev/null)"; then
  printf '%s\n' "$made" >&2
  # `all predefined address pools have been fully subnetted`: every pool is
  # taken by some 30 networks. Two #554 reviewers met it, one retrying 75 s
  # without knowing why (#554 retro), and #572's, #580's and #573's
  # implementers each stalled many minutes on it, the pre-push hook's plain
  # dev.sh too (#573 retro). A run with no Postgres and no published port
  # needs no network of its own, so it joins the host's, which takes no pool.
  if [[ $made == *"fully subnetted"* ]] && [ -z "$PG_WANTED" ] && [ ${#PUBLISH[@]} -eq 0 ]; then
    echo "dev.sh: every docker address pool is taken, so this run, which needs no" \
         "Postgres and publishes no port, joins the host network instead of $NETWORK" >&2
    JOIN=host NETWORK=host
  else
    die "cannot create the network $NETWORK. When docker's error above names" \
        "the address pools, every pool is taken until a network goes:" \
        "\`docker network ls\` lists who holds them; remove your own that no run" \
        "uses (a SIGKILL leaves $PREFIX-dev-*). A run with --pg waits for a free" \
        "pool. The host's fix, default-address-pools in /etc/docker/daemon.json," \
        "is the owner's call"
  fi
fi
if [ ${#LABELS[@]} -gt 0 ]; then
  # A volume `docker run -v` makes carries no label; create names an
  # existing volume again and leaves it as it is.
  for volume in "$PREFIX-dev-venv" "$PREFIX-dev-cache"; do
    docker volume create "${LABELS[@]}" "$volume" >/dev/null ||
      die "cannot create the volume $volume"
  done
fi

if [ -n "$PG_WANTED" ]; then
  # --rm removes the anonymous volume of the image's VOLUME with it (D115).
  docker run -d --rm --name "$PG" --network "$NETWORK" "${LABELS[@]}" \
    -e POSTGRES_PASSWORD=postgres -e POSTGRES_DB=derbynet postgres:17 >/dev/null ||
    die "cannot start postgres:17 as $PG"
  # The image's first start serves initdb on the socket only, then
  # restarts, so wait on TCP (tools/pytest-postgres.sh).
  WAIT="${DERBYNET_PG_WAIT:-120}"
  for _ in $(seq 1 "$WAIT"); do
    docker exec "$PG" pg_isready -h 127.0.0.1 -U postgres -q 2>/dev/null && break
    sleep 1
  done
  if ! docker exec "$PG" pg_isready -h 127.0.0.1 -U postgres -q 2>/dev/null; then
    # Its last lines say why: a busy machine once gave up waiting with no
    # message (#52 retro, tools/pytest-postgres.sh).
    echo "dev.sh: Postgres in $PG was not ready after $WAIT s (set DERBYNET_PG_WAIT);" \
         "its last log lines:" >&2
    docker logs --tail 20 "$PG" >&2 || true
    exit 2
  fi
  ENV+=(-e "DATABASE_URL=postgres://postgres:postgres@$PG:5432/derbynet")
fi

if [ -n "$DETACH" ]; then
  # No --rm: the volumes are named (D115), and the image declares no VOLUME.
  docker run -d --init --cidfile "$CIDFILE" --name "$NAME" --network "$NETWORK" \
    --shm-size=2g "${LABELS[@]}" "${PUBLISH[@]}" "${MOUNTS[@]}" "${BINDS[@]}" "${ENV[@]}" "${EXTRA[@]}" -w "$WORKDIR" \
    "$IMAGE" "$@" >/dev/null || die "docker could not start $NAME"
  STARTED=1
  exit 0
fi

TTY=()
if [ -t 0 ] && [ -t 1 ]; then TTY=(-t); fi
# In the background, so a signal reaches the traps at once; `<&0` keeps
# this script's stdin, which bash gives a background command as /dev/null.
docker run --rm -i "${TTY[@]}" --init --name "$NAME" --network "$NETWORK" \
  --shm-size=2g "${LABELS[@]}" "${PUBLISH[@]}" "${MOUNTS[@]}" "${BINDS[@]}" "${ENV[@]}" "${EXTRA[@]}" \
  -w "$WORKDIR" \
  "$IMAGE" "$@" <&0 &
status=0
wait "$!" || status=$?
exit "$status"
