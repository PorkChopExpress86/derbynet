# What listens on a port of this host, for checks.sh and guide-commands.sh,
# which source this file.  It runs only host tools checks.sh may run, which
# tests/test_docker_checks.py checks with checks.sh: its HOST_BASELINE, whose
# awk reaches past D146's list pending the owner's confirmation (#579).
#
# A port taken on a CI runner before the job has started anything is the
# runner's fault, not the PR's (#715): image.yml's guide and checks jobs
# failed so on some westus2 runners, and each job rerun on another runner
# passed.  The one exception is named_https's case below, where those jobs
# publish Caddy's HTTPS on a named address instead (D167).
# runner_fault's line is the one plan/bin/ci-failures reads.

# tcp_tables: the tables of this host's TCP sockets, /proc/net/tcp and tcp6,
# on one line, or the files HOST_TCP_TABLES names, for a test that the CI
# runner's own sockets must not reach; its paths hold no spaces, since the
# list splits on them.  A host booted with ipv6.disable=1 has no tcp6, and awk
# exits 2 on a file it cannot open.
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

# named_https <port> <address>: for <address>, an IPv4 address, prints
# "<address>:<port>", the DERBYNET_HTTPS_PORT that publishes Caddy's HTTPS
# there, when at least one socket listens on TCP <port> of this host and
# each one listens on an IPv4 address other than 0.0.0.0 and <address>.
# Docker's publish on every address fails then, and its publish on
# <address> binds.  A westus2 runner's outbound-proxy on 127.0.0.2:443 is
# that case (#773), and image.yml's checks and guide jobs publish there
# (D167).  It prints nothing and fails when no socket listens on <port>, or
# one listens on 0.0.0.0, on <address> or on an IPv6 address.  /proc/net/tcp
# writes an IPv4 address as the host's 32-bit word, low byte first here.
# The hex words and ports compare as strings: as numbers, 0E00 and 0E01 both
# read as 0.
named_https() {
    local port="$1" address="$2" tables
    [[ $address =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)\.([0-9]+)$ ]] || return 1
    read -r -a tables <<<"$(tcp_tables)"
    awk -v port="$(printf '%04X' "$port")" -v own="$(printf '%02X%02X%02X%02X' \
            "${BASH_REMATCH[4]}" "${BASH_REMATCH[3]}" "${BASH_REMATCH[2]}" "${BASH_REMATCH[1]}")" '
        $4 == "0A" && split($2, at, ":") && at[2] "" == port {
            seen++
            if (length(at[1]) != 8 || at[1] == "00000000" || at[1] "" == own) clash++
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
