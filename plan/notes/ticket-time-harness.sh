#! /bin/bash
#
# Times ui/tests/browser/test_harness.py (196 tests, -n auto) on each SIDE
# in turn, ROUNDS times, for the harness gap of #550's report
# (plan/notes/ticket-time-profile.md, section 4), each run through
# plan/notes/ticket-time.sh into server/var/ticket-time/TAG-I-SIDE/.
#
# Usage: DERBYNET_TEST_PREFIX=PREFIX plan/notes/ticket-time-harness.sh ROUNDS TAG SIDE ...
#
#   host-nopyc  the host's uv on server/.venv with PYTHONDONTWRITEBYTECODE=1,
#               as the shell that ran set `h-` exported it
#   host        the host's uv on CPython 3.14 with bytecode written, in
#               server/var/venv314
#   image       the dev image's own Python
#   uvpy        the dev image with uv's CPython 3.14 mounted from UVPY
#               (default ~/.local/share/uv/python/cpython-3.14.10-linux-x86_64-gnu),
#               in server/var/venv-uvpy
#
# The host sides need the host's uv: they measure what the container is
# measured against. Remove server/var/venv314 and server/var/venv-uvpy
# afterwards, since the source scans walk server/var/. It exits 1 when a
# run fails, after the rest have run.

set -e -o pipefail

rounds=$1
tag=$2
shift 2
root=$(cd "$(dirname "$0")/../.." && pwd)
uvpy=${UVPY:-$HOME/.local/share/uv/python/cpython-3.14.10-linux-x86_64-gnu}
tt=$root/plan/notes/ticket-time.sh
harness=(-n auto -m browser ui/tests/browser/test_harness.py -p ticket_timeline --durations=20)
cd "$root/server"

# Each run in the background, so a SIGTERM or SIGINT here reaches it. The
# trap ignores a second one until the run has stopped.
trap 'trap "" TERM INT; kill -TERM $(jobs -p) 2>/dev/null || :; wait; exit 143' TERM
trap 'trap "" TERM INT; kill -TERM $(jobs -p) 2>/dev/null || :; wait; exit 130' INT
failed=0
for i in $(seq "$rounds"); do
  for side in "$@"; do
    out=var/ticket-time/$tag-$i-$side
    case $side in
      host-nopyc)
        run=(env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$root/plan/notes"
          "$tt" "$out" uv run --locked pytest "${harness[@]}") ;;
      host)
        run=(env -u PYTHONDONTWRITEBYTECODE UV_PROJECT_ENVIRONMENT="$root/server/var/venv314"
          PYTHONPATH="$root/plan/notes" "$tt" "$out" uv run --locked --python 3.14 pytest "${harness[@]}") ;;
      image)
        run=("$tt" "$out" tools/dev.sh -e "PYTHONPATH=$root/plan/notes" uv run --locked pytest "${harness[@]}") ;;
      uvpy)
        run=("$tt" "$out" tools/dev.sh -v "$uvpy:/uvpy:ro" -e UV_PYTHON=/uvpy/bin/python3.14
          -e "UV_PROJECT_ENVIRONMENT=$root/server/var/venv-uvpy" -e "PYTHONPATH=$root/plan/notes"
          uv run --locked pytest "${harness[@]}") ;;
      *) echo "no side named '$side'" >&2; exit 2 ;;
    esac
    "${run[@]}" &
    wait "$!" || failed=1
  done
done
exit "$failed"
