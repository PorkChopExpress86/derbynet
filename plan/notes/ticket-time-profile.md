# Where a ticket's local test time goes (#550, 2026-12-03)

Each run a ticket's hand-off can make, timed at least three times at one head on this machine, with what limits it and the cuts worth making. Nothing here changes a run. Each cut is a follow-up ticket, and each keeps every run D85 names unless it says which owner question it needs (section 5).

**Head.** Every timed run, probe and harness set read `53b5222b` (this branch's second commit, which changes only `plan/`), but for harness set `v-` at `100a131b` and the `interpreter` probe at `fe8bb5c8`, later commits that change only `plan/notes/` and `plan/tests/`. Later commits on the branch add this report and `ticket-time-runs.tsv`.

**Machine.** Intel i7-10700, 8 cores and 16 threads, 31 GB. Other sessions and other projects' containers share it. `-n auto` gave 16 workers in every run that used it.

**Method.**
- `plan/notes/ticket-time.sh` runs one command and keeps its wall-clock, its exit status, each output line stamped with the seconds since the start, and the load average every 10 s in `plan/bin/ci-load sample`'s format.
- `plan/notes/ticket_timeline.py`, loaded as a pytest plugin, writes each test's start, end, xdist worker and setup, call and teardown times, and each process's configure, collection and finish. As a script it sums a run: the time before the first test, the tail from the first worker running out to the last, and the share of worker time spent in tests.
- Every run but the pre-push hook also ran with `--durations=50`. The hook's pytest half cannot take the plugin, so a separate profiling run of `source-checks.sh` gave its per-test times (section 3.1).
- Four rounds, each in the order hook, SQLite, browser, Postgres, then the two load runs, one run at a time. Round 4 left out the load runs, whose spread was already under 1%.
- The 1-minute load average includes the run's own processes, so a 16-worker run drives it to about 15 to 25 by itself. `load start` is the sample at the run's start.
- `ticket-time-runs.tsv` holds one row per run: the timed runs (`r<round>-<run>`), the probes (`p-...`, not reported as run times), the harness runs (`h-`, `p-<n>-`, `u-`, `v-`) and their warm-ups. The raw logs and timelines stayed on the measuring machine; section 6 gives the commands that make them again.

**Where a round crossed another session's run.** From the lead's logs:
- `plan/bin/pr-merge 602` ran `source-checks.sh` from about 16:32 to 16:46 UTC, over the first 7 min of r1-hook.
- The #581 retro's push ran the pre-push hook from about 16:56 to 17:13 UTC, over the end of r1-sqlite, all of r1-browser and the start of r1-pg.
- From 22:00 UTC the load average stood at 14 to 30 from other sessions' work, over the harness runs (section 4), which were interleaved for that reason.
- r1-sqlite is the slowest SQLite run (666 s against 568 to 590 s for the others), so the table gives each run's median and range over all rounds, and the text says where round 1 moves it.

## 1. The table

Wall-clock seconds from the command's start to its exit, `dev.sh`'s container start included. All exits 0 except r4-pg (one flake, section 3.4).

| Run | Runs | Median s | Range s | Load start / median / max (range over runs) | Limiter |
|---|---|---|---|---|---|
| Pre-push hook, first push of a branch that changes `plan/` | 4 | 911 | 886 to 947 | 2.4 to 10.1 / 1.4 to 3.7 / 8.6 to 10.7 | `tests/test_pytest_under_load.py` on one core (617 s of 664 s of test time in the pytest half of the probe `p-sourcechecks`, section 3.1); plan/tests on one core, 182 to 188 s |
| Full SQLite, `pytest -n auto` | 4 | 580 | 568 to 666 | 1.6 to 5.7 / 4.9 to 6.8 / 17.8 to 22.4 | one worker's tail of `tests/test_pytest_under_load.py`, 417 to 499 s after the first worker ran out; median worker end 153 to 181 s |
| Full Postgres, `pytest-postgres.sh -n auto` | 4 | 705 | 668 to 720 | 6.8 to 12.4 / 3.9 to 7.1 / 21.9 to 25.3 | the same tail, 453 to 518 s; median worker end 197 to 221 s |
| Browser suite, `pytest -n auto -m browser ui` | 4 | 188 | 176 to 195 | 1.8 to 3.5 / 13.5 to 16.0 / 15.3 to 22.7 | the 16 workers, each test mostly waiting on its page, with 23% CPU contention (section 3.3); a 32 s test that starts late adds a 33 to 51 s tail |
| Load run, SQLite, 25 repeats of three `test_replay.py` tests, `-n 4` | 3 | 358 | 355 to 358 | 2.3 to 3.2 / 10.7 to 11.3 / 11.9 to 13.0 | 4 workers, each busy 100% of the run on tests that wait on the page's own timers |
| Load run, Postgres, the same | 3 | 372 | 372 to 373 | 10.1 to 11.9 / 11.4 to 12.7 / 13.2 to 15.3 | the same |

Without round 1, the SQLite median is 571 s (568 to 590) and the Postgres median 702 s (668 to 720).

A hand-off makes only some of these. D85 has it run the affected tests, their repeats under load, `source-checks.sh` and ruff, and Postgres when the diff touches database code; CI runs the full suites. The full suites are what a hand-off pays when it runs the whole suite, and what a reviewer pays to confirm a finding in one.

## 2. What none of these is

Checked for each run, so the times are test time:
- **Errors.** Every timed run passed but r4-pg's one flake (section 3.4). Each load run passed 100 of 100.
- **Start-up.** `dev.sh` and `uv run` come before pytest's configure: wall minus the plugin's span is 3.3 to 3.9 s on the full SQLite runs, 5.2 to 5.6 s on Postgres (its container's start included), and 2.3 to 2.5 s on the browser suite. The venv volume was synced before the first timed run, so no run includes `uv sync`, and the image was built, so none includes a build. The browser cache and the Tailwind CLI are in the image.
- **Waiting for the load lock.** The load runs' logs show no wait in the line: pytest's configure came 2.4 to 4.4 s after the start.
- **Collection.** Each full suite spends 17 to 20 s before its first test (29 s in r1-sqlite), all 16 workers collecting the 10,728 tests at once; the browser suite 7.7 to 8.5 s, the load runs 2.3 to 2.9 s.

## 3. Each run's limiter

### 3.1 Pre-push hook

Phases from the stamped log, seconds, rounds 1 to 4:

| Phase | r1 | r2 | r3 | r4 |
|---|---|---|---|---|
| commit-closes, check-paths, ruff, generator, migration and golden checks | 7 | 7 | 7 | 7 |
| `source-checks.sh --quick` (2115 tests, xdist) | 23 | 24 | 24 | 23 |
| plan/tests, unittest, one core (960 tests) | 188 | 182 | 186 | 187 |
| pytest half, one core (2311 tests) | 694 | 733 | 669 | 691 |

- The profiling run `p-sourcechecks` (854 s, the pytest half 666 s) gave 617 s of the 664 s of test time to `tests/test_pytest_under_load.py`. The next file took 7 s.
- Six cases of `test_a_signal_to_a_waiter_behind_another_takes_it_out_of_the_line` take 62 s each. `finish()` in that file writes `go` only in a folder that holds a `test_*.py`, and the hand-off `hold()` starts runs `HAND_OFF`, which waits up to 600 x 0.1 s for `go` in its own folder. Run alone, the six took 374.5 s (`p-waiter-head`); with `finish()` writing `go` in every folder, in a scratch copy, 7.3 s (`p-waiter-fixed`). The whole file took 617.8 s and then 248.9 s, 196 of 196 passing both ways.
- plan/tests: the slowest files are `test_pre_push.py` (54 s), `test_affected_tests.py` (43 s) and `test_pr_merge.py` (37 s) of 187 s, all on one core. Under pytest with `-n auto` the same tests took 32 s (`p-plantests-xdist`), with two collection errors only pytest hits (it takes the helpers `testing_targets` and `tests_that_call` for tests).
- With `-n auto` passed to the script's pytest half, the pytest half took 288 s (`p-sourcechecks-xdist`), its tail one worker running the waiter cases; with the `finish()` fix as well, 98 s (`p-sourcechecks-fixed-xdist`).

### 3.2 Full suites, SQLite and Postgres

- Worker time in tests is 32 to 39% of 16 workers over the run. The median worker ends 153 to 181 s into the tests on SQLite and 197 to 221 s on Postgres; the run ends 545 to 630 s and 642 to 693 s in.
- In all eight runs the last worker was running `tests/test_pytest_under_load.py`, and the second-to-last worker had run out 230 to 380 s earlier. That file takes 643 to 763 s of worker time a run, spread over three or four workers, its six 62 s cases among it.
- With the `finish()` fix, in the scratch copy, one full SQLite run took 329 s (`p-sqlite-fixed`); its workers ran out between 133 and 293 s, the last still on that file for its last 94 s. xdist's `--dist load` hands that file's tests out late and together.
- One run each with `--dist worksteal` and no fix took 341 s on SQLite and 391 s on Postgres, but failed tests that pass in the usual order: 14 failures and 13 errors on SQLite, 8 errors on Postgres, in `ui/tests/test_query_growth.py`, `ui/tests/test_replay_pages.py`, `ui/tests/test_results_pages.py` and `ui/tests/test_poll_signatures.py` (`p-sqlite-worksteal`, `p-pg-worksteal`). Those tests depend on what runs before them on their worker.
- The longest single tests: `tests/test_operand_mutants.py::test_each_mutant_listed_over_the_repos_scripts_parses` (62 to 83 s) and the setup of `tests/test_transcript_diff_live.py::test_two_runs_with_shifted_ids_match` (57 to 75 s). Neither ends a run.

### 3.3 Browser suite

- 971 tests, worker time in tests 80 to 88%. The first worker runs out 130 to 137 s in, the median 142 to 149 s. `ui/tests/test_kiosk_screens_tool.py::test_overlapping_text_and_text_cut_with_an_ellipsis_fail_their_pages` (32 s) starts 129 to 151 s in and ends within 4 s of the run's last test in each round.
- The load average sits at 13 to 16 through the run. With 8 workers (`p-browser-n8`, one run) the suite took 296 s, and its 971 tests 1890 s of worker time against 2323 s with 16 workers in r3. So with 16 workers each test runs about 23% slower from sharing the CPU, and the suite still ends 1.6 times sooner: the run is bound by the number of workers, each test mostly waiting on its page, with the CPU close to its limit at 16.

### 3.4 Load runs

- 100 runs: the first test at two sizes, 25 times each, and the other two at one size. Each call took the same time under load as in the browser suite with no load: 18.1 to 18.9 s, 13.1 to 13.5 s and 4.7 to 5.1 s against 18.3 to 19.1 s, 13.0 to 14.1 s and 4.5 to 5.1 s. So the tests wait on the page's timers, not on the CPU, and 100 runs of those lengths over 4 workers come to about 340 s, which is what each run took after its 3 s start.
- One run with `-n 8` took 195 s, 100 of 100 passing (`p-load8`).
- r4-pg failed `tests/test_parity_django.py::test_where_uv_is_at_hand_it_runs_the_server_right_there` once. With `--count 200 -n auto` it failed 19 of 200 on SQLite and 16 of 200 on Postgres (`p-flake-sqlite`, `p-flake-pg`). #606 gives the cause.

## 4. The container's harness gap

The prototype at 41e3b629 measured `ui/tests/browser/test_harness.py` at 16.4 to 17.0 s on the host and 20.1 to 20.3 s in its image. With #549's dev image, four sets of interleaved runs (196 tests, `-n auto`, each run's wall-clock as `ticket-time-runs.tsv` gives it, median and range): five pairs each at `53b5222b`, and six for `v-` at `100a131b`, which changes only `plan/`:

| Set | Host | Container | Load average |
|---|---|---|---|
| `h-`: host venv with no bytecode written, on CPython 3.15.2 | 28.4 s (28.2 to 29.0) | 25.0 s (24.6 to 25.2) | 17 to 26 |
| `p-<n>-`: host venv on CPython 3.14.10 with bytecode written | 20.9 s (20.6 to 21.7) | 24.7 s (24.4 to 25.1) | 16 to 33 |
| `u-`: the container with uv's CPython 3.14.10 mounted, against the image's | 21.8 s (21.4 to 22.0) | 25.1 s (24.7 to 25.3) | 13 to 28 |
| `v-`: the host as in `p-`, against the container with uv's CPython as in `u-` | 21.2 s (20.8 to 21.3) | 21.5 s (21.2 to 22.0) | 13 to 26 |

- **The first set is not the gap.** This shell exports `PYTHONDONTWRITEBYTECODE=1`, and `uv` picked CPython 3.15.2 for the host venv. So the host compiled every module of its venv in each of its 17 processes: with bytecode written and Python 3.14, the same host took 20.9 s against 28.4 s, and the second set gives the gap the prototype saw: 3.8 s.
- **Where the 3.8 s goes,** from the timelines' medians (host against container): the start, wall minus the plugin's span (uv's on the host, dev.sh's and uv's in the container), 0.9 s against 2.4 s (1.5 s); the workers' configure from 0.84 to 2.37 s after the controller's against 1.51 to 4.03 s, and the first test at 2.8 s against 4.2 s (1.4 s); the first test's setup on each worker 6.0 s against 6.8 s, which shows in the tests' span 16.2 s against 17.0 s (0.8 s). These sum to 3.7 s.
- **`dev.sh`'s share,** from set `v-`, which alternates the host with the container on uv's CPython: the container is 0.35 s slower by median, and slower in each of the six pairs, by 0.2 to 0.8 s. Its start is 2.0 s against the host's 0.9 s (1.9 to 2.0 s against 0.8 to 1.1 s), so `dev.sh`'s start costs 1.1 s, and the container gets 0.65 s of it back in a shorter tests' span (15.7 s against 16.35 s), which this report does not explain. Of set `p-`'s 1.5 s start gap, then, about 1.1 s is `dev.sh` and the rest the image's interpreter: in set `u-` the start took 2.3 s on the image's Python against 1.8 s on uv's.
- **The image's interpreter is the rest.** `interpreter_probe.py` (probe `interpreter`, at `fe8bb5c8`, three rounds, both interpreters in one container through their venvs), the image's `/usr/local/bin/python3.14` against uv's CPython 3.14.10: a 5 million step loop took 0.147 to 0.159 s against 0.087 to 0.097 s; importing nine standard library modules 0.165 to 0.186 s against 0.043 to 0.048 s; 16 interpreters importing pytest, xdist, pytest-django, pytest-playwright, Playwright and Django at once 0.90 to 0.95 s against 0.49 to 0.53 s. The loop imports nothing, so the image's build also runs bytecode about 1.6 times slower. The image's `/usr/local/lib/python3.14` holds 1059 `.py` files, site-packages included, 655 of them the standard library alone, and 87 `.pyc` files, in a folder its user cannot write, so every process compiles the rest of what it imports again. uv's holds 259 `.pyc` beside the same 655 standard library `.py` files. With uv's CPython in the container (set `u-`), the harness took 21.8 s against 25.1 s on the image's.
- **Ruled out:** the venv's bytecode in the container (the venv's `.pyc` files exist and are written), the number of workers (16 on both), and, from the prototype, `--ipc=host` and process spawn cost.
- **What it costs the suites:** one full SQLite run on uv's CPython in the container spent 2514 s of worker time in tests outside `tests/test_pytest_under_load.py`, against 2506 to 2590 s on the image's, so the full suites gain only their start-up (`p-sqlite-uvpy`, whose three failures are source scans that walked the probe's venv under `server/var/`).

## 5. Cuts

Each is a follow-up ticket. D85's runs are the affected tests, the repeats under load, `source-checks.sh` and ruff, Postgres for database code, and CI's full suites; D97 and D101 set the load counts.

| Cut | Saves (measured) | D85's runs | Follow-up |
|---|---|---|---|
| `finish()` releases every hand-off in `tests/test_pytest_under_load.py` | about 370 s of the hook; 250 to 370 s of each full run (329 s against 580 s on SQLite, one run) | all kept; no assertion changes | #605 |
| `source-checks.sh`'s whole run puts its pytest half on xdist and plan/tests on every core or beside it | alone, about 560 s of the hook (530 to 600 s over the four hooks: pytest half 288 s against 669 to 733 s, plan/tests 32 s against 182 to 188 s); with the `finish()` fix also in, the two cuts together about 750 s (pytest half 98 s) | all kept; the hook's run still counts for D112 and D129 | #609 |
| The full suites take `--dist worksteal`, after the tests that depend on their order are fixed | about 100 s of each full run after the first cut (the workers ran out from 133 to 293 s); 240 s on SQLite and 310 s on Postgres before it, from one run each | all kept | #610 |
| The repeats under load run with `-n 8` | about 160 s of each load run (195 s against 358 s, one run) | counts kept; **owner question**: twice the browsers beside the busy loops is more load per test, and may change which flakes the repeats find | #608 |
| The dev image's Python imports its standard library from bytecode, or the image uses uv's CPython | about 3 s of each pytest run in the image (21.8 s against 25.1 s on the harness) | all kept | #607 |

#606 is the flake of section 3.4, a defect rather than a cut. With the first two cuts, the hook's run comes to about 7 + 24 + 32 + 98 s, under 3 min where it took 15 min; with the first, a full suite to about 330 s on SQLite.

Not proposed: collection (17 to 20 s of each full run, all workers at once), the two 60 to 80 s single tests (neither ends a run), and the browser suite's last 32 s test (33 to 51 s of tail, a scheduling order xdist decides).

## 6. Reproducing the numbers

From `server/` in a clone, with `DERBYNET_TEST_PREFIX` set. Each command writes a new folder under `var/ticket-time/`, which it makes (git ignores `var/`, and the dev image sees it at its host path). `ticket-time.sh` exports `DERBYNET_TIMELINE_DIR`, which `dev.sh` passes on, and the plugin needs its folder on `PYTHONPATH`. A run's `result` gives its wall-clock, its load, and the dev.sh containers of other prefixes that ran beside it (`others`; a run with any is timed again), its `run.log` the `--durations=50` lines and the stamped phases, and `ticket_timeline.py` on its `timeline/` the rest: the time before the first test, each worker's busy time and end, the tail and the share of worker time in tests. Each row of `ticket-time-runs.tsv` is those two.

### The timed runs (section 1)

```sh
PLUG="-p ticket_timeline --durations=50"
PP="PYTHONPATH=$(cd .. && pwd)/plan/notes"
# the hook, as a first push of the branch (it pushes nothing)
../plan/notes/ticket-time.sh var/ticket-time/hook bash -c "printf '%s %s %s %s\n' refs/heads/BRANCH $(git rev-parse HEAD) refs/heads/BRANCH 0000000000000000000000000000000000000000 | ../.githooks/pre-push origin URL"
../plan/notes/ticket-time.sh var/ticket-time/sqlite tools/dev.sh -e "$PP" uv run pytest -n auto $PLUG
../plan/notes/ticket-time.sh var/ticket-time/browser tools/dev.sh -e "$PP" uv run pytest -n auto -m browser ui $PLUG
../plan/notes/ticket-time.sh var/ticket-time/pg tools/dev.sh --pg -e "$PP" tools/pytest-postgres.sh -n auto $PLUG
# a load run's script refuses a pipe, so its output goes to a file
DERBYNET_LOAD_RUN_DIR=$PWD/var/ticket-time/load/load-run ../plan/notes/ticket-time.sh var/ticket-time/load bash -c 'exec "$@" >"$0" 2>&1' var/ticket-time/load/raw.log tools/dev.sh --lock -e "$PP" tools/pytest-under-load.sh -m browser -n 4 --count 25 NODE_IDS $PLUG
tools/dev.sh python3 -I ../plan/notes/ticket_timeline.py var/ticket-time/sqlite/timeline
```

The load runs' node ids are what `plan/bin/affected-tests` printed for a scratch diff at `53b5222b` that changed the bodies of three tests of `ui/tests/browser/test_replay.py`, as #494 changed them, with and without a line added to `kiosks/services.py`: the tool prints the load line on Postgres when the diff has database code and on SQLite otherwise, so the two diffs give one line each.

- `ui/tests/browser/test_replay.py::test_now_racing_lingers_through_a_replay_and_lands_again_after_it`
- `ui/tests/browser/test_replay.py::test_now_racing_columns_take_the_next_lineup_at_the_first_poll_after_a_replay`
- `ui/tests/browser/test_replay.py::test_a_poll_reply_that_lands_during_a_replay_is_applied`

### The probes (sections 3 and 4)

Each probe is one run of `../plan/notes/ticket-time-probes.sh NAME` into `var/ticket-time/p-NAME/`. The script holds each probe's command line.

| NAME | Its numbers |
|---|---|
| `sourcechecks` | 3.1: the pytest half's 666 s, 617 s of its 664 s of test time in `tests/test_pytest_under_load.py` |
| `sourcechecks-xdist` | 3.1 and 5: the pytest half on xdist, 288 s |
| `sourcechecks-fixed-xdist` | 3.1 and 5: the same with the `finish()` fix, 98 s |
| `plantests` | 3.1: plan/tests' slowest files under pytest on one core, of 187 s of test time |
| `plantests-xdist` | 3.1 and 5: plan/tests with `-n auto`, 32 s, and its two collection errors |
| `waiter-head`, `waiter-fixed` | 3.1: the six waiter cases, 374.5 s and 7.3 s |
| `underload-head`, `underload-fixed` | 3.1: the whole file, 617.8 s and 248.9 s |
| `sqlite-fixed` | 3.2 and 5: the full SQLite run with the fix, 329 s |
| `sqlite-worksteal`, `pg-worksteal` | 3.2 and 5: 341 s and 391 s, and their failures |
| `browser-n8` | 3.3: the browser suite on 8 workers, 296 s |
| `load8` | 3.4 and 5: a load run with `-n 8`, 195 s |
| `flake-sqlite`, `flake-pg` | 3.4: 19 and 16 failures of 200 |
| `sqlite-uvpy` | 4: a full SQLite run on uv's CPython in the dev image |
| `interpreter` | 4: `interpreter_probe.py` on the image's Python and on uv's, three rounds |

A `-fixed` probe makes a worktree of HEAD at `~/.cache/derbynet-ticket-time/fixed` (`FIXED` names another), applies the `finish()` fix there, runs, copies its folder back and removes the worktree. The fix is one line of `tests/test_pytest_under_load.py`:

```diff
-        if folder.is_dir() and list(folder.glob("test_*.py")):
+        if folder.is_dir():
```

#605 put that line on master. At a head from then on the patch changes nothing, a `-fixed` probe runs the code its `-head` twin runs, and the numbers above, measured at 53b5222b, come back only from a checkout of that commit.

To apply it by hand in a scratch clone of a head before #605 and run the file:

```sh
sed -i 's/if folder.is_dir() and list(folder.glob("test_\*.py")):/if folder.is_dir():/' tests/test_pytest_under_load.py
tools/dev.sh uv run pytest tests/test_pytest_under_load.py
```

The `uvpy` probes and `interpreter` mount uv's CPython 3.14.10 from `~/.local/share/uv/python/cpython-3.14.10-linux-x86_64-gnu` (`UVPY` names another) and keep its venv in `var/venv-uvpy`.

### The harness gap (section 4)

`../plan/notes/ticket-time-harness.sh ROUNDS TAG SIDE ...` runs `ui/tests/browser/test_harness.py` on each side in turn, ROUNDS times, into `var/ticket-time/TAG-I-SIDE/`. Each set followed one warm-up round under the tag with a `w` added:

```sh
../plan/notes/ticket-time-harness.sh 5 h host-nopyc image
../plan/notes/ticket-time-harness.sh 5 p host image
../plan/notes/ticket-time-harness.sh 5 u image uvpy
../plan/notes/ticket-time-harness.sh 6 v host uvpy
```

Its `host` side needs the host's own venv, which only the host can run, with bytecode on and Python 3.14. Bare, without the timing, it is:

```sh
env -u PYTHONDONTWRITEBYTECODE UV_PROJECT_ENVIRONMENT=$PWD/var/venv314 uv run --locked --python 3.14 pytest -n auto -m browser ui/tests/browser/test_harness.py
```

Remove `var/venv314` and `var/venv-uvpy` afterwards: the source scans walk `server/var/`.
