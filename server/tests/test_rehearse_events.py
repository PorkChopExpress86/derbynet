"""`tools/rehearse-events.sh` (#823), with a stand-in `docker` and `tools/dev.sh`.

The script and the real `tools/event-parity.sh` run on folders a test
builds. The stand-ins play what `rehearse_events/record.sh` recorded from
`migrate_from_php`, `import_derbynet` and `event_parity.py` on a made-up
database, `names.sql`'s, or what a test changed in that. A database here is
a text file that names the recording to play; a test of SQLite's own files
makes a real one, for which the stand-in plays `names`."""

import hashlib
import os
import re
import shutil
import signal
import sqlite3
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.file_modes import locked, not_as_root
from tests.outside_process import pid_in, stop, until
from tests.test_event_parity import recorded
from tools import event_parity
from transfer.legacy import tables
from transfer.legacy.install import find_events
from transfer.legacy.photos import HEADSHOTS, Photos
from transfer.legacy.report import Kind, Report
from transfer.legacy.source import SourceError, read_source

SERVER = Path(__file__).resolve().parents[1]
SCRIPT = SERVER / "tools" / "rehearse-events.sh"
RECORDINGS = Path(__file__).with_name("rehearse_events")
# The exit code of each recorded run, as record.sh printed it.
EXITS = {
    "names.migrate": 0,
    "names.import": 0,
    "names.compare": 1,
    "names.compare--control": 1,
    "failed.migrate": 1,
    "failed.import": 1,
}

# Each word is in a name names.sql gives a racer, a car, a class, a subgroup,
# an award or the event's folder.
NAMES = [
    "Zephyrine",
    "Quillfeather",
    "Gumdrop",
    "Wombat",
    "Marmot",
    "Loudest",
    "Nimbus",
]
FOLDER = "Pack Nimbus"
CAR_NUMBER = re.compile(r"9\d{4}")

# The container files of `docker cp` go below files/, and a copy of each
# below handed/, in the order they came.
DOCKER = """#! /bin/bash
echo "docker $*" >>"$STUB_LOG"
state="$STUB_STATE" files="$STUB_FILES"
play() {
  cat "$STUB_RECORDINGS/$1.out"
  [ ! -e "$STUB_RECORDINGS/$1.err" ] || cat "$STUB_RECORDINGS/$1.err" >&2
  exit "$(cat "$STUB_RECORDINGS/$1.exit")"
}
pause() {
  if [ "${STUB_PAUSE:-}" = "$1" ]; then
    echo $$ >"$STUB_MARK.part" && mv "$STUB_MARK.part" "$STUB_MARK"
    exec sleep 60
  fi
}
# The recording a container's database names.
recording() {
  local head
  read -r head <"$files/$1" 2>/dev/null
  case "$head" in SQLite*) head=names ;; esac
  echo "${head%% *}"
}
case "$1" in
  image) echo "${LC_ALL:-}" >>"$STUB_LOG.locale"
    [[ " ${STUB_NO_IMAGE:-} " != *" $3 "* ]]; exit ;;
  volume)
    case "$2" in
      create) touch "$state/volume-$3" ;;
      rm) if [ -n "${STUB_STAYS_AFTER:-}" ] && grep -q "$STUB_STAYS_AFTER" "$STUB_LOG"
          then exit 1; fi
          if [ "$(grep -c "volume rm -f tp-rehearsal-django" "$STUB_LOG")" = \
            "${STUB_STAYS_AT:-no}" ]; then exit 1; fi
          for v in "${@:4}"; do
            if [ -e "$state/container-$v" ]; then exit 1; fi
            rm -f "$state/volume-$v"
          done ;;
    esac ;;
  run)
    [ -z "${STUB_NO_RUN:-}" ] || exit 125
    while [ $# -gt 0 ]; do
      case "$1" in
        --name) touch "$state/container-$2"; shift ;;
        -v) touch "$state/volume-${2%%:*}"; shift ;;
      esac
      shift
    done ;;
  rm)
    if [ -e "$STUB_MARK" ] && [ "${STUB_SLOW_RM:-}" = "$4" ]; then
      touch "$STUB_MARK-rm"; sleep 2
    fi
    for c in "${@:4}"; do rm -rf "$state/container-$c" "$files/$c"; done ;;
  cp)
    [ -z "${STUB_NO_CP:-}" ] || { echo "cannot copy $3" >&2; exit 1; }
    to="$files/${4%%:*}${4#*:}"
    mkdir -p "${to%/*}"
    cp -R "$3" "$to"
    n=("$STUB_HANDED"/*)
    cp -R "$3" "$STUB_HANDED/$(printf %03d ${#n[@]})-${4%%:*}" ;;
  exec)
    case " $* " in
      *" curl "*) [ -z "${STUB_NOT_READY:-}" ]; exit ;;
      *" chown "*) [ -z "${STUB_NO_CHOWN:-}" ]; exit ;;
      *" migrate_from_php /tmp/rehearsal "*)
        pause migrate
        play "$(recording "$4/tmp/rehearsal/event/derbynet.sqlite3").migrate" ;;
      *" import_derbynet "*)
        pause import
        play "$(recording "$4/tmp/parity/derbynet.sqlite3").import" ;;
    esac ;;
  port) echo 127.0.0.1:40001 ;;
esac
exit 0
"""

DEV = """#! /bin/bash
echo "dev.sh $*" >>"$STUB_LOG"
database="$STUB_FILES/tp-parity-django/tmp/parity/derbynet.sqlite3"
case " $* " in
  *" control "*) echo "$(cat "${@: -1}") control" >"${@: -1}" ;;
  *" compare "*)
    if [ "${STUB_PAUSE:-}" = compare ]; then touch "$STUB_MARK"; exec sleep 60; fi
    read -r recording control <"$database" 2>/dev/null
    case "$recording" in SQLite*) recording=names control= ;; esac
    cat "$STUB_RECORDINGS/$recording.compare${control:+--control}.out"
    exit "$(cat "$STUB_RECORDINGS/$recording.compare${control:+--control}.exit")" ;;
  *" --network host uv run python -c "*) exec "$STUB_PYTHON" "${@:6}" ;;
  *) exit 2 ;;
esac
"""


class Rehearsal:
    def __init__(self, tmp_path):
        self.tmp_path = tmp_path
        self.server = tmp_path / "checkout" / "server"
        self.tools = self.server / "tools"
        self.tools.mkdir(parents=True)
        for script in (SCRIPT, SCRIPT.with_name("event-parity.sh")):
            shutil.copy(script, self.tools)
        self.bin = tmp_path / "bin"
        self.recordings = tmp_path / "recordings"
        self.state, self.files, self.handed, self.folder = (
            tmp_path / name for name in ("state", "files", "handed", FOLDER)
        )
        self.cache = tmp_path / "cache"
        for folder in (
            *(self.bin, self.recordings, self.state, self.files),
            *(self.handed, self.folder, self.cache),
        ):
            folder.mkdir()
        for path, text in ((self.bin / "docker", DOCKER), (self.tools / "dev.sh", DEV)):
            path.write_text(text)
            path.chmod(0o755)
        for name, code in EXITS.items():
            for source in RECORDINGS.glob(f"{name}.*"):
                shutil.copy(source, self.recordings)
            (self.recordings / f"{name}.exit").write_text(str(code))
        self.log, self.mark = tmp_path / "log", tmp_path / "mark"
        self.var = self.server / "var"
        self.scratch = self.var / "tp-rehearsal"

    # What a test puts in the folder.

    def recording(self, name, tool, lines=None, code=None):
        """A recording `name`, which is `names` but for `tool`'s lines and
        exit code."""
        for source in self.recordings.glob("names.*"):
            copy = self.recordings / source.name.replace("names.", f"{name}.", 1)
            if not copy.exists():
                shutil.copy(source, copy)
        if lines is not None:
            text = "".join(f"{line}\n" for line in lines)
            (self.recordings / f"{name}.{tool}.out").write_text(text)
        if code is not None:
            (self.recordings / f"{name}.{tool}.exit").write_text(str(code))
        return name

    def recorded(self, tool):
        return (RECORDINGS / f"{tool}.out").read_text().splitlines()

    def event(self, path, recording="names", database="derbynet.sqlite3"):
        """An event folder at `path` below the folder."""
        folder = self.folder / path
        for photos in ("racers", "cars"):
            (folder / photos).mkdir(parents=True)
        (folder / database).write_text(f"{recording}\n")
        return folder

    # A run.

    def env(self, **extra):
        return {
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "HOME": str(self.tmp_path),
            "XDG_CACHE_HOME": str(self.cache),
            "DERBYNET_TEST_PREFIX": "tp",
            "STUB_LOG": str(self.log),
            "STUB_STATE": str(self.state),
            "STUB_FILES": str(self.files),
            "STUB_HANDED": str(self.handed),
            "STUB_RECORDINGS": str(self.recordings),
            "STUB_MARK": str(self.mark),
            "STUB_PYTHON": sys.executable,
            **extra,
        }

    def command(self, *args, folder=None):
        script = str(self.tools / "rehearse-events.sh")
        return [script, "php-image", "django-image", str(folder or self.folder), *args]

    def __call__(self, *args, folder=None, before=(), cwd=None, **extra):
        return subprocess.run(
            # Far above what the longest takes here. Its TERM reaches a step
            # that hangs, where this call's own timeout would leave it.
            ["timeout", "60", *before, *self.command(*args, folder=folder)],
            capture_output=True,
            text=True,
            errors="surrogateescape",
            env=self.env(**extra),
            cwd=cwd,
            timeout=90,
        )

    def popen(self, *args, **extra):
        return subprocess.Popen(
            self.command(*args),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=self.env(**extra),
            start_new_session=True,
        )

    # What it left.

    def left(self):
        """Containers and volumes, and folders of server/var."""
        folders = self.var.iterdir() if self.var.exists() else ()
        return sorted(p.name for p in (*self.state.iterdir(), *folders))

    def private(self):
        [folder] = (self.cache / "derbynet-rehearsal").iterdir()
        return folder

    def why(self, number):
        """What the private folder says of a failed database."""
        return (self.private() / f"database-{number}" / "why.txt").read_text()

    def index(self):
        return (self.private() / "index.txt").read_text().splitlines()

    def calls(self, text):
        lines = self.log.read_text().splitlines() if self.log.exists() else []
        return [line for line in lines if text in line]


# All a finished run leaves in server/var: a lock file, which is empty.
LOCK = ["tp-rehearsal.lock"]


@pytest.fixture
def rehearsal(tmp_path):
    return Rehearsal(tmp_path)


TABLES = [table.name for table in tables.TABLES] + ["raceinfo"]
DIFFERENCES = ["standings", "awards", "speed awards", "results", "racers", "heats"]
REASONS = "|".join(
    [
        "the event could not be copied",
        "migrate_from_php failed",
        "the parity check gave no result",
        "standings differ",
        "awards differ",
        "speed awards differ",
    ]
)
RESULT = (
    rf"(passed|FAILED: ({REASONS})(, ({REASONS}))*)"
    r"( \(differ in count only: (results|racers|heats) \d+"
    r"(, (results|racers|heats) \d+)*\))?"
)
# Every line a run can print but its last, with a number where a number goes.
LINES = re.compile(
    "|".join(
        [
            "",
            "===== paste into #62 from here =====",
            "===== to here =====",
            r"database \d+ of \d+",
            "  --control: two cars' times were swapped in the Django side's copy,"
            " so it should differ",
            "  copy: FAILED, so neither tool ran",
            "  migrate_from_php: (succeeded|FAILED)",
            r"  schema version: (\d+|-)",
            "  rows imported of rows read:",
            "  findings:",
            "    -",
            rf"    ({'|'.join(map(re.escape, TABLES))}): \d+ of \d+",
            rf"    ({'|'.join(Kind)}): \d+",
            r"  photos: (\d+|-) copied, (\d+|-) missing",
            r"  links in the photo folders, which the import skips: \d+",
            r"  photos beside the link to the database, left out here: \d+",
            "  parity check: (finished|FAILED, no result)",
            "  parity differences:",
            rf"    ({'|'.join(DIFFERENCES)}): (\d+|-)",
            f"  result: {RESULT}",
            "summary",
            rf"  database \d+(, the --control run)?: {RESULT}",
            r"  \d+ of \d+ databases imported with no error and had no difference"
            " in standings or award winners",
            r"  \.sqlite3 files skipped, which the private index lists: \d+",
            "  folders that could not be read, so events in them are missing"
            r" here: \d+",
            "THE RUN STOPPED BEFORE ITS END: this is no result",
        ]
    )
)


def public(result):
    """The lines of a run to paste, each checked to be of LINES: the last,
    which names the private folder, is left out."""
    *lines, last = result.stdout.splitlines()
    assert last.startswith("Not to paste: ") and "WHICH HOLDS NAMES" in last
    assert result.stderr == ""
    assert [line for line in lines if not LINES.fullmatch(line)] == []
    return lines


def block(lines, number):
    """The lines of `database NUMBER of N`, without its heading."""
    start = next(i for i, x in enumerate(lines) if x.startswith(f"database {number} "))
    return lines[start + 1 : lines.index("", start)]


def results(lines):
    """Each database's line of the summary."""
    summary = lines[lines.index("summary") + 1 :]
    return [line[2:] for line in summary if line.startswith("  database ")]


# ----- what a run prints -----


def test_a_run_prints_each_database_s_counts_and_a_total(rehearsal):
    """`names` is v1's event, so its heats differ in count alone."""
    rehearsal.event("2019")

    result = rehearsal()

    assert result.returncode == 0
    lines = public(result)
    assert lines == [
        "===== paste into #62 from here =====",
        "",
        "database 1 of 1",
        "  migrate_from_php: succeeded",
        "  schema version: 1",
        "  rows imported of rows read:",
        "    actionhistory: 1 of 1",
        "    awards: 3 of 3",
        "    ballotawards: 0 of 0",
        "    classes: 6 of 6",
        "    classes.rankids: 0 of 0",
        "    constituentclasses: 0 of 0",
        "    kiosks: 3 of 3",
        "    partitions: 6 of 6",
        "    playlist: 0 of 0",
        "    racechart: 328 of 329",
        "    raceinfo: 23 of 23",
        "    ranks: 6 of 6",
        "    registrationinfo: 82 of 82",
        "    roster: 82 of 82",
        "    rounds: 6 of 6",
        "    scenekiosk: 13 of 13",
        "    scenes: 6 of 6",
        "    voters: 0 of 0",
        "    votes: 0 of 0",
        "  findings:",
        "    changed-value: 18",
        "    dropped-key: 4",
        "    dropped-row: 1",
        "    missing-photo: 8",
        "    unknown-kiosk-page: 1",
        "  photos: 0 copied, 8 missing",
        "  parity check: finished",
        "  parity differences:",
        "    standings: 0",
        "    awards: 0",
        "    speed awards: 0",
        "    results: 0",
        "    racers: 0",
        "    heats: 2",
        "  result: passed (differ in count only: heats 2)",
        "",
        "summary",
        "  database 1: passed (differ in count only: heats 2)",
        "  1 of 1 databases imported with no error and had no difference in"
        " standings or award winners",
        "  .sqlite3 files skipped, which the private index lists: 0",
        "  folders that could not be read, so events in them are missing here: 0",
        "===== to here =====",
    ]
    assert str(rehearsal.private()) in result.stdout.splitlines()[-1]
    assert rehearsal.left() == LOCK


@not_as_root
@pytest.mark.parametrize("trace", [False, True], ids=["plain", "set -x"])
def test_no_name_no_path_and_no_car_number_is_printed(rehearsal, trace):
    """A pass, an import that fails with the event folder's path and a name
    in its error, a database this user cannot read, whose copy fails with its
    path, and a file and a folder whose names hold a newline. Each name is in
    the private folder, so it was there to leak."""
    rehearsal.event("2019 Nimbus")
    rehearsal.event("2020 Nimbus", "failed")
    shut = rehearsal.event("2021 Nimbus") / "derbynet.sqlite3"
    loose = "Nimbus\nDIFFERS award Loudest"
    rehearsal.event(loose)
    (rehearsal.folder / f"{loose}.sqlite3").write_text("names\n")
    before = ["bash", "-x"] if trace else []

    with locked(shut):
        result = rehearsal(before=before, **({"SHELLOPTS": "xtrace"} if trace else {}))

    assert result.returncode == 1
    lines = public(result)
    text = "\n".join(lines).lower()
    for name in [*NAMES, "derbynet.sqlite3", "/tmp", str(rehearsal.tmp_path)]:
        assert name.lower() not in text
    assert not CAR_NUMBER.search(text)
    assert results(lines) == [
        "database 1: passed (differ in count only: heats 2)",
        "database 2: FAILED: migrate_from_php failed, the parity check gave no result",
        "database 3: FAILED: the event could not be copied",
        "database 4: passed (differ in count only: heats 2)",
        "database 5: passed (differ in count only: heats 2)",
    ]
    kept = "".join(
        path.read_text() for path in rehearsal.private().glob("**/*") if path.is_file()
    )
    for name in [*NAMES, "/tmp/rehearsal/event: ", str(shut)]:
        assert name in kept
    assert CAR_NUMBER.search(kept)


def test_the_import_runs_as_derbynet_on_a_copy_given_to_it(rehearsal):
    """The copy's mode lets its owner alone read it."""
    rehearsal.event("2019")

    assert rehearsal().returncode == 0

    django = "tp-rehearsal-django"
    expected = [
        f"docker volume create {django}",
        f"docker run -d --name {django} -v {django}:/var/lib/derbynet django-image",
        f"docker exec {django} curl -m 10 -fsS -o /dev/null http://127.0.0.1/index.php",
        f"docker cp -q {rehearsal.scratch}/data {django}:/tmp/rehearsal",
        f"docker exec {django} chown -R derbynet /tmp/rehearsal",
        f"docker exec -u derbynet {django} python manage.py migrate_from_php"
        " /tmp/rehearsal",
    ]
    calls = [line for line in rehearsal.calls(django) if "docker rm" not in line]
    assert [line for line in calls if "volume rm" not in line] == expected


def test_a_failed_import_shows_a_dash_for_each_number_it_did_not_print(rehearsal):
    rehearsal.event("2020", "failed")

    expected = [
        "  migrate_from_php: FAILED",
        "  schema version: -",
        "  rows imported of rows read:",
        "    -",
        "  findings:",
        "    -",
        "  photos: - copied, - missing",
        "  parity check: FAILED, no result",
        "  parity differences:",
        *(f"    {kind}: -" for kind in DIFFERENCES),
        "  result: FAILED: migrate_from_php failed, the parity check gave no result",
    ]

    result = rehearsal()

    assert result.returncode == 1
    assert block(public(result), 1) == expected
    assert "  0 of 1 databases imported with no error" in result.stdout


def test_a_failed_database_leaves_the_others_reported(rehearsal):
    rehearsal.event("a")
    rehearsal.event("b", "failed")
    rehearsal.event("c")

    result = rehearsal()

    assert result.returncode == 1
    lines = public(result)
    assert [line.split(":")[1].split()[0] for line in results(lines)] == [
        "passed",
        "FAILED",
        "passed",
    ]
    assert "  2 of 3 databases imported with no error" in result.stdout
    assert rehearsal.left() == LOCK


def test_control_swaps_times_in_its_database_only(rehearsal):
    for name in "abc":
        rehearsal.event(name)

    result = rehearsal("--control", "2")

    assert result.returncode == 1
    lines = public(result)
    passed = "passed (differ in count only: heats 2)"
    differ = re.fullmatch(
        "database 2, the --control run: FAILED: standings differ, speed awards differ"
        r" \(differ in count only: results (\d+), heats 2\)",
        results(lines)[1],
    )
    assert differ and int(differ[1]) > 0
    assert results(lines)[0] == f"database 1: {passed}"
    assert results(lines)[2] == f"database 3: {passed}"
    assert [any("--control" in x for x in block(lines, n)) for n in (1, 2, 3)] == [
        False,
        True,
        False,
    ]
    assert len(rehearsal.calls("event_parity.py control")) == 1


# ----- a database that fails never reads as passed -----


def failing(rehearsal, cases):
    """Runs a database for each recording, and returns its results."""
    for name in cases:
        rehearsal.event(name, name)
    result = rehearsal()
    assert result.returncode == 1
    return dict(zip(sorted(cases), results(public(result)), strict=True))


def test_an_import_that_ends_early_fails(rehearsal):
    """Cut at places all through its summary, its last line alone left off
    among them, with a clean exit, and killed after it printed all."""
    lines = rehearsal.recorded("names.migrate")
    first = next(i for i, x in enumerate(lines) if x.endswith("): committed"))
    last = lines.index("check_invariants: no violations")
    cases = [
        rehearsal.recording(f"cut{n:03}", "migrate", lines[:n])
        for n in (0, *range(last, first - 1, -7))
    ]
    cases.append(rehearsal.recording("killed", "migrate", code=137))

    found = failing(rehearsal, cases)

    assert {line.split(": ", 1)[1] for line in found.values()} == {
        "FAILED: migrate_from_php failed (differ in count only: heats 2)"
    }


def test_an_import_whose_summary_ends_whole_passes(rehearsal):
    """The near miss of the cuts above."""
    lines = rehearsal.recorded("names.migrate")
    whole = lines[: lines.index("check_invariants: no violations") + 1]
    rehearsal.event("a", rehearsal.recording("whole", "migrate", whole))

    assert rehearsal().returncode == 0


def spoiled(lines, after, *extra):
    at = next(i for i, line in enumerate(lines) if after in line) + 1
    return [*lines[:at], *extra, *lines[at:]]


def test_an_import_report_with_a_line_the_script_does_not_know_fails(rehearsal):
    """A name of several lines in a detail, a table and a kind of finding
    this script has no name for, a count too long to be one, and an import
    that was rolled back."""
    lines = rehearsal.recorded("names.migrate")
    detail = next(line for line in lines if line.startswith("    registrationinfo"))
    changes = {
        "a_name": spoiled(lines, detail, "Quillfeather"),
        "b_count": spoiled(lines, detail, "  symlink: 90001"),
        "c_table": spoiled(lines, "  awards: ", "  quillfeather: 1 of 1"),
        "d_kind": spoiled(lines, detail, "  quillfeather: 1"),
        "e_long": [
            line.replace("raceinfo: 23 of 23", "raceinfo: 23 of 9012345678")
            for line in lines
        ],
        "f_back": [line.replace("): committed", "): rolled back") for line in lines],
        "g_path": [line.replace("/tmp/rehearsal/event/", "/tmp/") for line in lines],
        "h_photos": [line.replace(" files copied", " files") for line in lines],
        "i_kind": spoiled(
            lines, "items dropped or changed:", "  quillfeather: 1", "    a detail"
        ),
        "j_name": spoiled(lines, "items dropped or changed:", "Quillfeather"),
    }
    assert all(change != lines for change in changes.values())
    cases = [
        rehearsal.recording(name, "migrate", change) for name, change in changes.items()
    ]

    found = failing(rehearsal, cases)

    for line in found.values():
        assert "FAILED: migrate_from_php failed" in line


def test_a_line_that_looks_like_a_count_is_not_counted_outside_the_summary(rehearsal):
    """Before the summary and after it, where names are printed."""
    lines = rehearsal.recorded("names.migrate")
    fake = ["  racechart: 90001 of 90001", "  symlink: 90001"]
    rehearsal.event("a", rehearsal.recording("fake", "migrate", [*fake, *lines, *fake]))
    rehearsal.event("b")

    result = rehearsal()

    lines = public(result)
    assert block(lines, 1) == block(lines, 2)


def test_a_comparison_that_ends_early_fails(rehearsal):
    """Nothing printed, cut before its verdict, and a verdict, its lines and
    event-parity.sh's exit code that do not say the same; an import that
    fails prints no verdict. In `i_forged` an award's name holds the verdict
    and the comparison was killed right after it."""
    lines = rehearsal.recorded("names.compare")
    same, differ = "event-parity: no differences", "event-parity: differences found"
    assert lines[-1] == differ
    counts = [line for line in lines[:-1] if not line.startswith("DIFFERS")]
    cases = {
        "a_nothing": ("compare", [], 0),
        "b_cut": ("compare", lines[:-1], 1),
        "c_no_differs": ("compare", counts, 0),
        "d_denied": ("compare", [*lines[:-1], same], 0),
        "e_no_line": ("compare", [*counts, differ], 1),
        "f_named": ("compare", [*counts, same, "x"], 0),
        "g_import": ("import", None, 1),
        "h_unknown": ("compare", ["DIFFERS ladder: x", *lines], 1),
        "i_forged": ("compare", [*counts, "award Loudest", same], 137),
        "j_exits_0": ("compare", lines, 0),
        "k_exits_1": ("compare", [*lines[:-1], same], 1),
    }
    for name, case in cases.items():
        rehearsal.recording(name, *case)

    found = failing(rehearsal, cases)

    assert {line.split(": ", 1)[1] for line in found.values()} == {
        "FAILED: the parity check gave no result"
    }


def test_a_line_a_name_forged_is_named_in_the_private_folder(rehearsal):
    """The owner sees which line failed a good database: a name with a line
    break in the comparison, with a known difference, an unknown difference
    and a known difference beside a real difference, and in the import's
    report."""
    lines = rehearsal.recorded("names.compare")
    good = [line for line in lines if not line.startswith("DIFFERS")]
    good[-1] = "event-parity: no differences"
    report = rehearsal.recorded("names.migrate")
    detail = next(line for line in report if line.startswith("    registrationinfo"))
    known = ["award Loudest", "DIFFERS award Gumdrop: PHP car 90001"]
    unknown = ["award Loudest", "DIFFERS Gumdrop: PHP car 90001"]
    cases = [
        rehearsal.recording("a", "compare", [*known, *good], 0),
        rehearsal.recording("b", "compare", [*unknown, *good], 0),
        rehearsal.recording("c", "migrate", spoiled(report, detail, "Gumdrop")),
        rehearsal.recording("d", "migrate", report[:9]),
        rehearsal.recording("e", "compare", [*known, *lines]),
    ]

    found = failing(rehearsal, cases)

    def line(number, text):
        folder = rehearsal.private() / f"database-{number}"
        printed = (folder / "event-parity.out").read_text().splitlines()
        return printed.index(text) + 1

    assert f" {line(1, known[1])}:{known[1]}\n" in rehearsal.why(1)
    assert "exited with 0" in rehearsal.why(1)
    assert f"line {line(2, unknown[1])} is" in rehearsal.why(2)
    assert rehearsal.why(2).endswith(f": {unknown[1]}\n")
    n = report.index(detail) + 2
    assert rehearsal.why(3).endswith(f"line {n}: Gumdrop\n")
    assert "line 9: " in rehearsal.why(4)
    assert "FAILED: awards differ (differ in count only: heats 2)" in found["e"]
    assert rehearsal.why(5).endswith(f": {line(5, known[1])}:{known[1]}\n")


def test_each_kind_of_difference_is_counted_and_three_fail(rehearsal, capsys):
    """`event_parity.py` compares an event with one that has another racer,
    heat, result, standing, award and speed award; then each kind alone, and
    then the event with itself. Each verdict and exit code is its own."""

    def other(got, racer, roundid):
        got["racer.list"]["racers"][0]["lastname"] = "Other"
        got["stats"]["heats"]["scheduled"] = 9
        got["results"][str(roundid)]["results"][0]["finishtime"] = 9
        got["standings"]["standings"]["st-ff"][0] = [racer[102]]
        got["award.list"]["awards"][0]["racerid"] = racer[103]
        got["award.list"]["speed-awards"][0]["racerid"] = racer[103]

    report = event_parity.compare(recorded("PHP"), recorded("Django", other))
    differs = [line for line in report.lines if line.startswith("DIFFERS")]
    first = {
        kind: next(line for line in differs if line.startswith(f"DIFFERS {start}"))
        for kind, start in {
            "standings": "standings",
            "awards": "award",
            "speed awards": "speed award",
            "results": "result ",
            "racers": "racer",
            "heats": "heats",
        }.items()
    }

    def played(name, report):
        code = event_parity.outcome(report)
        lines = capsys.readouterr().out.splitlines()
        rehearsal.event(name, rehearsal.recording(f"{name}r", "compare", lines, code))

    played("0", report)
    for n, line in enumerate(first.values(), 1):
        alone = event_parity.Report()
        alone.differ(line.removeprefix("DIFFERS "))
        assert alone.lines == [line]
        played(str(n), alone)
    played("7", event_parity.compare(recorded("PHP"), recorded("Django")))

    lines = public(rehearsal())

    shown = block(lines, 1)
    counted = [
        line.strip().split(": ")
        for line in shown[shown.index("  parity differences:") + 1 : -1]
    ]
    assert [kind for kind, _ in counted] == list(first)
    assert sum(int(n) for _, n in counted) == len(differs)
    assert all(int(n) > 0 for _, n in counted)
    assert results(lines)[1:] == [
        "database 2: FAILED: standings differ",
        "database 3: FAILED: awards differ",
        "database 4: FAILED: speed awards differ",
        "database 5: passed (differ in count only: results 1)",
        "database 6: passed (differ in count only: racers 1)",
        "database 7: passed (differ in count only: heats 1)",
        "database 8: passed",
    ]


@pytest.mark.parametrize(
    "stub", ["STUB_NO_RUN", "STUB_NO_CP", "STUB_NO_CHOWN", "STUB_NOT_READY"]
)
def test_a_docker_step_that_fails_fails_the_database(rehearsal, stub):
    """The wait for a server sleeps through a stand-in `sleep` that returns
    at once."""
    (rehearsal.bin / "sleep").write_text("#! /bin/bash\n")
    (rehearsal.bin / "sleep").chmod(0o755)
    rehearsal.event("a")

    result = rehearsal(**{stub: "1"})

    assert result.returncode == 1
    assert "FAILED: migrate_from_php failed" in results(public(result))[0]
    assert rehearsal.calls("migrate_from_php") == []
    assert rehearsal.left() == LOCK


def test_the_summary_names_are_the_importer_s():
    """A table or a kind of finding the importer gains would fail every
    database until the script knows it."""
    script = SCRIPT.read_text()
    listed = {
        name: re.search(rf'^{name}=" (.*) "$', script, re.M)[1].split()
        for name in ("TABLES", "KINDS")
    }
    assert listed == {"TABLES": sorted(TABLES), "KINDS": sorted(Kind)}


def test_the_script_reads_the_whole_of_report_summary(rehearsal):
    """What `report.summary()` prints today for an import into a new server,
    with every table and every kind of finding, and with kinds whose details
    it cuts short. The recordings would not show a line reworded since."""
    report = Report(
        source={
            "path": "/tmp/rehearsal/event/derbynet.sqlite3",
            "kind": "sqlite",
            "version": 7,
            "time_zone": "America/Chicago",
        },
        event={"name": "Pack Nimbus", "slug": "pack-nimbus"},
        photos={"paths": 24, "files_copied": 12},
        outcome="committed",
    )
    for n, table in enumerate(TABLES):
        report.count(table, n + 1, n)
    for n, kind in enumerate(Kind, 1):
        for _ in range(n):
            report.add(kind, "roster", n, "Gumdrop")
    lines = report.summary().splitlines()
    rehearsal.event("a", rehearsal.recording("today", "migrate", lines))

    result = rehearsal()

    assert result.returncode == 0
    shown = block(public(result), 1)
    expected = [
        "  migrate_from_php: succeeded",
        "  schema version: 7",
        "  rows imported of rows read:",
        *(
            f"    {t}: {TABLES.index(t)} of {TABLES.index(t) + 1}"
            for t in sorted(TABLES)
        ),
        "  findings:",
        *(f"    {kind}: {list(Kind).index(kind) + 1}" for kind in sorted(Kind)),
        f"  photos: 12 copied, {list(Kind).index(Kind.MISSING_PHOTO) + 1} missing",
    ]
    assert shown[: len(expected)] == expected


# ----- the events in the folder -----


def indexed(rehearsal, what):
    return [
        line.split(": ", 1)[1]
        for line in rehearsal.index()
        if re.match(rf"{what}:", line)
    ]


def test_an_event_folder_gives_one_database_and_the_index_the_rest(rehearsal):
    both = rehearsal.event("2019/both", database="both.sqlite3")
    (both / "derbynet.sqlite3").write_text("names\n")
    own = rehearsal.event("2019/own", database="own.sqlite3")
    (own / "backup" / "older").mkdir(parents=True)
    (own / "backup" / "older" / "derbynet.sqlite3").write_text("names\n")
    (own / "racers" / "copy.sqlite3").write_text("names\n")
    (own / "folder.sqlite3").mkdir()
    rehearsal.event("2019/own/nested")
    upper = rehearsal.event("2019/upper")
    (upper / "racers").rename(upper / "Racers")
    (upper / "cars").rename(upper / "Cars")
    (rehearsal.folder / "2018.sqlite3").write_text("names\n")
    (rehearsal.folder / "2018.sqlite3.bak").write_text("names\n")

    folder = rehearsal.folder
    expected = [
        f"FOLDER: {folder}",
        f"database 1 (file): {folder}/2018.sqlite3",
        f"database 2 (event folder): {both}/derbynet.sqlite3",
        f"skipped (in an event folder): {both}/both.sqlite3",
        f"database 3 (event folder): {own}/own.sqlite3",
        f"skipped (in an event folder): {own}/backup/older/derbynet.sqlite3",
        f"skipped (in an event folder): {own}/nested/derbynet.sqlite3",
        f"skipped (in an event folder): {own}/racers/copy.sqlite3",
        f"database 4 (event folder): {upper}/derbynet.sqlite3",
    ]

    result = rehearsal()

    assert result.returncode == 0
    assert rehearsal.index() == expected
    lines = public(result)
    assert "  .sqlite3 files skipped, which the private index lists: 4" in lines


def test_a_database_has_one_number_whatever_the_caller_s_language(rehearsal):
    """`en_US` sorts `a` before `B`. The dev image has no locale that does,
    so this reads the one that the script gives its steps too."""
    for name in ("a", "B", "é"):
        rehearsal.event(name)

    assert rehearsal(LC_ALL="C.utf8").returncode == 0

    names = [Path(path).parent.name for path in indexed(rehearsal, r"database \d .*")]
    assert names == ["B", "a", "é"]
    seen = Path(f"{rehearsal.log}.locale").read_text().split()
    assert set(seen) == {"C"}


def test_a_relative_folder_is_not_looked_up_in_cdpath(rehearsal):
    """`cd` prints the folder it finds there."""
    rehearsal.event("2019")
    parent = rehearsal.folder.parent

    result = rehearsal(folder=FOLDER, cwd=parent, CDPATH=str(parent))

    assert result.returncode == 0
    assert rehearsal.index()[0] == f"FOLDER: {rehearsal.folder}"


def test_the_folder_itself_can_be_an_event(rehearsal):
    folder = rehearsal.event(".", database=f"{FOLDER}.sqlite3")
    (folder / "other.sqlite3").write_text("names\n")

    expected = [
        f"FOLDER: {folder}",
        f"database 1 (event folder): {folder}/{FOLDER}.sqlite3",
        f"skipped (in an event folder): {folder}/other.sqlite3",
    ]

    assert rehearsal().returncode == 0
    assert rehearsal.index() == expected


def test_the_event_folders_are_find_events_s(rehearsal):
    """Every combination of a `racers` and a `cars` folder, a file and none,
    in each spelling, with each database name, and links and a loop."""
    photos = {
        "none": lambda path: None,
        "lower": lambda path: path.mkdir(),
        "upper": lambda path: path.with_name(path.name.title()).mkdir(),
        "file": lambda path: path.write_text(""),
    }
    databases = ["derbynet.sqlite3", "{}.sqlite3", "other.sqlite3"]
    kept = 0
    for racers, make_racers in photos.items():
        for cars, make_cars in photos.items():
            for n, database in enumerate(databases):
                if (racers == "none") != (cars == "none") and n:
                    continue
                folder = rehearsal.folder / f"y{kept % 3}" / f"{racers}-{cars}-{n}"
                folder.mkdir(parents=True)
                make_racers(folder / "racers")
                make_cars(folder / "cars")
                (folder / database.format(folder.name)).write_text("names\n")
                kept += 1
    (rehearsal.folder / ".hidden").symlink_to(rehearsal.folder / "y1")
    (rehearsal.folder / "y0" / "loop").symlink_to(rehearsal.folder)
    link = rehearsal.folder / "y2" / "link"
    [event] = rehearsal.folder.glob("y?/lower-lower-0")
    link.symlink_to(event)
    expected = {str(event.database) for event in find_events(rehearsal.folder)}
    assert len(expected) > 6 and f"{link}/derbynet.sqlite3" in expected

    assert rehearsal(STUB_NO_CP="1").returncode == 1

    found = indexed(rehearsal, r"database \d+ \(event folder\)")
    assert len(found) == len(set(found))
    assert set(found) == expected


@not_as_root
@pytest.mark.parametrize("mode", [0, 0o300, 0o444, 0o644])
def test_a_folder_it_cannot_read_fails_the_run(rehearsal, mode):
    """`find_events()` stops there (D168); this goes on to the rest."""
    rehearsal.event("2019")
    shut = rehearsal.event("2020/x").parent

    with locked(shut, mode):
        result = rehearsal()

    assert result.returncode == 1
    lines = public(result)
    assert results(lines) == ["database 1: passed (differ in count only: heats 2)"]
    assert (
        "  folders that could not be read, so events in them are missing here: 1"
        in lines
    )
    assert indexed(rehearsal, "folder that cannot be read") == [str(shut)]


@not_as_root
@pytest.mark.parametrize(
    "path, kind, unread",
    [
        ("derbynet.sqlite3", "event folder", 0),
        ("derbynet.sqlite3-wal", "event folder", 0),
        ("derbynet.sqlite3-journal", "event folder", 0),
        ("racers", "file", 1),
        ("cars/0-cropped", "event folder", 0),
    ],
)
def test_an_event_it_cannot_read_whole_fails(rehearsal, path, kind, unread):
    """A folder with no write bit beside what it cannot read is copied by
    then, and is removed all the same. `find_events()` takes a folder whose
    `racers` it cannot read for no event, and walks into `racers`."""
    event = rehearsal.event("2019")
    (event / "cars" / "0-cropped").mkdir()
    for side in ("-wal", "-journal"):
        (event / f"derbynet.sqlite3{side}").write_text("rows")
    shut = event / "cars" / "shut"
    shut.mkdir()
    (shut / "a.jpg").write_text("photo")

    with locked(shut, 0o555), locked(event / path):
        result = rehearsal()

    assert result.returncode == 1
    assert results(public(result)) == [
        "database 1: FAILED: the event could not be copied"
    ]
    assert block(public(result), 1)[0] == "  copy: FAILED, so neither tool ran"
    assert len(indexed(rehearsal, rf"database 1 \({kind}\)")) == 1
    assert len(indexed(rehearsal, "folder that cannot be read")) == unread
    assert rehearsal.calls("docker run") == []
    assert rehearsal.left() == LOCK


@not_as_root
def test_a_database_it_can_read_is_taken_over_one_it_cannot(rehearsal):
    """As `test_find_events_takes_the_database_it_can_read_of_the_two`."""
    event = rehearsal.event("2019", database="2019.sqlite3")
    (event / "derbynet.sqlite3").write_text("names\n")

    with locked(event / "derbynet.sqlite3"):
        assert rehearsal().returncode == 0

    assert indexed(rehearsal, r"database 1 \(event folder\)") == [
        f"{event}/2019.sqlite3"
    ]


# ----- what the tools get -----


def test_the_copy_has_both_photo_folders_under_their_lower_case_names(rehearsal):
    """A file in both `racers` and `Racers` is the lower-case folder's, where
    the importer looks first. A folder with no write bit is copied and
    removed."""
    event = rehearsal.event("2019")
    (event / "racers" / "a.jpg").write_text("lower")
    (event / "Racers" / "0-cropped").mkdir(parents=True)
    (event / "Racers" / "a.jpg").write_text("upper")
    (event / "Racers" / "0-cropped" / "b.jpg").write_text("cropped")
    (event / "racers" / "0-cropped").mkdir()
    (event / "racers" / "0-cropped" / "c.jpg").write_text("cropped too")
    (event / "cars").rmdir()
    loose = rehearsal.folder / "loose.sqlite3"
    loose.write_text("names\n")
    (rehearsal.folder / "cars").mkdir()
    (rehearsal.folder / "cars" / "c.jpg").write_text("beside the file")

    with locked(event / "Racers" / "0-cropped", 0o555):
        assert rehearsal().returncode == 0

    def files(folder):
        return {
            str(path.relative_to(folder)): path.read_text()
            for path in folder.glob("**/*")
            if path.is_file()
        }

    handed = [path for path in sorted(rehearsal.handed.iterdir()) if path.is_dir()]
    data = [files(path) for path in handed if path.name.endswith("rehearsal-django")]
    expected = [
        {
            "event/derbynet.sqlite3": "names\n",
            "event/racers/a.jpg": "lower",
            "event/racers/0-cropped/b.jpg": "cropped",
            "event/racers/0-cropped/c.jpg": "cropped too",
        },
        {
            "event/derbynet.sqlite3": "names\n",
            "event/cars/c.jpg": "beside the file",
        },
    ]
    assert data == expected
    assert all(
        (path / "event" / "cars").is_dir()
        for path in handed
        if path.name.endswith("rehearsal-django")
    )
    parity = [path for path in handed if "parity" in path.name]
    assert len(parity) == 8
    assert rehearsal.left() == LOCK


def wal_database(path, rows):
    """A database whose rows are all in its -wal file, as one that another
    program has open is. The connection keeps it so until it is closed."""
    db = sqlite3.connect(path)
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("PRAGMA wal_autocheckpoint = 0")
    db.execute("CREATE TABLE RaceInfo (itemkey, itemvalue)")
    db.executemany("INSERT INTO RaceInfo VALUES (?, 1)", [(n,) for n in range(rows)])
    db.commit()
    return db


def handed_databases(rehearsal):
    """The databases the import got and the parity check's servers got."""
    [data] = rehearsal.handed.glob("*-tp-rehearsal-django")
    parity = [p for p in rehearsal.handed.glob("*-tp-parity-*") if p.is_file()]
    assert len(parity) == 2
    return data / "event" / "derbynet.sqlite3", parity


def test_rows_in_the_wal_file_reach_both_halves(rehearsal):
    """Both read the same rows, which the database file alone does not hold,
    and the run leaves another program's open database as it was."""
    path = rehearsal.event("2019") / "derbynet.sqlite3"
    path.unlink()
    db = wal_database(path, 7)
    alone = rehearsal.tmp_path / "alone.sqlite3"
    shutil.copy(path, alone)
    assert "raceinfo" not in read_source(alone).tables if alone.stat().st_size else True
    before = tree(rehearsal.folder)

    result = rehearsal()

    assert result.returncode == 0, result.stdout
    assert tree(rehearsal.folder) == before
    db.close()
    imported, parity = handed_databases(rehearsal)
    for database in (imported, *parity):
        assert len(read_source(database).tables["raceinfo"]) == 7


def test_an_unfinished_write_is_taken_back_for_the_parity_check_only(rehearsal):
    """The import gets the -journal, which it refuses, so the database fails
    there."""
    path = rehearsal.event("2019") / "derbynet.sqlite3"
    path.unlink()
    crashed = rehearsal.tmp_path / "crashed.sqlite3"
    db = sqlite3.connect(crashed)
    db.execute("PRAGMA cache_size = 1")
    db.execute("CREATE TABLE RaceInfo (itemkey, itemvalue)")
    db.executemany("INSERT INTO RaceInfo VALUES ('old', ?)", [("x" * 900,)] * 99)
    db.commit()
    db.execute("UPDATE RaceInfo SET itemkey = 'new'")
    shutil.copy(crashed, path)
    shutil.copy(f"{crashed}-journal", f"{path}-journal")
    db.close()

    assert rehearsal().returncode == 0

    imported, parity = handed_databases(rehearsal)
    with pytest.raises(SourceError, match="unfinished write"):
        read_source(imported)
    for database in parity:
        rows = read_source(database).tables["raceinfo"]
        assert {row["itemkey"] for row in rows} == {"old"}


@pytest.mark.parametrize("side", ["-wal", "-journal"])
def test_a_side_file_that_cannot_be_folded_in_fails_the_parity_check(rehearsal, side):
    """The text file is no database, so SQLite refuses it. event-parity.sh
    would have compared the file without its rows."""
    event = rehearsal.event("2019")
    (event / f"derbynet.sqlite3{side}").write_text("rows")

    result = rehearsal()

    assert result.returncode == 1
    assert results(public(result)) == [
        "database 1: FAILED: the parity check gave no result"
    ]
    assert rehearsal.calls("tp-parity-django:") == []


def tree(folder):
    """Every path below `folder` with its type, mode, times and content."""
    found = {}
    for path in [folder, *folder.glob("**/*")]:
        info = path.lstat()
        what = (
            os.readlink(path)
            if path.is_symlink()
            else hashlib.sha256(path.read_bytes()).hexdigest()
            if path.is_file()
            else ""
        )
        found[str(path)] = (info.st_mode, info.st_mtime_ns, info.st_ctime_ns, what)
    return found


@not_as_root
def test_the_folder_is_left_as_it_was(rehearsal):
    """With links out of it, folders and a database with no write bit, a
    -wal file that no program has open, and an event that fails."""
    outside = rehearsal.tmp_path / "outside"
    outside.mkdir()
    (outside / "photo.jpg").write_text("photo")
    event = rehearsal.event("2019")
    (event / "racers" / "photo.jpg").symlink_to(outside / "photo.jpg")
    (event / "cars").rmdir()
    (event / "cars").symlink_to(outside)
    path = rehearsal.event("2020") / "derbynet.sqlite3"
    path.unlink()
    open_path = rehearsal.tmp_path / "open.sqlite3"
    db = wal_database(open_path, 3)
    shutil.copy(open_path, path)
    shutil.copy(f"{open_path}-wal", f"{path}-wal")
    db.close()
    path.chmod(0o444)
    rehearsal.event("2021", "failed")
    before = {**tree(rehearsal.folder), **tree(outside)}

    with locked(rehearsal.folder / "2020", 0o555), locked(rehearsal.folder, 0o555):
        result = rehearsal("--control", "3")

    assert [line.split(": ", 1)[1] for line in results(public(result))] == [
        "passed (differ in count only: heats 2)",
        "passed (differ in count only: heats 2)",
        "FAILED: migrate_from_php failed, the parity check gave no result",
    ]
    after = {**tree(rehearsal.folder), **tree(outside)}
    # The test's own chmod moved these folders' change times.
    for path in (rehearsal.folder, rehearsal.folder / "2020"):
        before[str(path)] = after[str(path)] = None
    assert after == before


def files_and_links_out(event, outside):
    """`Racers/a.jpg` leads to a file outside, and `racers/a.jpg` is a file
    that is copied to the same place."""
    (event / "Racers").mkdir()
    (event / "Racers" / "a.jpg").symlink_to(outside / "a.jpg")
    (event / "racers" / "a.jpg").write_text("own")


def links_out_and_files(event, outside):
    """The other way round, where the importer skips the link."""
    (event / "racers" / "a.jpg").symlink_to(outside / "a.jpg")
    (event / "Racers").mkdir()
    (event / "Racers" / "a.jpg").write_text("own")


def a_link_to_a_file(event, outside):
    (event / "racers" / "a.jpg").symlink_to(outside / "a.jpg")


def a_link_to_a_folder(event, outside):
    """And a folder that is copied to the same place."""
    (event / "Racers").mkdir()
    (event / "Racers" / "0-cropped").symlink_to(outside)
    (event / "racers" / "0-cropped").mkdir()
    (event / "racers" / "0-cropped" / "a.jpg").write_text("own")


def racers_a_link(event, outside):
    (event / "racers").rmdir()
    (event / "racers").symlink_to(outside)


def a_link_to_nothing(event, outside):
    for name in ("a.jpg", "a name of\ntwo lines.jpg"):
        (event / "racers" / name).symlink_to(outside / "gone" / "a.jpg")


def loops(event, outside):
    (event / "racers" / "a.jpg").symlink_to("b.jpg")
    (event / "racers" / "b.jpg").symlink_to("a.jpg")
    (event / "racers" / "0-cropped").symlink_to(".")


def a_hard_link(event, outside):
    """And a file that is copied to the same place."""
    (event / "Racers").mkdir()
    os.link(outside / "a.jpg", event / "Racers" / "a.jpg")
    (event / "racers" / "a.jpg").write_text("own")


def files_without_a_write_bit(event, outside):
    (event / "Racers").mkdir()
    for name in ("Racers", "racers"):
        (event / name / "a.jpg").write_text(name)
        (event / name / "a.jpg").chmod(0o444)


def a_fifo(event, outside):
    os.mkfifo(event / "racers" / "a.jpg")


def racers_twice(event, outside):
    """`Racers` leads to `racers`, which holds a link."""
    (event / "racers" / "a.jpg").symlink_to(outside / "a.jpg")
    (event / "Racers").symlink_to("racers")


def imported_photos(database):
    """What the importer takes for a racer's `a.jpg` and its cropped copy,
    and the number of them that it reports missing."""
    report = Report(source={})
    photos = Photos(
        *(report, "/nowhere"),
        source_path=database,
        legacy_dirs={},
        search_dirs={},
    )
    for name in ("a.jpg", "0-cropped/a.jpg"):
        photos.rebase(name, HEADSHOTS, f"/var/lib/derbynet/{name}")
    found = {
        name: [(relative, path.read_text()) for path, _, relative in queued]
        for name, queued in photos.pending.items()
    }
    missing = [f for f in report.findings if f.kind == Kind.MISSING_PHOTO]
    return {"found": found, "missing": len(missing)}


OWN = {"a.jpg": [("a.jpg", "own")], "0-cropped/a.jpg": [("a.jpg", "own")]}
OUTSIDE = {name: [("a.jpg", "outside")] for name in OWN}
CROPPED_OWN = {"0-cropped/a.jpg": [("0-cropped/a.jpg", "own")]}
LOWER = {name: [("a.jpg", "racers")] for name in OWN}


@pytest.mark.parametrize(
    "shape, found, links",
    [
        (files_and_links_out, OWN, 1),
        (links_out_and_files, OWN, 1),
        (a_link_to_a_file, {}, 1),
        (a_link_to_a_folder, CROPPED_OWN, 1),
        (racers_a_link, OUTSIDE, 0),
        (a_link_to_nothing, {}, 2),
        (loops, {}, 3),
        (a_hard_link, OWN, 0),
        (files_without_a_write_bit, LOWER, 0),
        (a_fifo, {}, 0),
        (racers_twice, {}, 1),
    ],
)
def test_the_copy_has_the_importer_s_photos_and_no_link(rehearsal, shape, found, links):
    """The importer finds the same photos in the copy as in the event, the
    copy holds folders and regular files alone, and neither the event nor
    what a link leads to is written to."""
    outside = rehearsal.tmp_path / "outside"
    outside.mkdir()
    (outside / "a.jpg").write_text("outside")
    event = rehearsal.event("2019")
    shape(event, outside)
    before = {**tree(rehearsal.folder), **tree(outside)}

    result = rehearsal("--control", "1")

    assert {**tree(rehearsal.folder), **tree(outside)} == before
    shown = [line for line in public(result) if line.startswith("  links in")]
    skipped = f"  links in the photo folders, which the import skips: {links}"
    assert shown == ([skipped] if links else [])
    kept = (rehearsal.private() / "database-1" / "copy.out").read_text()
    assert len(kept.splitlines()) == links
    handed = [*rehearsal.handed.glob("**/*")]
    assert len(handed) > 6
    others = [p for p in handed if p.is_symlink() or not (p.is_file() or p.is_dir())]
    assert others == []
    [data] = rehearsal.handed.glob("*-tp-rehearsal-django")
    expected = {"found": found, "missing": 2 - len(found)}
    assert imported_photos(event / "derbynet.sqlite3") == expected
    assert imported_photos(data / "event" / "derbynet.sqlite3") == expected


def linked(rehearsal, path):
    """A database at `path` that is a link, with all its rows in the -wal
    beside the file it leads to, and photos there."""
    elsewhere = rehearsal.tmp_path / "elsewhere"
    for name in ("racers", "racers/0-cropped", "cars"):
        (elsewhere / name).mkdir(parents=True)
        (elsewhere / name / "a.jpg").write_text("beside the file")
    link = rehearsal.folder / path
    link.unlink(missing_ok=True)
    link.symlink_to(elsewhere / "real.sqlite3")
    Path(f"{link}-wal").write_text("no rows of this database")
    return link, elsewhere, wal_database(elsewhere / "real.sqlite3", 7)


@pytest.mark.parametrize(
    "path, left_out", [("2019/derbynet.sqlite3", 2), ("2019.sqlite3", 0)]
)
def test_a_database_that_is_a_link_is_read_as_sqlite_reads_it(
    rehearsal, path, left_out
):
    """With the -wal beside the file it leads to and not the -wal beside the
    link, as an event's database and as a file, and the importer reads the
    same rows through the link itself (#872). Of the photos the copy has
    those beside that file, as the importer does, and the run counts the
    event folder's own, except in a folder that leads to a copied folder."""
    event = rehearsal.event("2019") if left_out else None
    link, elsewhere, db = linked(rehearsal, path)
    if event:
        for name in ("a.jpg", "a name of\ntwo lines.jpg"):
            (event / "racers" / name).write_text("own")
        (event / "Racers").symlink_to("racers")
        (event / "cars").rmdir()
        (event / "cars").symlink_to(elsewhere / "cars")
    before = {**tree(rehearsal.folder), **tree(elsewhere)}

    result = rehearsal()

    assert result.returncode == 0, result.stdout
    assert {**tree(rehearsal.folder), **tree(elsewhere)} == before
    # Before the close, which moves the -wal's rows into the database.
    through_link = read_source(link).tables
    db.close()
    imported, parity = handed_databases(rehearsal)
    assert read_source(imported).tables == through_link
    for database in (imported, *parity):
        assert len(read_source(database).tables["raceinfo"]) == 7
    found = imported_photos(imported)
    assert found == imported_photos(link)
    assert found["found"]["a.jpg"] == [("a.jpg", "beside the file")]
    said = f"  photos beside the link to the database, left out here: {left_out}"
    shown = [line for line in public(result) if "beside the link" in line]
    assert shown == ([said] if left_out else [])
    listed = (rehearsal.private() / "database-1" / "left-out.txt").read_text()
    assert len(listed.splitlines()) == left_out


@not_as_root
def test_photos_left_out_that_cannot_be_counted_fail_the_copy(rehearsal):
    event = rehearsal.event("2019")
    _, _, db = linked(rehearsal, "2019/derbynet.sqlite3")
    (event / "racers" / "0-cropped").mkdir()

    with locked(event / "racers" / "0-cropped"):
        result = rehearsal()

    db.close()
    assert results(public(result)) == [
        "database 1: FAILED: the event could not be copied"
    ]


def test_a_file_that_is_no_regular_file_fails_its_database(rehearsal):
    """Nothing opens a FIFO, which would wait for a writer. The private
    folder names the file."""
    os.mkfifo(rehearsal.event("a") / "fifo")
    (rehearsal.folder / "a" / "derbynet.sqlite3").unlink()
    (rehearsal.folder / "a" / "fifo").rename(
        rehearsal.folder / "a" / "derbynet.sqlite3"
    )
    os.mkfifo(rehearsal.event("b") / "derbynet.sqlite3-wal")
    (rehearsal.event("c") / "derbynet.sqlite3-journal").symlink_to("nothing")
    os.mkfifo(rehearsal.folder / "d.sqlite3")
    (rehearsal.folder / "e.sqlite3").symlink_to("nothing")
    (rehearsal.folder / "f.sqlite3").symlink_to("f.sqlite3")
    rehearsal.event("g")

    failed = "FAILED: the event could not be copied"
    expected = [f"database {n}: {failed}" for n in range(1, 7)]
    expected.append("database 7: passed (differ in count only: heats 2)")

    result = rehearsal()

    assert result.returncode == 1
    assert results(public(result)) == expected
    names = [
        *("a/derbynet.sqlite3", "b/derbynet.sqlite3-wal"),
        *("c/derbynet.sqlite3-journal", "d.sqlite3", "e.sqlite3", "f.sqlite3"),
    ]
    said = [rehearsal.why(n) for n in range(1, 7)]
    assert said == [f"no regular file: {rehearsal.folder}/{name}\n" for name in names]


# ----- the private folder and the copies -----


def test_the_private_folder_is_the_user_s_alone_and_new_each_run(rehearsal):
    rehearsal.event("2019\nDIFFERS award")

    assert rehearsal().returncode == 0

    private = rehearsal.private()
    for path in [private.parent, *private.glob("**/*"), private]:
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode == (0o700 if path.is_dir() else 0o600), path
    assert indexed(rehearsal, r"database 1 \(event folder\)") == [
        f"$'{rehearsal.folder}/2019\\nDIFFERS award/derbynet.sqlite3'"
    ]
    assert rehearsal().returncode == 0
    assert len(list(private.parent.iterdir())) == 2


def pause(rehearsal, step, **extra):
    """A run of an event, stopped in `step` of the --control database."""
    rehearsal.event("2019")
    run = rehearsal.popen("--control", "1", STUB_PAUSE=step, **extra)
    until(rehearsal.mark.exists)
    return run


STEPS = ["migrate", "import", "compare"]


@pytest.mark.parametrize("step", STEPS)
@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_a_signal_ends_the_run_and_removes_its_copies(rehearsal, step, signum):
    """At once, not when the step it is in ends. Until then the copies are in
    a folder that its owner alone can open."""
    run = pause(rehearsal, step)
    assert stat.S_IMODE(rehearsal.scratch.stat().st_mode) == 0o700
    assert (rehearsal.scratch / "data/event/derbynet.sqlite3").exists()
    started = time.monotonic()

    run.send_signal(signum)
    out, err = run.communicate(timeout=50)

    assert time.monotonic() - started < 50
    assert run.returncode == 128 + signum
    lines = public(subprocess.CompletedProcess([], 0, out, err))
    assert "THE RUN STOPPED BEFORE ITS END: this is no result" in lines
    assert "summary" not in lines and "passed" not in out
    assert rehearsal.left() == LOCK


def test_a_second_signal_leaves_the_removal_to_finish(rehearsal):
    run = pause(rehearsal, "migrate", STUB_SLOW_RM="tp-rehearsal-django")

    run.terminate()
    until(Path(f"{rehearsal.mark}-rm").exists)
    os.killpg(run.pid, signal.SIGTERM)
    os.killpg(run.pid, signal.SIGINT)

    assert run.wait(timeout=50) == 143
    run.communicate()
    assert rehearsal.left() == LOCK


def test_a_stopped_run_ends_after_event_parity_sh_has_removed_its_own(rehearsal):
    """So the next run finds no step of it that holds the lock."""
    run = pause(rehearsal, "compare", STUB_SLOW_RM="tp-parity-php")

    run.terminate()

    assert run.wait(timeout=50) == 143
    run.communicate()
    assert Path(f"{rehearsal.mark}-rm").exists()
    assert rehearsal().returncode == 0


def test_a_reader_that_goes_away_leaves_nothing(rehearsal):
    """As `| head -1` does."""
    run = pause(rehearsal, "migrate")
    run.stdout.close()
    os.kill(pid_in(rehearsal.mark), signal.SIGTERM)

    assert run.wait(timeout=50) == 141
    run.stderr.close()
    assert rehearsal.left() == LOCK


@pytest.mark.parametrize("step", STEPS)
def test_the_next_run_removes_what_a_killed_run_left(rehearsal, step):
    run = pause(rehearsal, step)
    os.killpg(run.pid, signal.SIGKILL)
    run.communicate(timeout=50)
    assert (rehearsal.scratch / "data/event/derbynet.sqlite3").exists()
    left = {
        "migrate": ["container-tp-rehearsal-django", "volume-tp-rehearsal-django"],
        "import": ["tp-parity", "container-tp-parity-django", "volume-tp-parity-php"],
        "compare": ["tp-parity", "container-tp-parity-php", "volume-tp-parity-django"],
    }[step]
    assert set(left) < set(rehearsal.left())
    # One that never gets as far as event-parity.sh, whose own start removes
    # its copy and containers.
    shutil.rmtree(rehearsal.folder / "2019" / "cars")
    (rehearsal.folder / "2019" / "cars").symlink_to("/proc/1/fd")

    result = rehearsal(STUB_NO_RUN="1", STUB_NO_CP="1")

    assert result.returncode == 1
    assert rehearsal.left() == LOCK


def test_a_run_waits_for_no_other_under_its_prefix(rehearsal):
    """Only the script is killed, so its step goes on, and a new run would
    remove the copy it reads."""
    run = pause(rehearsal, "migrate")
    step = pid_in(rehearsal.mark)
    run.kill()
    run.wait(timeout=50)

    refused = rehearsal()

    assert refused.returncode == 2
    assert "a killed one" in refused.stderr
    assert (rehearsal.scratch / "data/event/derbynet.sqlite3").exists()
    stop(step, rehearsal.server)
    run.communicate()
    until(lambda: rehearsal().returncode == 0)
    assert rehearsal.left() == LOCK


SAID = "A copy, container or volume could not be removed, and can hold names"


def test_a_copy_or_volume_that_stays_ends_the_run(rehearsal):
    """The next event would be copied over it, and its import would find the
    photos of this one."""
    rehearsal.event("2019")
    rehearsal.event("2020")

    result = rehearsal(STUB_STAYS_AFTER="event_parity.py compare")

    assert result.returncode == 1
    lines = result.stdout.splitlines()
    assert "  result: passed (differ in count only: heats 2)" in lines
    assert "database 2 of 2" not in lines
    assert "THE RUN STOPPED BEFORE ITS END: this is no result" in lines
    assert lines[-2].startswith(SAID)


def test_a_last_removal_that_fails_is_exit_1(rehearsal):
    """A volume the run could not look for at its end, after every database
    passed: the start removes, the event's end, and then the run's."""
    rehearsal.event("2019")

    result = rehearsal(STUB_STAYS_AT="3")

    assert result.returncode == 1
    lines = result.stdout.splitlines()
    assert "  database 1: passed (differ in count only: heats 2)" in lines
    assert "THE RUN STOPPED BEFORE ITS END: this is no result" not in lines
    assert lines[-2].startswith(SAID)


def assert_did_not_start(rehearsal, result):
    assert result.returncode == 1
    assert result.stderr == ""
    lines = result.stdout.splitlines()
    assert "THE RUN STOPPED BEFORE ITS END: this is no result" in lines
    assert lines[-2].startswith(SAID)
    assert rehearsal.calls("docker run") == []


def test_a_run_does_not_start_beside_a_volume_it_cannot_remove(rehearsal):
    rehearsal.event("2019")

    result = rehearsal(STUB_STAYS_AFTER="docker image")

    assert_did_not_start(rehearsal, result)


@not_as_root
def test_a_run_does_not_start_beside_a_copy_it_cannot_remove(rehearsal):
    rehearsal.event("2019")
    stuck = rehearsal.var / "tp-parity" / "stuck"
    stuck.mkdir(parents=True)
    (stuck / "derbynet.sqlite3").write_text("names\n")

    with locked(stuck, 0o555):
        result = rehearsal()

    assert_did_not_start(rehearsal, result)
    # The error of `rm`, which names the file.
    log = (rehearsal.private() / "rehearse.log").read_text()
    assert str(stuck / "derbynet.sqlite3") in log


# ----- a call it cannot run -----


CALL = "php-image django-image FOLDER"


@pytest.mark.parametrize(
    "call, extra, message",
    [
        pytest.param("php-image FOLDER", {}, "usage:", id="too few"),
        pytest.param(f"{CALL} x", {}, "usage:", id="too many"),
        pytest.param(f"{CALL} --keep", {}, "usage:", id="no such option"),
        pytest.param(f"{CALL} --control", {}, "--control takes", id="control alone"),
        pytest.param(f"{CALL} --control 0", {}, "--control takes", id="control 0"),
        pytest.param(f"{CALL} --control 01", {}, "--control takes", id="control 01"),
        pytest.param(f"--control x {CALL}", {}, "--control takes", id="control x"),
        pytest.param(f"--control 2 {CALL}", {}, "FOLDER holds 1", id="control 2"),
        pytest.param(
            *(CALL, {"STUB_NO_IMAGE": "php-image"}, "PHP_IMAGE is no image"),
            id="no PHP image",
        ),
        pytest.param(
            *(CALL, {"STUB_NO_IMAGE": "django-image"}, "DJANGO_IMAGE is no image"),
            id="no Django image",
        ),
        pytest.param(f"{CALL}/gone", {}, "FOLDER is no folder", id="no folder"),
        pytest.param(
            f"{CALL}/2019/derbynet.sqlite3", {}, "FOLDER is no folder", id="a file"
        ),
        pytest.param(f"{CALL}/2019/cars", {}, "no event database", id="no event"),
        pytest.param(
            *(CALL, {"DERBYNET_TEST_PREFIX": ""}, "export DERBYNET_TEST_PREFIX"),
            id="no prefix",
        ),
        pytest.param(
            *(CALL, {"DERBYNET_TEST_PREFIX": "../../x"}, "is no prefix"),
            id="a prefix that is a path",
        ),
        pytest.param(f"{CALL}/..", {}, "FOLDER holds or is in", id="holds server/var"),
        pytest.param(
            *(CALL, {"XDG_CACHE_HOME": "FOLDER/2019"}, "FOLDER holds or is in"),
            id="holds the private folder",
        ),
        pytest.param(
            *(CALL, {"XDG_CACHE_HOME": "CHECKOUT/x"}, "in the repository"),
            id="a private folder in the repository",
        ),
    ],
)
def test_exit_2_before_any_container_with_no_path(rehearsal, call, extra, message):
    """And before it removes or writes anything."""
    rehearsal.event("2019")

    def real(text):
        folder = str(rehearsal.folder)
        checkout = str(rehearsal.server.parent)
        return text.replace("FOLDER", folder).replace("CHECKOUT", checkout)

    result = subprocess.run(
        [str(rehearsal.tools / "rehearse-events.sh"), *map(real, call.split())],
        capture_output=True,
        text=True,
        env=rehearsal.env(**{key: real(value) for key, value in extra.items()}),
        timeout=60,
    )

    assert result.returncode == 2
    assert result.stdout == ""
    [line] = result.stderr.splitlines()
    assert message in line
    assert str(rehearsal.tmp_path) not in line and "Nimbus" not in line
    assert all(call.startswith("docker image") for call in rehearsal.calls(""))
    assert rehearsal.left() == [] and list(rehearsal.cache.iterdir()) == []


@pytest.mark.parametrize("own", ["tp-rehearsal", "tp-parity/x"])
def test_a_folder_the_run_would_remove_is_refused(rehearsal, own):
    """Its first step removes both."""
    folder = rehearsal.var / own
    folder.mkdir(parents=True)
    (folder / "derbynet.sqlite3").write_text("names\n")

    result = rehearsal(folder=folder)

    assert result.returncode == 2
    assert "FOLDER holds or is in" in result.stderr
    assert (folder / "derbynet.sqlite3").exists()


@not_as_root
def test_a_private_folder_or_var_it_cannot_make_exits_2(rehearsal):
    rehearsal.event("2019")
    rehearsal.var.mkdir()

    with locked(rehearsal.var, 0o555):
        no_var = rehearsal()
    with locked(rehearsal.cache, 0o555):
        no_private = rehearsal()

    assert no_var.returncode == 2
    assert no_private.returncode == 2
    assert "cannot write to server/var" in no_var.stderr
    assert "cannot make the private folder" in no_private.stderr
    assert rehearsal.calls("docker run") == []
