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
# sees at its host path. It gets run.log, load.log, timeline/ (exported as
# DERBYNET_TIMELINE_DIR, which dev.sh passes on, for ticket_timeline.py) and
# result, which holds the head, the exit status, the wall-clock seconds and
# the 1-minute load average's minimum, median and maximum over the run.
# COMMAND reads no stdin. It exits with COMMAND's status.

set -e -o pipefail

out=$1
shift
mkdir "$out"
mkdir "$out/timeline"
export DERBYNET_TIMELINE_DIR
DERBYNET_TIMELINE_DIR=$(cd "$out/timeline" && pwd)

while :; do
  echo "$(date -u +%T) $(</proc/loadavg)"
  sleep 10
done >"$out/load.log" 2>/dev/null &
sampler=$!
trap 'kill "$sampler"' EXIT

since() {
  awk -v now="$EPOCHREALTIME" -v start="$1" 'BEGIN { printf "%8.1f", now - start }'
}
start=$EPOCHREALTIME
status=0
"$@" </dev/null 2>&1 | while IFS= read -r line; do
  printf '%s %s\n' "$(since "$start")" "$line"
done >"$out/run.log" || status=${PIPESTATUS[0]}
wall=$(since "$start")
wall=${wall##* }

{
  echo "head $(git rev-parse HEAD)"
  echo "status $status"
  echo "wall $wall"
  echo "load $(awk '{print $2}' "$out/load.log" | sort -n |
    awk '{v[NR]=$1} END {print v[1], v[int((NR+1)/2)], v[NR]}')"
} >"$out/result"
cat "$out/result"
exit "$status"
