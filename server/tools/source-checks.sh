#! /bin/bash
#
# Runs the tests that read only the source, not a database or a page: the PHP
# cites and claims, the QUIRK_DECISIONS records, copied helpers, the rules in
# services, read-then-act views, browser tab closes, one-shot box reads (#237
# retro), empty 200s a browser test
# answers (#224 retro), one reader of legacy ids in transfer (#231
# retro), the registry, tests that
# flush the seeded rows, frozen exception classes, and the parity gate's
# entries for the suites server.yml runs, fixtures only xdist provides (#220
# retro), a test that starts Playwright in the pytest process (#239 retro),
# prose that calls a clamped font by its viewport term (#283 retro),
# the first entry of a folder listing taken as it comes (#312 retro),
# the role page lists of testing/test-permissions.sh against the page gates
# (#319 retro), a fake clock paused at its install time and a browser test
# that takes no fixture (#317 retro), a browser test that skips on its size
# in its body (#366), a shell function that records state
# called in a subshell (#59 retro), a Docker listing whose failure a
# subshell loses (#833 retro), a set -e script that captures a
# `curl -s` reply with no -S or || handler (#537 retro), a script that makes
# a repository under a hook's GIT_DIR (#822), a guide's command with no row in
# docs/guide-commands.tsv (#414), a number a tool script reads with no
# check that it is one (#417 retro), a plan tool that credits a ruling to
# the lead and a docstring after a function's first statement (#470 retro),
# the heat chart's rows, each with its case (0.3 s; #515's first hand-off
# ran --quick, and its new row's missing case failed that run: #515 retro),
# and plan/tests, the plan tools' tests
# that plan-checks.yml runs (#218 retro).  #238 found eleven guards left out
# (the browser fixture order among them, which only the full suite caught);
# tests/test_source_checks.py now fails a test module that imports `ast` or
# walks a tree with `rglob` and is neither listed here nor exempted.  They
# took 16 min at a load average of 34 (#311's pr-merge run), and
# .githooks/pre-push runs them.  #48 found five of them failing
# one full-suite round at a time (#48 retro); run this after each batch of
# edits.
#
# Usage: server/tools/source-checks.sh [--quick] [pytest argument ...]
#
# --quick leaves out plan/tests and tests/test_pytest_under_load.py, the two
# slowest parts, and runs the rest on xdist: run it before each push.  Of
# plan/tests it keeps test_doc_commands.py, which reads the Markdown files,
# the docstrings of server/tools/ and the files that name the host's python3
# in 0.2 to 0.4 s at a load average of 14 (#580): #555's prose "through
# `uv run --with`" failed it only in the hook's whole run, at the push (#555
# retro), and test_stub_loops.py, which reads every test's stand-in scripts
# in about 2 s: #561's unbounded stand-in loop passed --quick and failed the
# push hook (#561 retro).  #373's
# push ran the whole script in the hook, which found a made-up path in a
# test string that read as a cite (test_php_cite_lines.py) after about 15
# min, and the fix needed a second push (#373 retro).  It refuses a tree
# with untracked files, which the checks that read `git ls-files` skip
# (#414 retro): git add new files first.

set -e -o pipefail

# Under `timeout`, tests/test_pytest_under_load.py's runs of that script see
# the timeout above them, are refused, and fail: #282 lost a round to it.
# These refuse it too; they took 16 min at a load average of 34 (#311).
# In the image, as the pre-push hook runs them, the host's timeout is no
# parent, and tools/dev.sh says it in DEV_HOST_TIMEOUT: #665's `timeout ...
# git push` ran the whole script and failed 102 of those tests (#665 retro).
if [ -n "${DEV_HOST_TIMEOUT:-}" ]; then
  echo "source-checks.sh: it runs under timeout (DEV_HOST_TIMEOUT), which" \
       "tests/test_pytest_under_load.py's tests would take for their own:" \
       "run it, or the git push that runs it, with no timeout." >&2
  exit 2
fi
pid=$PPID
while [ "${pid:-0}" -gt 1 ]; do
  if [ "$(ps -o comm= -p "$pid" || true)" = timeout ]; then
    echo "source-checks.sh: it runs under timeout, which" \
         "tests/test_pytest_under_load.py's tests would take for their own." \
         "It took 16 min at a load average of 34 (#311): run it with no timeout." >&2
    exit 2
  fi
  pid=$(ps -o ppid= -p "$pid" | tr -d ' ') || pid=1
done

quick=()
if [ "${1:-}" = --quick ]; then
  shift
  quick=(--deselect tests/test_pytest_under_load.py)
  # Several checks read the tracked files alone (`git ls-files`, as in
  # tests/test_pipefail_pipes.py), and a push checks the commit: #414's
  # --quick passed with a new script untracked, and the hook's run refused
  # three of its pipes 19 min later (#414 retro).  Outside a work tree (the
  # tests' copies of this script) there is nothing to list.
  if top="$(git -C "$(dirname "$0")" rev-parse --show-toplevel 2>/dev/null)"; then
    untracked="$(git -C "$top" -c core.quotePath=false ls-files --others --exclude-standard)"
    if [ -n "$untracked" ]; then
      echo "source-checks.sh --quick: these files are untracked, and the" \
           "checks that read tracked files skip them; git add each one" \
           "(or remove it) and run again (#414 retro):" >&2
      sed 's/^/  /' <<<"$untracked" >&2
      exit 2
    fi
  fi
  echo "source-checks.sh --quick: skips plan/tests (but test_doc_commands.py and" \
       "test_stub_loops.py) and" \
       "tests/test_pytest_under_load.py; the pre-push hook runs the whole" \
       "script, so a green --quick run is not a green push." >&2
fi

cd "$(dirname "$0")/.."
# One file of plan/tests, in a unittest run of its own: its count and its
# slowest test on one line, or all it printed when it fails.  The slowest
# file sets how long plan/tests take: one test held most of
# test_pr_evidence.py's time for five days, and each push log named the file
# alone (#833 retro).  Bash writes its stdout a line at a time, and the files
# share one pipe, so each prints under a lock on plan/tests: a passing file's
# count landed inside a failing file's block (#774).
plan_test() {
  local out slowest status=0
  if out="$(python3 -I -m unittest discover -s ../plan/tests -p "$1" --durations 1 2>&1 </dev/null)"; then
    slowest="$(sed -n 's/^\([0-9.]*s\) .*(\(.*\))$/, slowest \1 \2/p' <<<"$out" | tail -n 1)"
    out="plan/tests/$1: $(grep '^Ran ' <<<"$out")$slowest"
  else
    out="plan/tests/$1 failed:"$'\n'"$out"
    status=1
  fi
  { flock 9; printf '%s\n' "$out"; } 9<../plan/tests
  return "$status"
}
export -f plan_test

# plan/tests, a file to a core, as `unittest discover` finds them: a name
# once, since it runs every file of that name. Bash may ignore SIGINT in the
# process substitution these run in, and a plan test's Ctrl-C trap needs it:
# the runner's bash 5.2.21 did, in PR #647's CI.
plan_tests() {
  find ../plan/tests -name 'test*.py' -printf '%f\n' | sort -u |
    env --default-signal=INT xargs -d '\n' -n 1 -P "$(nproc)" \
      bash -c 'plan_test "$0"' || return 1
}

# plan/bin reads the parity gate and the workflows; #222 broke a plan test.
# Both halves run whatever the other says, plan/tests beside the pytest half
# (#609), and the script exits with the pytest half's failure, or else
# plan/tests': #312 stopped at a failing plan test and needed a second
# scratch merge to learn the pytest half passed (#312 retro).
status=0
plan_pid=
if [ "${#quick[@]}" -eq 0 ]; then
  # What they print waits in the pipe, so it follows the pytest half's.
  exec 3< <(plan_tests 2>&1)
  plan_pid=$!
else
  # A copy of this script with no such test (the hook's tests') runs none.
  for source_test in test_doc_commands.py test_stub_loops.py; do
    if [ -f "../plan/tests/$source_test" ]; then
      python3 -I -m unittest discover -s ../plan/tests -p "$source_test" </dev/null ||
        status=$?
    fi
  done
fi
env -u DATABASE_URL uv run --locked pytest -q -p no:cacheprovider -n auto "${quick[@]}" \
  tests/test_php_claims.py \
  tests/test_php_cite_lines.py \
  tests/test_clamp_claims.py \
  tests/test_get_only_branches.py \
  tests/test_deviations.py \
  tests/test_dev_image_ships.py \
  tests/test_parity_gate_ci.py \
  tests/test_pytest_under_load.py \
  tests/test_plan_tests_count.py \
  tests/test_network_changed.py \
  tests/test_no_xdist_fixtures.py \
  tests/test_playwright_in_process.py \
  tests/test_transactional_tests.py \
  tests/test_docker_checks.py \
  tests/test_guide_commands.py \
  tests/test_workflow_contexts.py \
  tests/test_readme_compose.py \
  tests/test_media_pins.py \
  tests/test_pipefail_pipes.py \
  tests/test_subshell_state.py \
  tests/test_silent_curl.py \
  tests/test_git_environment.py \
  tests/test_arithmetic_operands.py \
  tests/test_lead_rulings.py \
  tests/test_docstring_position.py \
  tests/test_x264_frame_cap.py \
  tests/test_listing_order.py \
  tests/test_tuple_asserts.py \
  tests/test_plan_source_checks.py \
  tests/test_role_pages_fixture.py \
  transfer/tests/test_id_readers.py \
  ui/tests/test_no_copied_helpers.py \
  ui/tests/test_rules_in_services.py \
  ui/tests/test_read_then_act.py \
  ui/tests/test_browser_tab_close.py \
  ui/tests/test_browser_one_shot_reads.py \
  ui/tests/test_browser_stop_sending.py \
  ui/tests/test_browser_empty_fulfill.py \
  ui/tests/test_browser_promise_waits.py \
  ui/tests/test_browser_missing_allowance.py \
  ui/tests/test_browser_clock_pause.py \
  ui/tests/test_browser_size_skips.py \
  ui/tests/test_browser_source_only.py \
  ui/tests/test_browser_cut_timers.py \
  ui/tests/test_php_libraries.py \
  legacy_api/tests/test_registry.py \
  core/tests/test_read_only_guard.py \
  core/tests/test_exception_classes.py \
  tests/test_source_checks.py \
  tests/test_management_commands.py \
  tests/test_golden_marker.py \
  ui/tests/test_browser_fixture_order.py \
  ui/tests/test_photo_urls.py \
  ui/tests/test_phone_grids.py \
  ui/tests/test_race_day_screens.py \
  ui/tests/test_relative_urls.py \
  ui/tests/test_vendored.py \
  ui/tests/test_settings_bounds.py \
  ui/tests/test_htmx.py::test_no_reply_replaces_an_element_a_trigger_listens_to \
  ui/tests/test_htmx.py::test_no_control_queues_behind_a_poll \
  tests/test_operand_mutants.py::test_every_awk_of_the_repos_scripts_is_read_or_named \
  media/tests/test_repository_paths.py \
  racing/engine/tests/test_no_django.py \
  racing/engine/tests/test_heat_state.py \
  legacy_api/tests/test_testing_scripts.py \
  "$@" || status=$?
if [ -n "$plan_pid" ]; then
  cat <&3 >&2
  wait "$plan_pid" || [ "$status" -ne 0 ] || status=1
fi
exit "$status"
