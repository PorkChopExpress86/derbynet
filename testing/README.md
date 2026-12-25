# DerbyNet test suite

The tests are shell scripts that drive a running DerbyNet server over HTTP, plus
a few Puppeteer scripts in `puppeteer/`.  `exercise-one-database.sh` runs all of
them.  The `php-suite` GitHub Actions workflow runs the suite against the PHP
server image on every push to master, and on a pull request that changes the
suite or what the image is built from.

## Run the suite on Linux

You need `docker` and `bash`.  From the root of a git checkout, run:

    testing/docker/run-suite.sh

The script does everything inside containers, and takes a while (a first run
also downloads and builds the images).  It

1. builds a harness image with the test tools,
2. builds the gitignored files the PHP pages need (`website/inc/banner.inc`,
   `website/timer.php`, and so on),
3. builds the server image from `installer/docker/Dockerfile` and starts it with
   a fresh data volume,
4. raises the PHP and nginx timeouts, which `test-extended-scheduling.sh` needs,
5. runs `test-face-detection.sh`, `js-syntax-check.sh`, and
   `exercise-one-database.sh http://localhost ez`, and
6. removes the server container and its volume.

A successful run prints the line

    <<<<<<<<<<<<<<<<<<<<<<<< Test run complete >>>>>>>>>>>>>>>>>>>>>>>>

as the last line of the suite's output.  Any failure stops the run with
`TEST FAILURE` and the last response received.  `testing/output.curl`,
`testing/debug.curl`, and `testing/suite.log` hold the details.

Name the steps to run some of them, e.g. `run-suite.sh harness assets server`
to leave a server running, and then `run-suite.sh suite`; `run-suite.sh logs`
prints the server's log, and `run-suite.sh clean` removes the server.  Set
`DERBYNET_TEST_PREFIX` to change the prefix (`derbynet-test`) on the names of
the images, container, and volume.

Run from a regular checkout, not a `git worktree`: the containers can't see the
repository's git directory, and the build needs it.

To see what PHP does with one script, from a regular checkout or a worktree,
build the images once with `run-suite.sh harness assets server clean` from the regular
checkout (a missing image makes the script print that command, with the
checkout's path and the prefix), and then run

    testing/docker/php-scratch.sh test-points-racing.sh

The images are named after `DERBYNET_TEST_PREFIX`, or `DERBYNET_PHP_IMAGES` when
it is set, so a run under a prefix of its own uses images built under another
without retagging them; the container and volume keep the prefix:

    DERBYNET_TEST_PREFIX=r4x DERBYNET_PHP_IMAGES=derbynet-pollres testing/docker/php-scratch.sh test-points-racing.sh

It starts a throwaway PHP server, creates the event, runs the script against
it, and removes the server. Pass `--no-event` for a script that sets the event
up itself, such as `exercise-one-database.sh`. A fresh PHP server has no event,
so a script that logs in first fails with `parse error: Invalid numeric literal`
until `setup.nodata` has created one.

Most suite scripts expect the state an earlier script left. A probe that needs
racers runs a setup script first, without `--no-event`, since `reset-database.sh`
needs the event: `setup-single-group-operation.sh` leaves 14 racers checked in
and the first heat racing, and `setup-basic-no-photos.sh` imports the roster
that `test-basic-checkins.sh` checks in. #251 lost two tries to
`test-basic-checkins.sh` with no roster and to `--no-event` before
`reset-database.sh` (#251 retro).

The `server` workflow runs three helpers between its suites, each with the
base URL first. `import-csv-roster.sh <url> <file>` imports the racers of a
CSV file of first name, last name, car number and partition
(`data/outlaw-class.csv`). `photo-setup.sh` uploads the headshots and car
photos in `data/` that the photo suites assign. `snapshot-round-trip.sh`
takes a snapshot, changes the database, and puts the snapshot back, refused
as nobody and accepted as the coordinator.
`server/legacy_api/tests/test_testing_scripts.py` fails when a script CI
runs, other than a `test-*.sh` suite, is not named in this file.

Each fetch in `common.sh` (`curl_getj`, `curl_postj`, `curl_page` and the
other `curl_` functions) overwrites `$DEBUG_CURL` with its own response, so a
probe reads what it needs from that file before its next fetch. #500's second probe
fetched the standings between a heat's fetch and the `jq` over its racers,
and printed an empty roster (#500 retro).

A server database can't be reused: setup (`ez-new=testdb`) fails with
`already_exists` the second time, so each run needs a fresh data volume.  The
script always makes one.

To measure a PHP page in a browser, pass `--keep`: the server stays up on a
port of localhost, in the state the script left, and the script prints that
URL and the command that removes the server.  Put a probe script in `testing/`
(such as `testing/zz-probe-250.sh`, deleted afterwards), where `common.sh`
finds `default.passwords`.  #250 ran the containers by hand to keep a server,
and lost three tries to the working folder, a login the next harness run no
longer had, and the passwords file (#250 retro).

Under the master schedule, PHP's on-deck chart holds only the heats of the
current heat's round number (`json-ondeck.inc:22-24`), so with no current heat
it is empty. A schedule generated with the master schedule already on makes its
first heat current (`action.schedule.generate.inc:55-57`); turning the setting
on after generating leaves no current heat, and the chart empty until
`heat.select`. #283's probe waited on an empty chart until it timed out. The
#283 retro's runs, 8 racers in two classes on 4 lanes: Lions scheduled with
the setting off, 16 chart rows; the setting turned on, 0; then `heat.select
next-up`, 16, or White's Wolves scheduled with it on, 32, round 1 current.

## Run individual scripts from the host

The scripts need `bash`, `curl`, `jq`, `perl`, `xmllint` (Debian and Ubuntu
package `libxml2-utils`, used only for the XML responses), `md5sum`, and
ImageMagick's `identify` and `convert` (`test-photo-manipulations.sh` measures
photos with them).  The Puppeteer tests and `js-syntax-check.sh`
also need `node`: run `npm ci` in `testing/puppeteer` and
`export NODE_PATH=$PWD/testing/puppeteer/node_modules`.

Start a server that listens on a port of localhost:

    DERBYNET_TEST_PORT=8080 testing/docker/run-suite.sh harness assets server timeout

Then give the script the server's URL, for example

    bash testing/exercise-one-database.sh http://localhost:8080 ez

Stop the server with `testing/docker/run-suite.sh clean`.

## Write a test that works against any server

The suite is meant to gate more than one server, so a test checks behavior
through JSON and stable keys, and not through what the PHP server happens to
render or number:

- To look at a page, use `curl_page`.  It checks the status and the error text
  and doesn't parse the HTML.  `page_text` gives a page's visible text.
- To check standings, read the workbook that `export-json.php` serves with
  `standings_sheet`, `standings_row` and `expect_row`.
- Which pages each role can open is `fixtures/role-pages.json`, and
  `test-permissions.sh` holds every server to it, with the pages Django decided
  otherwise in `fixtures/role-pages-django.json` (see below).
- Never write a database ID.  Look it up by a stable key with `racerid_of`
  (car number), `racerid_named`, `roundid_of` (class and round), `classid_of`,
  `rankid_of`, `partitionid_of` and `awardid_of`, or take it from the response
  that created the thing.  Each lookup fails when nothing matches.  To check
  that a group is gone, use `expect_no_class`, `expect_no_rank` or
  `expect_no_partition`, which fail unless the server sent the list.
  `normalize_ids` replaces every ID in a response with a label, to compare it
  with a golden response.
- `check-no-literal-ids.sh` fails when a script contains a literal ID.  An
  exception goes in `check-no-literal-ids.allowlist`, with its reason.

The suite also runs with the IDs shifted.  `DERBYNET_SHIFT_IDS=1
testing/docker/run-suite.sh` makes the server's SQLite tables never reuse an ID,
the way Django's don't, and creates and deletes throwaway rows after every
database reset (`shift-ids.sh`), so that nothing created in the suite gets its
usual ID.

`test-ab-initio-setup.sh` is PHP only.  Set `DERBYNET_BACKEND=django` to skip it.
With `DERBYNET_BACKEND=django`, `test-visit-each-page.sh` expects `print.php` to
answer 404, since the Django server drops the printables (#55).  Given the role
as its second argument, as `test-each-role.sh` gives it, it also expects
`replay.message` refused as `notauthorized` for RaceCrew and the anonymous
role, which lack `CONTROL_RACE` (D16).  `action.replay.message.inc` has no
permission check (line 4 is a "TODO: Permissions?" comment), and against PHP
`test-each-role.sh` passes as all three roles (#240, run with
`docker/php-scratch.sh`).  Any other role, or none, fails the script on
Django.

With `DERBYNET_BACKEND=django`, `exercise-one-database.sh` skips its four
Puppeteer steps, which drive PHP's pages, and names the test that replaces
each (#240).  The `exercise` job of `.github/workflows/server.yml` runs the
whole script that way against Django, on SQLite and on Postgres, from
`setup.nodata` (`ez`) to the snapshot round trip, and fails on the first
failed step.

`test-permissions.sh` holds each server to the page access it decided on.  By
default it checks PHP's: every page in `fixtures/role-pages.json`, where an
allowed page answers 200 and a denied one redirects to the login page.  With
`DERBYNET_BACKEND=django` it differs in two ways (#204):

- Django answers each old page URL with a 301 to its rebuilt page (D20), so
  the script follows that one redirect and judges the page it lands on: an
  allowed page answers 200, and a denied one a 302 to the login page.  A second
  redirect, or one to another server, fails.  The 301 targets are not in any
  fixture, so moving a page doesn't break the suite.
- `fixtures/role-pages-django.json` is an override that moves each page whose
  access Django decided otherwise into the other list, with the quirk id or
  owner decision that says why, so it reads as a diff against the PHP fixture.
  Anonymous visitors and `RaceCrew` are denied `replay.php` and `camera.php`,
  which need `CONTROL_RACE` (D16), `timer-test.php`, which needs it too (S21,
  D72), and `preferences.php`, which needs a login with `SET_UP` (S4): PHP
  serves anyone its RaceInfo dump (`website/preferences.php:7-15`,
  `website/inc/preferences.inc:534`), `ballot_password` among it (`:93`).
  `RaceCrew`'s permissions, 8687 (`server/accounts/defaults.py:15`), lack
  `CONTROL_RACE`, 512 (`server/accounts/permissions.py:29`).  `RaceCrew` is
  also denied `fakeroster.php`, which needs `SET_UP` (C56), and
  `fake-timer.php`, which needs `TIMER_MESSAGE`, 4096
  (`server/accounts/permissions.py:32`), as the messages it sends do (D96).
  Anonymous visitors are denied `fake-timer.php` by the PHP fixture already,
  and `RaceCoordinator` holds every bit.  The script fails
  when the override moves a page the PHP fixture doesn't have in the other
  list, and prints how many pages it checked for each role.
  `server/tests/test_role_pages_fixture.py` holds both fixtures to the page
  gates in the source, with no server, and `server/tools/source-checks.sh`
  runs it before a push (#319 retro).
  `vote.php` needs no override: Django's ballot page is anonymous (#54, the
  `vote` entry of `server/ui/navigation.py`), and the Django leg finds its 301
  to `/vote/`, then 200, for every role.

`test-photo-manipulations.sh` checks how the renders of a photo with EXIF
orientation 6 come out.  The PHP server ignores the tag (#73) and won't be
fixed, so by default the script expects PHP's sideways renders.  With
`DERBYNET_BACKEND=django` it expects upright ones.

`test-basic-racing.sh` checks the lane bias F statistic on `history.php`.  PHP
prints 0.090, because its sums of squares count one lane twice and leave out
the last (#20 Q24).  With `DERBYNET_BACKEND=django` it expects Django's 0.073.

`test-reschedule.sh` checks PHP's charts by default.  With
`DERBYNET_BACKEND=django` it expects the charts and car numbers of Django,
which keeps the running and staged heats (D34, Q20), and the `notonroster`
refusals of a racer who is not on the round's roster (D39, Q25): the 17
previews that fit a Lions racer into White's Wolves, and one latecomer that
`partition=2` puts in a new partition.  Its stress-loop latecomers join White's
Wolves instead, so Django fits them in, and the charts are checked.  It reads its
standings from `export-json.php`, since Django does not serve
`query=standings`.

`test-balloting.sh` votes as PHP's voters do by default: it gives the empty
ballot password to `ballot.get` and deletes the cookie jar to change voters.
With `DERBYNET_BACKEND=django` a racer's voting token is the voter (D86,
#206): the coordinator reads the tokens of cars 101 and 161 from the
check-in page's Voting code sheet, and each voter names its token to
`ballot.get` as `voting_token`.  That branch also checks that a call with no
token, or with one that names no racer, is refused with `no-token`, and that
a second session holding the first token sees that voter's choices.  The
parity gate compares the step only up to where the two legs part
(`STEP_DIVERGENCES` in `server/tools/parity_gate.py`).

## Dev and demo scripts

These are not part of the suite, and run against the PHP or the Django server.
Each takes the base URL first.

- `demo.sh` runs an unattended kiosk demo until stopped: it resets the
  database, imports and checks in the roster, races heats, and moves every
  kiosk through the check-in, slideshow, on-deck, now-racing, results and award
  pages.  `demo-multi.sh` does the same with three kiosks, `main`, `aux` and
  `ondeck`, each on its own page.
- `setup-basic.sh` and `setup-basic-no-photos.sh` start an event named
  `testdb` with the suite's roster, with or without photos.
  `setup-single-group-operation.sh` sets up one group of 14 racers, checked
  in, with the first heat racing.  `checkin-all.sh` checks in every racer.
- `run-scout-heats.sh` races every first round of `import-roster.sh`'s roster.
  `test-aggregate-rounds.sh` and `test-aggregate-classes.sh` run it.
- `send-snapshot.sh <url> <file>` puts a snapshot back.
  `post-timer-log.sh <url> < text` appends to the timer log as the timer.
- `simulate-replay.sh <url> [seconds]` polls `replay.message` the way
  `replay.php` does, and prints each replay command.
- `polling-loop.sh` polls `poll.coordinator` nonstop, for load.  For a
  race day's whole load, with every kiosk, the timer, the coordinator, replay
  and the kiosk dashboard at their real rates, use `server/tools/load_test.py`.
  `server/README.md` ("Race-day load test") has its usage, and the one command
  for the race-day run on the desktop server (D63).

CI runs the ones that end on their own against Django, in
`.github/workflows/server.yml`.  `server/legacy_api/tests/test_testing_scripts.py`
checks that PHP has every endpoint a script in `testing/` names and that Django
serves it or defers it to a backlog ticket, that every script a script runs is
there, and that each parses.

## Race a round with derby-timer.jar

`race-with-derby-timer.sh` races one round with the real `derby-timer.jar` and
its simulated timer, as the `server` workflow does, and fails unless every heat
gets a result.  It needs `java`, and the jar built first.
`build-timer-without-website.sh` builds the jar and the Electron app's files
with the root `build.xml`.  It clones the checkout's last commit into the folder
you name and deletes `website/` and `docs/` there in a commit (#765, #822).  Git
refuses a folder that is not empty, so name a new one for each build.  The
script fails, naming the file, unless the jar holds its four status icons and
the app's `src/` each file the timer loads.  It also fails, naming the line,
unless the jar's manifest and the app's `timer.html` hold a revision of digits
only and a series, and `timer.html` a build date.  It packages no app: `true`
stands in for `yarn`, so nothing is downloaded.  Start the Django server as
`server/README.md` ("Run the shell suites against Django") does, then from the
repository's top folder:

    tree="$(mktemp -d)"
    bash testing/build-timer-without-website.sh "$tree"
    bash testing/race-with-derby-timer.sh http://127.0.0.1:8000 "$tree/timer/dist/lib/derby-timer.jar"

The build script needs `git`, `ant` and a JDK.  On a host with no `ant` or JDK,
run it in the harness image that `DERBYNET_TEST_PREFIX=P testing/docker/run-suite.sh harness`
builds as `P-harness`, from a regular clone, since the container cannot reach
the repository a worktree belongs to:

    docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp \
        -v "$PWD:/derbynet:ro" -v "$tree:/tree" P-harness \
        bash testing/build-timer-without-website.sh /tree

`race-with-derby-timer-cases.sh` runs it once for each case in its table, with
the stand-ins in `timer-stand-in/` first on the PATH, and prints `ok` or
`WRONG` for each.  Run it after changing the script.  Each case takes one to
five minutes and resets the database.  Name cases to run only those:

    bash testing/race-with-derby-timer-cases.sh http://127.0.0.1:8000 heat-result dump-on-pass

## Compare two runs

`common.sh` appends every request and its response to `output.curl`, next to
the scripts.  Run the same scripts against two servers from two copies of
`testing/` under `server/var/`, which the dev image sees, then compare the
transcripts from `server/`:

    tools/dev.sh uv run python -m tools.transcript_diff --labels php,django var/php/testing/output.curl var/django/testing/output.curl

It pairs the exchanges in order, numbers database ids by first appearance,
masks clocks, cache breakers and session ids, and prints each difference with
its endpoint, request and JSON or XML path.  It exits 1 on any difference.
The docstring of `server/tools/transcript_diff.py` lists what it normalizes.

## The parity gate

`.github/workflows/parity.yml` runs `exercise-one-database.sh` against the PHP
server and against the Django server, on SQLite and on Postgres, and compares
the runs step by step (#37).  With `PARITY_DIR` set, each step of
`exercise-one-database.sh` (`steps.sh`) saves its slice of `output.curl` and
its outcome there, retries once a failed step that resets the database itself,
and the run goes on past a failure.  `server/tools/parity_gate.py` then judges
the two legs: the steps that wait on another ticket are in its `WAITING`, the
steps the Django leg skips in its `SKIPS`, the steps whose replies may differ
until a ticket lands in its `REPLIES_DIFFER`, and the reply paths a recorded
divergence changes in one step only, with the values it explains, in its
`STEP_PATHS`.  The reply paths a divergence changes in every reply of an
endpoint are in `PARITY_PATHS` in `server/legacy_api/registry.py`.  Both are
lists of `ParityPath` (`server/legacy_api/parity_paths.py`), which loads no
Django.  A page that curl reached by a redirect, and that is the same page on
both servers, is in `SAME_PAGES` in `server/tools/transcript_diff.py`.  The
timer's and the replay client's contact windows are judged on each leg's own
clock (`server/tools/contact_windows.py`), since the legs run at different
speeds.  The `track` job keeps one issue on this fork, "Parity gate: failing
steps", that lists the failing steps and changes when that list does
(`server/tools/parity_tracking.py`, #218).
A leg that ends writes `complete` next to `steps.tsv`; the gate fails a leg
without it.

The gate runs nightly, on demand, and on a push to a branch named
`parity-check/<anything>`.  It does not run on pull requests, because it can't
pass yet and `plan/bin/pr-merge` merges only when every check passed, so push a
change to the gate to `parity-check/<name>` too.  Its checks then show on the
pull request, and `pr-merge` leaves them out.

To judge a change to the gate or to its allowances, rerun the gate on the legs
of a finished run (below), or push the change to `parity-check/<name>` for new
legs; neither needs root.  To run the legs locally, from a regular checkout
with the images built (`run-suite.sh harness assets`), the Django server needs
`/var/lib/derbynet`, PHP's data folder, since the gate compares the data folder
in front of an event's (`server/tools/transcript_diff.py`).  Making it needs
root once; `parity-django.sh` mounts it into the dev image, where its server
runs.  The legs go under `server/var/`, which the dev image sees.  The Django
server listens on the host's network, so give it a port no other program holds
(18080 below; `ss -ltn` lists the taken ones):

    sudo install -d -o "$(id -u)" -g "$(id -g)" /var/lib/derbynet
    DERBYNET_PARITY_DIR="$PWD/server/var/leg-php" \
        testing/docker/run-suite.sh server timeout autoincrement parity
    DERBYNET_PARITY_DATA_DIR=/var/lib/derbynet \
        server/tools/parity-django.sh server/var/leg-django 18080
    cd server && tools/dev.sh uv run python -m tools.parity_gate \
        var/leg-php/steps var/leg-django/suite/steps

To judge the legs of a finished run again, from its `leg-php` and
`leg-django-<database>` artifacts:

    gh run download <run> --repo PorkChopExpress86/derbynet \
        -n leg-php -D server/var/php
    gh run download <run> --repo PorkChopExpress86/derbynet \
        -n leg-django-sqlite -D server/var/django
    cd server && tools/dev.sh uv run python -m tools.parity_gate var/php var/django

A difference that depends on how fast a server answers usually comes from a
contact window: PHP counts a replay client as connected for 10 s after its
last poll (`REPLAY_TIMEOUT_LIMIT`, `website/inc/replay.inc`) and a timer for
60 s (`website/inc/timer-state.inc`).  Django keeps both, in
`server/racing/services/replay.py` and `server/racing/services/timer.py`.

## Test photos

`data/carphotos/pattern-o6.jpg` stands in for a phone photo taken in portrait:
four colored quarters, stored turned 90 degrees, with EXIF orientation 6 to
turn them back.  `data/carphotos/make-pattern-o6.py` made it.  To make it
again, run the script with Pillow 11.0.0, which gives the same bytes:

    docker run --rm -v "$PWD/testing/data/carphotos:/d" python:3.12-slim \
        sh -c 'pip install -q pillow==11.0.0 && python /d/make-pattern-o6.py /d/pattern-o6.jpg'
    git status testing/data/carphotos     # prints no change

Check the tag with a reader that prints its number, such as
`exiftool -n -Orientation` or Pillow's `getexif()[0x112]`.  `file` prints
`orientation=upper-right` for tag 6.

## macOS

`suite-local-mac.sh` runs the suite against a DerbyNet installed on the local
machine.
