# DerbyNet Django server

This directory holds the Django port of the DerbyNet server. The PHP server in `website/` keeps running until the cutover release (ADR-01, ADR-13). The architecture decisions are in [`docs/adr/`](docs/adr/README.md).

## Set up

Install [uv](https://docs.astral.sh/uv/). It installs Python 3.14 for you if the host lacks it. From this directory, run:

```sh
uv sync
```

`uv sync` creates `.venv/` with the locked versions from `uv.lock`, including the development tools.

`manage.py`, `derbynet/settings.py` and what they import run on every developer's OS, Windows included. A POSIX-only call (`os.geteuid`, `os.getuid`, `fcntl`, `pwd`) there sits behind the image's own check or a `hasattr`: `refuse_root` in `manage.py` reads the image's marker before `os.geteuid()` (`tests/test_manage_py.py::test_a_host_with_no_geteuid_runs`, #345's review). A guard on `manage.py` reaches only `manage.py`: name the other ways in to the same code (`python -m django`, `django-admin`) and which the guard covers, as #345's PR did under `## Still open`.

## Test and lint

```sh
uv run pytest
uv run ruff check
uv run ruff format --check
uv run python manage.py makemigrations --check --dry-run
```

The `server` GitHub Actions workflow runs these four commands on Python 3.14, once on SQLite and once on Postgres, with pytest spread over one worker per core (`uv run pytest -n auto`, pytest-xdist). A test's parametrize ids must come out the same in every worker, so build them from values with a fixed `repr`, never from a bare `object()`. `git config core.hooksPath .githooks` runs the three lint commands, the other `--check` tools, and `tools/source-checks.sh` (the tests that read only the source; 516 s at a load average of 18 to 27, #311; `--quick` skips plan/tests and `tests/test_pytest_under_load.py` and runs the rest on xdist, 65 s, #373 retro) before each push that changes `server/`, and `docs/adr/check-paths.sh --docs`, the guides' check, about 3 s, before every push of a branch, since a guide can cite any path (#345 retro). Before a push, run what `../plan/bin/affected-tests [BASE]` prints: it maps the branch's changed files to the tests that cover them, says whether the diff needs Postgres (models, migrations, services, querysets or raw SQL, the database settings, `core/tests/populated.py`), lists the browser tests that measure text, and prints the commands; CI runs the full suites, and is the only full run for a diff that reaches every suite (owner, 2026-11-11; D85 in `plan/owner-decisions.md`). To run the tests on Postgres locally, run `tools/pytest-postgres.sh`, which starts a throwaway Postgres 17 container, passes its arguments to `uv run pytest`, and removes the container. Or set `DATABASE_URL` yourself, for example `DATABASE_URL=postgres://postgres:postgres@localhost:5432/derbynet uv run pytest`.

Model tests build their data with the factory_boy factories in `<app>/tests/factories.py`. `EventFactory` creates an event through `core.services.new_event()`, so each event comes with its settings, state rows, and the six legacy scenes. Each table's ids start at their own multiple of 1000 in every test database (`django_db_setup` in `conftest.py`), so a test that writes an id where a position or another table's id belongs fails on SQLite too.

### In the dev image

`tools/dev.sh` runs a command in the dev image of `docker/dev/` (D146), which holds Python 3.14, uv, Playwright's Chromium, xmllint, ImageMagick, a JDK, jq, curl, git and gh, so these checks need only `docker`, `bash`, `git` and `gh` on the host. It builds the image the first time, and again when `docker/dev/` or the playwright version in `uv.lock` changes. Run it from inside the checkout; the command runs in the same folder, as your uid and gid. The venv and the cache folder live on the volumes `PREFIX-dev-venv` and `PREFIX-dev-cache`, where PREFIX is `DERBYNET_TEST_PREFIX` (default `derbynet`); give each concurrent run its own prefix, as for the other Docker runs.

```sh
tools/dev.sh uv run pytest -n auto
tools/dev.sh --pg uv run pytest -n auto
tools/dev.sh uv run python manage.py build_timer
tools/dev.sh uv run pytest -n auto -m browser ui
tools/dev.sh uv run ruff check
tools/dev.sh uv run python manage.py makemigrations --check --dry-run
tools/dev.sh uv run python manage.py build_timer --check
(cd .. && server/tools/dev.sh python3 -I -m unittest discover -s plan/tests)
```

`--pg` runs the command against a throwaway `postgres:17` beside it, the database of the workflow's pytest job, and sets `DATABASE_URL`, as `tools/pytest-postgres.sh` does on the host. `--lock` shares the load lock of `tools/hold-load-lock.sh` with the host. `--gh` gives gh in the container the host's login through a read-only file in `XDG_RUNTIME_DIR` that is removed when the run ends. A SIGTERM, SIGINT or SIGHUP of the wrapper removes the run's containers, network and that file; a SIGKILL removes none of them, and its container goes on until its command ends. `--git-write` makes a worktree's main `.git` writable, which `git commit` and `tools/mutate.py` need; without it that `.git` is read-only. `ui/tests/test_css_build.py` skips until `tools/dev.sh python3 -I ui/css_build.py fetch` puts the Tailwind CLI in the cache volume, as on CI's pytest job. `tests/test_detach.py` skips in the image, which has no user systemd manager. The workflow's `dev-image` job builds the image and runs ruff, plan/tests and the browser harness tests through the wrapper.

## Schedule generator tables

`racing/engine/scheduling/generator_tables.py` holds the PHP schedule generator tables (`website/inc/generators/*.inc`) as data. Do not edit it. Regenerate it, and commit the result, with:

```sh
uv run python tools/convert_generators.py
uv run python tools/convert_generators.py --check   # exits 1 if the module is out of date; CI runs this
```

`racing.engine.scheduling.generators.scheduler_data(nlanes, ncars)` returns `{"generators": [...], "permutation_sets": [...]}` or `None` when no table covers the counts. The module loads on the first call. `racing/engine/tests/test_generator_tables.py` compares the tables with the PHP dump in `tests/golden/engine/scheduler-data/`.

## Schedule generation

`racing.services.schedule.generate_schedule(round, n_times_per_lane)` replaces a round's chart and returns its number of heats. `unschedule(round)` deletes it. On failure `generate_schedule` raises `ScheduleFailure` with a `code` of `nlanes`, `results-exist`, `too-few-racers`, `cant-fulfill` or `busy`, and the old chart stays. `cant-fulfill` covers fewer than one run per lane and every request the generator tables cannot meet. Under normal scheduling on two or more lanes, that is more runs per lane than the tables give, 7 lanes, more than 8 lanes, or more than 200 racers. One lane (up to 6 runs per lane), rotation scheduling (any number of runs), and `max-runs-per-car` (exactly one run) do not need a table, so they schedule any racer and lane count. PHP reports success on these requests and writes an empty round, or answers 500. `racing.engine.scheduling.rough.max_runs_per_lane(nlanes, nracers)` tells a form how many runs per lane the tables give.

The engine modules in `racing/engine/scheduling/` are ported from `website/inc/schedule_*.inc`. `ordered.py` keeps the literal port of PHP's greedy reorder as `reference_ordered_schedule`, and `make_ordered_schedule` makes the same choices in integer arithmetic. The parity tests compare both with the PHP fixtures:

```sh
uv run pytest racing/engine/tests/test_schedule_parity.py -m pr     # every pull request, about a minute
uv run pytest racing/engine/tests/test_schedule_parity.py -m full   # the whole sweep, in the schedule-parity workflow
```

A plain `uv run pytest` runs the `pr` grid and skips `full`.

To time the largest case, 200 racers on 6 lanes with 6 runs per lane (1200 heats):

```sh
uv run python -m timeit -n 3 -r 3 -s 'from racing.engine.scheduling.ordered import make_ordered_schedule' 'make_ordered_schedule(6, 200, 6, 0)'
```

## Master schedule

`generate_schedule` and `unschedule` renumber the event's master heats in the same transaction as the chart, through `racing.services.master.reassign_master_heats(event)`. As in PHP, this runs whether `use-master-sched` is on or off. Raced heats keep their numbers. The unraced heats are numbered from 1 above the highest raced number, interleaved across the rounds of each round level by weight. The engine is `racing/engine/scheduling/master.py`. `assign_master_heats` does the numbering, and `master_target` gives the heat that `next-up`, `next` and `prev` land on. `racing/engine/tests/test_master_parity.py` checks the numbering against `tests/golden/http/master-schedule/half-weights.http`.

## The current heat and results

`racing/engine/heat_state.py` is the current-heat state machine, ported from `autoadvance.inc`, `racing-state.inc` and the `heat.*`, `result.write` and timer `FINISHED` handlers. `TABLE` holds every transition as data: an event, a guard, and the steps it runs in order. `decide(state, event, chart)` returns the final state, the effects in PHP's order (replay commands are observable), and the first failure. A step can decide a follow-on event, as PHP's handlers call one another, so one call covers a timer result, its advance, and the racing-off and playlist hook that end a round. `racing/engine/results.py` parses posted lanes, mirrors them for `reverse-lanes`, tests for an all-zero result (every lane the heat schedules, and none of its byes, where PHP reads every lane up to the lane count; Q17, fixed by #65), and merges posted results over stored ones with PHP's `empty()` rule and place derivation (ties share a place, 1, 1, 3). A manual time that is not a number counts as not posted (Q16). From the timer, a car with no time, a zero, or a time that is not a number did not finish and gets `DID_NOT_FINISH`, 9.999 s, so the heat counts as run and places from the times (D42). When no scheduled lane has a time above zero, no car finished, and the heat stops racing as an all-zero result does (`is_false_start`).

`racing.services.heats.transition(state, event)` carries out one decision on the locked `RaceState`. It reads the chart and the held emptied heats, writes the state, sends replay commands through `racing.services.replay.send` (rows in the same transaction, only while the replay client's last poll has not lapsed: 10 s, counted in whole seconds as `replay.inc:35` counts them, `replay.lapsed`), applies the racing scene, and runs the playlist hook last. The services each open their own transaction and lock `RaceState` first:

- `racing.services.heats`: `select_heat`, `set_racing`, `advance`, `rerun`, `reinstate`, `cancel_running_round`.
- `racing.services.results`: `record_timer_result(event, fields)` returns `recorded`, `notracing`, `all-zero`, `wrong-heat` or `nocurrentround`; `record_manual_result(event, fields, expected=None)` refuses with `wrong-heat` when the heat the race coordinator was shown has moved (D19); `delete_results(event, round=None, heat=None)`.
- `racing.services.playlist`: `apply_due_scene(event, now)` shows a finished step's scene once its due time has passed: PHP's `time() + 10` and `$when < time()` (`playlist.inc:157`, `scenes.inc:110`) count whole seconds, so from 10 to 11 s after the round ends (#360). The kiosk poll and a periodic check call it.

Rules the services keep:

- Only `next` runs the playlist hook, and a move to another round sets the current group (Q2, C4 in #64).
- A rerun saves each lane's time and place in `RaceState.last_heat`, and a reinstate brings both back (Q4, C6 in #64). A last heat imported from PHP keeps PHP's one column and reinstates it as PHP does (`action.heat.reinstate.inc:19-23`).
- `next` lands on a held emptied heat, which the race crew runs or skips by hand (D39). Once the current heat moves to another round, an emptied heat with no heat after it in its own round is let go, so `next-up` never returns to it (D40). A rerun or a new chart that keeps the current round is no move, and the staged heat, the next heat on the track, always stays.
- A result on any heat of the waiting final, from the timer, by hand, from a reinstate, from a Discard's Undo or from `result.import` (D143), closes the intermission, and so does a rerun of any heat (D136). Every `RacingOn` that turns racing on closes it, the playlist's for a step that does not wait included (#514). A timer test started during an intermission leaves racing off and the intermission open, while it runs and after it ends, and while the intermission is open the timer's messages treat the test as racing, so the timer stages and records it, a result written by hand moves the test on, and the dashboard's simulated-racing herald, the timer test page's Simulate racing switch and the timer status page's banner show it running (D145). With no intermission open they read racing alone, as PHP's do, so a Skip or racing turned off during the test stops the timer. A waiting step whose round has a result does not wait again when the round before it ends again or a Skip reaches it, so Skip never passes a final that has a result.
- A reinstate, a manual result or a result delete on the round that ended before an open intermission rebuilds the waiting final in the same transaction (D27). With the intermission closed, any such change to the results of the round that feeds a waiting final with no heat run rebuilds it too, a Discard, its Undo and a `result.import` line included, and a final not made yet stays unmade (D141). A rerun of a heat of that round is such a change: it clears the final as a delete does, and the round ending again makes it from the new standings (D144, D135); PHP keeps a round's roster once it has one (`website/inc/playlist.inc:85`).
- Once a heat of a final has a result, a caller without `CONTROL_RACE` gets `results-locked` for a manual result, a delete, a rerun or a reinstate on a round the final was chosen from, or a combined round of several groups was drawn from (D32, D41). The timer is never refused.
- `unschedule` of the current round cancels it, and under the master schedule each chart change except a reschedule (Q6) moves to `next-up`.
- `racing.services.audit.write` records the timer and heat audit (D19) after the race-state transaction, in its own durable transaction. It waits at most 1 s for the database, and on a timeout or any database error logs a warning and skips the records, so it never delays the timer (D26).

`racing/services/tests/test_timer_transcripts.py` replays the timer and replay transcripts of `tests/golden/http/` through the services, `racing/tests/test_playlist_script.py` replays `testing/test-playlist.sh` and compares the race state at each of its polls with `http/suite/playlist-states.http`, `racing/services/tests/test_heat_state_parity.py` replays `capture/scenarios/13-heat-state.sh` (Q4, Q11, Q16, D42), and `racing/services/tests/test_heat_concurrency.py` runs the lock under real threads on SQLite and on Postgres.

## Rescheduling

`racing.services.reschedule.reschedule(round, racer_id=None, dry_run=False)` adjusts a round that has started. It fits a late racer into the remaining heats, or with no `racer_id` every passed racer of the roster who has no heat. It also turns departed racers into byes and squeezes out heats whose racers can fill byes elsewhere. A late racer joins only this way: the race coordinator previews with `dry_run=True`, then presses Add to schedule, which makes the same call without it (D32). The dry run changes nothing, racing state included (Q5). The call returns the reply's `chart` strings. It fails with `RescheduleFailure` and code `busy`, `nochart`, `alreadyscheduled` (the racer already has heats in the round, as after a second press of Add to schedule) `nlanes` (the chart uses lanes past the lane count), `noracer` (`racer_id` is not a racer of the round's event) or `notonroster` (the racer is not on the round's roster, such as a racer of another group or one not picked for a final, D39). `racing.services.rounds.adjustments(event)` lists the unscheduled and departed racers of each round, for the poll's `adjustments` field.

The search is `racing/engine/scheduling/adjuster.py`, a port of PHP's `ScheduleAdjuster` that keeps its algorithm and loop order, except that a bye in heat index 0 can take a displaced racer, which PHP's `!$relos[$lane]` refuses (Q3, fixed by #65). PHP stops each search on the clock. The service passes a `DeadlineBudget` with PHP's deadlines, and tests pass a `NodeBudget`, which stops after a number of proposals and so always gives the same chart. The search runs on a snapshot, outside any transaction. The write then rechecks the snapshot under the `RaceState` lock, tries once more if a result or the roster changed, and then fails with `busy` (Q15). `RaceState.reschedule_started_at` keeps a second reschedule of the event out until 120 whole seconds have passed, as PHP's `time() - $conflicting < 2 * OVERALL_TIME_LIMIT` counts them (`action.schedule.reschedule.inc:769`, #360). PHP fits late racers in while `time() - $t1 < OVERALL_TIME_LIMIT`, 60 whole seconds (`:800`), and so does the service.

Django differs from PHP in four ways (D34, Q21, Q25 and Q3 in #20).

- The running heat, the one `RaceState` names, and the staged heat keep their racers, lanes and heat numbers. The staged heat is the next unraced heat after the current heat in the same round. Under the master schedule it is the unraced heat with the next master number, which can be in another round, and it keeps its master number too, so `next` still lands on it (D39). A heat with a result in any lane has run, so a partly run current heat is not the running heat, and the staged heat is the next heat with no result. Under the master schedule the running heat also keeps its master number, so it stays first. A late racer goes into later heats, or into heats added at the end, and no heat before them is squeezed out. A departed racer leaves both heats too: its lane runs empty, and every other car keeps its lane (D37). When every car of one of them leaves, the heat keeps its number with no lanes (D39). A Django-only `racing.models.EmptiedHeat` row holds its round, heat number, master number and `held_at` until the race passes it, which is once a later heat of its own round gets a result whose `completed` is at or after `held_at`. Which round is current does not matter, and results written before the heat emptied and master renumbering never pass it, so under the master schedule a heat of a round that does not run again stays held with its number. PHP's `write-heat-results.inc` sets `completed` on every result write, and so does every result writer in `racing.services.results` and `racing.services.heats`; a rerun and a result delete clear it. A result with no `completed`, as in some imported databases, never passes a held heat. Every reader goes through `racing.services.master.held_emptied_heats(event)`, which ignores passed rows. The race position reads it, and every reschedule of its round keeps it like the running and staged heats. `reassign_master_heats` numbers it as an unraced heat and deletes passed rows. `master_index(event)`, the index `master_target` reads, lists it as a heat with no result, so `next` lands on it and moves on from it. The heat state machine reads the same index (see "The current heat and results"). `generate_schedule` and `unschedule` drop the round's rows. A committed squeeze in the current round still turns racing off, and a current heat that has already run follows its new number.
- PHP adds up to one heat per usable lane for a racer who does not fit, but never searches with the last one, so it can answer `nochart`. Django searches with it. Every chart PHP does produce stays the same, except where Q3, below, removes a heat.
- PHP fits in any racer it is given. Django refuses a racer who is not on the round's roster with `notonroster` (D39, Q25). That changes the 17 previews in `test-reschedule.sh` that fit a Lions racer into White's Wolves.
- PHP's squeeze takes heat index 0 for no heat, so a bye in the round's first heat never takes a racer of a heat it could squeeze out. Django uses that bye, so its chart can have one heat fewer (Q3, fixed by #65; `http/reschedule/first-heat-bye.http`).

`racing/engine/tests/test_reschedule_parity.py` replays each reschedule PHP recorded, rebuilding the chart it started from with `racing/engine/tests/reschedule_replay.py`, and compares the chart and the `timing.internal` keys. `racing/services/tests/test_reschedule_replay.py` runs the same scripts against the database and the real service and compares them with the same expected replies, so the replay's copy of the service's rules cannot drift. After a change to the adjuster, regenerate the Q3, Q20, Q21 and Q25 deviation entries, and commit them:

```sh
uv run python tools/reschedule_deviations.py
uv run python tools/reschedule_deviations.py --check   # exits 1 if they are out of date
```

## Race control and the racing polls

`legacy_api/handlers/race_control.py` serves `heat.select`, `heat.rerun`, `heat.reinstate`, `result.write`, `result.delete`, `schedule.generate`, `schedule.unschedule`, `schedule.reschedule`, `roster.new` and `roster.delete` over the services above, and `query=poll.coordinator`, `query=poll` and `query=poll.results` over `racing/services/polls.py` (#31). The services take the `RaceState` lock and read the current heat under it, so no handler reads race state before it calls one; `result.delete`'s `current` round and heat are `racing.services.results.CURRENT`, resolved under the lock.

- `racing.services.polls.coordinator(event)` builds the coordinator payload, PHP's ten keys from `query.poll.coordinator.inc`. `query=poll.coordinator` serves it, the ten actions append it as PHP's `require` does, and the new dashboard (#41) reads the same function. `poll.coordinator` is anonymous, as in PHP and #31, where #17's table asks for a login: `run_heat` in `testing/common.sh` polls it as the Timer role, whose empty password counts as no login. `heat.select` and `heat.rerun` refuse a caller without `CONTROL_RACE` inside the handler and still append the payload, as PHP does (`action.heat.select.inc:27`, `:80`; `action.heat.rerun.inc:13`, `:74`).
- `racing.services.polls.POLL_VALUES` maps each `query=poll` value key to the one function that answers it, so the key list is data. `awards` adds nothing, as in PHP, and `race-structure` adds four top-level keys.
- `ondeck` lists every heat lane of the event outside the master schedule, because PHP's `json_ondeck()` never narrows its query (C25). It is kept for parity and is a known cost for a large event. #52 measured it: for 200 racers in four rounds on 6 lanes (1200 cells), `query=poll&values=ondeck,rounds,current-heat,current-reschedule,intermission` takes about 85 ms on SQLite and 95 ms on Postgres on a desktop and answers 419 KB. The on-deck kiosk asks it 1 s after each reply, so each such kiosk costs about 0.4 MB/s and a tenth of a worker. Narrowing the query is a fix the owner would have to accept, since it changes the reply.
- `query=poll.results` lists the current round's results (or `roundid`'s) and every result written in the last 300 s, in whole seconds, as PHP's `completed > date('Y-m-d H:i:s', time() - 300)` counts them (`query.poll.results.inc:27-31`, #360). `polls.poll_results` takes the window's bound from `from_php_time`, an aware UTC datetime, so the server's time zone never splits it. It now has a PHP capture, `http/poll/poll-results.http`, which matches but for R8 and R9: PHP writes a space before its JSON, and with `details` repeats each column under its position as PDO fetches it.
- `schedule.reschedule` answers `busy` while another reschedule of the event holds `RaceState.reschedule_started_at`, or until 120 whole seconds after one that died without clearing it. It checks that before the round, as PHP checks its marker first, so a `roundid` that names no round is `busy` then and `nochart` otherwise (`reschedule.refuse_missing_round`).
- `schedule.generate` fails in PHP's order: `nlanes`, `results-exist`, `too-few-racers`, then `cant-fulfill`. A `roundid` that names no round still gets the lane check first (`schedule.refuse_missing_round`). PHP's `trace` field adds a `trace` key to the reply; Django drops it (R6).
- Fixes and differences from PHP are recorded on each endpoint's `divergences` in the registry, for the parity gate (#37): `roster.new` needs `CONTROL_RACE` (S17) and fails with `invalid-roundid` (C24), `result.delete` has no `sql` key (C23), and the R3 and R5 to R9 differences #31 made, accepted in D51.

`legacy_api/tests/test_race_control_parity.py` replays `capture/scenarios/04-schedules.sh`, `05-master-schedule.sh`, `11-reschedule-quirks.sh`, `16-poll-results.sh` and the polls and awards of `06-race-day.sh` through these endpoints, with ids mapped by first appearance (`legacy_api/tests/php_http.py`). The capture's timer messages go through `timer-message` from a Timer login, and its playlist steps (#34) through the services. `WRITE_DEVIATIONS=1 uv run pytest legacy_api/tests/test_race_control_parity.py` rewrites its deviation entries. `legacy_api/tests/test_race_control_concurrency.py` posts two `schedule.reschedule` calls, and `heat.select` with `result.write`, at once on real transactions.

## Closed lanes

`racing/services/lanes.py` lets the race coordinator close a damaged lane and reopen it (#108, D36, D37, D45). PHP has no lane closure.

- `close_lanes(event, lanes, scoring=None)` adds the lanes to `unused-lane-mask`, so every later round and every late racer fitted in leaves them out. Every round with a chart and a heat left to run, started or not, and every interleaved round under the master schedule, is rescheduled on the open lanes (D45), and each one that was racing (a result, or the running or staged heat) gets a `racing.models.LaneClosure`. A round only scheduled has no time to drop, so it gets none. All of them go through one reschedule guard, snapshot, recheck and retry (Q15), and every chart is written in one transaction. The rounds to close are read again under the lock, so a round scheduled or finished meanwhile makes the closure search again. `ScheduleAdjuster.close_lanes(mask)` empties the closed lanes of every unraced heat except the running and the staged heat, drops a heat left with no car, and squeezes out heats of byes. A full chart then still gives every racer the round's runs per lane in each open lane. A racer left with no run in an open lane, as in an abbreviated round, gets one run on an open lane, in the first bye after the staged heat or in a heat added at the end. That counts the cars whose only run to come was in the closed lane. A closure never fits in a late racer. With no round left to run it writes a `LaneClosure` with no round and changes only later rounds.
- The standings drop every result of a round in a lane closed for that round, reopened or not, and keep the rows as they are. Under points racing the other cars of the heat move up a place for each dropped car ahead of them (`racing/engine/standings/closed_lanes.py`), and every round's points count the lanes its chart uses less the lanes closed in it, so first place on 4 lanes with one closed or unused is worth 3. PHP counts `lane-count` whatever lanes are unused (D46, Q26 in #20). The finalist cut reads the same standings.
- With `scoring`, the event's `scoring` setting changes, and so does `Round.scoring` of each round being closed that has a result. Before that, every finished round with no `Round.scoring` keeps the old value there. A round with no result follows the event setting, and so takes the new scoring (D45), as every round does in PHP.
- `reopen_lanes(event, lanes)` clears the lanes from the mask, only while no round has been scheduled since they closed (`generate_schedule` records the first one). Otherwise it fails with `round-scheduled` and changes nothing. A round with a `LaneClosure` keeps the lane closed for its remaining heats and keeps its dropped times. `Round.chart_mask` holds the lanes a closure took the round's current chart off, and a reschedule keeps off them. `generate_schedule` clears it, so with no closure a reschedule reads the mask in force, as PHP does (`action.schedule.reschedule.inc:125`). So a reopened lane, on the dashboard or on the settings page, is used only by charts made after the reopen (D37), and a new chart keeps only the closures of lanes still closed. `poll_lanes` lists a lane only while it is closed for later rounds or for the remaining heats of a round it closed in.
- `poll_lanes(event)` is the dashboard's poll field (#41): each lane closed now, the rounds it closed in, whether it can still be reopened, and the scoring in force.

## Groups, rounds and the playlist

`roster/services/groups.py` holds the partition, group (legacy class) and subgroup (legacy rank) services behind `action.partition.*`, `action.class.*` and `action.rank.*`, and `form_groups_by_rule(event, rule)` for the three group formation rules. `racing/services/rounds.py` holds `prepare_new_round`, `write_roster(round, finalists)`, `delete_round_roster`, `round_counts` and `ready_aggregate_groups`. `racing/services/playlist.py` runs the playlist: `start_playlist`, `round_ended`, and the operator gate. When a round ends and the next step has `waits_for_operator`, the next round is scheduled and selected, racing stays off, and `RaceState.waiting_entry` and `ended_round` hold the intermission until `start_waiting_step(event)` starts it or `skip_waiting_step(event, finalists_for)` passes over it to the next step (D28). `rebuild_waiting_round` makes a waiting round's roster and chart again after a result in the round that feeds it changes (D27). A domain failure raises `GroupFailure`, `RoundFailure` or `PlaylistFailure` with PHP's code. Every service that changes a roster takes the `RaceState` lock first, as `generate_schedule` needs.

Owner decision D31 sets two rules where PHP behaves otherwise.

- A real rule change deletes every round, chart, aggregate link, group award and playlist step, and is refused with `results-exist` once any heat has a result. Applying the rule already in force writes nothing and succeeds, even once results exist.
- Partition names are unique per event with case ignored. Adding or renaming a partition to a name that matches another partition in any case is refused with `name-taken` (an exact match on `partition.add` keeps PHP's `already-exists`). `find_or_create_partition` returns the partition that matches, so a racer imported with `LIONS` joins `Lions`. The services compare `Partition.name_key`, Python's `casefold()`, because SQLite's `lower()` folds only ASCII letters. The importer renames a legacy partition that matches an earlier one in any case.

A final with fewer than 2 racers, zero included, gets D28's "The final needs at least 2 racers." from `start_waiting_step` (D34). Only a waiting round that was deleted during the intermission, and so is remade empty, says "The waiting round has no racers in its roster."

The finalists of a follow-on or aggregate round come from the standings (see below), so `write_roster` and the playlist services take them as input. `racing/engine/groups/aggregates.py` orders the aggregate groups (Q8), computes what each draws from, and finds the aggregates ready for a roster.

`legacy_api/handlers/timer.py` serves the timer protocol over `racing/services/timer.py` (#32): `timer-message` (`HELLO`, `IDENTIFIED`, `STARTED`, `FINISHED`, `HEARTBEAT`, `MALFUNCTION`, `FLAGS`), `timer.assign-flag`, `timer.assign-port`, `timer.assign-device`, `timer.remote-start`, `timer.test`, `query=timer.settings`, `query=timer.log` and `query=poll.timer.test`. `legacy_api.views.post_timer_log` serves `post-timer-log.php` at the root and under `/derbynet/`.

- `timer.handle_message` runs one message in one transaction that locks `RaceState`, then `TimerStatus`, and builds the reply as text in PHP's child order: the message's own children, then `<abort />`, `<heat-ready/>`, the pending `<assign-*/>` with a `<query/>`, `<remote-start/>`, `<remote-log/>`, and the racing-off `<abort/>`. A `FINISHED` calls `results.timer_result_locked`, the same write, replay and advance as `record_timer_result`, inside that transaction.
- `timer.TimerState` is PHP's `TimerState`: the 60 s contact timeout, the 60 s malfunction, `unhealthy` and `troubled`. Reading it writes nothing (D100). The timeout is written, and logged as `timer.*overdue` dated to the first moment the timeout holds (`timer.timed_out_at`), by `timer.time_out`: on the next timer message, and on `heat.rerun`, which applies it before it moves a staging timer back to connected (`action.heat.rerun.inc:59-63`). Both count whole seconds, as `last_contact + 60 < time()` (`timer-state.inc:72`) and `malfunction_expiration <= time()` (`timer-state.inc:82`) do. `polls.timer_state` reads the same class.
- Every message, and every change of the timer's state, is written to the audit (`AuditEvent` 500 and 501) after the transaction, with the timer results and malfunctions PHP records (D19, D26). A failed audit write never changes the reply.
- A queued remote start is taken with one `UPDATE ... WHERE remote_start_requested`, so one `<remote-start/>` goes out per `timer.remote-start`, however many heartbeats arrive together. A timer's offer holds while `remote-start + 60 >= time()` (`remote-start.inc:14`), in whole seconds, both where `timer.has_remote_start` reads it and where `timer.request_remote_start` filters on it.
- A staged heat of the timer test is a `TimerStatus` staged heat with no round. The timer test moves the current heat through `heat_state.TimerTestStart` and `TimerTestEnd`.
- Hardening from #15: the `timer.*` actions and queries need `CONTROL_RACE` (S21), and `post-timer-log.php` needs `TIMER_MESSAGE` from the session (S22). The log file is opened only when its stored path names a `timer-*.log` in the event's logs folder. `IDENTIFIED` sets the lane count only while no heat is scheduled; once a schedule exists the race keeps its count, and the timer status card and the race dashboard show the timer's beside it (D74, fixing C26; `racing.services.timer.heats_scheduled`).

`legacy_api/tests/test_timer_parity.py` replays `capture/scenarios/03-timer.sh` and matches every timer transcript byte for byte. `testing/race-with-derby-timer.sh` races a round with the real `derby-timer.jar` and its simulated timer, in the `server` workflow.

`legacy_api/handlers/groups.py` serves `class.add`, `class.edit`, `class.delete`, `class.order`, `query=class.list`, the five `rank.*` actions and the six `partition.*` actions over these services (#30). `roster/services/structure.py` builds the `classes` list (`json_all_classes()`), the `partitions` list that `poll` will serve (#31), and the `partition.*structure` entry for the action log. The services also log `class.*create`, `round.*create`, `rank.*create`, `partition.*create`, `class.*delete` and `rank.*delete` with PHP's keys, in the transaction of the change, so `history.php`'s replay reads new events as it reads imported ones. Every ordering endpoint writes the posted order and renumbers the rows 1 to n in one transaction, where PHP's duplicate cleanups crash or loop (C16). `partition.move` accepts only `classid` or `rankid` as `from_group_field` (S9), and refuses an unknown partition or target with `no-such-partition`, `bad-group` or `bad-from-group`. `class.list` needs a login (D5). `legacy_api/tests/test_groups_parity.py` replays the group scripts' recordings through these endpoints and compares `class.list` with PHP's after every step.

`roster/tests/test_group_scenarios.py` and `racing/tests/test_round_scenarios.py` replay the group and round scripts of the shell suite through these services, using `roster/tests/php_replay.py`, and compare the state with what PHP recorded. PHP rebuilds the groups, with new ids, when a script applies the rule in force, so the replay checks that Django changes nothing and then rebuilds them itself, so later requests find the rows they name.

## Standings and speed awards

`racing/engine/standings/` ports PHP's standings (`website/inc/standings.inc`), finalist cut (`website/inc/roster.inc`), speed awards (`website/inc/awards.inc`), award names (`website/inc/ordinals.inc`) and lane bias test (`website/inc/lane-bias.inc`) as pure Python. `oracle.Standings(event)` gives the result rows, best first, each with its places, and the ladders keyed as PHP keys them: `st-r<round>`, `st-rr<round>-<subgroup>`, `st-q<group>` and `st-ff`. Scores follow PHP's SQLite rules on every database: `math.fsum` for `SUM`, NULLs left out as SQL leaves them, a single heat scoring as itself under drop-slowest (Q12), and names compared as `NOCASE`, which folds ASCII letters only.

`racing/services/standings.py` reads an event with a few ORM queries. `standings_snapshot(event)` returns the standings, and its `speed_awards`, computed from the rows as they are. It caches nothing: reading the rows is most of the time (8.8 ms of 11.6 ms for 200 racers and 1200 results on SQLite, measured with `tools/time_standings.py` on an i7-10510U laptop), so a cache would save little even for the award kiosk's 0.5 s `award.current` poll. The ladders and orders it returns are tuples and read-only mappings. `current_award(event)` resolves `RaceState.current_award_key` for speed awards. `racing/services/lane_bias.py` holds `lane_bias(event)`.

`racing/services/rounds.py` holds `new_round_roster(source, top, bucketed, extras)`, the service behind `roster.new`. The source is `FollowOn(round)`, `FromAggregate(group)` or `NewAggregate(name, groups, subgroups)`; a new aggregate becomes the `full-field-calc` group, as in PHP. In one transaction it makes the round or clears its roster, cuts the standings, and enters the qualifiers, then the extra racers the race coordinator allowed in (D32), which never take a qualifier's place. When the roster would be empty it fails with `no_racers` and changes nothing. `playlist_finalists(extras)` is the `finalists_for` the playlist services take, with each final's extras keyed by its group and round number, so no other final gets them. It returns the racers with the cut's concerns, for the intermission to show (D28). Both also enter the racers `racing.services.finals` allowed into the round, read from their `FinalRequest` rows at every build, so `roster.new`, the playlist activation and the D27 rebuild all keep them.

`racing/services/finals.py` owns the allowed racers of a final and the finalist suggestions (#103, D32). A racer who passed check-in after the group's round 1 ended, with no round 1 result, asks for a place with `request_final_place(racer)`, which makes a `racing.models.FinalRequest` keyed on the group and sets the racer not eligible for speed awards (D33). A racer whose round 1 still has unraced heats is refused with `late-racer`, and joins round 1 with Add to schedule instead. The race coordinator calls `allow_final_request` or `decline_final_request`, and can still allow a declined request. An allowed racer goes into the next round the group races in, its round 2 final (#20) or a combined round drawn from it, whichever was made first and has heats left to run (D44). A racer allowed after the final has run goes into a later combined round, or into the next round built. A request is spent on the first round it puts the racer on: `FinalRequest.placed_round` names that round, every rebuild of it keeps the racer, and no later round takes the racer. Declining clears it. A combined round that draws from subgroups takes only racers of those subgroups. Allowed racers follow the qualifiers in the order they were allowed. A request stops counting once its racer moves to another group or the racer's check-in is reverted (D36), and allowing such a request is refused with `wrong-group` or `not-checked-in`. Allowing into a final that already has a roster adds the racer to it with no heats, so the race coordinator fits the racer in with a reschedule preview and Add to schedule; allowing never writes a chart. Every final keeps the cut it was built with, from `roster.new` or its playlist step, in `Round.cut_top` and `Round.cut_bucketed` (D43). `finalist_suggestions(final)` compares that cut of the round before the final with the final's roster less its allowed racers, and returns the racers to add and to remove without changing anything; it never names a racer with an award setting. A round made without a stored cut, as before D43, fails with `no-cut`. `add_to_final` and `remove_from_final` act on a suggestion. An added racer keeps its award settings and has no heats until Add to schedule, and a removed racer's unraced heats become byes at the next reschedule. `poll_finals(event)` is the dashboard's poll field (#41): the open and declined requests that still apply, and the suggestions of each final with a raced heat, or `"failure": "no-cut"` for a final with no stored cut.

Award eligibility follows owner decisions D33, D34 and D35:

- A racer has two award settings. `Racer.exclude` is "not eligible for any award", and `Racer.not_eligible_for_speed_awards` is new. The legacy API reads and writes `exclude` only.
- Every award unit lists the partitions its awards can go to: the pack, each group (aggregates included), each subgroup, and later each judged award (#33). `awards.models.AwardPartition` stores a list only where it is narrowed, and `awards/services.py` reads and sets them. No stored list means every partition, those added later too; a narrowed list keeps exactly its partitions; deleting a partition deletes it from every list, and a list left empty goes back to all partitions. The legacy API never writes the lists, and only `award.winner` reads them.
- A racer who cannot win a ladder's speed awards keeps the standings rows, marked in `Row.not_eligible` with the reason, and takes no place and adds no `T` mark there. Every other place, ladder, speed award and finalist is then what PHP gives with that racer removed. A racer whose partition a unit's list leaves out is marked only in the ladder that unit's awards read, and keeps every other place. The `full-field-calc` group's award ladder is the pack's.
- A cut skips any racer who cannot win the speed awards of the group the new round is for, and takes the next racer. It reads that group's list, never the pack's. `racing/engine/standings/eligibility.py` holds the one rule the ladders, the awards and the cut share.

`racing/engine/tests/test_standings_parity.py`, `test_speed_awards_parity.py`, `test_ordinals.py` and `test_lane_bias.py` compare the engine with every PHP standings, award and engine fixture, and `racing/tests/test_finalists.py` replays every `roster.new` and playlist cut of the shell suite. To time `standings_snapshot()` and the speed awards on a 200-racer event with 1200 results:

```sh
export DATABASE_URL=sqlite:////tmp/standings-timing.sqlite3
uv run python manage.py migrate -v 0
uv run python -m tools.time_standings
```

## Awards, judging and presentation

`legacy_api/handlers/awards.py` serves `award.edit`, `award.delete`, `award.order`, `award.adhoc`, `award.winner`, `award.import`, `award.present`, `award.calc-rule`, `award.xbs`, `query=award.current` and `query=award.list` (#33). The writes are in `awards/editing.py`, which takes the `RaceState` lock first and fails with `AwardFailure` and PHP's code, and the replies in `awards/listing.py`, which builds `json_out_awards()` and `award.current`.

- `award.winner` keeps PHP's checks for every judged award: `ineligible` for a racer not eligible for any award (`exclude`), then `wrong-class` and `wrong-subgroup`, an aggregate checked through its groups and its own subgroups. A racer who is not eligible for speed awards can still win a judged award (D33). A racer whose partition the award's partition list leaves out is `ineligible` too (D35).
- `query=award.current` answers anonymously, for the award kiosk (D5), and resolves a `speed-` key through `racing.services.standings.current_award`. It caches nothing, as the standings section above explains. `query=award.list` needs a login.
- The ballot endpoints (`ballot.open`, `query=ballot.get`, `vote.cast`, `query=ballot.results`, #54) are `legacy_api/handlers/ballot.py` over `awards/balloting.py`. The voter is a racer's voting token (#206, D86): every racer has one (`Racer.voting_token`, a random GUID), and every phone holding it edits the same one ballot. The vote link `/vote/code/<token>` puts the token in the session and redirects to `/vote/`; on `action.php`, `ballot.get` takes it as `voting_token=<GUID>`, and later calls in the session use it. `ballot.get` and `vote.cast` refuse a session with no token of a racer of the active event with `no-token`, as they do a call whose `ballot_key` is not that token's (the vote page sends the key of the ballot it loaded, so a tab changes only that ballot), and a caller's `ballot_code` is ignored (S15). The ballot password gates nothing; its setting is still stored, listed and carried in snapshots. The `Voter` row is named by a SHA-256 of the token; #54's session-named rows and a deleted racer's ballot keep counting. `vote.cast` refuses a racer who cannot win the award, or one named twice, with `ineligible` (S14). `ballot.results` needs `JUDGING` (S16). `ballot.open` takes only `open` and `closed` (C55). `ballot.get` adds the voter's row on its first call, closed or open, as PHP does (`query.ballot.get.inc:22`, `voterid.inc:18-23`).
- `/vote/` (`vote.php` answers with a 301, D20) is the voter's page, anonymous; a racer's voting code is its login (D86), where `vote.php` asks for the ballot password. Without a valid token it asks the voter to scan a code; a bad vote link answers one 404 page for every kind of bad code. It reads `ballot.get`, posts each change to `vote.cast`, and polls `/ballot/status`, which answers only `{"balloting": "open"|"closed"}`, every 5 s (S2). Each award's racers are `Eligibility`'s (S14, D35). The judging page's Manage ballot sheet has the open switch, each award's votes per ballot and its tally with Choose; its ballot password field is gone (D86).
- Each racer's card on the check-in page opens a Voting code sheet (#206, D86), the QR code of the racer's vote link, for a logged-in role that holds `CHECK_IN_RACERS` itself; a phone holding only the check-in link's grant (#16) does not see it. A Django snapshot carries each racer's token in a `votingtoken` column, and a load keeps it (D87); a file without the column gets new tokens.
- Differences from PHP, accepted in D58, are A1 to A5 in `deviations.json`: a pack-wide award lists `classid` and `rankid` 0, never PHP's null (A1); a `class_and_rank`, `full-field-calc` or award key PHP would store unchecked is refused (A2, A4, A5); and `award.present` with no parameters answers success (A3).

`legacy_api/tests/test_awards_parity.py` replays `capture/scenarios/17-awards.sh` through these endpoints, and `WRITE_DEVIATIONS=1` rewrites its entries.

## Photos, slides and replay video (#35)

`media/photos.py` ports `PhotoRepository` and `PhotoRender`. `photo.php`, `image.php` and `slide.php` answer at the root and under `/derbynet/`, to anyone, with PHP's cache headers. `media/tests/` holds the tests, and the photo and slide shell suites run against Django in CI with `DERBYNET_BACKEND=django`.

- The upload is stored byte for byte, so `original`, `cropped` and a racer's photo serve it unchanged until the photo is cropped or turned (#8). Every decode applies the EXIF orientation first, so renders, crops, autocrop and rotation see the photo upright, and renders carry no orientation tag (#73). A crop box is in the upright frame of the `work` render. `photo.rotate` stores the turn in `media.PhotoRotation`, keyed by folder and file name, and a turned original is served from `0-rotated`.
- Renders are made on first request under a per-file lock, in PHP's folders (`0-cropped`, `0-work`, `<W>x<H>`), with PHP's truncated sizes. Only the sizes in `photos.ALLOWED_BOXES` are made. Any other size gets the largest allowed render that fits inside it, so a client can't create folders.
- A racer with no photo, or whose file is missing, gets `media/data/1x1.png` (PHP's `website/img/1x1.png`) with status 200. `photo.php/info/...` answers 404 (S8).
- `photo.upload` decodes the file with Pillow and takes JPEG, PNG and GIF under a matching image extension, up to `DERBYNET_PHOTO_UPLOAD_MAX_MB`. `filename-change` names the stored file (C27). Autocrop finds the face with OpenCV's `haarcascade_frontalface_alt2`, or runs `DERBYNET_FACEDETECT` with no shell, and keeps PHP's crop math. A miss warns `No face detected for autocrop.` (#74). `media/tests/test_faces.py` holds OpenCV to PHP's miss count over `testing/data/headshots`.
- `photo.crop` needs `ASSIGN_RACER_IMAGE` (S19). `video.upload` needs `CONTROL_RACE` (D16), takes `.mkv` and `.webm` only, and is capped by `DERBYNET_VIDEO_UPLOAD_MAX_MB` (S20). It keeps the base name with its spaces and `&`, as PHP's `basename()` does, and drops control characters (#53). `query=slide.next` takes `classids` as integers only (S10).
- `image.php` and `slide.php` look in the event's `imagery` or `slides` folder, then the same folder under `DERBYNET_CONFIG_DIR`, then the image set the `images-dir` setting names, from `media/image_sets` (copied from `website/Images`).
- A file is written before the transaction that names it, and removed only after the transaction that stops naming it commits. P1 to P7 in `racing/engine/tests/golden.py` list the other differences from PHP, which wait for an owner decision.

## Standings differential test against PHP

`tools/standings_differential/` runs the real PHP standings, finalists and speed-award code and the Django engine in `racing/engine/standings/` on the same seeded random events, and compares every result row, ladder, catalog entry, class and rank key, finalist cut, speed award and `award.current` answer. It needs Docker and a local image with `php84` and the website at `/var/www/html`. From this directory, run:

```sh
uv run python -m tools.standings_differential [IMAGE] --controls
```

`IMAGE` defaults to `derbynet-local`. The run makes 2000 random events and 200 events for each targeted batch in `generate.py`, takes about two minutes, and exits 1 if any comparison differs. `--controls` also breaks the engine in a dozen seeded ways and checks that the comparison reports each. Each PHP run is a `docker run --rm` container named after `--name-prefix`, with no volume. pytest does not run the tool against PHP, because CI has no PHP image.

The comparison counts three deliberate differences apart, Q7, Q8 and Q22 (#20). A key whose place ends in two or more letters, such as `speed-1ab`, names the 28th award of a tie in Django, where PHP reads its last letter only. It counts as Q22 only when Django answers with the award its letters name: as in PHP, a key counts the awards of its place that match its ids, every group's and subgroup's when it has none. An event counts as Q7 only when a model of PHP's award loop, changed only in its tie indexing, gives Django's awards one way and PHP's the other. A `current_award_key` with an oddly written number, such as `speed-02` or `speed-2- 1`, is compared like any other: the engine reads it with PHP 8's comparison rules. A key that makes PHP's `award.current` throw, such as `speed-x1`, is recorded as naming no award, which is what the engine answers. `racing/engine/tests/test_differential_controls.py` runs every seeded fault in CI against the engine's own answers.

## Inspect an event

The server has no Django admin (ADR-16). To see what one event holds, print its rows for every event-scoped model as JSON:

```sh
uv run python manage.py dump_event <slug>
```

The command only reads.

## Import a past DerbyNet event

`import_derbynet` loads one event from the PHP server as a new event. The source is an event folder's `derbynet.sqlite3`, at any schema version from 1 to 10, a file saved from `action.php?query=snapshot.get&photos`, or a zip from `export_event` (#212). The importer copies a SQLite source, with its `-wal` and `-journal` files, to a private temporary folder and reads the copy read-only, so the source folder is never written and can be read-only. A source with an unfinished write in its `-journal` is refused. Stop the PHP server before importing its database.

```sh
uv run python manage.py import_derbynet /path/to/2024/pack42/derbynet.sqlite3 --report report.json
```

| Option | Effect |
|---|---|
| `--event NAME` | The new event's name. Default: the source's folder name, `pack42` above. |
| `--photos-dir DIR`, `--car-photos-dir DIR` | Where to look for photos first. Then the source's `racers/` and `cars/` folders. |
| `--replace` | Replace the event of the same name. Its rows go, and after the commit its `racers/`, `cars/`, `videos/` and `logs/` folders go too. The new event starts with empty `videos/` and `logs/`. Without `--replace`, an existing name is refused. |
| `--time-zone ZONE` | The IANA time zone the PHP server kept local times in, such as `America/Chicago`. Default: this server's `TIME_ZONE`. The report records it. |
| `--accept-violations` | Keep the import when `check_invariants()` finds violations. Without it, they roll the import back. |
| `--report PATH` | Write the full report as JSON. A summary always goes to stdout. The path cannot be the source or its `-wal`, `-shm` or `-journal` file. |
| `--force-report` | Overwrite an existing `--report` file. Without it, an existing file is refused before the import starts. |

The report counts the rows read and imported per legacy table, and lists every row dropped and every value changed, with the reason.

The import copies photos into a new folder, `events/<name>.import-<token>` under `DERBYNET_DATA_DIR`, and points the event's photo, video and log directories at it in the same transaction as the rows. A killed import leaves either the old event with its folders or the new event with the new folder. The next import removes what a killed one left behind and lists it in the report under `recovered`. With `--replace`, the old event's folders are removed after the commit.

The tests read fixtures that `transfer/tests/fixtures/legacy/build.sh` made with the PHP server.

## Run both servers

From the repository root, first build the files the PHP pages need, as step 2 of the top-level `README.md` says (`ant generated`). Then run:

```sh
docker compose -f server/compose.yaml up
```

Compose starts three services. They share no database.

- `php` runs the `jeffpiazza/derbynet_server` image with `website/` mounted read-only, on port 8080.
- `php-setup` creates an event database for `php` on the first start, then exits. Without one, PHP redirects every request to `setup.php`.
- `django` runs `manage.py migrate` and then `manage.py runserver 0.0.0.0:8000` with `server/` mounted, so code edits reload.

Check that both answer:

```sh
curl -s 'http://localhost:8080/action.php?query=role.list'
curl -s -o /dev/null -w '%{http_code}' http://localhost:8000/health/
```

These variables change the defaults:

| Variable | Default | Effect |
|---|---|---|
| `DERBYNET_PHP_PORT` | `8080` | Host port for `php` |
| `DERBYNET_DJANGO_PORT` | `8000` | Host port for `django` |
| `DERBYNET_WEBSITE_DIR` | `../website` | The PHP document root to mount, relative to `server/` |

`docker compose -f server/compose.yaml down -v` stops the servers and deletes their data.

## Point a test script at either server

The scripts in `testing/` take the server's base URL as their first argument. Pass the PHP server or the Django server:

```sh
testing/login-coordinator.sh http://localhost:8080
testing/login-coordinator.sh http://localhost:8000
```

The Django server serves `/action.php` with PHP's dispatch rules and envelope. Each module in `legacy_api/handlers/` registers its endpoints on import, and every other name answers `unrecognized` until M3 ports it. The steps of `.github/workflows/server.yml` list the shell suites that run against Django. A suite is added there once it passes on SQLite and Postgres with no stand-in.

### Run the shell suites against Django

The suites reset the database, seed slides, and check the database invariants through endpoints that a real race must not expose. Set `DERBYNET_ENABLE_TEST_ENDPOINTS=1` on the Django server that a suite runs against. With it set, `test.setup` exists and `database.check` answers anyone. Without it, `test.setup` answers `unrecognized` and `database.check` needs `SET_UP`. The CI job `server` sets it for its shell-suite steps.

A new server has no event, and `reset-database.sh` needs one to reset. Create an empty active event first. The command does nothing when an event exists:

```sh
cd server
export DERBYNET_ENABLE_TEST_ENDPOINTS=1
uv run python manage.py migrate
uv run python manage.py create_test_event
uv run python manage.py runserver 127.0.0.1:8000 &
../testing/reset-database.sh http://127.0.0.1:8000
DBCHECK=1 ../testing/reset-database.sh http://127.0.0.1:8000
```

`DBCHECK=1` makes `testing/common.sh` call `database.check` before every POST. The script needs `curl`, `jq` and `xmllint`.

## Race-day load test (#37)

`tools/load_test.py` plays a race day's clients against a server. Each client sends its real request at its real rate, with its real login. This section is the one description of the script, and its docstring and `tools/load-run.sh` point here.

| Client | Request | Pacing | Login |
|---|---|---|---|
| 10 kiosks (`--kiosks`) | `query=poll.kiosk&address=load-kiosk-NN` | every 5 s, even while the last one is in flight (`kiosk-poller.js` uses a bare `setInterval`) | none |
| the same kiosks, showing now-racing | `query=poll` with `now-racing.js`'s `values`, the `roundid` and `heat` of the lineup shown (0 and 0 at first), and `row-height` | 0.5 s after each response | none |
| one timer | `action=timer-message`, as `derby-timer.jar` sends it | 0.5 s after each response, and a queued message at once | `Timer` |
| coordinator page | `query=poll.coordinator` with the heat it shows (0 and 0 at first) | every 2 s, skipping a tick while one is in flight | `RaceCoordinator` |
| replay station | `action=replay.message&status=0&finished-replay=0` | every 0.25 s, skipping a tick while one is in flight | `RaceCoordinator` |
| kiosk dashboard | `query=poll.kiosk.all` | 2 s after each response | `RaceCoordinator` |

Each kiosk is one browser: its two pollers share a session, and a request that overlaps another gets a connection of its own. The kiosks poll anonymously. The dashboard needs `PRESENT_AWARDS` and replay needs `CONTROL_RACE` (D16). `tests/test_load_test_live.py` checks both. `row-height` is what `now-racing.js` computes on a 1080p TV: 1080 px less about 100 px of banner and header, split over the lanes, less the photo cell's 7 px border. That is 238 for 4 lanes, and `--row-height` sets another value. A row height of 0 would let the server skip the photo work.

The timer talks as `derby-timer.jar` does (`HttpTask.java`, `Message.java`). It sends `HELLO`, answers the reply's `<query/>` with `FLAGS`, and sends `IDENTIFIED`. After that it sends a `HEARTBEAT` 0.5 s after each response. On `<heat-ready>` it waits `--stage-seconds` (1 s), then sends `STARTED` at once. When the slowest car is in, it sends `FINISHED` at once, with the heat's `roundid` and `heat` and a time from 2.5 to 4 s for each lane of the lane mask. So the timer sends a little more than 2 messages a second.

With `--setup`, the script first resets the event's database. It imports `--racers` racers (40) in `--groups` groups (4), checks them in, and schedules every round on the master schedule with `--lanes` lanes (4). It shows head shots on now-racing, points every kiosk at the now-racing page, and starts racing. When the schedule runs out, the script purges the results and races the schedule again from the first heat, so the timer races heats for the whole run. Those restarts are load a race day doesn't have, and the report counts them. Without `--setup`, the script uses the event as it is and never purges it.

```sh
uv run python -m tools.load_test --url http://127.0.0.1:8000 --setup --duration 300 \
    --pid <server pid> --max-p95-ms 300 --max-p99-ms 1000 --json report.json
```

The report is markdown, and `--json` and `--markdown` also write it to files. It gives:

- the machine, OS, Python and Django versions, and the run length;
- per endpoint, the requests, errors, 5xx responses, and p50, p95, p99 and maximum latency;
- each client's achieved rate against its target and against the rate the server's latency allows (expected: a client that waits a pause after each reply, or skips the ticks a slow reply covers, falls behind its target), and how late the script started its requests (lag);
- the `FINISHED` messages the timer sent and the server accepted, and the heats the server recorded (the `heats_run` of `poll.coordinator`);
- with `--pid`, the CPU and memory of that process and its children, and the host's CPU, read from `/proc`. `--pid` needs the script on the server's machine.

The script exits 1 on any of these:

- an error: a 5xx, another HTTP error, a failed connection, or a `failure` outcome;
- a `database is locked`;
- a refused or unrecorded `FINISHED`, or, with `--setup`, no heat finished;
- a p95 over `--max-p95-ms` or a p99 over `--max-p99-ms`, on `poll`, `poll.kiosk`, `poll.coordinator`, `poll.kiosk.all`, `replay.message`, or the timer's `HEARTBEAT` and `FINISHED`, counted only for an endpoint with at least 20 requests.

It exits 2 when setup fails. Ctrl-C stops it early and still prints the report. It uses only the standard library.

When a check fails, the report names the likely limiting resource from the samples, with these rules:

| Rule | Named limit |
|---|---|
| any `database is locked` | SQLite's write lock |
| host CPU mean 75% or more, or a 1 s peak of 95% or more | CPU |
| server RSS grew by at least 50 MB and a quarter of its starting size | memory |
| a client's p95 lag over 100 ms, or under 90% of its expected rate | the load script itself, short of CPU |

When no rule matches, the report says nothing stood out. Without `--pid` it also asks for one.

### The race-day run on the desktop server

`tools/load-run.sh` serves Django as production will (ADR-08), then runs the load script against it. It uses a fresh SQLite database under `var/` and refuses to run unless SQLite is in WAL mode. It serves the database with gunicorn from the `serve` dependency group, which `uv.lock` pins, with `DEBUG` off. It starts 4 sync workers, the Docker image's `GUNICORN_WORKERS` default (`server/docker/README.md`) until this run sets it, and `DERBYNET_LOAD_WORKERS` changes it. On the desktop server that serves the race (D63), after `uv sync`, run:

```sh
server/tools/load-run.sh 30
```

It runs for 30 minutes at the #37 thresholds, p95 300 ms and p99 1 s. It writes `server/var/load-report-<time>/load-report.md`, ready to paste into #37, with `load-report.json` and gunicorn's log next to it. A second argument sets the report folder. The first run downloads gunicorn. The load script runs on the same machine as the server, as the report notes, so its CPU counts in the host CPU row.

## Legacy handlers

A handler lives in `legacy_api/handlers/` and registers under its exact PHP name with `@action(...)` or `@query(...)` from `legacy_api/registry.py`. Each declares its `permission`, a `Perm` from `accounts/permissions.py` or an `Access` value. The dispatcher checks it against the session's `role` and `permissions` keys before the handler runs. A handler resolves every id from a request with `ctx.resolve(Model, raw_id)`, which finds rows of the active event only, and writes through services, never the ORM. Each new endpoint adds a request to `LEAK_REQUESTS` in `legacy_api/tests/test_event_leak.py`. An endpoint whose reply differs from PHP's on purpose lists each difference in its `divergences`, as `<id>: <what>`, where the id is a row of #64, an owner decision or a quirk of #20.

## Roles and logins

Roles are rows of `accounts.Role`, with hashed passwords and PHP's permission bits (ADR-07, ADR-16). A new database starts with PHP's five default roles and passwords, which `testing/default.passwords` lists. A login stores the role name and its bits in the session. A session with no login holds the bits of the anonymous role, the one named `''`. Before the first event exists, every session also holds `SET_UP`. `Access.LOGGED_IN` admits only a role that has a password. Anyone can log in as `Timer`, because its password is empty, so a timer handler requires `TIMER_MESSAGE` instead. A logout clears the whole session.

A session keeps the bits it got at login. A role edit or an `import_roles` run does not change a session that is already logged in, until that session expires after 24 hours. PHP behaves the same way.

To keep the roles and passwords of a PHP install, import its `config-roles.inc`. The import replaces every role:

```sh
uv run python manage.py import_roles /path/to/local/config-roles.inc --dry-run
uv run python manage.py import_roles /path/to/local/config-roles.inc
```

`--dry-run` prints each role and its bit mask and writes nothing. When the file holds PHP that the command cannot read, it runs `php` instead, if `php` is installed. That executes the file as PHP, with `--dry-run` too, so import only a file you trust.

Pages log in at `login/` and log out with a POST to `logout/`. A manager page takes its permission from its navigation registry entry (see "The manager UI shell"), which applies `page_requires()` from `accounts/views.py`: a visitor without it goes to `login/?next=<page>`, and an htmx request gets 403. A mobile check-in link is `mcheckin.php?tok=<make_mcheckin_token()>`. It grants check-in, revert and photo upload to the phone's session, and expires after 60 minutes.

A POST to `/action.php` that carries an `Origin` header for another site answers `notauthorized`. The server's own origin and the origins in `DERBYNET_CSRF_TRUSTED_ORIGINS` pass. Hardware clients send no `Origin`.

Behind a proxy that ends TLS, the server takes its own scheme from the `X-Forwarded-Proto` header. If the proxy does not send that header, the server thinks it serves `http`, and every browser POST to `/action.php` answers `notauthorized`, logins included. Set the proxy to send `X-Forwarded-Proto: https`, or set `DERBYNET_CSRF_TRUSTED_ORIGINS` to the public origin, such as `https://derby.example`.

## The manager UI shell (#40)

The `ui` app holds the base of every M4 page: `ui/base.html`, the CSS build, the vendored htmx, Alpine.js and SortableJS, the #39 components, the navigation registry, home and login.

- **Navigation registry.** `ui/navigation.py` lists one `NavEntry` per manager page: its URL name and path, its permission, its section (Before, During, After, Other), its phone rank per role (D20), and the ticket that builds it. The registry makes each page's URL with the entry's guard, and the home page, the desktop sidebar, the phone bottom nav and its More drawer show an entry exactly when that guard lets the visitor in (C36). A page whose ticket has not landed is a placeholder. To build a page, set the entry's `view`; give each extra URL of the page, such as a polled partial, the same guard with `@requires_page("<key>")`. The guard sends a page request without the permission to `login/?next=` and answers an htmx request with 403 and a toast. `ui/tests/data/role_nav.json` holds what each default role sees.
- **Old page URLs.** `ui/redirects.py` builds the 301s from the registry (D20): once an entry's `view` is set, its `php` page redirects to the new page, query string kept, at the root and under `derbynet/`. A placeholder never takes its PHP URL. A `php` value with a query string, such as `photo-thumbs.php?repo=head`, is no URL path, so the ticket that builds it adds a view for the PHP path that reads the query. `EXTRA_PAGES` holds PHP pages that are not registry pages.
- **CSS.** `ui/tailwind/app.css` is the Tailwind input, and `ui/static/ui/app.css` the committed, minified build. After changing classes in a template, run `uv run python manage.py build_css` and commit the CSS. The build uses the Tailwind standalone CLI, pinned by version and sha256 in `ui/css_build.py`, never Node. `--fetch` downloads the CLI once into `~/.cache/derbynet/` (or set `DERBYNET_TAILWIND` to a binary), and the build itself then needs no network. `--check` exits 1 when the committed file is stale. The `ui` CI job runs the same check as `python -I ui/css_build.py check`, in a bare Python container with no Django, no network and no Node. An app whose templates use Tailwind classes adds an `@source` line to the input.
- **Front-end libraries.** `ui/static/ui/vendor/VENDORED.md` lists each file, its version, source URL and sha256, and `ui/tests/test_vendored.py` checks them. Nothing loads from a CDN (`test_vendored.py` scans every template). SortableJS loads only on a page with a sortable list.
- **htmx defaults.** `ui/base.html` sends the CSRF token in `hx-headers`, swaps nothing on a 204, and swaps a 403 or 422 into the `#toasts` region whatever the request's target. `ui.responses.service_error(request, message)` is the 422 toast a view returns when a service refuses. `{% poll_trigger 2 %}` polls a section every 2 s and pauses while a sheet is open or a field in the section has focus.
- **Components.** `ui/templates/ui/components/` holds the #39 catalog. Wrapping components take a body with `{% component "sheet" name="x" title="..." %}...{% endcomponent %}` (`{% load ui %}`): sheet, confirm sheet, card list, card, filter bar and sortable list. The others are includes: switch, segmented control, search field, status pill, stepper, toast and icon. With `DERBYNET_DEBUG=1` or `DERBYNET_ENABLE_TEST_ENDPOINTS=1`, `components/` shows them all.
- **Default passwords.** Every page shows a logged-in role a banner while a role keeps the password `accounts/defaults.py` seeds (D16). Each role stores whether it keeps that password (`Role.keeps_seeded_password`), which `Role.set_password` sets by comparing the new password with the seeded one, so no page hashes for the banner (#441).
- **Server URLs.** `ui.server_urls.preferred_urls(request, use_https=False)` ports PHP's `preferred_urls()`: the URL in `<config dir>/config-url` when that file exists, else one URL per host address, or the `Host` header behind a proxy.
- **Session and database writes.** Page, sheet and poll views never write the session (#15) or the database (#41). `ui/tests/test_every_view.py` sends a GET to every `ui` URL under `ui.tests.sessions.no_session_writes()` and `ui.tests.db.no_db_writes()`, and sends every URL junk in each parameter its module names, failing on a 500. A new URL is covered once it exists.

### Browser tests

The Playwright tests live in `ui/tests/browser/` and run only with `-m browser`:

```sh
uv run playwright install chromium
uv run pytest -m browser ui
```

Each test that takes `page` runs on a phone (390x844, touch) and a desktop (1280x800) against pytest-django's live server. A test that runs at one size is marked `@pytest.mark.sizes("desktop", reason=...)` (or `"phone"`), and collection deselects its other size before any page opens, so `--collect-only` lists no case at that size; a mark that names no size, a size not in `SIZES`, no reason, or a test with no page stops the collection (`split_by_size` in `ui/tests/browser/conftest.py`, `ui/tests/test_browser_sizes.py`). A `pytest.skip` on `page.size` in a test's body, or in a helper under `ui/tests`, fails `ui/tests/test_browser_size_skips.py`, since it runs after the page has loaded (#366). A page error, a console error, a failed request for a static file, or an `alert()` fails the test, unless it calls `page_errors.allow(pattern)`. A click, tap or check on a control that a toast overlaps, or comes within 48 px of above or below, fails at once: Playwright clicks the centre, which a toast over the control's edge missed locally and hit on CI's fonts, and CI's fonts also move the page by up to 32 px (#212 retro, PR #223). Chromium draws `system-ui` in fontconfig's `sans-serif`, which is DejaVu Sans on Ubuntu 24.04 with Playwright's fonts, as on CI, and Noto Sans where Noto is installed; `DERBYNET_BROWSER_FONT="DejaVu Sans"` makes Chromium draw `system-ui` in the family it names, and refuses a family that is not installed (`font_config` in `ui/tests/browser/conftest.py`, checked by `ui/tests/browser/test_harness.py`). With it, #273's 1280x800 "Heat 100" failed as on CI and passed without it (#273 retro). Close them first with `dismiss_toasts(page)`. `login(role)` logs in through the login page, `shoot(page, name)` saves a screenshot under `DERBYNET_SCREENSHOT_DIR` (default `var/screenshots`), and `assert_accessible(page)` fails on any serious or critical axe-core 4.10.3 violation. `test_smoke.py` opens every registry page for each default role at both sizes, so a new page is covered once its entry exists. The `ui` CI job runs them on SQLite and on Postgres and uploads the screenshots as the `ui-screenshots` and `ui-screenshots-postgres` artifacts. To run them on Postgres locally, run `tools/pytest-postgres.sh -m browser ui`. htmx binds swapped-in `hx-*` attributes when the swap settles, and the page settles at once (`defaultSettleDelay` 0, checked by `test_htmx.py`), so a control is live as soon as it shows. Call `htmx_settled(page)` before reading what a request changed. To load a page on a paused clock, call `pause_clock_at(page, at)` (`ui/tests/browser/helpers.py`) before the page's first `goto`, never `page.clock.install(time=at)` then `pause_at(at)`: the clock runs from its install, so once the two calls are more than a moment apart, as under load, `at` is in the past and `pause_at` fails "Cannot fast-forward to the past" (#317, #348). The helper installs the clock a minute before `at`, and refuses a page that has loaded. When a test returns, the harness stops every timer in every tab, closes the context's other tabs, and waits for the requests in flight before any fixture tears down. Close a second tab with `close_tab(page, tab)`, which waits for its requests: a tab closed with one out fails the test, and `ui/tests/test_browser_tab_close.py` finds a plain `tab.close()`. A probe that holds a document's response at the server stalls the next `frame.evaluate` on that frame, the harness's own `stop_timers` and settle included, since Playwright waits for the frame's pending navigation; the document then commits inside that call, not where the probe meant, and each case waits out the hold: #531's first probe took 10.9 s a case and showed nothing (#531 retro). To hunt a flaky browser test, repeat it under load: `tools/pytest-under-load.sh --postgres --flake-ticket -m browser -n 4 --count 25 -k phone <test>` (pytest-repeat; the repeat count joins the test id, so select the size with `-k`). A flake ticket's load runs, its hand-off's included, pass `--flake-ticket` (D122, below): `plan/bin/affected-tests --flake-ticket` prints it on each of the script's lines. A changed test file that is no flake repeats at the count `plan/bin/affected-tests` gives: 25 when it involves timing (a poll, a timer, an animation, a network race, a fake clock), 5 per font for a deterministic layout or measurement test (owner, 2026-11-11), except for a kiosk file (`ui/tests/browser/test_kiosk*.py`), whose repeats under load, a flake ticket's whole-file 25 included, run in the default font only, while its one `DERBYNET_BROWSER_FONT="DejaVu Sans"` run is the hand-off's, with no load and no `--count`, through `tools/pytest-under-load.sh --no-load` (D133, D138), and none when the file's diff only moves top-level code, unchanged, into a module it imports (D97; the tool prints "import-only (D97): none", and a flake ticket keeps its 25). The script starts and stops its own busy loops and keeps pytest's whole output and a junit file under `var/load-runs/`, or a new folder named by `DERBYNET_LOAD_RUN_DIR` (it refuses one that holds files); run it in the background, never under `timeout` or through a pipe, and wait on its last line, `pytest exited N`. `-h` or `--help` among the script's own options (`--postgres`, `--loops N`, `--flake-ticket`, `--no-load`, read before any refusal, so through a pipe too) prints its usage and exits 0 with no lock taken; after the first pytest argument it reaches pytest, which then runs under load (#434 retro, `tests/test_pytest_under_load.py`). One load run at a time holds the machine: the script takes an exclusive lock on `~/.cache/derbynet/load-run.lock` (or `DERBYNET_LOAD_LOCK`), and a second run waits for it, printing the holder's pid, folder, commit and arguments, then `Got the load lock after N s`; start it in the background and wait on its notification rather than asking for a slot. Waiting runs take the lock in turn: each joins a line (`LOCK.line/`, `tools/load-lock-line.sh`), prints its place and the runs ahead of it, again whenever that changes, and a waiter that died leaves the line (#417). The line serves every hand-off under `tools/hold-load-lock.sh` before any load run, and each kind in the order it came, so a hand-off waits for the holder and the hand-offs ahead of it only (#419). The run first in line tries the lock once a second, so the lock may stay free for up to 1 s after a release. While a run from a branch cut before #419 waits in the line, every run keeps the order runs came in, as that run does. A run from a branch cut before the line takes the lock outside it, so it may go ahead of the line, but never runs beside a holder. A SIGKILL frees the lock, since only the script holds it. When every failure and error in its junit file is `net::ERR_NETWORK_CHANGED`, the network changed under the run, as another project's container joined or left a Docker bridge. A failure counts only as a raised Playwright error, whose junit message starts `playwright._impl._errors.Error: Page.goto: net::ERR_NETWORK_CHANGED at http://...` (after pytest's `failed on setup with "` for a fixture's), or as the browser harness's own teardown assert (an error `failed on teardown with ...` whose traceback ends at `ui/tests/browser/conftest.py`) whose every item is `'request failed: http://... net::ERR_NETWORK_CHANGED'` or Chromium's console line for one, `'console: Failed to load resource: net::ERR_NETWORK_CHANGED'`, with at least one request and no more console lines than requests (the assert prints every item, one per line, since pytest's own diff names only the first of several; #366's load runs listed a console line after each request, and until #366's retro no teardown that lists one could start a rerun): the bare text, which an assert can print, never counts. A run that starts no rerun names each failure that is not a changed network, by its test, and says when that test also failed on one. The script then prints the kernel log's veth lines over the run and reruns the failed files alone, with no busy loops and `-n 0` (or none beside `-p no:xdist`), before it frees the lock, with the run's database, font and `-m`, `-k` and `-p` options, into `rerun.log` and `rerun-junit.xml` beside the first run's files (`tools/network_changed.py`, D122). A failure of any other kind starts no rerun, and neither does a run given `-x` or `--maxfail`, which stopped before every test ran; only a first run that exited 1, tests that ran and failed, can be passed, and any other status stays (#506 review). With veth lines in the window and a clean rerun the script exits 0, and the run counts as passed for D101's repeats only; its last line still says `pytest exited N` with the first run's status, then `the script exits 0 (D122)`. A veth count of 0 or one it can't read, a failed rerun, and `--flake-ticket` keep pytest's status. `--no-load` runs pytest once with no busy loops, whatever `--loops` says, for a hand-off's browser step: `plan/bin/affected-tests` prints each `-m browser` line, the DejaVu Sans one among them, as `tools/pytest-under-load.sh --no-load ...`, so a step that fails only on `net::ERR_NETWORK_CHANGED` reruns its failed files alone, on the same conditions, and a clean rerun passes the step, its last line ending `the script exits 0 (D138)`; a flake ticket's hand-off passes `--flake-ticket` too, as `plan/bin/affected-tests --flake-ticket` prints it (D138, amending D122). #499's hand-off lost a 19-file browser step to it, and the lead reran the whole step by hand. It waits in the line as a hand-off, ahead of the load runs, and under a holder of its own lock, such as `tools/hold-load-lock.sh`'s COMMAND, it runs under that lock, with no wait and no holder lines of its own. The lock needs `flock(1)` from util-linux (`brew install flock` on macOS), and the script refuses to start without it. A hand-off's runs without load, which run alone, go through `tools/hold-load-lock.sh COMMAND ...` (`-h` or `--help` as its first argument prints its usage; it takes no option, so a first argument starting with `-` is refused with exit 2 and no lock, since no COMMAND starts with `-`: #434's `--help` once queued on the lock to run a command named `--help`): it waits in the same line, ahead of the load runs, holds the lock while COMMAND runs, so the next load run waits for it, and lets COMMAND's pytest name no holder. #350's hand-off polled for a free lock and waited about 2 h, since #348's queued load runs took it again within seconds (`tests/test_pytest_under_load.py`). A load run started under it is refused, since it would wait on it for ever: run the repeats after it. A `--no-load` run under it runs under its lock (D138). Every other pytest run that runs tests names a held lock in its header and summary (`load run: ...; results beside it are not clean`); `--collect-only`, `--setup-plan` and `--setup-only` runs name nothing, since #316's hand-off failed beside #317's load run at a load average of 35 (#316 retro). Each browser test, its fixtures included, fails after `BROWSER_TIMEOUT` (300 s, in `conftest.py`, pytest-timeout), so a hang ends the run; `--timeout N` sets every test's bound instead and `--timeout 0` turns it off (#247 retro). The bound fires once, so after it the harness reads nothing more from the page and closes its context: a read of a page frozen in a script loop would wait for ever (#250 retro). A run with no xdist takes `-n 0` or `-p no:xdist`; `tests/test_no_xdist_fixtures.py` fails a fixture that needs xdist's `worker_id`.

#### Load runs on CI (#415)

`.github/workflows/ci-load.yml` runs the load commands `plan/bin/affected-tests` prints for a head on GitHub's runners, with each `--count N` split into shards of at most 5 that run at once, where the laptop's lock runs one load run after another. Start it on a pushed head, from the repository's root:

```sh
gh workflow run ci-load.yml --repo PorkChopExpress86/derbynet -f sha="$(git rev-parse HEAD)"
```

The run is named `CI load at <SHA>`. For a flake ticket on a browser test file, whose whole-file 25 with `--flake-ticket` is the evidence D101 and D122 ask, add `-f flake_ticket=true`: the run is named `CI load at <SHA> (flake ticket)`, and it passes `--flake-ticket` to each shard. At a head whose `tools/pytest-under-load.sh` predates the flag the plan step fails with an error line saying to merge master into the branch, so no run named for a flake ticket lacks it. When `affected-tests` prints no load command, as for a flake ticket on a test file that is no browser test, which D85, D101 and D122 set no repeats for, the plan step fails with an error line that names the local `tools/pytest-under-load.sh` command for the repeats the ticket asks (#529 retro). `plan/bin/pr-evidence N --check BODY.md --pr <PR>` accepts either name, and with `--flake-ticket` it accepts only the second. Every input but `sha`, `flake_ticket` and `per_shard` makes the run a trial, named `CI load trial at <SHA> (...)`, which `pr-evidence` does not accept, since it did not run what `affected-tests` prints for the head:

- `-f files="server/ui/tests/browser/test_kiosks.py"` feeds those files to `affected-tests --stdin` instead of the diff, for a master head or a head before a fix.
- `-f base=REV` names another BASE than `origin/master`.
- `-f count=N`, `-f loops_per_cpu=N` and `-f workers=N` (pytest's `-n`) replace the count, the busy loops per CPU and the workers.

`-f per_shard=N` sets the shard size and keeps the name, since the shards' counts still sum to each command's.

`plan/bin/ci-load`, from the workflow's own commit, checks the inputs, plans the shards, checks each shard's font, samples its load average and sums the run. The plan job runs it and `affected-tests` on Python 3.14, which `affected-tests` needs to parse the head's tests; the shard and summary jobs run it on the runner's `python3`. The tests are the head's.

Each shard runs the head's `tools/pytest-under-load.sh` with its own lock file and two busy loops per logical CPU (8 on a 4-CPU runner), twice the laptop's 8 loops on 8 threads. At one per CPU, #224's flake at its pre-fix head passed 25 counts on CI where the laptop failed it 2 to 3 times in 50; at two it failed 8 times in 50 (#415's sweep). The shard uploads its `pytest.log`, `junit.xml` and the script's exit code as an artifact named after the shard, kept 7 days.

A command that names no font draws Noto Sans, the laptop's `system-ui` font: the shard installs `fonts-noto-core` and fails unless `fc-match sans-serif` gives Noto Sans. A line that is no `tools/pytest-under-load.sh` command, or one that passes `--no-load`, such as the hand-off's browser lines and D133's DejaVu Sans run once with no load (D138), is listed as skipped in the summary.

The summary job adds up the shards, names the head, each command and its count, and fails when any shard's script exited non-zero or left no exit code. A PR body cites a passed run at its head as `- CI load: <run URL>`, which `plan/bin/pr-evidence N --check BODY.md --pr <PR>` checks against GitHub: master's workflow, its first attempt, the PR's head, no trial, and for a flake ticket (`--flake-ticket`) the `(flake ticket)` run. CI load is extra evidence until the owner amends D85: it replaces no local load run.

### The race dashboard (#41)

`ui/dashboard/` is the race dashboard, the D64 layout A: a sticky card with the current heat and its three large buttons, the other heat controls and the timer and replay status, notification cards, the not-added list (D36), final requests and finalist suggestions (D32), the playlist intermission (D12), and the round cards.

- `presenter.present(payload, extras)` turns the coordinator payload (`racing.services.polls.coordinator`) and what the payload lacks into the template context. It reads no database, so `ui/tests/test_dashboard_golden.py` renders PHP's recorded payloads with it. `state.build()` reads the rest through the racing services.
- The live region polls `dashboard/live/` every 2 s and sends the heat it shows, the hold of a finished heat (10 s, as `coordinator-poll.js` holds it) and a signature of what it shows. The view answers 204 while the signature matches. The seconds since the timer and the replay client called are left out of the signature and count up on the page. The page and its poll write neither the session nor the race state: a finished playlist step's scene comes due at the next kiosk poll, which applies it before it reads the scene, as PHP's `query.poll.kiosk.inc` does (`test_the_page_and_its_poll_leave_a_due_playlist_scene_to_the_kiosks`).
- Every control posts to a view under `dashboard/` that calls a racing service, and answers with the live region out of band and a toast, or a 422 toast. Sheets load their body when they open, outside the live region. Discard names the round and heat on screen and calls `results.discard_heat`, which returns what it cleared under the race-state lock, and its Undo calls `results.restore_results`.
- The dashboard polls its own view behind `CONTROL_RACE` and never reads `poll.coordinator`, so it needs no login-only feed (D52, `test_the_dashboard_never_reads_the_legacy_coordinator_feed`).

### Results, standings, history, imports and exports (#49)

- `ui/results/` is results by racer, public as kiosk data (#15, D5, D70), over `racing.services.racer_results`: one card per racer per round with each heat's lane and time, place under points racing, or "--", and "DNF" beside a 9.999 (D42). `?racerid=` is parsed as an integer, where PHP put it into SQL (S13). The rounds poll every second and answer 204 while a hash of their rendering holds.
- `ui/standings/` is the standings catalog as a select and the chosen presentation as a ranked list, public (D5). Places and marks are `standings_snapshot()`'s: a racer not eligible (D33) or outside the ladder's award list (D35) is listed in score order with no place. `Snapshot.heat_times(round, racer)` gives each heat with `dropped` for a lane closed in that round, which the card strikes through (D37).
- `ui/history/` is the Retrospective: the lane bias card and the timeline by the hour, behind CHECK_IN_RACERS, with `?debug` (every logged request) for SET_UP. `legacy_api.history_formatter.history()` reads the log through `transfer.action_log.resolved_log()`, which maps an imported row's legacy ids to new ids through `transfer.LegacyId`; an id with no entry becomes an `Unmapped` marker, shown raw with "(old id, not imported)" where the log never named it.
- `ui/imports/` is one page per kind (roster, awards, results). The browser reads the file with SheetJS 0.13.5, PHP's own build, loaded only there, with PHP's encoding select, worksheet select and header row switch; a results file is read with `raw` so its completion times stay text. Columns map to fields by a select each, filled in from header names. `transfer.batch_import` previews the rows (new partitions with case ignored, D34; repeated car numbers; missing required fields) and imports them through the per-row services of `racer.import`, `award.import` and `result.import`, each row in a savepoint of one transaction: any failing row rolls the whole file back, and every row's error is listed (D69, a deliberate difference from PHP). The legacy endpoints keep PHP's row by row. A committed import records the page's token in the history, so the same request sent twice imports once. A results file's columns are matched by header name, such as `FinishTime` and `Scale MPH`, and a file whose header names none is read in PHP's fixed order (D71), which matches neither PHP's own export nor `derbynet-results-sample.csv`. The preview lists car numbers the file repeats, and apart from them the numbers a racer already has.
- `ui/exports/` downloads `export_all()` as `.xlsx` (openpyxl), `.ods` (written by hand) or one sheet as `.csv`, from `racing.services.workbook_files`, and links `export-json.php`. PHP's `.xls` is dropped, as #49 plans. Sheet names lose `: \ / ? * [ ]`, are cut to 31 characters and numbered when repeated: PHP's cleaning loop edits a copy, so SheetJS refused such an export (proposed #64 row C51).

## The browser timer and the timer pages (#50)

`/timer.php` serves the in-browser Web Serial timer. Its scripts and CSS are the timer's own, unchanged; the page differs from PHP's `timer.php` only as listed below. Build its generated files after a change to `templates/timer.html`, `templates/timer-profiles.js` or `timer/`. On a fresh checkout or worktree, `ui/tests/browser/test_timer.py` builds the scripts and `profiles.js` itself, once:

```sh
uv run python manage.py build_timer          # template, scripts, CSS and profiles.js
uv run python manage.py build_timer --check  # exits 1 if the committed template is stale; CI runs this
```

The command writes the Django template `ui/templates/ui/timer/browser.html` from `templates/timer.html` (committed), copies `timer/derbynet-timer/src` into `ui/static/timer/js/timer/` and `css/timer.css`, and fills `profiles.js` from `org.jeffpiazza.derby.profiles.AllProfiles` (both gitignored). It compiles the timer's Java sources with `javac`, with no Ant; a host with no JDK runs that step in a pinned JDK container through docker, and `--no-profiles` skips it. Each file it writes is 0644 and each folder it writes into 0755, whatever the umask, so a server running as another user can read them (#312). The ui CI job runs the build before the browser tests, and the Docker image's static stage runs it too (`server/docker/Dockerfile`, #58), so nothing runs Java at request time. The image's server folder holds only the committed files, and its collected copy under `STATIC_ROOT` holds the build: the page's files are read from `ui/static/timer/` first and then from that copy, so `runserver` after `build_timer` serves the new build, and the image serves its collected copy. With a checkout mounted over the image's server folder (the root README's `--profile image`), a checkout that has run `build_timer` serves its own build, and one that has not serves the image's (`timer_build.asset_roots`, #312). jQuery, `mobile.js`, `modal.js`, `ajax-setup.js`, `global.css`, `mobile.css` and the images the page loads are committed copies under `ui/static/timer/`, served at the relative paths the page uses (`js/`, `css/`, `img/`), so the timer outlives `website/`.

How the page and the timer pages differ from PHP:

- `/timer.php` needs `TIMER_MESSAGE` (D5; PHP needs `SET_UP`) and shows its Timer settings button only with `CONTROL_RACE` (D53). Both are in `ROUTE_DIVERGENCES`.
- A guard added at the top of the template sends a browser without Web Serial to `/timer/no-serial/`, which says to use desktop Chrome or Edge and, when the page is no secure context, links to its `https` address. PHP's page shows its own "no Web Serial" dialog over a broken page (D72).
- `timer-test.php` is split in two, as #50's scope lists them: the timer status page (`/timer/`: state, details, settings sheet, remote logging, log tail, Start Race, refused results) and the timer test (`/timer/test/`), where `timer-test.php` redirects (D72). Both need `CONTROL_RACE` (S21).
- A lane toggle on the timer test posts the lane and its end state, not the whole mask, and stages a new test heat at every change (`racing.services.timer.set_test_lane`). PHP's `tt-mask`, which the legacy endpoint keeps, lands on the heat already staged after a second change, so the timer never hears of it (`racing/tests/test_timer_test_lanes.py`; D72, C52).
- The log tail stops while the page is hidden (D72); PHP polls on.
- The fake timer needs `TIMER_MESSAGE`, as every `timer-message` it sends does and as `/timer.php` does, so RaceCrew cannot open it, and the timer status page links to it only for a session that holds it (D96; PHP's page needs `CHECK_IN_RACERS`, `fake-timer.php:9`). Its intro links the race dashboard and the timer test only for a session that can open them, and names them as plain text otherwise, so a Timer session gets no link (D98; PHP links `coordinator.php` and `timer.php` for every role, `fake-timer.php:99-100`). It is in `ROUTE_DIVERGENCES`.
- The fake timer's script is `ui/static/ui/fake-timer.js`, a port of `website/js/fake-timer.js` with the same messages and timings: the PHP file posts to the relative `action.php`, which from `/timer/fake/` misses the server, and drives the PHP page's jQuery table.

The pages are in `ui/timer/`.

## The kiosk pages (#52)

`/kiosk.php` (and `/derbynet/kiosk.php`) serves the 15 built-in kiosk pages from the registry in `kiosks/pages.py`, keyed by the legacy page string, which `poll.kiosk` keeps answering so `KioskPoller`'s string compare still works. `kiosks.pages.from_legacy()` splits a legacy `!page#json` string for the importer and `snapshot.put`, and `setting()` is the one serializer of `poll.kiosk`'s `kiosk-setting`. The pages are templates under `ui/templates/kiosk/` with scripts `ui/static/ui/kiosk*.js` and `kiosk.css`; `kiosk.js` gives each page `kioskNudge()`, which fetches every poll endpoint at once, for #56's push stream (D21, ADR-15), over the PHP poll intervals, and gives up a request with no reply after 15 s, as `now-racing-poller.js`'s watchdog does. `fullscreen.php`, `/ondeck/` (for `ondeck.php`) and `/slideshow/` (for `slideshow.php`) render the same templates. `tools/kiosk_screens.py` shoots every page at 1920x1080, 1280x800 and 390x844 against either server, and records video. It fails a page that scrolls, clips text, cuts text short with an ellipsis, or draws text over another element (#256), at the screenshot check and at each second of the recording, and its docstring says what each check counts.

How they differ from PHP, each in the registry's `ROUTE_DIVERGENCES`, `UNDECIDED_DIVERGENCES` or an endpoint's `divergences`:

- The pages are rebuilt (D10, ADR-10); the function checklist of #52, not the look, is the bar. A page string with no registry entry, a `local/kiosks/` page or a path such as `../settings.php`, renders identify (D10). A new event seeds no Wrap-Up page for Aux2, where PHP names `local/kiosks/feedback.kiosk` (D10, `scene.list`).
- `kiosk.php` grants no permission, and the award kiosk clears no award on load (S28).
- `please-check-in` reads `classids` as whole numbers (S12). The award kiosk plays only `confetti.webm` (C34). The standings kiosk is public on purpose (S29, D5) and lists racers not eligible for its speed awards marked, with no place (D33, D35), and dropped times struck through (D37), from #49's `ui.standings.state`.
- While the playlist waits for the operator, the racing pages (now racing in its three layouts, on deck, results by racer) show the leaders of the round that ended, from `racing.services.playlist.intermission()` through `query=poll`'s Django-only `intermission` value, until the next round starts (D12).
- The on-deck page counts the race's lanes, not the lanes of the results (D73). Its running heat glides near the top in place of the Just Finished and Now Staging animation (D10). Each heat's label ("Heat 100", or "Lions, Round 1, Heat 12" under the master schedule) wraps in its column at every window size, as PHP's does (`website/css/ondeck.css:49-51` sets no white-space or overflow rule), and its column keeps its width, so the lanes keep theirs; from 641 to 1023 px wide its side padding is 0.5vw, not 1vw, so "Heat" stays whole at 641x844 on DejaVu Sans (the lead's ruling under D10/ADR-10 on #273). From 641 px its font is its row's, `clamp(1rem, 2.2vh, 2rem)`, or a cap of 2.85vw (to 1023 px) or 2.5vw (from 1024 px), whichever is smaller, as PHP ties its label font to the window's width (`website/css/ondeck.css:49-51`, 1.5vw), so in a tall window such as 800x1280 "Heat" no longer breaks inside the word; a landscape window keeps its row font. A round's divider wraps between words at 1.2 times the row font and is never cut. PHP's divider sets no white-space rule either (`website/css/ondeck.css:49-51`); it fits one line there only because its 1.5vw font is small, 5.85px at 390 px wide (the php-scratch probe in #283's PR). No word that fits its box breaks across lines, and a word wider than its box breaks inside (D10/ADR-10, #283; `ui/tests/browser/test_kiosk_ondeck_labels.py`). Results by racer glide up where PHP moves a row every 2 s (D10). Its racer cards are #49's, with dark ink on a white card in the light theme and light on dark in the dark theme, where PHP draws a table: the running round's racer headers white on blue, the other rounds' headers and every time in the browser's default black, and every other row cream (D10, #247).
- Now racing wraps a long name and shrinks the lane font by 0.9 until every lane's names fit their row with each word whole, as PHP's FontAdjuster shrinks every cell until the table fits (`now-racing-adjust-fonts.js:42-66`), but only for a new lineup, a photo that loads or a resize, never on PHP's 75 ms timer. The font stays within kiosk.css's `.k-lane` clamp, where PHP's loop sets no minimum (D10, ADR-10): 16 to 96 px above 640 px wide, and 14.4 to 32 px at 640 px or less, where the 32 px cap is never reached, because the font starts at no more than 4% of the width, 25.6 px at 640 px. At the floor a word wider than its box breaks, and a name with more lines than its row holds is cut at the row's foot. At 640 px or less a lane's photo takes at most 40% of the racer's column, so on a phone it leaves the name room, where PHP puts the photo in a cell of its own (`now-racing.kiosk:69`) limited only by the row height (`now-racing.js:147-152`) (D10, ADR-10, #250). The columnar pages wrap a name where PHP clips it to one line (`now-racing-columnar.css:122-131`; D10, ADR-10), and the on-deck chart wraps it, as PHP's cell does (`ondeck.css:55-58` sets no white-space rule). `ui/tests/browser/test_kiosk_names.py` checks each.
- On a phone (640 px wide or less) the banner's title wraps at 0.36 of the banner's height, and a title of three or more lines grows the banner, whose height becomes a minimum, where wider windows keep the title on one line at 0.48, cut with an ellipsis past its box (D10, ADR-10, #272). So a short title is smaller on a phone than on a TV. PHP wraps the title on every page (`website/css/global.css:25-34`), in a banner 64 px high (`website/css/global.css:10-14`), or 6.8vh on the columnar pages (`website/css/now-racing-columnar.css:1-3`), and only now racing also shrinks it, by 0.9 while it is taller than 60 px (`now-racing-adjust-fonts.js:34-40`). At 390x844 the wrapped lines of scale-MPH and of the columnar pages fall below PHP's banner (the php-scratch run in #272's PR). `ui/tests/browser/test_kiosk_banner.py` checks the phone and the wider windows.
- The slideshow crossfades from one slide to the next over 1.2 s, where PHP cuts at once (`slideshow.js:51-52`, `slideshow.css:56-59`) (D10, ADR-10). The old slide fades out as the new one fades in, and is removed when its fade ends, so after the change only the new slide shows, as in PHP (#253). `ui/tests/browser/test_kiosk_slideshow.py` checks both ends of the fade.

## The replay page and the remote camera (#53)

`/replay/` is `replay.php` and `/replay/camera/` is `camera.php`; the PHP paths answer with a 301 (D20). Both need `CONTROL_RACE` (D5, D9, D16). The views are in `ui/replay/`, the templates in `ui/templates/ui/replay/`, and the scripts are `website/js`'s, ported without jQuery to `ui/static/ui/`: `message-poller.js`, `viewer-signaling.js`, `camera-signaling.js`, `circular-frame-buffer.js`, `video-capture.js` and `video-device-picker.js`, with the page logic in `replay.js` and `camera.js`. `racing.services.replay.page_settings()` gives both pages their settings. `ui/tests/browser/test_replay.py` drives them with Chromium's two fake cameras.

How they differ from PHP, each in the registry's `ROUTE_DIVERGENCES`:

- The setup picks the camera, the resolution and the frame rate, opens them as exact constraints, and remembers them in the browser's `localStorage`, matched by id or, in a new session, by label (D9). The camera page remembers its camera too.
- A clip runs from `replay-skipback` before the finish to the post-roll (`replay_post_roll_ms`) after it, cut to `replay_max_clip_ms` (D18). The setup shows these settings with a link to the settings page.
- The operator's delay counts from the end of the post-roll, where recording stops (D18).
- A right-click replay names its clip after the current START, where PHP uploads `undefined.mkv` (C53). The camera sends one offer per solicitation and offers again to a viewer that nags while not connected, and the replay page handles signaling messages one at a time (C54).
- `g_websocket_url` renders empty, so both pages poll (#56). The websocket path's flush calls `ws.send` (C32).
- `replay_ice_servers` (D76; default `stun:stun.l.google.com:19302`, PHP's hardcoded server) lists the ICE server URLs, separated by spaces or commas; empty means host candidates only, for a LAN with no internet. The replay page and the remote camera get its STUN URLs only. The settings field takes STUN URLs only (#241); a URL it refuses but the legacy API or a snapshot import stored, such as a `turn:` URL, which needs credentials the setting cannot hold yet, or a malformed URL, is not sent to either page and is logged as a warning, because Chromium's `RTCPeerConnection` throws on it and the remote camera would never connect (#259).

## Settings

`derbynet/settings.py` reads every install-level setting from the environment.

| Variable | Default | Effect |
|---|---|---|
| `DERBYNET_DATA_DIR` | `server/var/data` | Root for event folders and media |
| `DERBYNET_CONFIG_DIR` | `server/var/config` | Holds `secret_key` and other install-level files |
| `DATABASE_URL` | `sqlite:///<DERBYNET_DATA_DIR>/derbynet.sqlite3` | Parsed with `dj-database-url` |
| `DERBYNET_POSTGRES_HOST`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | unset | `docker/compose.yaml`'s Postgres service. With `DATABASE_URL` unset and `database-engine` in `DERBYNET_CONFIG_DIR` saying `postgres`, as the image's entrypoint writes it, the database is `postgres://USER:PASSWORD@HOST:5432/DB`, each part percent-encoded, so an exec'd `manage.py` uses the server's database (#308) |
| `DERBYNET_URL_PREFIX` | empty | Sets `FORCE_SCRIPT_NAME`, for example `/derbynet` |
| `DERBYNET_TIME_ZONE` | `TZ` when it is an IANA name, else `UTC` | Sets `TIME_ZONE`, with `USE_TZ = True`. An invalid value raises `ImproperlyConfigured` |
| `DERBYNET_DEBUG` | `0` | Sets `DEBUG`. Only `0` and `1` are accepted |
| `DERBYNET_ALLOWED_HOSTS` | `*` | Comma-separated. LAN installs are reached by bare IP address. A list always keeps `localhost`, `127.0.0.1` and `[::1]`, for the image's health check (#61) |
| `DERBYNET_CSRF_TRUSTED_ORIGINS` | empty | Comma-separated extra origins for the new UI behind a proxy |
| `DERBYNET_LOCK_SETTINGS` | `0` | Sets `LOCK_SETTINGS`. `settings.write` then refuses the photo, car photo, and video folders, as PHP's `settings.lock` file did for a hosted install |
| `DERBYNET_ENABLE_TEST_ENDPOINTS` | `0` | Registers `test.setup` and lets anyone call `database.check`. Only the shell suites set it |
| `DERBYNET_PHOTO_UPLOAD_MAX_MB` | `30` | The largest photo `photo.upload` takes, in MB. The photo stand posts `MAX_FILE_SIZE=30000000` |
| `DERBYNET_PHOTO_MAX_MEGAPIXELS` | `50` | The largest photo, in megapixels, that is decoded. `photo.upload` refuses a larger one, and renders of one answer 404 |
| `DERBYNET_VIDEO_UPLOAD_MAX_MB` | `100` | The largest replay clip `video.upload` takes, in MB |
| `DERBYNET_FACEDETECT` | unset | An executable autocrop runs on the photo's path instead of OpenCV. Its last line of output is `x y width height` |
| `DERBYNET_VERSION` | the checkout's branch and commit, else `dev` | The build version the menu shows |
| `DERBYNET_DOCS_ROOT` | `server/var/docs` | Where `manage.py build_docs` writes the guides of `docs/` and where `/docs/` reads them (#61). The Docker image renders them at build time into `/opt/derbynet/docs` |
| `DERBYNET_STATIC_ROOT` | unset | Sets `STATIC_ROOT`, where `collectstatic` writes. The Docker image collects into `/opt/derbynet/static` and its nginx serves `/static/` from there |
| `MAX_UPLOAD_SIZE` | `100M` | An nginx size (`16M`, `512k`, `1G`) that sets `DATA_UPLOAD_MAX_MEMORY_SIZE`. The Docker image gives nginx's `client_max_body_size` the same value |
| `DJANGO_SECRET_KEY` | unset | When unset, the server generates a key into `<DERBYNET_CONFIG_DIR>/secret_key` with mode 0600 on first start, and reuses it after that |

SQLite runs in WAL mode with `synchronous=NORMAL`, `IMMEDIATE` transactions, and a 20 second busy timeout (ADR-05). WAL writes `-wal` and `-shm` files next to the database, so keep `DERBYNET_DATA_DIR` on a writable local disk. A database on a network share can be corrupted. A Postgres `DATABASE_URL` is used as `dj-database-url` parses it, with no extra options.

## Setup, snapshots, preferences and exports (#36)

- `query=stats` needs a login, and gives `race_info` to `SET_UP` only (D16). `racing/services/stats.py` counts.
- `export-json.php` is `racing.services.workbook.export_all()`: Roster, Results, one Standings sheet per catalog entry, and Awards. It encodes without numeric coercion (`encode_php_json(numeric_check=False)`), so a car name "111" stays text. `racing/tests/test_workbook_parity.py` checks the Standings and speed-award sheets against every PHP capture.
- `preferences.upload` and `preferences.php` are `roster/services/preferences.py`. The file needs `SET_UP` and leaves out `ballot_password` (S4). An upload is not one transaction: a bad line leaves the lines before it applied, as in PHP.
- `database.purge` is `racing/services/purge.py`. `purge=schedules` also renumbers master heats, as every chart change does.
- `result.import` is `racing/services/result_import.py`, one transaction per line.
- `snapshot.get` writes the event under the legacy table and column names, numbered from 1 (`transfer/snapshot.py`). The ids a kiosk's `classids` and standings `key` and the `current_award_key` hold are written as those numbers too, and every import maps them to the new rows (`transfer/legacy/embedded.py`, #231). An id that names no row is dropped and reported (D83): a kiosk left with no class gets `classids` `[0]`, which names no class, so it shows nobody, not every class, as PHP shows nobody for a list of ids that name no class and every class for an empty one (`please-check-in.kiosk:101-102`; `testing/test-kiosk-classids.sh` passes against both servers); a standings `key` or award key that names no row becomes `""`. `snapshot.put` hands the file to the importer, which replaces the active event. A round trip loses `ntrophies`, `note`, `checkin_time` and what the legacy schema has no column for.
- `setup.nodata` makes or opens an event (`core/setup_event.py`). `file.directory.nodata`, `file.stat` and `file.directory.new.nodata` stay under the data folder.
- `legacy_api/history_formatter.py` turns the action log into the sentences of `history.php`. `tests/data/history/` holds two PHP events' rows and the text PHP printed for them.

## Settings, set-up, roles and about pages (#48)

- `/settings/` is `settings.php` as collapsible sections: Track, Racers, Awards, Photos, Rules, Weigh-in and Replay. `core/settings_page.py` holds the field table. Each field saves on change through `save_field()`, which posts what `settings.js` posts to `settings_form.apply_form`, so a value reads back PHP's `RaceInfo` text (`ui/tests/data/settings_php.json`, from PHP). A number outside its field's range is refused, the range of `settings.php`'s input or of `coordinator.php`'s replay choices, where PHP stores any number; the linger's minimum of 0 is the owner's (D80). A folder must be under the data folder (S25). The replay post-roll and longest clip are Django-only fields (D18). The track's lanes in use and the rules' scheduling method are the halves of #44's scheduling partial. The lane fields are disabled while unraced heats exist. The Weigh-in section saves through `set_partition_weigh_in`, and says before the save that a new mode clears the partition's weigh-ins.
- `/setup/` is the first-run wizard: create or open an event (`core.setup_event`), migrations, the time zone (D56), the lanes, the photo folders, the roster or a fake roster, and the login. Its steps and health checks (`core/diagnostics.py`) replace `setup.php`'s status list (D80). Every purge, Re-Initialize and snapshot import goes through `transfer/backups.py`, which first writes a complete snapshot, under the same lock as the change, to `<event dir>/snapshots/before-<what>-<timestamp>.xml` and keeps every one (D78). The preferences upload lists the lines it applied (`preferences.apply_report`). The fake roster sheet needs `SET_UP`, as `racer.fake` does (C56), and makes exactly the racers asked for (C57).
- `/settings/roles/` lists each role's permissions and default password, and changes a password through `accounts.services.change_password` (D79).
- `/about/` shows the version, the time zone, the schema, and the timer from `timer-human` (C35). It never shows a configuration dump (S30). It drops `about.php`'s local URLs, user agent and JavaScript version (D80). The database location, the health checks, `database.check` and the downloads need `SET_UP`.

## Events: copy, switch, archive, export and read-only past events (#212)

- `/setup/events/`, linked from the set-up page, lists every event with its date, state (active, read-only, archived, open for editing) and racer count. PHP has no such page; `setup.php` makes and opens event folders only. The rules are `core/events.py`'s.
- **Create** makes an event with its folders, and does not make it active (D81); `ez-new` still does, as in PHP. **Copy from** offers settings, classes and ranks (with their partitions and car number ranges), award definitions, kiosk names and scenes, and never copies racers, results or photos (D14). `core.events.COPIED` and `NOT_COPIED` name every event-scoped model, so a new model needs a decision. Partitions come with classes and ranks, and a copied award has no winner; ad hoc awards stay behind (D81). The event's own folders are never copied.
- **Switch** (`switch_to`, and `setup.nodata`'s `ez-new` and `ez-old` through `make_active`) makes the replaced event read-only (D14), and is refused with `racing` while the active event's racing flag is on (D81), stricter than #9's "heat running". A switch never unlocks an event (D81). Field clients send no event id and move on their next request: `core/tests/test_event_lifecycle.py` keeps a timer and a kiosk talking across a switch.
- **Settings lock.** Under `DERBYNET_LOCK_SETTINGS`, creating, switching, archiving and reopening an event refuse with `locked` on every route (the events page, the wizard, `setup.nodata`), and the events page hides those controls; export stays (D81; #9, Hosted lock).
- **Lock order.** A transaction that locks the site row and an event's `RaceState` takes the site row first (`core.events.lock_site_state`): a switch, an archive, and an import that replaces the active event.
- **Archive** marks a past event archived and read-only; the active event is refused, and an archived event can still be made active, staying read-only. **Reopen for editing** clears both and leaves the active event alone (D81).
- **Read-only.** `lock_race_state` refuses a read-only event with `EventReadOnly` (`event-read-only`), and every write service takes it. The legacy dispatcher answers it as a failure, and `ui.middleware.EventReadOnlyToast` as an error toast with HTTP 422. `legacy_api/tests/test_read_only_event.py` sends every legacy action to a read-only race day and checks its rows and its media files, then sends it again after Reopen; `core/tests/test_read_only_guard.py` (in `tools/source-checks.sh`) fails a service function with a row or file write that no refusal comes before on every path. Each refusing action carries `READ_ONLY_DIVERGENCE` (D14, D81) in the registry, and `READ_ONLY_EXEMPT` names the others. A refused action still writes its ActionLog row, as PHP logs every action (D81). What a field client writes to stay connected still works (D81): timer heartbeats and state (a FINISHED message answers `event-read-only` and records nothing), kiosk polls, the replay station's poll, WebRTC signalling, and a playlist scene that fell due before the switch. `lock_race_state(..., writable=False)` is for those and for the lifecycle's own reads.
- **Export.** `manage.py export_event <slug> [--output PATH] [--force]` and the page's Export zip write `derbynet.sqlite3`, a standalone legacy database at schema 10 with `snapshot.get`'s tables, beside `racers/`, `cars/`, `videos/`, `logs/`, `imagery/` and `slides/` (`transfer/export.py`). `import_derbynet` reads the zip back as a new event, media included. A read-only event exports, and an import's `--replace` refuses a read-only event. Beyond `snapshot.get`'s tables the database carries racers' notes and check-in times, the classes' and ranks' `ntrophies`, and the kiosks, and the zip carries the whole media folders, unassigned photos included. A round trip still loses what D65 lists for a snapshot that the legacy schema cannot hold: lane closures, allowed racers, the timer audit, and a result's fraction of a second; `transfer/export.py` lists each.

## The guides under /docs/ (#61)

The guides are Markdown files in `../docs/`, with their images in `../docs/img/<guide>/`. `ui/docs/build.py` lists them in `GUIDES`, and `uv run python manage.py build_docs` renders each one with the `markdown` package into `DERBYNET_DOCS_ROOT`. The Docker image renders them at build time. `/docs/` lists them and `/docs/<slug>/` shows one, to anyone, logged in or not, before the first event too (D92). A guide that has not been built answers 404, and the list says how to build them. The help link in the menu opens `/docs/quick-reference/`, and `/quickref.pdf`, PHP's help link, answers 301 there (D94). Links between guides and to their images are written relative to the page, so they work under `DERBYNET_URL_PREFIX`; a link to another repository file goes to GitHub. `docs/adr/check-paths.sh --docs ../docs` checks the guides, and the `plan-checks` workflow runs it. It checks a link's `#part` against the ids the build gives the guide's headings, which `python ui/docs/build.py --anchors FILE` prints, so the check and the pages share one rule.
