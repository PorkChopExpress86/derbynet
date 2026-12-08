#! /bin/bash
#
# Removes what server/tools/dev.sh made under one DERBYNET_TEST_PREFIX, by
# the names dev.sh gives it, and prints each name it removes (D115).
#
# Usage: server/tools/remove-prefix.sh [PREFIX]
#
#   containers and networks  PREFIX-dev-PID and PREFIX-dev-pg-PID
#   the cache volume         PREFIX-dev-cache
#   images                   PREFIX-dev:TAG, every tag
#   files a SIGKILL left     PREFIX-dev-gh.* and PREFIX-dev-cid.* under
#                            XDG_RUNTIME_DIR, else TMPDIR, else /tmp
#
# PREFIX defaults to DERBYNET_TEST_PREFIX.  Each name is matched whole, so
# PREFIX t1 leaves the objects of t1x, t10 and t1-x: #709's implementer
# matched `^t709` and removed the sibling prefix t709l's volume and image
# (#709 retro).  A --detach container takes its caller's name, which this
# leaves to that caller (the verify skill's bin/cleanup removes its own by
# label).
#
# It refuses an empty PREFIX, one that makes PREFIX-dev no image name docker
# takes, and derbynet, the default every unprefixed run shares.  While a
# container of PREFIX runs it removes nothing and exits 1, naming it: clean
# up after the prefix's last dev.sh call, which may be
# `plan/bin/pr-evidence --check`'s.  A SIGKILLed `dev.sh --pg` leaves
# PREFIX-dev-pg-PID running, which this refuses on until it is removed by
# hand with `docker rm -f`.  It exits 1 when a removal fails, after trying
# the rest, and 2 on a call it cannot run.

# No -e: a failed removal is named, and the removals after it still run.
set -u -o pipefail

die() {
  echo "remove-prefix.sh: $*" >&2
  exit 2
}

[ $# -le 1 ] || die "takes one PREFIX, not $#: $*"
PREFIX="${1-${DERBYNET_TEST_PREFIX:-}}"
[ -n "$PREFIX" ] || die "give a PREFIX, or set DERBYNET_TEST_PREFIX"
# Docker's grammar for one component of an image name.
COMPONENT='^[a-z0-9]+((\.|_|__|-+)[a-z0-9]+)*$'
[[ "$PREFIX-dev" =~ $COMPONENT ]] ||
  die "'$PREFIX' is no prefix dev.sh can tag an image with: $PREFIX-dev is no docker image name"
[ "$PREFIX" != derbynet ] ||
  die "derbynet is the default every unprefixed run shares; give a prefix of your own"

# `ours NAME`: dev.sh gave NAME to a container or network of PREFIX.
ours() {
  local rest="${1#"$PREFIX"-}"
  [ "$rest" != "$1" ] && [[ "$rest" =~ ^dev(-pg)?-[0-9]+$ ]]
}

# `listed COMMAND...`: the names COMMAND lists that are PREFIX's.
listed() {
  local name out
  out="$("$@")" || die "cannot list: $*"
  while IFS= read -r name; do
    if [ -n "$name" ] && ours "$name"; then echo "$name"; fi
  done <<<"$out"
}

running="$(listed docker ps --format '{{.Names}}')" || exit 2
containers="$(listed docker ps -a --format '{{.Names}}')" || exit 2
networks="$(listed docker network ls --format '{{.Name}}')" || exit 2
volumes="$(docker volume ls -q)" || die "cannot list: docker volume ls -q"
images="$(docker images --format '{{.Repository}}:{{.Tag}}')" || die "cannot list: docker images"
[ -z "$running" ] || {
  echo "remove-prefix.sh: running under $PREFIX, so nothing was removed:" $running >&2
  exit 1
}

failed=0 removed=0
# `remove KIND NAME COMMAND...`: runs COMMAND and says what went.
remove() {
  local kind="$1" name="$2"
  shift 2
  if "$@" >/dev/null; then
    echo "removed $kind $name"
    removed=$((removed + 1))
  else
    echo "remove-prefix.sh: cannot remove $kind $name" >&2
    failed=1
  fi
}

for name in $containers; do
  remove container "$name" docker rm -f -v "$name"
done
for name in $networks; do
  remove network "$name" docker network rm "$name"
done
if grep -qxF -- "$PREFIX-dev-cache" <<<"$volumes"; then
  remove volume "$PREFIX-dev-cache" docker volume rm "$PREFIX-dev-cache"
fi
# By tag, which leaves the layers another prefix's image shares.
for image in $images; do
  if [ "${image%:*}" = "$PREFIX-dev" ] && [ "${image##*:}" != '<none>' ]; then
    remove image "$image" docker rmi "$image"
  fi
done
for path in "${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}/$PREFIX"-dev-{gh,cid}.??????; do
  if [ -e "$path" ]; then remove file "$path" rm -rf -- "$path"; fi
done

[ "$removed" -gt 0 ] || [ "$failed" = 1 ] || echo "nothing of $PREFIX to remove"
exit "$failed"
