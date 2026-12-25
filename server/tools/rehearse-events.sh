#! /bin/bash
#
# Rehearses the move from PHP on every past event in a folder (#823,
# server/README.md, "Rehearsal on a folder of past events"): runs
# migrate_from_php and tools/event-parity.sh on a copy of each and prints
# only counts, which are safe to paste into #62.  The host needs docker, bash
# (D146) and the GNU commands every Linux has, flock among them.
#
# Usage: server/tools/rehearse-events.sh PHP_IMAGE DJANGO_IMAGE FOLDER [--control N]
#
# An event is a folder `find_events()` (server/transfer/legacy/install.py)
# takes for one, FOLDER itself included, or a .sqlite3 file outside such a
# folder.  FOLDER is only read: each event is copied to
# server/var/PREFIX-rehearsal (mode 0700), PREFIX being
# DERBYNET_TEST_PREFIX, and the tools get the copy, one event at a time.
# The copy holds folders and regular files of its own, and never a link, so
# nothing that writes to it writes anywhere else.
# --control N passes --control to event-parity.sh for database N.
#
# What the caller sees is written by `say` and `die` alone.  Everything
# else, this script's own errors and `set -x` included, goes to a new folder
# of mode 0700 under ${XDG_CACHE_HOME:-~/.cache}/derbynet-rehearsal/, which
# the run's last line names.  `say` gets this script's own words and the
# numbers read_migrate and read_parity take from the lines they know, and
# `because` says in that folder why a database failed.
#
# A database fails when its copy, its import or its parity run does not
# finish, when either tool prints a report this script cannot read whole, or
# when a standing, an award or a speed award differs.  The run goes on to the
# next.  It exits 0 when none failed, 1 when one did, a folder could not be
# read, the run stopped early or something it made could not be removed, and
# 2 before it starts a container on a call it cannot run.  Containers,
# volumes and copies go at exit, and a run removes what a killed one left
# (D115); server/var/PREFIX-rehearsal.lock, which is empty, stays.

{ set +x; } 2>/dev/null
exec 3>&1 4>&2 >/dev/null 2>&1
# No -e: a step that fails is one database's result, and the next one runs.
set -u -o pipefail
shopt -s dotglob
# `cd` prints the folder it found through CDPATH.
unset CDPATH
# Byte order, so a database has one number whatever the caller's language.
export LC_ALL=C

say() { printf '%s\n' "$*" >&3; }
die() {
  printf '%s\n' "rehearse-events.sh: $*" >&4
  exit 2
}
usage() {
  printf '%s\n' "usage: rehearse-events.sh PHP_IMAGE DJANGO_IMAGE FOLDER [--control N]" >&4
  exit 2
}

# ----- the call; no message repeats an argument, which can be a path -----

CONTROL=0 ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --control)
      CONTROL="${2:-}"
      # 0 stands for no --control.
      [ "$CONTROL" != 0 ] || CONTROL=
      shift ;;
    -*) usage ;;
    *) ARGS+=("$1") ;;
  esac
  shift
done
[ ${#ARGS[@]} = 3 ] || usage
case "$CONTROL" in
  '' | *[!0-9]* | 0?*) die "--control takes the number of a database" ;;
esac
PHP_IMAGE="${ARGS[0]}" DJANGO_IMAGE="${ARGS[1]}"
PREFIX="${DERBYNET_TEST_PREFIX:-}"
[ -n "$PREFIX" ] || die "export DERBYNET_TEST_PREFIX, which names the run's containers and volumes"
# The test of remove-prefix.sh, which goes with this one: change both.  dev.sh
# tags an image PREFIX-dev, and PREFIX is part of a path that is removed.
COMPONENT='^[a-z0-9]+((\.|_|__|-+)[a-z0-9]+)*$'
[[ "$PREFIX-dev" =~ $COMPONENT ]] ||
  die "DERBYNET_TEST_PREFIX is no prefix dev.sh can tag an image with"
HOW='server/README.md, "Event parity against PHP", says how to build both'
docker image inspect "$PHP_IMAGE" || die "PHP_IMAGE is no image on this host; $HOW"
docker image inspect "$DJANGO_IMAGE" || die "DJANGO_IMAGE is no image on this host; $HOW"
# The x keeps a newline that ends the folder's name.
FOLDER="$(cd -- "${ARGS[2]}" && pwd -P && echo x)" || die "FOLDER is no folder this user can open"
FOLDER="${FOLDER%$'\n'x}"

cd "$(dirname "$0")/.."
NAME="$PREFIX-rehearsal" PARITY="$PREFIX-parity"
DJANGO="$NAME-django"
VAR="$(realpath -m var)"
WORK="$VAR/$NAME"
PRIVATE_ROOT="$(realpath -m -- "${XDG_CACHE_HOME:-${HOME:-}/.cache}/derbynet-rehearsal")"

# apart A B: neither folder is the other or in it.
apart() { [[ "${1%/}/" != "${2%/}/"* && "${2%/}/" != "${1%/}/"* ]]; }
for own in "$WORK" "$VAR/$PARITY" "$PRIVATE_ROOT"; do
  apart "$FOLDER" "$own" ||
    die "FOLDER holds or is in a folder this run writes to: give the folder of the events alone"
done
apart "$(realpath ..)" "$PRIVATE_ROOT" ||
  die "the private folder would be in the repository: set XDG_CACHE_HOME to a folder outside it"

# ----- the events in FOLDER -----

DATABASES=() INDEX=() SKIPPED=0 UNREAD=0
# Each folder walked, between //, which no path that pwd prints holds.
SEEN=//

# note WHAT PATH: a line of the private index, one line whatever PATH holds.
note() {
  local path="$2"
  [[ "$path" != *[[:cntrl:]]* ]] || path="${path@Q}"
  INDEX+=("$1: $path")
}
found() {
  DATABASES+=("$2")
  note "database ${#DATABASES[@]} ($1)" "$2"
}
skip() {
  SKIPPED=$((SKIPPED + 1))
  note "skipped ($1)" "$2"
}

# holds FOLDER NAME...: `_has_subdirectory()`.
holds() {
  local name
  for name in "${@:2}"; do
    if [ -d "$1/$name" ] && [ -r "$1/$name" ]; then return 0; fi
  done
  return 1
}

# database_of FOLDER: sets DATABASE to `_database_file()`'s, or else to the
# one that is there and cannot be read, whose copy then fails.
database_of() {
  local test
  for test in -r -e; do
    for DATABASE in "$1/derbynet.sqlite3" "$1/${1##*/}.sqlite3"; do
      if [ "$test" "$DATABASE" ]; then return 0; fi
    done
  done
  return 1
}

# walk FOLDER: as `find_events()` walks it, each folder once (D166).  Where
# that stops on a folder it cannot read (D168), this counts it and goes on,
# and the run exits 1.
walk() {
  local folder="$1" real entry
  if holds "$folder" Racers racers && holds "$folder" Cars cars && database_of "$folder"; then
    found "event folder" "$DATABASE"
    while IFS= read -r -d '' entry; do
      if [ "$entry" != "$DATABASE" ]; then skip "in an event folder" "$entry"; fi
    done < <(find "$folder/" -name '*.sqlite3' ! -type d -print0 | sort -z)
    return
  fi
  if [ ! -r "$folder" ] || ! real="$(cd -- "$folder" && pwd -P && echo x)"; then
    UNREAD=$((UNREAD + 1))
    note "folder that cannot be read" "$folder"
    return
  fi
  if [[ "$SEEN" == *"//$real//"* ]]; then return; fi
  SEEN+="$real//"
  for entry in "${folder%/}"/*; do
    if [ -d "$entry" ]; then
      walk "$entry"
    elif [[ "$entry" == *.sqlite3 ]]; then
      found "file" "$entry"
    fi
  done
}

note "FOLDER" "$FOLDER"
walk "$FOLDER"
COUNT=${#DATABASES[@]}
[ "$COUNT" -gt 0 ] ||
  die "FOLDER holds no event database; folders in it that could not be read: $UNREAD"
[ "$CONTROL" -le "$COUNT" ] || die "--control $CONTROL names no database: FOLDER holds $COUNT"

# ----- what the run makes and removes -----

mkdir -p "$VAR" && exec 5>"$WORK.lock" || die "cannot write to server/var"
# Every step inherits the lock, so what a kill left running holds it too.
flock -n 5 || die "a run under this DERBYNET_TEST_PREFIX, or the last step of a killed one, still goes on"
umask 077
PRIVATE="$(mkdir -p "$PRIVATE_ROOT" && mktemp -d "$PRIVATE_ROOT/$(date +%Y%m%d-%H%M%S).XXXXXX")" ||
  die "cannot make the private folder"
exec >"$PRIVATE/rehearse.log" 2>&1
printf '%s\n' "${INDEX[@]}" >"$PRIVATE/index.txt"

# remove: fails when a copy or a volume stays, as a volume does while its
# container is there.  event-parity.sh's own go too, since a kill leaves them
# and its --control copy.
remove() {
  local left=0
  rm -rf "$WORK" "$VAR/$PARITY" || left=1
  docker rm -f -v "$DJANGO" "$PARITY-php" "$PARITY-django"
  docker volume rm -f "$DJANGO" "$PARITY-php" "$PARITY-django" || left=1
  return "$left"
}

# below PID: the processes PID started, and those they started.
below() {
  local pid
  for pid in $(ps -o pid= --ppid "$1"); do
    echo "$pid"
    below "$pid"
  done
}

# finish: at any exit, whose status stays unless names are left behind.
ENDED=
finish() {
  local status=$? pid
  # A second signal leaves the removal to finish.
  trap '' TERM INT HUP PIPE
  # The step a signal cut short, and what it runs, which bash would wait for
  # before it took the step's own trap.
  for pid in $(jobs -rp); do kill "$pid" $(below "$pid"); done
  wait
  if [ -z "$ENDED" ]; then say "THE RUN STOPPED BEFORE ITS END: this is no result"; fi
  say "===== to here ====="
  if ! remove; then
    say "A copy, container or volume could not be removed, and can hold names: see server/var/ and docker volume ls"
    [ "$status" != 0 ] || status=1
  fi
  say "Not to paste: both tools' full output, WHICH HOLDS NAMES, is in $PRIVATE"
  exit "$status"
}
trap finish EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
trap 'exit 129' HUP
trap 'exit 141' PIPE

# run LOG COMMAND...: in the background, so that a signal's trap runs at once.
run() {
  local log="$HERE/$1"
  shift
  "$@" </dev/null >"$log.out" 2>"$log.err" 3>&- 4>&- &
  wait "$!"
}

# ----- one database -----

DATA="$WORK/data"
COPY="$DATA/event/derbynet.sqlite3"
# Where the container has DATA.
INSIDE=/tmp/rehearsal

# because TEXT: why this database failed, for its private folder.
because() { printf '%s\n' "$*" >>"$HERE/why.txt"; }

# take FROM TO: a copy of the regular file FROM, or of the one it links to,
# that this user can write.  Opening a FIFO would wait for its writer.
take() {
  [ -f "$1" ] || { because "no regular file: $1"; return 1; }
  cp --no-preserve=mode -- "$1" "$2"
}

# take_photos FROM TO: the regular files below FROM, which can itself be a
# link.  A link below it is left out and printed, one a line, since the
# import skips one (`_is_file()`, server/transfer/legacy/photos.py), so its
# photo counts as missing here too.
take_photos() (
  cd -- "$1" &&
    find . -type d -print0 | (cd "$2" && xargs -0 mkdir -p --) &&
    find . -type f -print0 | xargs -0 -r cp --no-preserve=mode --parents -t "$2" -- &&
    find . -type l -print0 | xargs -0 -r printf '%q\n'
)

# has FOLDER NAME: the photo folder is there, and is not Racers or Cars as a
# second name of the lower-case one.
has() {
  [ -d "$1/$2" ] && { [ "$2" = "${2,,}" ] || [ ! "$1/$2" -ef "$1/${2,,}" ]; }
}

# copy_event DATABASE: the shape migrate_from_php finds.  Of a DATABASE that
# is a link, SQLite reads the -wal and -journal beside the file it leads to,
# and the import looks for photos there too (`source_dir`,
# server/transfer/legacy/photos.py), so photos beside the link are only
# listed.  Of a photo in racers/ and in Racers/ the lower-case one is copied
# last and stays, as the import looks there first.
copy_event() {
  local real= suffix name
  mkdir -p "$DATA/event/racers" "$DATA/event/cars" && take "$1" "$COPY" &&
    real="$(realpath -- "$1" && echo x)" || return 1
  real="${real%$'\n'x}"
  for suffix in -wal -journal; do
    if [ -e "$real$suffix" ] || [ -L "$real$suffix" ]; then
      take "$real$suffix" "$COPY$suffix" || return 1
    fi
  done
  for name in Racers racers Cars cars; do
    if has "${real%/*}" "$name"; then
      take_photos "${real%/*}/$name" "$DATA/event/${name,,}" || return 1
    fi
    if has "${1%/*}" "$name" && [ ! "${1%/*}/$name" -ef "${real%/*}/$name" ]; then
      find "${1%/*}/$name/" ! -type d -print0 | xargs -0 -r printf '%q\n' >&6 || return 1
    fi
  done 6>"$HERE/left-out.txt"
}

answers() {
  for _ in $(seq 120); do
    docker exec "$DJANGO" curl -m 10 -fsS -o /dev/null http://127.0.0.1/index.php && return
    sleep 1
  done
  return 1
}

# migrate: migrate_from_php on DATA in a new container.
migrate() {
  docker volume create "$DJANGO" &&
    docker run -d --name "$DJANGO" -v "$DJANGO:/var/lib/derbynet" "$DJANGO_IMAGE" &&
    run answers answers &&
    run docker-cp docker cp -q "$DATA" "$DJANGO:$INSIDE" &&
    run docker-chown docker exec "$DJANGO" chown -R derbynet "$INSIDE" &&
    run migrate_from_php docker exec -u derbynet "$DJANGO" python manage.py migrate_from_php "$INSIDE"
}

# The names `report.summary()` (server/transfer/legacy/report.py) prints a
# count beside: the tables of tables.py and raceinfo.py, and report.py's Kind.
TABLES=" actionhistory awards ballotawards classes classes.rankids constituentclasses kiosks partitions playlist racechart raceinfo ranks registrationinfo roster rounds scenekiosk scenes voters votes "
KINDS=" ambiguous-time bad-value changed-value constituent-mismatch dropped-key dropped-row duplicate-key missing-photo photo-path symlink unknown-key unknown-kiosk-page unparsed-action unscoped-award "
SUMMARY="^$INSIDE/event/derbynet\.sqlite3 "'\((sqlite|snapshot), schema ([0-9]{1,4})\): committed$'

# read_migrate FILE: sets SCHEMA, ROWS, FINDINGS, COPIED and MISSING from the
# summary, from its first line, with this script's own path, to its last.
# Fails when a line in between is none the summary prints there, or the last
# never comes: a name can hold a newline and a line that looks like a count.
read_migrate() {
  local line at=start due=0 got=0 n=0
  SCHEMA=- COPIED=- MISSING=- ROWS=() FINDINGS=()
  while [ "$at" != end ] && IFS= read -r line; do
    n=$((n + 1))
    case "$at" in
      start) if [[ "$line" =~ $SUMMARY ]]; then SCHEMA="${BASH_REMATCH[2]}" at=head; fi ;;
      head) if [ "$line" = "rows imported of rows read:" ]; then at=rows; fi ;;
      rows)
        if [[ "$line" =~ ^"  "([a-z.]+)": "([0-9]{1,9}" of "[0-9]{1,9})$ && "$TABLES" == *" ${BASH_REMATCH[1]} "* ]]; then
          ROWS+=("${BASH_REMATCH[1]}: ${BASH_REMATCH[2]}")
        elif [[ "$line" =~ ^"photos: "[0-9]{1,9}" paths, "([0-9]{1,9})" files copied"$ ]]; then
          COPIED="${BASH_REMATCH[1]}" MISSING=0 at=findings
        else
          break
        fi ;;
      findings)
        # A kind's count is followed by a detail for each, or by 5 and a line
        # that counts the rest.
        if [[ "$line" == "    "* ]]; then
          got=$((got + 1))
        elif [ "$got" != "$due" ]; then
          break
        elif [ "$line" = "check_invariants: no violations" ]; then
          at=end
        elif [[ "$line" =~ ^"  "([a-z-]+)": "([1-9][0-9]{0,8})$ && "$KINDS" == *" ${BASH_REMATCH[1]} "* ]]; then
          FINDINGS+=("${BASH_REMATCH[1]}: ${BASH_REMATCH[2]}")
          got=0 due="${BASH_REMATCH[2]}"
          if [ "${BASH_REMATCH[1]}" = missing-photo ]; then MISSING="$due"; fi
          [[ "$due" == [1-5] ]] || due=6
        elif [ "$line" != "items dropped or changed:" ]; then
          break
        fi ;;
    esac
  done <"$1"
  [ "$at" = end ] || {
    because "migrate_from_php.out: the report ends too early, or a line in it is not the importer's own." \
      "A line break in a name can do that.  This is as far as it made sense, line $n: $line"
    return 1
  }
}

# read_parity FILE STATUS: sets DIFFERS to the kind of each difference that
# event_parity.py prints.  Fails on a DIFFERS line of a kind this does not
# know, and when these three do not say the same, since the comparison did
# not finish or a name forged a line: the DIFFERS lines, the verdict, which is
# the last line it prints, and STATUS, event-parity.sh's exit status.
read_parity() {
  local line n=0 last= expected="0 event-parity: no differences"
  DIFFERS=()
  while IFS= read -r line; do
    n=$((n + 1))
    last="$line"
    case "$line" in
      "DIFFERS standings "*) DIFFERS+=(standings) ;;
      "DIFFERS award"*) DIFFERS+=(awards) ;;
      "DIFFERS speed award"*) DIFFERS+=("speed awards") ;;
      "DIFFERS result "*) DIFFERS+=(results) ;;
      "DIFFERS racer"*) DIFFERS+=(racers) ;;
      "DIFFERS heats "*) DIFFERS+=(heats) ;;
      DIFFERS*)
        because "event-parity.out: line $n is a difference of no kind this script knows." \
          "A line break in a name can do that: $line"
        return 1 ;;
    esac
  done <"$1"
  if [ ${#DIFFERS[@]} != 0 ]; then expected="1 event-parity: differences found"; fi
  [ "$2 $last" = "$expected" ] || {
    because "event-parity.out: the comparison did not finish, or a line in it is not its own." \
      "A line break in a name can do that.  event-parity.sh exited with $2, line $n is the last: $last"
    because "Its lines that start with DIFFERS, by number:" "$(grep -n ^DIFFERS "$1")"
    return 1
  }
}

# differ KIND: how many of DIFFERS are of KIND.
differ() {
  local kind count=0
  for kind in "${DIFFERS[@]}"; do
    if [ "$kind" = "$1" ]; then count=$((count + 1)); fi
  done
  echo "$count"
}

# fold: SQLite writes the rows of COPY's -wal into it, or takes back the
# unfinished write in its -journal, since event-parity.sh copies one file.
FOLD='import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
sys.exit(db.execute("PRAGMA journal_mode = DELETE").fetchone() != ("delete",))'
fold() {
  if [ -e "$COPY-wal" ] || [ -e "$COPY-journal" ]; then
    run fold tools/dev.sh --network host uv run python -c "$FOLD" "$COPY"
  fi
}

# rehearse NUMBER DATABASE: prints one database's block and adds its line to
# RESULTS, and to PASSED when it passed.
rehearse() {
  local heading="database $1" control=() why=() counts=() kind number line links beside
  HERE="$PRIVATE/database-$1"
  mkdir "$HERE"
  say ""
  say "database $1 of $COUNT"
  if [ "$1" = "$CONTROL" ]; then
    control=(--control) heading="database $1, the --control run"
    say "  --control: two cars' times were swapped in the Django side's copy, so it should differ"
  fi

  if ! run copy copy_event "$2"; then
    why+=("the event could not be copied")
    say "  copy: FAILED, so neither tool ran"
  else
    if migrate && read_migrate "$HERE/migrate_from_php.out"; then
      say "  migrate_from_php: succeeded"
    else
      why+=("migrate_from_php failed")
      SCHEMA=- COPIED=- MISSING=- ROWS=() FINDINGS=()
      say "  migrate_from_php: FAILED"
    fi
    say "  schema version: $SCHEMA"
    say "  rows imported of rows read:"
    for line in "${ROWS[@]:--}"; do say "    $line"; done
    say "  findings:"
    for line in "${FINDINGS[@]:--}"; do say "    $line"; done
    say "  photos: $COPIED copied, $MISSING missing"
    links="$(wc -l <"$HERE/copy.out")"
    if [ "$links" != 0 ]; then
      say "  links in the photo folders, which the import skips: $links"
    fi
    beside="$(wc -l <"$HERE/left-out.txt")"
    if [ "$beside" != 0 ]; then
      say "  photos beside the link to the database, left out here: $beside"
    fi

    if fold && { run event-parity tools/event-parity.sh "$PHP_IMAGE" "$DJANGO_IMAGE" "$COPY" "${control[@]}"
      read_parity "$HERE/event-parity.out" "$?"; }; then
      say "  parity check: finished"
      say "  parity differences:"
      for kind in standings awards "speed awards" results racers heats; do
        number="$(differ "$kind")"
        say "    $kind: $number"
        if [ "$number" = 0 ]; then continue; fi
        case "$kind" in
          results | racers | heats) counts+=("$kind $number") ;;
          *)
            why+=("$kind differ")
            because "event-parity.out: $kind differ, or a line break in a name says so.  The lines, by number:" \
              "$(grep -n "^DIFFERS ${kind%s}" "$HERE/event-parity.out")" ;;
        esac
      done
    else
      why+=("the parity check gave no result")
      say "  parity check: FAILED, no result"
      say "  parity differences:"
      for kind in standings awards "speed awards" results racers heats; do say "    $kind: -"; done
    fi
  fi

  if [ ${#why[@]} = 0 ]; then
    PASSED=$((PASSED + 1)) line="passed"
  else
    line="FAILED: $(printf '%s, ' "${why[@]}")" line="${line%, }"
  fi
  if [ ${#counts[@]} != 0 ]; then
    line+=" (differ in count only: $(printf '%s, ' "${counts[@]}")" line="${line%, })"
  fi
  say "  result: $line"
  RESULTS+=("$heading: $line")
  # The next event would be copied over this one.
  remove || exit 1
}

say "===== paste into #62 from here ====="
remove || exit 1
PASSED=0 RESULTS=()
n=0
for database in "${DATABASES[@]}"; do
  n=$((n + 1))
  rehearse "$n" "$database"
done

say ""
say "summary"
for line in "${RESULTS[@]}"; do say "  $line"; done
say "  $PASSED of $COUNT databases imported with no error and had no difference in standings or award winners"
say "  .sqlite3 files skipped, which the private index lists: $SKIPPED"
say "  folders that could not be read, so events in them are missing here: $UNREAD"
ENDED=1
[ "$PASSED" = "$COUNT" ] && [ "$UNREAD" = 0 ]
