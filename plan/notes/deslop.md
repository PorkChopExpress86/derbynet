# Deslop: the ranked modules and the per-module procedure (#555, #556)

D148 cleans the Django app code under `server/` one module per PR, with no change a race crew, a timer, a kiosk or a test can see. This note gives the commands that rank the modules, the ranking they gave, and the procedure each follow-up PR (#556) uses. #555 cleaned the first module, `ui/dashboard/presenter.py`.

## The commands

The tools come from uv's `--with` option and a pinned Node image, so `uv.lock` and `pyproject.toml` stay as they are and no suite's inputs change. `deslop_rank.py`, beside this note, joins their outputs; it is not under `server/tools/`, which D148 leaves out.

App code is each tracked Python, JavaScript, template and CSS file under `server/` outside `tests/`, `migrations/`, `vendor/` and `node_modules/` folders, `server/tools/`, the conftest files, the `.min.js` files and `racing/engine/scheduling/generator_tables.py`: 540 files at `HEAD_SHA`, 305 of them Python. Run from `server/`, one at a time; each coverage run is a full run, about 11 min on SQLite, 11 min on Postgres and 3 min for the browser suite on 16 cores:

```sh
mkdir -p ../.slop-cov
git ls-files '*.py' | grep -v -E '(^|/)(tests|migrations)/|^tools/|conftest\.py$|generator_tables\.py$' > ../.slop-cov/app-py.txt
tools/dev.sh -e COVERAGE_FILE=$PWD/../.slop-cov/sqlite.cov uv run --with pytest-cov pytest -n auto --cov=. --cov-config=../plan/notes/deslop.coveragerc --cov-report=
tools/dev.sh --pg -e COVERAGE_FILE=$PWD/../.slop-cov/pg.cov uv run --with pytest-cov pytest -n auto --cov=. --cov-config=../plan/notes/deslop.coveragerc --cov-report=
tools/dev.sh -e COVERAGE_FILE=$PWD/../.slop-cov/browser.cov uv run --with pytest-cov pytest -n auto --cov=. --cov-config=../plan/notes/deslop.coveragerc --cov-report= -m browser ui
tools/dev.sh -e COVERAGE_FILE=$PWD/../.slop-cov/all.cov uv run --with coverage coverage combine --rcfile=../plan/notes/deslop.coveragerc --keep ../.slop-cov/sqlite.cov ../.slop-cov/pg.cov ../.slop-cov/browser.cov
tools/dev.sh -e COVERAGE_FILE=$PWD/../.slop-cov/all.cov uv run --with coverage coverage report --rcfile=../plan/notes/deslop.coveragerc -m --sort=miss > ../.slop-cov/report.txt
tools/dev.sh sh -c 'uv run --with vulture vulture --min-confidence 60 $(cat ../.slop-cov/app-py.txt)' > ../.slop-cov/vulture.txt
tools/dev.sh sh -c 'uv run --with pylint pylint --disable=all --enable=duplicate-code,too-many-statements --min-similarity-lines=4 --ignore-imports=y --ignore-docstrings=y --ignore-comments=y --max-statements=40 --output-format=parseable $(cat ../.slop-cov/app-py.txt)' > ../.slop-cov/pylint.txt
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp -e npm_config_cache=/tmp/npm -v "$PWD:/src:ro" -v "$PWD/../.slop-cov:/out" -w /src node:22.12.0-bookworm-slim npx --yes jscpd@4.0.5 --silent --min-lines 6 --min-tokens 50 --pattern '**/*.{html,js,css}' --ignore '**/vendor/**,**/*.min.js,**/tests/**,tools/**' --reporters json --output /out/jscpd .
tools/dev.sh python3 -I ../plan/notes/deslop_rank.py ../.slop-cov > ../plan/notes/deslop-ranking.tsv
```

`coverage combine` counts a line as reached when any of the three runs reaches it, and `deslop.coveragerc` stores paths relative to `server/`, so data from another checkout combines too. vulture exits 3 and pylint 8 when they find something. `.slop-cov/` is in `.gitignore`; `tools/dev.sh` mounts the drafts folder read-only, so the outputs live in the checkout.

## What each column holds

`deslop-ranking.tsv` holds every app file, one row each, with:

- **unreached**: the `Miss` column of `report.txt` (Python only).
- **vulture**: the module's findings in `vulture.txt`, imports left out.
- **dead names**: the findings nothing reads, below.
- **duplicate blocks**: pylint's R0801 blocks that name the module (its `==module:[a:b]` lines; pylint files every R0801 under the last module it read), and for JavaScript, templates and CSS, jscpd's clones of 6 lines or more, each side of a clone counting once.
- **long functions**: R0915, over 40 statements.
- **one-caller wrappers**: an undecorated function or method whose body, past its docstring, is one `return` or call that passes on only its own parameters, and that one line outside tests names. A call to the same name on another object, as a session proxy does, keeps an interface and is left out. The column shows the callers outside tests and in them.
- **names only tests read**: findings that only files in `tests/` folders and conftests name, with those files.

`deslop_rank.py` reads a name's readers with `git grep -I -nw NAME -- server website testing` from the repository root, less Markdown and mentions in backticks (a docstring's `` `name()` ``). website/ is grepped for the PR's evidence but does not count as a reader: the PHP often has the same name and never calls the port.

The list ranks by dead names, then duplicate blocks, long functions and one-caller wrappers together, then unreached statements.

## What counts as dead

- A finding is dead when nothing but its own definition names it, and, for a function, method or class, no run reaches its body. These are readers too, so `deslop_rank.py` leaves the finding out: a decorator other than `@property` (`@action(...)` in `legacy_api/handlers/`, `@register.filter`), a `getattr` that builds the name from a literal start (`on_` in `preferences.py`, `_` in `racing/services/heats.py`), a class body's assignment (a model field, a dataclass field, an enum member, an interface alias), anything in `derbynet/settings.py`, and Django's and the libraries' hook names (`Meta`, `Command`, `add_arguments`, `handle`, `pre_save`, `process_exception`, `extendMarkdown`, `text_factory`, `ready`). A URL conf, a template and a settings string name it, so grep finds them.
- vulture's `attribute` findings (`self.x = ...`) are listed but never dead: a library or a template reads most of them.
- A name only tests read is not dead: a test that calls it wrote a behavior down (D148). It goes on the owner's list below, not out of the code.
- An unreached line inside a function that has callers is untested, not dead: removing it changes what the function does on the input that reaches it. The coverage found 668 unreached statements in 21,500 at `51c19f40`, and each one #555 read was a guard or a branch of that kind, such as `heats_percent`'s zero-heats `return 0`.
- A local that only renames a value used once, and a one-caller wrapper, go inline.

## The top of the ranking at HEAD_SHA

The whole list is `deslop-ranking.tsv`. Its top rows:

TOP_TABLE

At `51c19f40`, before #555, `ui/dashboard/presenter.py` ranked first with two dead names (`_who` and `RoundCard.scheduled_percent`), `present()` at 55 statements, 8 unreached statements and no duplicate block. #555 took it over `racing/services/purge.py` and `ui/history/state.py`, which are smaller, because it had the most dead names, and those plus one alias were the whole change: a pilot that deletes code tests the procedure without a change any test must catch. `present()`, now 54 statements, stays whole: it builds one template context from one payload, and splitting it would add helpers and mutants for no reader's gain. Presenter stays on #556's list for that function only.

## Names only tests read, for the owner

No file outside `tests/` folders and conftests reads these, at `HEAD_SHA`. D148 keeps them; the owner decides each. Removing one also removes the tests named beside it, and the README or docstring sentence that names it changes with it.

TEST_ONLY

## Not ranked

- Coverage of a subprocess a test starts, such as `manage.py` run as a command, is not recorded, so its lines count as unreached.
- CI's legacy API run with `DERBYNET_ENABLE_TEST_ENDPOINTS=1` (`.github/workflows/server.yml`, "Test the legacy API with the test endpoints on") and the `-m full` schedule sweep are outside the union, so code only they reach counts as unreached.
- jscpd reads no Django template syntax, so it compares templates as markup.

## The per-module procedure

1. Rerun the commands above on the PR's base, and take the module's row from `deslop-ranking.tsv`.
2. Check each dead name again with the `git grep` above, and read `legacy_api/registry.py`, the URL confs and the templates for it.
3. Make only these changes: delete dead names, inline a one-use alias or a one-caller wrapper, merge a duplicate block, split a long function. Leave every comment that is not wrong, every test, conftest, migration, golden fixture, parity expectation and deviation, and `server/tools/` (D148). A merge keeps `legacy_api/tests/test_registry.py` (thin handlers) and `ui/tests/test_rules_in_services.py` (rules in services) true.
4. Run what `plan/bin/affected-tests` prints for the head, the mutant lines first: a change that adds a condition needs its mutants killed by the tests that exist.
5. Rerun the commands on the head, and fill the PR's table.

The PR shows:

- a table of the module's line count, statements, unreached statements, vulture findings, dead names, duplicate blocks, long functions and one-caller wrappers, before and after;
- `git diff --stat origin/master...HEAD`, which touches no `tests/` folder, conftest, migration, `server/tests/golden/` or `server/tools/`;
- `grep -rnw NAME server/ website/ testing/` for each removed name, empty;
- the full SQLite, Postgres and browser runs' summary lines, and CI's run link.
