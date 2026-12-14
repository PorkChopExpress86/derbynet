#!/bin/bash
# compose-up.sh <compose command...>: starts image.yml's compose stacks with
# `<compose command...> up -d --wait`.  It logs what listens on Caddy's host
# HTTPS port, and every container, before the up and again when the up fails,
# and then names the port's holder (#773).
#
# On some westus2 runners a runner service, outbound-proxy, listens on
# 127.0.0.2:443 from boot (#715's guide job logs named it), so compose.yaml's
# default 0.0.0.0:443 cannot bind there.  The steps that call this script
# publish HTTPS on one address that listener does not hold, through
# DERBYNET_HTTPS_PORT (127.0.0.1:443, or the LAN address's 443).
#
# The port is DERBYNET_HTTPS_PORT's last field, 443 when it is unset, as
# compose.yaml reads it.

set -euo pipefail

port="${DERBYNET_HTTPS_PORT:-443}"
port="${port##*:}"

listeners() {
    sudo -n ss "$@" "sport = :$port" 2>/dev/null || ss "$@" "sport = :$port"
}

report() {
    echo "== what listens on host port $port, and the containers, $1"
    listeners -ltnp || true
    docker ps -a --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}' || true
}

report "before up"
if "$@" up -d --wait; then
    exit 0
fi
report "after up failed"
if rows="$(listeners -Hltnp 2>/dev/null)"; then
    holder="$(tr -s ' ' <<<"$rows" | paste -sd ';' | sed 's/;/; /g')"
else
    holder="(ss did not run)"
fi
echo "compose-up.sh: up failed; host port $port is held by: ${holder:-no listening socket}" >&2
exit 1
