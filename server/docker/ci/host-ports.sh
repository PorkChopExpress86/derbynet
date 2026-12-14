# What listens on a port of this host, for checks.sh and guide-commands.sh,
# which source this file.  It runs only host tools checks.sh may run, which
# tests/test_docker_checks.py checks with checks.sh: its HOST_BASELINE, whose
# awk reaches past D146's list pending the owner's confirmation (#579).
#
# A port taken on a CI runner before the job has started anything is the
# runner's fault, not the PR's (#715): image.yml's guide and checks jobs
# failed so on some westus2 runners, and each job rerun on another runner
# passed.
# runner_fault's line is the one plan/bin/ci-failures reads.

# tcp_tables: the tables of this host's TCP sockets, /proc/net/tcp and tcp6,
# on one line, or the files HOST_TCP_TABLES names, for a test that the CI
# runner's own sockets must not reach.  A host booted with ipv6.disable=1 has
# no tcp6, and awk exits 2 on a file it cannot open.
tcp_tables() {
    local table found=()
    for table in ${HOST_TCP_TABLES:-/proc/net/tcp /proc/net/tcp6}; do
        [ ! -e "$table" ] || found+=("$table")
    done
    echo "${found[*]}"
}

# port_holder <port>: each socket listening on TCP <port> of this host, as
# its owner's uid and its inode; nothing when none listens.
port_holder() {
    local tables
    read -r -a tables <<<"$(tcp_tables)"
    awk -v port="$(printf ':%04X' "$1")" '
        $4 == "0A" && substr($2, length($2) - 4) == port {
            held = held sep "uid " $8 ", socket inode " $10
            sep = "; "
        }
        END { if (held != "") print held }' "${tables[@]}"
}

# named_https <port> <address>: "<address>:<port>", for DERBYNET_HTTPS_PORT,
# when every socket listening on TCP <port> of this host listens on an IPv4
# address that is neither 0.0.0.0 nor <address>, an IPv4 address: Docker's
# publish on every address fails there, and one on <address> binds.  Such is
# the outbound-proxy some westus2 runners start on 127.0.0.2:443 (#773), so
# image.yml's checks and guide jobs publish Caddy's HTTPS so there (D167).
# Nothing, and a failure, when nothing listens, or a socket listens on
# 0.0.0.0, on <address> or on IPv6, which no runner has shown.  /proc/net/tcp
# writes an IPv4 address as the host's 32-bit word, low byte first here.
named_https() {
    local port="$1" address="$2" tables
    [[ $address =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)\.([0-9]+)$ ]] || return 1
    read -r -a tables <<<"$(tcp_tables)"
    awk -v port="$(printf '%04X' "$port")" -v own="$(printf '%02X%02X%02X%02X' \
            "${BASH_REMATCH[4]}" "${BASH_REMATCH[3]}" "${BASH_REMATCH[2]}" "${BASH_REMATCH[1]}")" '
        $4 == "0A" && split($2, at, ":") && at[2] == port {
            seen++
            if (length(at[1]) != 8 || at[1] == "00000000" || at[1] == own) clash++
        }
        END { exit !(seen && !clash) }' "${tables[@]}" || return 1
    echo "$address:$port"
}

# runner_fault <port> <holder>: says on stderr that a socket the runner held
# before the job started anything, <holder>, took <port>.
runner_fault() {
    echo "RUNNER FAULT: host port $1 was taken before this job started anything," \
         "by $2. The runner failed, not the PR: rerun the job (#715)." >&2
}
