# Deslop: the ranked modules and the per-module procedure (#555, #556)

D148 cleans the Django app code under `server/` one module per PR, with no change a race crew, a timer, a kiosk or a test can see. This note gives the commands that rank the modules, the ranking they gave, and the procedure each follow-up PR (#556) uses. #555 cleaned the first module, `ui/dashboard/presenter.py`.

## The commands

The tools come from uv's `--with` option and a pinned Node image, so `uv.lock` and `pyproject.toml` stay as they are and no suite's inputs change. `deslop_rank.py`, beside this note, joins their outputs; it is not under `server/tools/`, which D148 leaves out.

App code is each tracked Python, JavaScript, template and CSS file under `server/` outside `tests/`, `migrations/`, `vendor/` and `node_modules/` folders, `server/tools/`, the conftest files, the `.min.js` files and `racing/engine/scheduling/generator_tables.py`: 539 files at `8d4a4015`, 304 of them Python. Run from `server/`, one at a time; each coverage run is a full run, about 10 to 11 min on SQLite, 10 to 14 min on Postgres and 3 to 4 min for the browser suite on 16 cores:

```sh
tools/dev.sh python3 -I ../plan/notes/deslop_rank.py --self-check
rm -rf ../.slop-cov ui/static/timer/js/timer ui/static/timer/css/timer.css
mkdir -p ../.slop-cov
git ls-files '*.py' | grep -v -E '(^|/)(tests|migrations)/|^tools/|conftest\.py$|generator_tables\.py$' > ../.slop-cov/app-py.txt
tools/dev.sh -e COVERAGE_FILE=$PWD/../.slop-cov/sqlite.cov uv run --with pytest-cov pytest -n auto --cov=. --cov-config=../plan/notes/deslop.coveragerc --cov-report=
tools/dev.sh --pg -e COVERAGE_FILE=$PWD/../.slop-cov/pg.cov uv run --with pytest-cov pytest -n auto --cov=. --cov-config=../plan/notes/deslop.coveragerc --cov-report=
tools/dev.sh -e COVERAGE_FILE=$PWD/../.slop-cov/browser.cov uv run --with pytest-cov pytest -n auto --cov=. --cov-config=../plan/notes/deslop.coveragerc --cov-report= -m browser ui
tools/dev.sh -e COVERAGE_FILE=$PWD/../.slop-cov/all.cov uv run --with coverage coverage combine --rcfile=../plan/notes/deslop.coveragerc --keep ../.slop-cov/sqlite.cov ../.slop-cov/pg.cov ../.slop-cov/browser.cov
tools/dev.sh -e COVERAGE_FILE=$PWD/../.slop-cov/all.cov uv run --with coverage coverage report --rcfile=../plan/notes/deslop.coveragerc -m --sort=miss > ../.slop-cov/report.txt
tools/dev.sh sh -c 'uv run --with vulture vulture --min-confidence 60 $(cat ../.slop-cov/app-py.txt)' > ../.slop-cov/vulture.txt
tools/dev.sh sh -c 'uv run --with pylint pylint --disable=all --enable=duplicate-code,too-many-statements --min-similarity-lines=4 --ignore-imports=y --ignore-docstrings=y --ignore-comments=y --max-statements=40 --output-format=parseable $(cat ../.slop-cov/app-py.txt)' > ../.slop-cov/pylint.txt
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -e npm_config_cache=/tmp/npm -v "$PWD:/src:ro" -v "$PWD/../.slop-cov:/out" -w /src node:22.12.0-bookworm-slim npx --yes jscpd@4.0.5 --silent --min-lines 6 --min-tokens 50 --pattern '**/*.{html,js,css}' --ignore '**/vendor/**,**/*.min.js,**/tests/**,tools/**' --gitignore --reporters json --output /out/jscpd .
tools/dev.sh python3 -I ../plan/notes/deslop_rank.py ../.slop-cov > ../plan/notes/deslop-ranking.tsv
tools/dev.sh python3 -I ../plan/notes/deslop_rank.py --top 20 ../plan/notes/deslop-ranking.tsv
```

The self-check runs the classifier and the wrapper finder on a small tree the script holds (a dead `@property`, a dead class, a function whose last statement spans lines, a one-caller wrapper imported by name, a `getattr`-built name, a name a template reads, a name only a test reads) and exits 1 on a wrong answer; plan/tests/test_deslop_rank.py runs it, and it stands in for unit tests. The `rm -rf` starts from a checkout with no build output: `manage.py build_timer` writes `ui/static/timer/js/timer/` and `ui/static/timer/css/timer.css`, which `.gitignore` holds, and a run that finds them built leaves `ui/timer_build.py`'s build path unreached (11 unreached statements on a clean checkout, 16 with the build in place). `coverage combine` counts a line as reached when any of the three runs reaches it, and `deslop.coveragerc` stores paths relative to `server/`, so data from another checkout combines too. vulture exits 3 and pylint 8 when they find something. `.slop-cov/` is in `.gitignore`; `tools/dev.sh` mounts the drafts folder read-only, so the outputs live in the checkout.

## What each column holds

`deslop-ranking.tsv` holds every app file, one row each, with:

- **unreached**: the `Miss` column of `report.txt` (Python only).
- **vulture**: the module's findings in `vulture.txt`, imports left out.
- **dead names**: the findings nothing reads, below.
- **duplicate blocks**: the distinct line ranges of the module that a duplicate finder matches elsewhere, overlapping ranges merged: pylint's R0801 ranges for Python (its `==module:[a:b]` lines; pylint files every R0801 under the last module it read, and lists a block once per pairing), and jscpd's clones of 6 lines or more for JavaScript, templates and CSS (a clone inside one file gives that file two ranges).
- **long functions**: R0915, over 40 statements.
- **one-caller wrappers**: an undecorated function or method whose body, past its docstring, is one `return` or call that passes on only its own parameters, and that one line outside tests names, its own lines and import lines left out, so a wrapper imported by name into its caller counts one caller. A call to the same name on another object, as a session proxy does, keeps an interface and is left out. The column shows the callers outside tests and in them.
- **names only tests read**: findings that only files in `tests/` folders and conftests name, with those files.

`deslop_rank.py` reads a name's readers with `git grep -I -nw NAME -- server website testing` from the repository root, less Markdown, mentions inside a pair of backticks (a docstring's `` `name()` ``) and import lines; it stops when `git grep` exits with anything but 0 or 1. website/ is grepped for the PR's evidence but does not count as a reader: the PHP often has the same name and never calls the port.

The list ranks by dead names, then duplicate blocks, long functions and one-caller wrappers together, then unreached statements.

## What counts as dead

- A finding is dead when nothing but its own definition (its decorators' lines and its `def` or `class` line) names it, and, for a function or method, no run reaches any statement of its body, judged at each statement's first line as coverage lists them. A class body runs at import, so a class is judged by its methods' bodies, and a class with no method is never dead. These are readers too, so `deslop_rank.py` leaves the finding out: a decorator other than `@property` (`@action(...)` in `legacy_api/handlers/`, `@register.filter`), a `getattr` that builds the name from a literal start (`on_` in `preferences.py`, `_` in `racing/services/heats.py`), a class body's assignment (a model field, a dataclass field, an enum member, an interface alias), anything in `derbynet/settings.py`, and Django's and the libraries' hook names (`Meta`, `Command`, `add_arguments`, `handle`, `pre_save`, `process_exception`, `extendMarkdown`, `text_factory`, `ready`). A URL conf, a template and a settings string name it, so grep finds them.
- vulture's `attribute` findings (`self.x = ...`) are listed but never dead: a library or a template reads most of them.
- A name only tests read is not dead: a test that calls it wrote a behavior down (D148). It goes on the owner's list below, not out of the code.
- An unreached line inside a function that has callers is untested, not dead: removing it changes what the function does on the input that reaches it. The coverage found 668 unreached statements in 21,500 at `51c19f40`, and each one #555 read was a guard or a branch of that kind, such as `heats_percent`'s zero-heats `return 0`.
- A local that only renames a value used once, and a one-caller wrapper, go inline.

## The top of the ranking at 7c8d9046

The whole list is `deslop-ranking.tsv`. Its top rows:

| # | Module | Lines | Dead names | Duplicate blocks | Long functions | One-caller wrappers | Unreached | vulture |
|---|---|---|---|---|---|---|---|---|
| 1 | `racing/models.py` | 400 | 0 | 2 | 0 | 0 | 0 of 173 | 47 |
| 2 | `ui/static/timer/js/mobile.js` | 188 | 0 | 2 | 0 | 0 | 0 of 0 | 0 |
| 3 | `transfer/importer.py` | 334 | 0 | 0 | import_derbynet (54) | 0 | 7 of 173 | 0 |
| 4 | `racing/services/workbook.py` | 321 | 0 | 0 | standings_rows (42) | 0 | 6 of 185 | 0 |
| 5 | `racing/services/schedule.py` | 234 | 0 | 1 | 0 | 0 | 5 of 95 | 0 |
| 6 | `core/models.py` | 289 | 0 | 1 | 0 | 0 | 4 of 136 | 22 |
| 7 | `racing/services/heats.py` | 518 | 0 | 0 | 0 | set_racing (1 caller, 12 in tests) | 4 of 255 | 13 |
| 8 | `ui/dashboard/presenter.py` | 474 | 0 | 0 | present (54) | 0 | 4 of 232 | 9 |
| 9 | `awards/models.py` | 146 | 0 | 1 | 0 | 0 | 2 of 35 | 4 |
| 10 | `racing/services/reschedule.py` | 567 | 0 | 1 | 0 | 0 | 1 of 197 | 0 |
| 11 | `racing/services/standings.py` | 296 | 0 | 1 | 0 | 0 | 0 of 84 | 0 |
| 12 | `roster/services/structure.py` | 188 | 0 | 1 | 0 | 0 | 0 of 58 | 0 |
| 13 | `ui/static/ui/camera.js` | 88 | 0 | 1 | 0 | 0 | 0 of 0 | 0 |
| 14 | `ui/static/ui/replay.js` | 713 | 0 | 1 | 0 | 0 | 0 of 0 | 0 |
| 15 | `ui/templates/ui/awards/list.html` | 31 | 0 | 1 | 0 | 0 | 0 of 0 | 0 |
| 16 | `ui/templates/ui/groups/editor.html` | 161 | 0 | 1 | 0 | 0 | 0 of 0 | 0 |
| 17 | `roster/services/preferences.py` | 573 | 0 | 0 | 0 | 0 | 50 of 333 | 12 |
| 18 | `legacy_api/history_formatter.py` | 621 | 0 | 0 | 0 | 0 | 49 of 360 | 39 |
| 19 | `media/photos.py` | 1304 | 0 | 0 | 0 | 0 | 42 of 699 | 1 |
| 20 | `transfer/legacy/tables.py` | 774 | 0 | 0 | 0 | 0 | 27 of 326 | 0 |

At `51c19f40`, before #555, `ui/dashboard/presenter.py` ranked first with two dead names (`scheduled_percent` and `_who`, as `deslop_rank.py` gives them on that checkout with its coverage, vulture and pylint outputs), `present()` at 55 statements, 8 unreached statements and no duplicate block. #555 took it over `racing/services/purge.py` and `ui/history/state.py`, which are smaller, because it had the most dead names, and deleting them and one alias was the whole change: a pilot that only deletes tries the procedure on a diff no test can see. `present()`, now 54 statements, stays whole: it builds one template context from one payload, and splitting it would add helpers and mutants for no reader's gain. Presenter stays on #556's list for that function only.

## Names only tests read, for the owner

No file outside `tests/` folders and conftests reads these, at `8d4a4015`. D148 keeps them; the owner decides each. Removing one also removes the tests named beside it, and the README or docstring sentence that names it changes with it.

- `awards/services.py` `partition_list`: `awards/tests/test_draws_from.py`, `awards/tests/test_judging.py`, `awards/tests/test_partition_lists.py`, `legacy_api/tests/test_racers.py`
- `core/events.py` `COPIED`: `core/tests/test_event_lifecycle.py`
- `core/events.py` `NOT_COPIED`: `core/tests/test_event_lifecycle.py`
- `legacy_api/encoding.py` `is_php_numeric`: `legacy_api/tests/test_encoding.py`
- `legacy_api/registry.py` `DEFERRED`: `legacy_api/tests/test_registry.py`, `legacy_api/tests/test_testing_scripts.py`
- `legacy_api/registry.py` `LIKE_PHP`: `ui/tests/test_navigation.py`
- `legacy_api/registry.py` `REMOVED`: `legacy_api/tests/test_registry.py`
- `legacy_api/registry.py` `UNDECIDED_DIVERGENCES`: `ui/tests/test_navigation.py`
- `legacy_api/xml.py` `take_action`: `legacy_api/tests/test_xml.py`
- `racing/engine/groups/aggregates.py` `constituents_closure`: `racing/engine/tests/test_aggregates.py`, `racing/engine/tests/test_aggregates_parity.py`
- `racing/engine/heat_state.py` `find_row`: `racing/engine/tests/test_heat_state.py`
- `racing/engine/results.py` `mirror_mask`: `racing/engine/tests/test_results.py`
- `racing/engine/scheduling/adjuster.py` `NodeBudget`: `racing/engine/tests/reschedule_replay.py`, `racing/engine/tests/test_adjuster.py`, `racing/engine/tests/test_close_lanes.py`, `racing/engine/tests/test_reschedule_determinism.py`, `racing/engine/tests/test_reschedule_properties.py`, `racing/engine/tests/test_reschedule_quirks.py`, `racing/services/tests/test_reschedule.py`, `racing/services/tests/test_reschedule_replay.py`, `ui/tests/test_kiosk_pages.py`
- `racing/engine/scheduling/lanes.py` `mirror_lanes`: `racing/engine/tests/test_lanes.py`
- `racing/engine/scheduling/ordered.py` `reference_ordered_schedule`: `racing/engine/tests/test_schedule_parity.py`
- `racing/services/heats.py` `cancel_running_round`: `racing/services/tests/test_heats.py`
- `racing/services/playlist.py` `skip_waiting_step`: `racing/services/tests/test_rounds.py`, `racing/tests/test_a_result_closes_the_intermission.py`, `racing/tests/test_race_day.py`, `racing/tests/test_result_changes_rebuild_the_final.py`, `racing/tests/test_timer_test_during_the_intermission.py`
- `racing/services/results.py` `record_timer_result`: `legacy_api/tests/test_race_control.py`, `racing/services/tests/test_audit.py`, `racing/services/tests/test_heat_concurrency.py`, `racing/services/tests/test_heat_state_parity.py`, `racing/services/tests/test_heats.py`, `racing/services/tests/test_lanes.py`, `racing/services/tests/test_master.py`, `racing/services/tests/test_points_rerun.py`, `racing/services/tests/test_timer_transcripts.py`, `racing/tests/test_a_result_closes_the_intermission.py`, `racing/tests/test_all_zero_lanes.py`, `racing/tests/test_did_not_finish.py`, `racing/tests/test_playlist_script.py`, `racing/tests/test_result_changes_rebuild_the_final.py`, `ui/tests/race.py`, `ui/tests/test_dashboard.py`
- `ui/server_urls.py` `preferred_urls`: `ui/tests/test_server_urls.py`
- `ui/timer_build.py` `JAVA_SRC`: `ui/tests/test_timer_pages.py`

## Not ranked

- Coverage of a subprocess a test starts, such as `manage.py` run as a command, is not recorded, so its lines count as unreached.
- CI's legacy API run with `DERBYNET_ENABLE_TEST_ENDPOINTS=1` (`.github/workflows/server.yml`, "Test the legacy API with the test endpoints on") and the `-m full` schedule sweep are outside the union, so code only they reach counts as unreached.
- jscpd reads no Django template syntax, so it compares templates as markup.

## Left for later

- `built_prefixes()` exempts every name with a `getattr`-built start anywhere in the module, such as every `_` name in `racing/services/heats.py`, not only the methods of the class that calls `getattr`.
- Callers are counted by name, so another module's name that happens to match counts as one: `ui/checkin/views.py`'s `_toast()` has one caller, but `ui/dashboard/views.py` imports `toast_html as _toast` and calls that, so the finder sees two.
- `forwards()` looks at the outermost call only, so `return f(g(x))` is not a wrapper. #556 checks its module for these by hand.

## The per-module procedure

1. Rerun the commands above on the PR's base, and take the module's row from `deslop-ranking.tsv`. Run them in a detached worktree of the base (`git worktree add --detach ../derbynet-wt-N-base origin/master`), not the branch's, so the code change of step 3 can go on beside them: the coverage runs import the module and the report reads its source again at the end, and #556 module 9 edited its module two minutes into a base run in the branch's worktree and had to stop and restart it.
2. Check each dead name again with the `git grep` above, and read `legacy_api/registry.py`, the URL confs and the templates for it.
3. Make only these changes: delete dead names, inline a one-use alias or a one-caller wrapper, merge a duplicate block, split a long function. Leave every comment that is not wrong, every test, conftest, migration, golden fixture, parity expectation and deviation, and `server/tools/` (D148). A merge keeps `legacy_api/tests/test_registry.py` (thin handlers) and `ui/tests/test_rules_in_services.py` (rules in services) true.
4. Commit the code change, and push nothing yet. Read its diff first for each docstring and comment it adds against the code, since an amend after the runs below starts them again: #556 module 10's `_decode_key()` docstring said every skipped key gets a report line, which the `CONVERTED` keys do not, and the fix stopped and restarted the code commit's ranking run. Rerun the commands at that commit and fill the PR's table. Commit the regenerated `deslop-ranking.tsv` and the note's top rows, the `--top 20` command's output pasted under a heading that names the code commit (`plan/tests/test_deslop_rank.py` checks the table against the TSV), so the list on master names the head it was taken at.
5. Push both commits in one push, the PR's first (D85's draft opens there): its hook's `tools/source-checks.sh` run at the tip is the hand-off's (D112, D129). A push of the code commit alone runs the hook twice, about 15 min each, the second on a commit that changes only `plan/notes/`: PR 583 did (#556 retro). Then run what `plan/bin/affected-tests` prints for the head, the ranking commit, the mutant lines first, while CI runs; their logs keep the `cwd ... HEAD <sha>` header, which names that head: a change that adds a condition needs its mutants killed by the tests that exist.

A change that only deletes code skips the coverage runs of steps 1 and 4 (D154). After the code commit, `tools/dev.sh python3 -I ../plan/notes/delete_only.py` decides: it prints `delete-only: yes` and exits 0 when `git diff --numstat --no-renames origin/master...HEAD -- server/` adds no line and deletes at least one, and names each file it deletes from. Such a PR commits nothing under `plan/notes/`: `deslop-ranking.tsv` and the table above stay as measured at the head their heading names, so every row is true as of that one commit. It is one commit in one push, and step 5's `affected-tests` lines run at it. The next module PR that is not delete-only, or the last module's PR, runs the commands and regenerates every row.

The PR shows:

- a table of the module's line count, statements, unreached statements, vulture findings, dead names, duplicate blocks, long functions and one-caller wrappers, before and after; a delete-only PR takes its after column's line count from `wc -l` and its dead names and one-caller wrappers from the `git grep` above, marks the cells it did not measure, and names any other row it knows moved, such as the module of a deleted name's only reader or of the other side of a deleted duplicate block;
- each module whose rank in the top rows above, or whose row of `deslop-ranking.tsv`, the diff changes (`git diff origin/master...HEAD -- plan/notes/`): a row that moves up because the PR's modules left above it, one that enters or leaves, and a row master's drift changed. Name each by its path, by a longer path ending in it (`server/...`), or by a tail of it that no other row of the table or the TSV ends in (`awards/list.html`, but not `models.py`); one line can hold them all. `plan/bin/pr-evidence 556 --check` names each one the body leaves out, and asks for `git fetch origin` when origin/master is older than the branch's base. #556 module 11's body (PR 703) left out the TSV row master's drift changed until review, and module 13's draft (PR 707) said no row outside its files moved when 14 had moved up and 4 had entered (#556 module 13 retro);
- `git diff --stat origin/master...HEAD`, which touches no `tests/` folder, conftest, migration, `server/tests/golden/` or `server/tools/`;
- `grep -rnw NAME server/ website/ testing/` for each removed name, empty;
- the full SQLite, Postgres and browser runs' summary lines, with the code commit named in a sentence ("Full runs at `<sha>`"), not in a `cwd ... HEAD` header line: `plan/bin/pr-evidence --check` refuses a header at any commit but the PR's head (PR 584's review); and CI's run link, which alone stands for the full runs in a delete-only PR (`server.yml` runs pytest on SQLite and Postgres and the browser suite);
- a list item for each line `plan/bin/pr-evidence 556` prints, which `--check` reads.
