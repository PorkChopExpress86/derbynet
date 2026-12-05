#! /bin/bash
#
# Runs one of #550's probes (plan/notes/ticket-time-profile.md), each
# through plan/notes/ticket-time.sh into server/var/ticket-time/p-NAME/, all
# in the dev image. The report gives each probe's numbers; none is a timed
# run of its section 1.
#
# Usage: DERBYNET_TEST_PREFIX=PREFIX plan/notes/ticket-time-probes.sh NAME
#
# A `-fixed` probe runs in a worktree of HEAD at FIXED (default
# ~/.cache/derbynet-ticket-time/fixed), made for the run and removed after
# it, with finish() in tests/test_pytest_under_load.py writing `go` in every
# folder: the one-line patch in the report's section 6. Master holds that
# line since #605: at a HEAD from then on the patch changes nothing, and a
# `-fixed` probe runs the code its `-head` twin runs. A `uvpy` probe and
# `interpreter` mount uv's CPython 3.14 from UVPY (default
# ~/.local/share/uv/python/cpython-3.14.10-linux-x86_64-gnu) and keep its
# venv in server/var/venv-uvpy, which the source scans walk: remove it
# afterwards. It exits with the probe's status.

set -e -o pipefail

name=$1
root=$(cd "$(dirname "$0")/../.." && pwd)
fixed=${FIXED:-$HOME/.cache/derbynet-ticket-time/fixed}
uvpy=${UVPY:-$HOME/.local/share/uv/python/cpython-3.14.10-linux-x86_64-gnu}
tt=$root/plan/notes/ticket-time.sh
out=var/ticket-time/p-$name
plug=(-p ticket_timeline --durations=50)
pp=(-e "PYTHONPATH=$root/plan/notes")
fixed_pp=(-e "PYTHONPATH=$fixed/plan/notes")
on_uvpy=(-v "$uvpy:/uvpy:ro" -e UV_PYTHON=/uvpy/bin/python3.14
  -e "UV_PROJECT_ENVIRONMENT=$root/server/var/venv-uvpy")
nodes=(
  ui/tests/browser/test_replay.py::test_now_racing_lingers_through_a_replay_and_lands_again_after_it
  ui/tests/browser/test_replay.py::test_now_racing_columns_take_the_next_lineup_at_the_first_poll_after_a_replay
  ui/tests/browser/test_replay.py::test_a_poll_reply_that_lands_during_a_replay_is_applied
)
flake=tests/test_parity_django.py::test_where_uv_is_at_hand_it_runs_the_server_right_there

# A `-fixed` probe's worktree: made, patched where HEAD is older than #605,
# and removed when the script exits.
fixed_tree() {
  # One a SIGKILL left behind.
  git -C "$root" worktree remove --force "$fixed" 2>/dev/null || :
  git -C "$root" worktree add -q --detach "$fixed" HEAD
  trap 'git -C "$root" worktree remove --force "$fixed"' EXIT
  sed -i 's/if folder.is_dir() and list(folder.glob("test_\*.py")):/if folder.is_dir():/' \
    "$fixed/server/tests/test_pytest_under_load.py"
  grep -q '^        if folder.is_dir():$' "$fixed/server/tests/test_pytest_under_load.py" ||
    { echo "the finish() patch did not apply" >&2; exit 2; }
}

cd "$root/server"
# Set before any step that starts a process, so a signal during the
# worktree add or the interpreter probe's syncs waits for that step and stops
# the script rather than leaving the step running. The run itself goes in the
# background, so a SIGTERM or SIGINT reaches it at once: bash defers a trapped
# signal while a foreground child runs. The trap ignores a second one until
# the run has stopped.
trap 'trap "" TERM INT; kill -TERM $(jobs -p) 2>/dev/null || :; wait; exit 143' TERM
trap 'trap "" TERM INT; kill -TERM $(jobs -p) 2>/dev/null || :; wait; exit 130' INT
case $name in
  *-fixed|*-fixed-*) fixed_tree; cd "$fixed/server" ;;
esac
case $name in
  sourcechecks) run=("$tt" "$out" tools/dev.sh "${pp[@]}" tools/source-checks.sh "${plug[@]}") ;;
  sourcechecks-xdist) run=("$tt" "$out" tools/dev.sh "${pp[@]}" tools/source-checks.sh -n auto "${plug[@]}") ;;
  sourcechecks-fixed-xdist)
    run=("$tt" "$out" tools/dev.sh "${fixed_pp[@]}" tools/source-checks.sh -n auto "${plug[@]}") ;;
  plantests) run=("$tt" "$out" tools/dev.sh "${pp[@]}" uv run pytest -p no:cacheprovider ../plan/tests "${plug[@]}") ;;
  plantests-xdist)
    run=("$tt" "$out" tools/dev.sh "${pp[@]}" uv run pytest -p no:cacheprovider -n auto ../plan/tests "${plug[@]}") ;;
  sqlite-worksteal) run=("$tt" "$out" tools/dev.sh "${pp[@]}" uv run pytest -n auto --dist worksteal "${plug[@]}") ;;
  pg-worksteal)
    run=("$tt" "$out" tools/dev.sh --pg "${pp[@]}" tools/pytest-postgres.sh -n auto --dist worksteal "${plug[@]}") ;;
  waiter-head)
    run=("$tt" "$out" tools/dev.sh "${pp[@]}" uv run pytest tests/test_pytest_under_load.py -k signal_to_a_waiter_behind "${plug[@]}") ;;
  waiter-fixed)
    run=("$tt" "$out" tools/dev.sh "${fixed_pp[@]}" uv run pytest tests/test_pytest_under_load.py -k signal_to_a_waiter_behind "${plug[@]}") ;;
  underload-head) run=("$tt" "$out" tools/dev.sh "${pp[@]}" uv run pytest tests/test_pytest_under_load.py "${plug[@]}") ;;
  underload-fixed)
    run=("$tt" "$out" tools/dev.sh "${fixed_pp[@]}" uv run pytest tests/test_pytest_under_load.py "${plug[@]}") ;;
  sqlite-fixed) run=("$tt" "$out" tools/dev.sh "${fixed_pp[@]}" uv run pytest -n auto "${plug[@]}") ;;
  sqlite-uvpy) run=("$tt" "$out" tools/dev.sh "${on_uvpy[@]}" "${pp[@]}" uv run --locked pytest -n auto "${plug[@]}") ;;
  browser-n8) run=("$tt" "$out" tools/dev.sh "${pp[@]}" uv run pytest -n 8 -m browser ui "${plug[@]}") ;;
  load8)
    # A load run's script refuses a pipe, so its output goes to a file.
    export DERBYNET_LOAD_RUN_DIR=$PWD/$out/load-run
    run=("$tt" "$out" bash -c 'exec "$@" >"$0" 2>&1' "$out/raw.log"
      tools/dev.sh --lock "${pp[@]}" tools/pytest-under-load.sh -m browser -n 8 --count 25 "${nodes[@]}" "${plug[@]}") ;;
  flake-sqlite) run=("$tt" "$out" tools/dev.sh uv run pytest -n auto --count 200 "$flake") ;;
  flake-pg) run=("$tt" "$out" tools/dev.sh --pg tools/pytest-postgres.sh -n auto --count 200 "$flake") ;;
  interpreter)
    # The image's venv is /home/dev/.cache/venv; each venv's python runs its base
    # interpreter and that interpreter's standard library.
    tools/dev.sh uv sync --locked --quiet </dev/null
    tools/dev.sh "${on_uvpy[@]}" uv sync --locked --quiet </dev/null
    run=("$tt" "$out" tools/dev.sh "${on_uvpy[@]}" python3 -I ../plan/notes/interpreter_probe.py
      /home/dev/.cache/venv/bin/python "$root/server/var/venv-uvpy/bin/python") ;;
  *) echo "no probe named '$name'" >&2; exit 2 ;;
esac

"${run[@]}" &
status=0
wait "$!" || status=$?
if [[ $name == *-fixed* ]]; then
  mkdir -p "$root/server/var/ticket-time"
  cp -r "$out" "$root/server/$out"
fi
exit "$status"
