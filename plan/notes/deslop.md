# Deslop: the ranked modules and the per-module procedure (#555, #556)

D148 cleans the Django app code under `server/` one module per PR, with no change a race crew, a timer, a kiosk or a test can see. This note gives the commands that rank the modules, the ranked list they gave at `51c19f40`, and the procedure each follow-up PR (#556) uses. #555 cleaned the first module, `ui/dashboard/presenter.py`.

## The commands

The commands are here, not in a script under `server/tools/`: `plan/bin/affected-tests` prints an `operand_mutants.py` line and a `mutate.py --listed` line for a new tool that holds a condition, and its mutants need a test, which D148 leaves out. Each tool comes from uv's `--with` option, so `uv.lock` and `pyproject.toml` stay as they are and no suite's inputs change.

App code is each tracked Python module under `server/` outside `tests/` and `migrations/` folders, `server/tools/`, the conftest files and `racing/engine/scheduling/generator_tables.py`. Run from `server/`, one at a time; each coverage run is a full run, about 10 min on SQLite, 10 min on Postgres and 3 min for the browser suite on 16 cores:

```sh
mkdir -p ../.slop-cov
git ls-files '*.py' | grep -v -E '(^|/)(tests|migrations)/|^tools/|conftest\.py$|generator_tables\.py$' > ../.slop-cov/app-py.txt
tools/dev.sh -e COVERAGE_FILE=$PWD/../.slop-cov/sqlite.cov uv run --with pytest-cov pytest -n auto --cov=. --cov-report=
tools/dev.sh --pg -e COVERAGE_FILE=$PWD/../.slop-cov/pg.cov uv run --with pytest-cov pytest -n auto --cov=. --cov-report=
tools/dev.sh -e COVERAGE_FILE=$PWD/../.slop-cov/browser.cov uv run --with pytest-cov pytest -n auto --cov=. --cov-report= -m browser ui
tools/dev.sh -e COVERAGE_FILE=$PWD/../.slop-cov/all.cov uv run --with coverage coverage combine --keep ../.slop-cov/sqlite.cov ../.slop-cov/pg.cov ../.slop-cov/browser.cov
tools/dev.sh -e COVERAGE_FILE=$PWD/../.slop-cov/all.cov uv run --with coverage coverage report -m --sort=miss --omit='*/tests/*,*/migrations/*,tools/*,conftest.py,*/conftest.py,racing/engine/scheduling/generator_tables.py' > ../.slop-cov/report.txt
tools/dev.sh sh -c 'uv run --with vulture vulture --min-confidence 60 $(cat ../.slop-cov/app-py.txt)' > ../.slop-cov/vulture.txt
tools/dev.sh sh -c 'uv run --with pylint pylint --disable=all --enable=duplicate-code,too-many-statements --min-similarity-lines=4 --ignore-imports=y --ignore-docstrings=y --ignore-comments=y --max-statements=40 --output-format=parseable $(cat ../.slop-cov/app-py.txt)' > ../.slop-cov/pylint.txt
```

`coverage combine` counts a line as reached when any of the three runs reaches it. vulture exits 3 and pylint 8 when they find something. `../.slop-cov/` sits in the checkout because `tools/dev.sh` mounts the drafts folder read-only; move it out before a hand-off run, or its header names untracked files.

What each output gives a module:

- **Unreached statements**: the `Miss` column of `report.txt`, with the lines in `Missing`.
- **vulture findings**: the lines of `vulture.txt` that start with the module's path.
- **Duplicate blocks**: the `==module:[a:b]` lines of `pylint.txt`'s R0801 findings that name the module. Pylint files every R0801 under the last module it read, so count the `==` lines, not the finding's own path.
- **Long functions**: the module's R0915 lines of `pylint.txt`, over 40 statements.
- **Dead names**: a vulture finding is dead only when nothing reads the name. For each one, from the repository root, `git grep -nw NAME -- server website testing` shows every reader; the name is dead when the only hit is its definition. A decorator that registers it (`@action(...)` in `legacy_api/handlers/`, `@register.filter`), a URL conf, a template, a settings string, a signal receiver, a `getattr` with a built name (the `HANDLERS` methods of `history_formatter.py`, `on_` methods of `preferences.py`, `_` steps of `racing/services/heats.py`), an enum member, a migration and a Django or library hook (`Meta`, `pre_save`, `process_exception`, `extendMarkdown`, `text_factory`) are all readers.

The list ranks by dead names, then duplicate blocks and long functions together, then unreached statements. A module joins it with at least one dead name, duplicate block or long function, or five unreached statements.

## What counts as dead

- A name nothing reads (above) whose body no run reaches. Delete it.
- A name only tests read is not dead: a test that calls it wrote a behavior down (D148). It goes on the owner's list below, not out of the code.
- An unreached line inside a function that has callers is untested, not dead: removing it changes what the function does on the input that reaches it. #555's coverage found 668 unreached statements in 21,500, and each one #555 read was a guard or a branch of that kind, such as `heats_percent`'s zero-heats `return 0`.
- A local that only renames a value used once, and a function with one caller that only forwards its arguments, go inline.

## The ranked list at 51c19f40

| # | Module | Dead names (nothing reads them) | Duplicate blocks | Long functions (statements) | Unreached statements | vulture findings |
|---|---|---|---|---|---|---|
| 1 | `ui/dashboard/presenter.py` | `_who`, `RoundCard.scheduled_percent` | 0 | `present (55)` | 8 of 240 | 10 |
| 2 | `racing/services/purge.py` | `MODES` | 0 | 0 | 3 of 91 | 1 |
| 3 | `ui/history/state.py` | `NOT_ENOUGH` | 0 | 0 | 0 | 4 |
| 4 | `ui/checkin/views.py` | 0 | 2 | 0 | 24 of 459 | 1 |
| 5 | `racing/services/playlist.py` | 0 | 2 | 0 | 8 of 452 | 2 |
| 6 | `ui/photos/views.py` | 0 | 2 | 0 | 3 of 216 | 0 |
| 7 | `racing/models.py` | 0 | 2 | 0 | 0 | 47 |
| 8 | `racing/services/rounds.py` | 0 | 2 | 0 | 0 | 0 |
| 9 | `roster/services/preferences.py` | 0 | 0 | `dump (59)` | 50 of 327 | 12 |
| 10 | `awards/editing.py` | 0 | 0 | `import_award (42)` | 15 of 330 | 0 |
| 11 | `transfer/legacy/raceinfo.py` | 0 | 0 | `apply_raceinfo (44)` | 15 of 123 | 0 |
| 12 | `legacy_api/handlers/groups.py` | 0 | 1 | 0 | 11 of 235 | 13 |
| 13 | `legacy_api/handlers/race_control.py` | 0 | 1 | 0 | 11 of 203 | 10 |
| 14 | `transfer/importer.py` | 0 | 0 | `import_derbynet (54)` | 7 of 173 | 0 |
| 15 | `racing/services/workbook.py` | 0 | 0 | `standings_rows (42)` | 6 of 185 | 0 |
| 16 | `awards/presentation.py` | 0 | 1 | 0 | 5 of 114 | 4 |
| 17 | `racing/services/schedule.py` | 0 | 1 | 0 | 5 of 95 | 0 |
| 18 | `core/models.py` | 0 | 1 | 0 | 4 of 135 | 22 |
| 19 | `awards/models.py` | 0 | 1 | 0 | 2 of 35 | 4 |
| 20 | `ui/playlist/state.py` | 0 | 1 | 0 | 2 of 128 | 8 |
| 21 | `racing/services/reschedule.py` | 0 | 1 | 0 | 1 of 197 | 0 |
| 22 | `racing/services/standings.py` | 0 | 1 | 0 | 0 | 0 |
| 23 | `roster/services/structure.py` | 0 | 1 | 0 | 0 | 0 |
| 24 | `legacy_api/history_formatter.py` | 0 | 0 | 0 | 49 of 360 | 39 |
| 25 | `media/photos.py` | 0 | 0 | 0 | 42 of 699 | 1 |
| 26 | `transfer/legacy/tables.py` | 0 | 0 | 0 | 27 of 326 | 0 |
| 27 | `racing/services/polls.py` | 0 | 0 | 0 | 19 of 422 | 0 |
| 28 | `ui/dashboard/views.py` | 0 | 0 | 0 | 17 of 471 | 0 |
| 29 | `ui/css_build.py` | 0 | 0 | 0 | 15 of 101 | 0 |
| 30 | `racing/services/timer.py` | 0 | 0 | 0 | 12 of 485 | 1 |
| 31 | `transfer/legacy/source.py` | 0 | 0 | 0 | 11 of 106 | 1 |
| 32 | `transfer/legacy/values.py` | 0 | 0 | 0 | 11 of 69 | 0 |
| 33 | `ui/timer_build.py` | 0 | 0 | 0 | 11 of 110 | 1 |
| 34 | `core/setup_event.py` | 0 | 0 | 0 | 10 of 96 | 0 |
| 35 | `ui/docs/build.py` | 0 | 0 | 0 | 10 of 126 | 2 |
| 36 | `transfer/legacy/folders.py` | 0 | 0 | 0 | 9 of 214 | 0 |
| 37 | `legacy_api/views.py` | 0 | 0 | 0 | 8 of 146 | 0 |
| 38 | `racing/services/finals.py` | 0 | 0 | 0 | 8 of 197 | 1 |
| 39 | `racing/engine/scheduling/adjuster.py` | 0 | 0 | 0 | 7 of 324 | 1 |
| 40 | `transfer/snapshot.py` | 0 | 0 | 0 | 7 of 168 | 0 |
| 41 | `ui/groups/views.py` | 0 | 0 | 0 | 7 of 351 | 0 |
| 42 | `awards/listing.py` | 0 | 0 | 0 | 6 of 138 | 0 |
| 43 | `core/diagnostics.py` | 0 | 0 | 0 | 6 of 120 | 0 |
| 44 | `racing/services/result_import.py` | 0 | 0 | 0 | 6 of 76 | 0 |
| 45 | `roster/services/racers.py` | 0 | 0 | 0 | 6 of 398 | 2 |
| 46 | `ui/judging/views.py` | 0 | 0 | 0 | 6 of 123 | 0 |
| 47 | `core/events.py` | 0 | 0 | 0 | 5 of 199 | 4 |
| 48 | `derbynet/settings.py` | 0 | 0 | 0 | 5 of 128 | 13 |
| 49 | `legacy_api/handlers/awards.py` | 0 | 0 | 0 | 5 of 158 | 9 |
| 50 | `legacy_api/handlers/racers.py` | 0 | 0 | 0 | 5 of 157 | 6 |
| 51 | `roster/models.py` | 0 | 0 | 0 | 5 of 88 | 14 |
| 52 | `transfer/batch_import.py` | 0 | 0 | 0 | 5 of 158 | 6 |
| 53 | `transfer/export.py` | 0 | 0 | 0 | 5 of 90 | 0 |
| 54 | `ui/playlist/views.py` | 0 | 0 | 0 | 5 of 176 | 0 |

## Names only tests read, for the owner

These have no reader in `server/`, `website/` or `testing/` outside a `tests/` folder (the `git grep` above, at `51c19f40`), and a test calls each one. D148 keeps them; the owner decides each.

- `awards/services.py` `partition_list`
- `legacy_api/encoding.py` `is_php_numeric`
- `legacy_api/xml.py` `take_action`
- `racing/engine/groups/aggregates.py` `constituents_closure`
- `racing/engine/heat_state.py` `find_row`
- `racing/engine/results.py` `mirror_mask`
- `racing/engine/scheduling/adjuster.py` `NodeBudget`
- `racing/engine/scheduling/lanes.py` `mirror_lanes`
- `racing/engine/scheduling/ordered.py` `reference_ordered_schedule`
- `racing/services/heats.py` `cancel_running_round`
- `racing/services/playlist.py` `skip_waiting_step`
- `racing/services/results.py` `record_timer_result`
- `ui/server_urls.py` `preferred_urls`
- `ui/timer_build.py` `JAVA_SRC`

## Not ranked

- The project's JavaScript, CSS and templates: the duplicate finders that read them (jscpd) need Node, which the dev image lacks, and pylint reads only Python. Their duplication is unmeasured.
- Coverage of a subprocess a test starts, such as `manage.py` run as a command, is not recorded, so its lines count as unreached.

## The per-module procedure

1. Rerun the commands above on the PR's base, and take the module's row from the outputs.
2. Check each dead-name candidate with the `git grep` above, and read `legacy_api/registry.py`, the URL confs and the templates for it.
3. Make only these changes: delete dead names, inline a one-use alias or a forwarding one-caller wrapper, merge a duplicate block, split a long function. Leave every comment that is not wrong, every test, conftest, migration, golden fixture, parity expectation and deviation, and `server/tools/` (D148). A merge keeps `legacy_api/tests/test_registry.py` (thin handlers) and `ui/tests/test_rules_in_services.py` (rules in services) true.
4. Run what `plan/bin/affected-tests` prints for the head, the mutant lines first: a change that adds a condition needs its mutants killed by the tests that exist.
5. Rerun the three coverage runs and the static commands on the head, and fill the PR's table.

The PR shows:

- a table of the module's line count (`wc -l`), unreached statements, duplicate blocks, long functions and vulture findings, before and after;
- `git diff --stat origin/master...HEAD`, which touches no `tests/` folder, conftest, migration, `server/tests/golden/` or `server/tools/`;
- `git grep -nw NAME -- server website testing` for each removed name, empty;
- the full SQLite, Postgres and browser runs' summary lines, and CI's run link.
