# What listens on a port of this host, for checks.sh and guide-commands.sh,
# which source this file.  It runs only the host tools D146 lets checks.sh
# run, and tests/test_docker_checks.py scans it with checks.sh.
#
# A port taken on a CI runner before the job has started anything is the
# runner's fault, not the PR's (#715): image.yml's guide and checks jobs
# failed so on 5 of 25 westus2 runners on 2026-12-08, and on none of 152 in
# other regions.  runner_fault's line is the one plan/bin/ci-failures reads.

# port_holder <port>: each socket listening on TCP <port> of this host, as
# its owner's uid and its inode, from /proc/net/tcp and tcp6; nothing when
# none listens.
port_holder() {
    awk -v port="$(printf ':%04X' "$1")" '
        $4 == "0A" && substr($2, length($2) - 4) == port {
            held = held sep "uid " $8 ", socket inode " $10
            sep = "; "
        }
        END { if (held != "") print held }' /proc/net/tcp /proc/net/tcp6 2>/dev/null
}

# runner_fault <port> <holder>: says on stderr that a socket the runner held
# before the job started anything, <holder>, took <port>.
runner_fault() {
    echo "RUNNER FAULT: host port $1 was taken before this job started anything," \
         "by $2. The runner failed, not the PR: rerun the job (#715)." >&2
}
