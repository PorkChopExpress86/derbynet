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

# port_holder <port>: each socket listening on TCP <port> of this host, as
# its owner's uid and its inode, from /proc/net/tcp and tcp6; nothing when
# none listens.  A host booted with ipv6.disable=1 has no tcp6, and awk
# exits 2 on a file it cannot open.
port_holder() {
    local tables=() table
    for table in /proc/net/tcp /proc/net/tcp6; do
        [ ! -e "$table" ] || tables+=("$table")
    done
    awk -v port="$(printf ':%04X' "$1")" '
        $4 == "0A" && substr($2, length($2) - 4) == port {
            held = held sep "uid " $8 ", socket inode " $10
            sep = "; "
        }
        END { if (held != "") print held }' "${tables[@]}"
}

# runner_fault <port> <holder>: says on stderr that a socket the runner held
# before the job started anything, <holder>, took <port>.
runner_fault() {
    echo "RUNNER FAULT: host port $1 was taken before this job started anything," \
         "by $2. The runner failed, not the PR: rerun the job (#715)." >&2
}
