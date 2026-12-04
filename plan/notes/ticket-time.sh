#! /bin/bash
#
# Times one run of a hand-off for #550's report
# (plan/notes/ticket-time-profile.md): its wall-clock, the load average
# every 10 s as `plan/bin/ci-load sample` writes it (`HH:MM:SS` UTC and
# /proc/loadavg), and each output line with the seconds since the start.
#
# Usage: plan/notes/ticket-time.sh OUT COMMAND [ARGUMENT ...]
#
# OUT is a new folder under server/var/, which git ignores and the dev image
# sees at its host path; its parents are made when missing. It gets run.log,
# load.log, timeline/ (exported as DERBYNET_TIMELINE_DIR, which dev.sh passes
# on, for ticket_timeline.py) and result, which holds the head, the exit
# status, the wall-clock seconds and the 1-minute load average's first
# sample, lower median and maximum over the run. COMMAND reads no stdin.
# It exits with COMMAND's status.
#
# The sampler and COMMAND run in the background in the script's own process
# group, so a kill of the caller's group takes them too, and the script waits
# on them: bash runs a trap only once a foreground child ends, but a `wait`
# returns at the signal. On a SIGTERM or SIGINT it ignores both from then on,
# sends a SIGTERM to every process below it and waits for its children. The
# loop that stamps the output ignores both, so it keeps what COMMAND prints
# while it stops.
# A process below it that ignores SIGTERM and keeps the output open keeps
# it waiting with no time limit; a SIGKILL to the group ends the run then.

set -e -o pipefail

out=$1
shift
mkdir -p "$(dirname "$out")"
mkdir "$out"
mkdir "$out/timeline"
export DERBYNET_TIMELINE_DIR
DERBYNET_TIMELINE_DIR=$(cd "$out/timeline" && pwd)

since() {
  awk -v now="$EPOCHREALTIME" -v start="$1" 'BEGIN { printf "%8.1f", now - start }'
}

# Each process below PID, from /proc's parent links; one forked meanwhile
# can be missed.
below() {
  local child
  for child in $(pgrep -P "$1"); do
    echo "$child"
    below "$child"
  done
}

stop() {
  trap '' TERM INT
  kill -TERM $(below $$) 2>/dev/null || :
  wait
}
trap stop EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

# `read -t` on a pipe nobody writes is a sleep with no child to outlive it.
(
  exec {never}<> <(:)
  while :; do
    echo "$(date -u +%T) $(</proc/loadavg)"
    read -r -t 10 -u "$never" || :
  done
) >"$out/load.log" 2>/dev/null &

start=$EPOCHREALTIME
"$@" </dev/null 2>&1 | {
  trap '' TERM INT
  while IFS= read -r line; do
    printf '%s %s\n' "$(since "$start")" "$line"
  done
} >"$out/run.log" &
status=0
wait "$!" || status=$?
wall=$(since "$start")
wall=${wall##* }

{
  echo "head $(git rev-parse HEAD)"
  echo "status $status"
  echo "wall $wall"
  echo "load $(awk 'NR == 1 {print $2}' "$out/load.log") $(awk '{print $2}' "$out/load.log" |
    sort -n | awk '{v[NR]=$1} END {print v[int((NR+1)/2)], v[NR]}')"
} >"$out/result"
cat "$out/result"
exit "$status"
