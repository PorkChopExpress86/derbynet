# Sourced by bin/phone and bin/cleanup after env.sh: what `tailscale serve` has
# on ports 443 and 80, and which of it this run started.  Both set
# `tailscale`, the command's path.
served=""

# `about PORT` sets what this run calls its serve on PORT, and from the record
# bin/phone writes there, `recorded` and `targets`: the address the serve gives
# the run's server and each $BASE it may proxy to.  The record holds $BASE since
# docker names the port of a VERIFY_PORT=0 run no more once its server is gone.
about() {
  case "$1" in
    443) scheme=https name=phone record="$SERVE_FILE" ;;
    80) scheme=http name=phone-http record="$HTTP_SERVE_FILE" ;;
  esac
  option="--$scheme=$1"
  recorded="" targets=""
  if [ -f "$record" ]; then
    recorded=$(awk 'NR == 1 { print $1 }' "$record")
    targets=$(awk '{ print $2 }' "$record")
  fi
  recorded=${recorded:-port $1}
}

# Sets `served` to a line "PORT<tab>PATH TARGET" for each thing tailscale serve
# has on a port of this machine, or fails when it cannot tell.  A foreground
# serve, one started without --bg, ends in " (foreground)".
read_serves() {
  local status lines
  status=$("$tailscale" serve status --json) \
    || { echo "tailscale serve status --json failed, so what it serves is unknown" >&2; return 1; }
  if [ "$status" = "No serve config" ]; then
    served=""
    return
  fi
  lines=$(python3 -I -c '
import json, sys

def lines(config):
    web = {}
    for key, server in (config.get("Web") or {}).items():
        handlers = web.setdefault(int(key.rpartition(":")[2]), [])
        for path, handler in (server.get("Handlers") or {}).items():
            handlers.append(path + " " + (handler.get("Proxy") or json.dumps(handler)))
    tcp = {
        int(port): json.dumps(handler)
        for port, handler in (config.get("TCP") or {}).items()
    }
    for port in tcp.keys() | web.keys():
        for target in web.get(port) or [tcp.get(port, "nothing")]:
            yield f"{port}\t{target}"
    for session in (config.get("Foreground") or {}).values():
        for line in lines(session):
            yield line + " (foreground)"

try:
    config = json.load(sys.stdin)
    print("\n".join(lines({} if config is None else config)))
except (ValueError, TypeError, AttributeError):
    sys.exit(1)
' <<<"$status") || {
    echo "cannot read what tailscale serve status --json printed, so what it serves is unknown:" >&2
    echo "$status" >&2
    return 1
  }
  served=$lines
}

# `on PORT`: what `served` has on PORT.
on() {
  awk -F '\t' -v port="$1" '$1 == port { print $2 }' <<<"$served"
}

# `has_ours PORT`: the serve this run started is on PORT, where another
# program may serve a path beside it.
has_ours() {
  local target
  about "$1"
  for target in $targets; do
    ! grep -qxF "/ $target" <<<"$(on "$1")" || return 0
  done
  return 1
}

# `ours PORT`: the serve this run started is on PORT, and nothing else is.
ours() {
  has_ours "$1" && [ "$(on "$1" | wc -l)" = 1 ]
}

# `still_on PORT...` names each PORT where the serve this run started is on, and
# the command that turns it off.
still_on() {
  local port on_ports=()
  for port in "$@"; do
    ! has_ours "$port" || on_ports+=("$port")
  done
  [ ${#on_ports[@]} = 0 ] || echo "this run's serve on port ${on_ports[*]} is still on;" \
    "turn it off with: VERIFY_RUN=$RUN VERIFY_PORT=${VERIFY_PORT:-8090} VERIFY_SERVER=django" \
    "VERIFY_SUDO=$(printf %q "${SUDO[*]}") $(printf %q "$BIN/cleanup")" >&2
}

# `ask_root` has VERIFY_SUDO ask for its password, so that the read before a
# change of the serves can come after it: sudo remembers the password for the
# commands of one shell, so call this outside a subshell.  The moment between
# that read and the change stays open: a serve that another program, or another
# run of these scripts, starts in it is replaced, or turned off.  That moment is
# as long as a second password prompt where sudo is set to ask every time.
ask_root() {
  "${SUDO[@]}" true || { echo "VERIFY_SUDO (${SUDO[*]}) grants no root" >&2; return 1; }
}
