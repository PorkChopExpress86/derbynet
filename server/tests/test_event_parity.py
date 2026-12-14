"""`tools/event_parity.py` and `tools/event-parity.sh` (#764), with no Docker.

The comparison runs in process on recorded answers in each server's shape:
PHP's and Django's ids differ, as the import renumbers them, and PHP's
result rows repeat each column under its position (R9) and take in another
round's recent row. The wrapper's copy runs with a stand-in `docker`, which
keeps a file for each container and volume it has, and a stand-in
`tools/dev.sh`, as test_standings_differential_wrapper.py does."""

import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from tools import event_parity

SERVER = Path(__file__).resolve().parents[1]
SCRIPT = SERVER / "tools" / "event-parity.sh"

CARS = {101: ("Ada", "Alpha"), 102: ("Ben", "Beta"), 103: ("Cy", "Gamma")}
NAMES = [name for pair in CARS.values() for name in pair]
# Each result row's heat, lane, car, time and place. The second heat holds a
# place with no time, a time with no place, and a lane with neither.
ROWS = [
    (1, 1, 101, 3.1, 1),
    (1, 2, 102, 3.2, 2),
    (1, 3, 103, 3.3, 3),
    (2, 1, 101, None, 2),
    (2, 2, 102, 3.5, None),
    (2, 3, 103, None, None),
]
# Where each side's ids start, as the import renumbers them.
BASE = {"PHP": 1, "Django": 40}


def recorded(side, change=None):
    """A server's answers for an event: a class with a subgroup, a round with
    a heat raced and a heat scheduled, a design award with a winner and a
    class award with none, and speed awards."""
    base = BASE[side]
    racer = {car: base + i for i, car in enumerate(CARS)}
    classid, rankid, roundid = base + 10, base + 20, base + 30
    results = [
        {
            "resultid": base + i,
            "roundid": roundid,
            "heat": heat,
            "lane": lane,
            "racerid": racer[car],
            "finishtime": finish,
            "finishplace": place,
        }
        for i, (heat, lane, car, finish, place) in enumerate(ROWS)
    ]
    # Another round's row, completed lately.
    results.append(dict(results[0], roundid=roundid + 1, heat=9))
    if side == "PHP":
        results = [
            row | {str(n): value for n, value in enumerate(row.values())}
            for row in results
        ]
    ladder = [[racer[car]] for car in CARS]
    got = {
        "racer.list": {
            "racers": [
                {
                    "racerid": racer[car],
                    "carnumber": car,
                    "firstname": first,
                    "lastname": last,
                    "classid": classid,
                    "class": "Lions & Tigers",
                    "rankid": rankid,
                    "rank": "Lions",
                    "passed": True,
                }
                for car, (first, last) in CARS.items()
            ]
        },
        "standings": {
            "standings": {
                f"st-r{roundid}": ladder,
                f"st-rr{roundid}-{rankid}": [list(rung) for rung in ladder],
                f"st-q{classid}": [list(rung) for rung in ladder],
                "st-ff": [list(rung) for rung in ladder],
            }
        },
        "award.list": {
            "awards": [
                {
                    "awardname": "Best in Show",
                    "classid": 0,
                    "rankid": 0,
                    "racerid": racer[102],
                },
                {
                    "awardname": "Most Lionic",
                    "classid": classid,
                    "rankid": 0,
                    "racerid": 0,
                },
            ],
            "speed-awards": [
                {"racerid": racer[101], "key": "speed-1", "place": 1},
                {"racerid": racer[102], "key": "speed-2", "place": 2},
                {
                    "racerid": racer[101],
                    "key": f"speed-1-{classid}",
                    "place": 1,
                    "classid": classid,
                },
                {
                    "racerid": racer[101],
                    "key": f"speed-1-{classid}-{rankid}",
                    "place": 1,
                    "classid": classid,
                    "rankid": rankid,
                },
            ],
            "classes": [
                {
                    "classid": classid,
                    "name": "Lions & Tigers",
                    "subgroups": [{"rankid": rankid, "name": "Lions"}],
                }
            ],
        },
        "stats": {
            "racers": {"total": len(CARS), "passed": len(CARS)},
            "heats": {"scheduled": 2, "raced": 2},
        },
        "rounds": {
            "rounds": [
                {
                    "roundid": roundid,
                    "class": "Lions & Tigers",
                    "round": 1,
                    "heats_scheduled": 2,
                    "heats_run": 2,
                }
            ]
        },
        "results": {str(roundid): {"results": results}},
    }
    if change:
        change(got, racer, roundid)
    return got


def run(django_change=None, php_change=None):
    report = event_parity.compare(
        recorded("PHP", php_change), recorded("Django", django_change)
    )
    return report, [line for line in report.lines if line.startswith("DIFFERS")]


def assert_no_names(lines):
    for line in lines:
        assert not any(name in line for name in NAMES), line


def test_equal_answers_exit_0_with_one_line_per_comparison(capsys):
    report, differs = run()

    assert differs == []
    assert event_parity.outcome(report) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == "event-parity: no differences"
    for line in [
        "racers: PHP 3, Django 3",
        "heats scheduled in all: PHP 2, Django 2",
        "heats scheduled in Lions & Tigers round 1: PHP 2, Django 2",
        "result rows in Lions & Tigers round 1: PHP 5, Django 5",
        "standings Lions & Tigers round 1: PHP 3 rungs, Django 3 rungs",
        "standings Lions & Tigers round 1 subgroup Lions: PHP 3 rungs, Django 3 rungs",
        "standings full field: PHP 3 rungs, Django 3 rungs",
        "standings Lions & Tigers qualifying: PHP 3 rungs, Django 3 rungs",
        "award Best in Show (overall): PHP car 102, Django car 102",
        "award Most Lionic (Lions & Tigers): PHP none, Django none",
        "speed award place 1 Lions & Tigers: PHP car 101, Django car 101",
        "speed award place 2 overall: PHP car 102, Django car 102",
        "speed award place 1 Lions & Tigers subgroup Lions:"
        " PHP car 101, Django car 101",
    ]:
        assert line in out
    assert_no_names(out)
    php, django = (
        {r["racerid"] for r in recorded(side)["racer.list"]["racers"]} for side in BASE
    )
    assert not php & django
    with pytest.raises(AssertionError):
        assert_no_names(["car 101 Ada"])


def swap_rungs(got, racer, roundid):
    ladder = got["standings"]["standings"][f"st-r{roundid}"]
    ladder[0], ladder[1] = ladder[1], ladder[0]


def other_winner(got, racer, roundid):
    got["award.list"]["awards"][0]["racerid"] = racer[103]


def fewer_heats(got, racer, roundid):
    got["rounds"]["rounds"][0]["heats_scheduled"] = 1


def fewer_results(got, racer, roundid):
    rows = got["results"][str(roundid)]["results"]
    rows[:] = [r for r in rows if (r["heat"], r["lane"]) != (1, 3)]


def fewer_passed(got, racer, roundid):
    got["stats"]["racers"]["passed"] = 2


def fewer_raced(got, racer, roundid):
    got["stats"]["heats"]["raced"] = 0


def empty_rung(got, racer, roundid):
    got["standings"]["standings"]["st-ff"][1] = []


def unknown_racer(got, racer, roundid):
    got["standings"]["standings"]["st-ff"][0] = [999]


def unknown_class(got, racer, roundid):
    got["award.list"]["awards"][1]["classid"] = 999


def other_speed_racer(got, racer, roundid):
    got["award.list"]["speed-awards"][0]["racerid"] = racer[103]


def speed_tie(got, racer, roundid):
    got["award.list"]["speed-awards"][1]["key"] = "speed-2a"


def other_speed_place(got, racer, roundid):
    got["award.list"]["speed-awards"][1] |= {"key": "speed-3", "place": 3}


@pytest.mark.parametrize(
    "change, expected",
    [
        (
            swap_rungs,
            [
                "DIFFERS standings Lions & Tigers round 1 rung 1:"
                " PHP cars 101, Django cars 102",
                "DIFFERS standings Lions & Tigers round 1 rung 2:"
                " PHP cars 102, Django cars 101",
            ],
        ),
        (
            other_winner,
            ["DIFFERS award Best in Show (overall): PHP car 102, Django car 103"],
        ),
        (
            fewer_heats,
            ["DIFFERS heats scheduled in Lions & Tigers round 1: PHP 2, Django 1"],
        ),
        (
            fewer_results,
            [
                "DIFFERS result in Lions & Tigers round 1 heat 1 lane 3:"
                " PHP car 103 time 3.3 place 3, Django no result"
            ],
        ),
        (fewer_passed, ["DIFFERS racers passed: PHP 3, Django 2"]),
        (fewer_raced, ["DIFFERS heats raced in all: PHP 2, Django 0"]),
        (
            empty_rung,
            ["DIFFERS standings full field rung 2: PHP cars 102, Django cars none"],
        ),
        (
            unknown_racer,
            [
                "DIFFERS standings full field rung 1:"
                " PHP cars 101, Django cars racerid 999"
            ],
        ),
        (
            unknown_class,
            [
                "DIFFERS award Most Lionic (Lions & Tigers): on PHP only",
                "DIFFERS award Most Lionic (classid 999): on Django only",
            ],
        ),
        (
            other_speed_racer,
            ["DIFFERS speed award place 1 overall: PHP car 101, Django car 103"],
        ),
        (
            speed_tie,
            [
                "DIFFERS speed award place 2 overall: on PHP only",
                "DIFFERS speed award place 2a overall: on Django only",
            ],
        ),
        (
            other_speed_place,
            [
                "DIFFERS speed award place 2 overall: on PHP only",
                "DIFFERS speed award place 3 overall: on Django only",
            ],
        ),
    ],
    ids=[
        "rung",
        "award-winner",
        "heat-count",
        "result-count",
        "racers-passed",
        "heats-raced",
        "empty-rung",
        "unknown-racer",
        "unknown-class",
        "speed-award-racer",
        "speed-award-tie",
        "speed-award-place",
    ],
)
def test_one_difference_exits_1_and_names_its_item(capsys, change, expected):
    report, differs = run(change)

    assert differs == expected
    assert event_parity.outcome(report) == 1
    assert capsys.readouterr().out.splitlines()[-1] == "event-parity: differences found"
    assert_no_names(report.lines)


def test_the_result_count_line_gives_both_sides_rows():
    report, _ = run(fewer_results)

    assert "result rows in Lions & Tigers round 1: PHP 5, Django 4" in report.lines


def no_round(got, racer, roundid):
    got["rounds"]["rounds"] = []
    got["results"] = {}


def no_full_field(got, racer, roundid):
    del got["standings"]["standings"]["st-ff"]


def longer_full_field(got, racer, roundid):
    got["standings"]["standings"]["st-ff"].append([racer[103]])


@pytest.mark.parametrize(
    "only, lines",
    [
        (
            "PHP",
            [
                "DIFFERS heats scheduled in Lions & Tigers round 1: PHP 2, Django -",
                "DIFFERS heats raced in Lions & Tigers round 1: PHP 2, Django -",
                "result rows in Lions & Tigers round 1: PHP 5, Django -",
                "DIFFERS result in Lions & Tigers round 1 heat 1 lane 1:"
                " PHP car 101 time 3.1 place 1, Django no result",
            ],
        ),
        (
            "Django",
            [
                "DIFFERS heats scheduled in Lions & Tigers round 1: PHP -, Django 2",
                "DIFFERS heats raced in Lions & Tigers round 1: PHP -, Django 2",
                "result rows in Lions & Tigers round 1: PHP -, Django 5",
                "DIFFERS result in Lions & Tigers round 1 heat 1 lane 1:"
                " PHP no result, Django car 101 time 3.1 place 1",
            ],
        ),
    ],
)
def test_a_round_on_one_side_only_is_a_difference(only, lines):
    other = {"PHP": "Django", "Django": "PHP"}[only]
    report, _ = run(**{f"{other.lower()}_change": no_round})

    for line in lines:
        assert line in report.lines
    assert report.differs


@pytest.mark.parametrize(
    "only, lines",
    [
        (
            "PHP",
            [
                "standings full field: PHP 3 rungs, Django - rungs",
                "DIFFERS standings full field: on PHP only",
            ],
        ),
        (
            "Django",
            [
                "standings full field: PHP - rungs, Django 3 rungs",
                "DIFFERS standings full field: on Django only",
            ],
        ),
    ],
)
def test_a_ladder_on_one_side_only_is_a_difference(only, lines):
    other = {"PHP": "Django", "Django": "PHP"}[only]
    report, _ = run(**{f"{other.lower()}_change": no_full_field})

    for line in lines:
        assert line in report.lines


@pytest.mark.parametrize(
    "longer, expected",
    [
        ("PHP", "DIFFERS standings full field rung 4: PHP cars 103, Django cars -"),
        ("Django", "DIFFERS standings full field rung 4: PHP cars -, Django cars 103"),
    ],
)
def test_a_ladder_longer_on_one_side_names_the_rungs_past_the_other(longer, expected):
    report, differs = run(**{f"{longer.lower()}_change": longer_full_field})

    assert differs == [expected]


def test_a_ladder_key_of_no_known_shape_keeps_its_key():
    def odd(got, racer, roundid):
        got["standings"]["standings"]["st-x"] = [[racer[101]]]

    report, differs = run(odd, odd)

    assert differs == []
    assert "standings ladder st-x: PHP 1 rungs, Django 1 rungs" in report.lines


def test_awards_of_one_name_and_group_are_each_compared():
    """A second award of the same name and group keeps its own line, so its
    winner is compared too (review c1)."""

    def second(got, racer, roundid, winner=101):
        awards = got["award.list"]["awards"]
        awards.append(dict(awards[0], racerid=racer[winner]))

    php = recorded("PHP", second)
    django = recorded("Django", lambda *a: second(*a, winner=103))
    report = event_parity.compare(php, django)

    assert "awards: PHP 3, Django 3" in report.lines
    assert [line for line in report.lines if line.startswith("DIFFERS")] == [
        "DIFFERS award Best in Show (overall) #2: PHP car 101, Django car 103"
    ]


def test_a_racer_whose_name_differs_is_on_one_side_only():
    def renamed(got, racer, roundid):
        got["racer.list"]["racers"][2]["lastname"] = "Gamm"

    report, differs = run(renamed)

    assert "DIFFERS racer car 103: on PHP only" in differs
    assert "DIFFERS racer car 103: on Django only" in differs
    assert_no_names(report.lines)


def test_two_racers_with_one_car_number_and_name_are_a_difference():
    """The translation cannot tell them apart, so it reports them rather than
    guess (the ticket's Risks)."""

    def twin(got, racer, roundid):
        racers = got["racer.list"]["racers"]
        racers[2] |= {"carnumber": 101, "firstname": "Ada", "lastname": "Alpha"}

    report, differs = run(twin)

    assert (
        "DIFFERS racers: 2 racers on Django share car 101 and one name,"
        " so they cannot be told apart"
    ) in differs
    assert_no_names(report.lines)


# ----- both servers over HTTP -----


class Fake:
    """A server that answers action.php from recorded answers, PHP's with a
    space before the JSON (R8), and records each action posted to it."""

    def __init__(self, side, refuse=None, not_ready=0, bare=False):
        self.got = recorded(side)
        self.space = " " if side == "PHP" else ""
        self.posts = []
        # The action that answers failure, and how many index.php reads fail.
        self.refuse, self.not_ready = refuse, not_ready
        # The refused action answers with no outcome at all.
        self.bare = bare
        self.index_reads = 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, status, body):
                data = (fake.space + json.dumps(body)).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                args = dict(urllib.parse.parse_qsl(url.query, keep_blank_values=True))
                if url.path == "/index.php":
                    fake.index_reads += 1
                    self.answer(500 if fake.index_reads <= fake.not_ready else 200, {})
                elif args["query"] == "poll.results":
                    self.answer(200, fake.got["results"][args["roundid"]])
                elif args["query"] == "poll":
                    self.answer(200, fake.got[args["values"]])
                else:
                    self.answer(200, fake.got[args["query"]])

            def do_POST(self):
                length = int(self.headers["Content-Length"])
                args = dict(
                    urllib.parse.parse_qsl(
                        self.rfile.read(length).decode(), keep_blank_values=True
                    )
                )
                fake.posts.append(args)
                if args["action"] != fake.refuse:
                    self.answer(200, {"outcome": {"summary": "success"}})
                elif fake.bare:
                    self.answer(200, {})
                else:
                    outcome = {
                        "summary": "failure",
                        "code": "no",
                        "description": "refused",
                    }
                    self.answer(200, {"outcome": outcome})

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture
def fakes(request):
    def make(side, **kwargs):
        fake = Fake(side, **kwargs)
        request.addfinalizer(fake.close)
        return fake

    return make


def compare_main(php, django):
    return event_parity.main(
        [
            "compare",
            "--php",
            php.url,
            "--django",
            django.url,
            "--php-database",
            "/var/lib/derbynet/parity/derbynet.sqlite3",
            "--event",
            "parity",
        ]
    )


LOGIN = {"action": "role.login", "name": "RaceCoordinator", "password": "doyourbest"}


def test_compare_opens_each_side_as_the_ticket_says_and_exits_0(fakes, capsys):
    php, django = fakes("PHP", not_ready=1), fakes("Django")

    assert compare_main(php, django) == 0
    # PHP refused the first read of index.php, so the wait read it again.
    assert php.index_reads == 2
    assert django.index_reads == 1
    setup, login, schema = php.posts
    assert setup == {
        "action": "setup.nodata",
        "connection_string": "sqlite:/var/lib/derbynet/parity/derbynet.sqlite3",
        "dbuser": "",
        "dbpass": "",
    }
    assert login == LOGIN
    assert schema == {"action": "database.execute", "script": "update-schema"}
    login, setup = django.posts
    assert login == LOGIN
    assert setup == {"action": "setup.nodata", "ez-old": "parity"}
    out = capsys.readouterr().out.splitlines()
    assert "award Best in Show (overall): PHP car 102, Django car 102" in out
    assert out[-1] == "event-parity: no differences"


def test_the_recorded_answers_keep_each_server_s_shape(fakes):
    """PHP's result rows repeat each column under its position (R9) and its
    bodies start with a space (R8); Django's do neither."""
    php_row, django_row = (
        next(iter(recorded(side)["results"].values()))["results"][0] for side in BASE
    )
    assert php_row["4"] == php_row["racerid"]
    assert "4" not in django_row
    for side, start in (("PHP", " {"), ("Django", "{")):
        url = fakes(side).url + "/action.php?query=stats"
        with urllib.request.urlopen(url) as reply:
            assert reply.read().decode().startswith(start)


def test_a_refused_step_exits_1_and_says_which(fakes, capsys):
    php, django = fakes("PHP"), fakes("Django", refuse="setup.nodata")

    assert compare_main(php, django) == 1
    captured = capsys.readouterr()
    assert captured.err == ("event-parity: Django: setup.nodata failed: no: refused\n")
    assert captured.out == ""


def test_an_answer_with_no_outcome_is_a_refusal(fakes, capsys):
    php, django = fakes("PHP", refuse="setup.nodata", bare=True), fakes("Django")

    assert compare_main(php, django) == 1
    assert capsys.readouterr().err == (
        "event-parity: PHP: setup.nodata failed: None: None\n"
    )


def test_a_server_that_never_answers_fails_without_waiting_on(monkeypatch):
    """With no time left, the first refused read fails the wait."""
    with socket.socket() as closed:
        closed.bind(("127.0.0.1", 0))
        port = closed.getsockname()[1]
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) > 3:
            raise AssertionError("the wait never gave up")

    monkeypatch.setattr(event_parity, "READY_SECONDS", 0)
    monkeypatch.setattr(event_parity.time, "sleep", sleep)
    with pytest.raises(event_parity.Failed, match="PHP: no answer at"):
        event_parity.Server("PHP", f"http://127.0.0.1:{port}").wait()
    assert sleeps == []


def test_the_password_is_the_role_s_line_with_a_colon(monkeypatch, tmp_path):
    passwords = tmp_path / "passwords"
    passwords.write_text("RaceCoordinator\nTimer:x\nRaceCoordinator:pw\n")
    monkeypatch.setattr(event_parity, "PASSWORDS", passwords)

    assert event_parity.password("RaceCoordinator") == "pw"
    with pytest.raises(event_parity.Failed, match="no password for Photo"):
        event_parity.password("Photo")


# ----- --control -----


def chart(path, rows):
    """A legacy database with a round and the given RaceChart rows."""
    db = sqlite3.connect(path)
    db.executescript(
        "CREATE TABLE Classes (classid INTEGER, class TEXT);"
        "CREATE TABLE Rounds (roundid INTEGER, round INTEGER, classid INTEGER);"
        "CREATE TABLE RegistrationInfo (racerid INTEGER, carnumber INTEGER);"
        "CREATE TABLE RaceChart (resultid INTEGER, roundid INTEGER, heat INTEGER,"
        " lane INTEGER, racerid INTEGER, finishtime REAL, finishplace INTEGER,"
        " completed TEXT);"
        "INSERT INTO Classes VALUES (7, 'Webelos');"
        "INSERT INTO Rounds VALUES (5, 2, 7);"
        "INSERT INTO RegistrationInfo VALUES (1, 101), (2, 102), (3, 103);"
        f"INSERT INTO RaceChart VALUES {rows};"
    )
    db.commit()
    return db


def test_control_with_no_heat_to_swap_exits_1_and_says_why(tmp_path):
    """Run as the script the wrapper runs."""
    path = tmp_path / "derbynet.sqlite3"
    chart(path, "(1, 5, 1, 1, 1, 3.5, 1, 'x'), (2, 5, 1, 2, 2, 3.5, 1, 'x')")
    result = subprocess.run(
        [sys.executable, str(SERVER / "tools" / "event_parity.py"), "control", path],
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 1
    assert result.stderr == (
        "event-parity: --control: no completed heat has two cars whose times differ\n"
    )


def test_control_swaps_two_cars_of_the_first_completed_heat_whose_times_differ(
    tmp_path, capsys
):
    """The first heat is a tie and the second is not completed, so the swap
    takes the third."""
    path = tmp_path / "derbynet.sqlite3"
    db = chart(
        path,
        "(1, 5, 1, 1, 1, 3.5, 1, 'x'), (2, 5, 1, 2, 2, 3.5, 1, 'x'),"
        " (3, 5, 2, 1, 1, 3.1, 1, NULL), (4, 5, 2, 2, 3, 3.9, 2, NULL),"
        " (5, 5, 3, 1, 3, 3.6, 2, 'x'), (6, 5, 3, 2, 2, 3.2, 1, 'x')",
    )

    assert event_parity.main(["control", str(path)]) == 0
    assert capsys.readouterr().out == (
        "control: swapped the finish times and places of cars 103 and 102"
        " in Webelos round 2 heat 3, in the Django side's copy only\n"
    )
    rows = db.execute(
        "SELECT resultid, finishtime, finishplace FROM RaceChart ORDER BY resultid"
    ).fetchall()
    assert rows == [
        (1, 3.5, 1),
        (2, 3.5, 1),
        (3, 3.1, 1),
        (4, 3.9, 2),
        (5, 3.2, 1),
        (6, 3.6, 2),
    ]


# ----- the wrapper -----

DEV = """#! /bin/bash
echo "dev.sh $*" >> "$STUB_LOG"
case " $* " in
  *" control "*) exit 0 ;;
esac
[ -z "${STUB_COMPARE_SLEEP:-}" ] || sleep "$STUB_COMPARE_SLEEP"
exit "${STUB_COMPARE_STATUS:-0}"
"""

# A volume a container still uses is not removed, as Docker refuses it.
DOCKER = """#! /bin/bash
echo "docker $*" >> "$STUB_LOG"
state="$STUB_STATE"
case "$1" in
  image) [[ " ${STUB_NO_IMAGE:-} " != *" $3 "* ]]; exit ;;
  volume)
    case "$2" in
      create) touch "$state/volume-$3" ;;
      rm) for v in "${@:3}"; do
            [ "$v" = -f ] || [ -e "$state/container-$v" ] || rm -f "$state/volume-$v"
          done ;;
    esac ;;
  run)
    while [ $# -gt 0 ]; do
      case "$1" in
        --name) touch "$state/container-$2"; shift ;;
        -v) [[ "${2%%:*}" == */* ]] || touch "$state/volume-${2%%:*}"; shift ;;
      esac
      shift
    done ;;
  rm)
    if [ -n "${STUB_RM_SLEEP:-}" ]; then touch "$STUB_MARK"; sleep "$STUB_RM_SLEEP"; fi
    for c in "${@:2}"; do [[ "$c" == -* ]] || rm -f "$state/container-$c"; done ;;
  exec)
    case " $* " in
      *" curl "*) [ -z "${STUB_NOT_READY:-}" ] ;;
      *" import_derbynet "*)
        printf '%s\\n' "$STUB_IMPORT_OUT"
        exit "${STUB_IMPORT_STATUS:-0}" ;;
    esac
    exit ;;
  port) echo 127.0.0.1:40001 ;;
esac
exit 0
"""

IMPORT_OUT = """\
Kiosk page 'x' is not a built-in page; showing identify.
/tmp/parity/derbynet.sqlite3 (sqlite, schema 1): committed
rows imported of rows read:
  classes.rankids: 0 of 0
  racechart: 3 of 4
items dropped or changed:
  dropped-row: 1
    racechart 4: racerid is empty, which a schema-1 database allows
  missing-photo: 1
    registrationinfo 1: imagefile 'Ada Alpha.jpg' not found
check_invariants: no violations"""

IMPORT_LINES = [
    "import_derbynet:",
    "rows imported of rows read:",
    "  classes.rankids: 0 of 0",
    "  racechart: 3 of 4",
    "items dropped or changed:",
    "  dropped-row: 1",
    "  missing-photo: 1",
]


@pytest.fixture
def wrapper(tmp_path):
    tools = tmp_path / "server" / "tools"
    tools.mkdir(parents=True)
    (tools / "event-parity.sh").write_bytes(SCRIPT.read_bytes())
    (tools / "dev.sh").write_text(DEV)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "docker").write_text(DOCKER)
    for stub in (tools / "dev.sh", bin_ / "docker"):
        stub.chmod(0o755)
    state = tmp_path / "state"
    state.mkdir()
    source = tmp_path / "event"
    (source / "racers").mkdir(parents=True)
    (source / "derbynet.sqlite3").write_text("a database")
    log = tmp_path / "log"

    class Wrapper:
        def __init__(self):
            self.database = source / "derbynet.sqlite3"
            self.state, self.log = state, log
            self.mark = tmp_path / "rm-started"

        path = f"{bin_}:{os.environ['PATH']}"

        def env(self, **extra):
            return {
                "PATH": self.path,
                "DERBYNET_TEST_PREFIX": "tp",
                "STUB_LOG": str(log),
                "STUB_STATE": str(state),
                "STUB_MARK": str(self.mark),
                "STUB_IMPORT_OUT": IMPORT_OUT,
                **extra,
            }

        def command(self, *args):
            return ["bash", str(tools / "event-parity.sh"), *args]

        def __call__(self, *args, **extra):
            args = args or ("php-image", "django-image", str(self.database))
            return subprocess.run(
                self.command(*args),
                capture_output=True,
                text=True,
                env=self.env(**extra),
                timeout=60,
            )

        def calls(self, start):
            lines = log.read_text().splitlines() if log.exists() else []
            return [line for line in lines if line.startswith(start)]

        def left(self):
            return sorted(p.name for p in state.iterdir())

        def popen(self, **extra):
            return subprocess.Popen(
                self.command("php-image", "django-image", str(self.database)),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env=self.env(**extra),
                start_new_session=True,
            )

        def wait_for(self, check):
            for _ in range(200):
                if check():
                    return
                time.sleep(0.05)
            raise AssertionError("the wrapper never got there")

    return Wrapper()


PHP_COPY = "tp-parity-php:/var/lib/derbynet/parity"
STARTED = ["container-tp-parity-django", "container-tp-parity-php"]


def started(wrapper):
    runs = wrapper.calls("docker run")
    return sorted(
        "container-" + c.split()[c.split().index("--name") + 1] for c in runs
    ), runs


def test_a_run_starts_both_servers_on_picked_ports_and_removes_them(wrapper):
    result = wrapper()

    assert result.returncode == 0, result.stderr
    names, runs = started(wrapper)
    assert names == STARTED
    assert all(" -p 127.0.0.1::80 " in run for run in runs)
    assert wrapper.left() == []
    compare = wrapper.calls("dev.sh")
    assert len(compare) == 1
    assert compare[0].startswith(
        "dev.sh --network host uv run python tools/event_parity.py compare "
    )
    assert "--php http://127.0.0.1:40001 --django http://127.0.0.1:40001" in compare[0]
    # The source has a racers/ folder and no cars/ folder.
    photos = [c for c in wrapper.calls("docker cp") if "derbynet.sqlite3" not in c]
    racers = wrapper.database.parent / "racers"
    php, django = photos
    assert php == f"docker cp -q {racers} {PHP_COPY}/racers"
    assert django == f"docker cp -q {racers} tp-parity-django:/tmp/parity/racers"


def test_a_django_server_that_never_answers_exits_1_and_removes_everything(
    wrapper, tmp_path
):
    """Its wait sleeps through a stand-in `sleep` that returns at once."""
    fast = tmp_path / "fast"
    fast.mkdir()
    (fast / "sleep").write_text("#! /bin/bash\n")
    (fast / "sleep").chmod(0o755)
    result = wrapper(STUB_NOT_READY="1", PATH=f"{fast}:{wrapper.path}")

    assert result.returncode == 1
    assert "event-parity.sh: the Django server never answered" in result.stderr
    assert not any("import_derbynet" in c for c in wrapper.calls("docker exec"))
    assert started(wrapper)[0] == STARTED
    assert wrapper.left() == []


def test_the_import_prints_its_counts_and_no_finding_s_detail(wrapper):
    result = wrapper()

    lines = result.stdout.splitlines()
    start = lines.index("import_derbynet:")
    assert lines[start : start + len(IMPORT_LINES)] == IMPORT_LINES
    assert "Ada" not in result.stdout + result.stderr
    assert "racerid is empty" not in result.stdout


def test_a_failed_import_exits_1_after_its_counts_and_removes_everything(wrapper):
    result = wrapper(STUB_IMPORT_STATUS="1")

    assert result.returncode == 1
    assert result.stdout.splitlines()[-len(IMPORT_LINES) :] == IMPORT_LINES
    assert "import_derbynet failed with exit 1" in result.stderr
    assert wrapper.calls("dev.sh") == []
    assert started(wrapper)[0] == STARTED
    assert wrapper.left() == []


def test_a_difference_exits_1_and_removes_everything(wrapper):
    result = wrapper(STUB_COMPARE_STATUS="1")

    assert result.returncode == 1
    assert started(wrapper)[0] == STARTED
    assert wrapper.left() == []


def test_control_swaps_in_a_copy_that_only_the_django_side_gets(wrapper, tmp_path):
    result = wrapper("php-image", "django-image", str(wrapper.database), "--control")

    assert result.returncode == 0, result.stderr
    copy = tmp_path / "server" / "var" / "tp-parity" / "derbynet.sqlite3"
    calls = wrapper.log.read_text().splitlines()
    swap = calls.index(f"dev.sh uv run python tools/event_parity.py control {copy}")
    assert swap < calls.index(wrapper.calls("docker run")[0])
    copies = [c for c in wrapper.calls("docker cp") if "derbynet.sqlite3" in c]
    php, django = copies
    assert php == f"docker cp -q {wrapper.database} {PHP_COPY}/derbynet.sqlite3"
    assert (
        django == f"docker cp -q {copy} tp-parity-django:/tmp/parity/derbynet.sqlite3"
    )
    assert not copy.parent.exists()


@pytest.mark.parametrize(
    "case, args, extra, message",
    [
        ("no PHP image", None, {"STUB_NO_IMAGE": "php-image"}, "no image 'php-image'"),
        (
            "no Django image",
            None,
            {"STUB_NO_IMAGE": "django-image"},
            "no image 'django-image'",
        ),
        (
            "no file",
            ("php-image", "django-image", "/no/such.sqlite3"),
            {},
            "is no file",
        ),
        ("a folder", ("php-image", "django-image", "/"), {}, "is no file"),
        ("too few", ("php-image", "django-image"), {}, "usage:"),
        ("not --control", ("php-image", "django-image", "DB", "--keep"), {}, "usage:"),
        (
            "no prefix",
            None,
            {"DERBYNET_TEST_PREFIX": ""},
            "export DERBYNET_TEST_PREFIX",
        ),
    ],
)
def test_exit_2_before_any_container(wrapper, case, args, extra, message):
    result = wrapper(*(args or ()), **extra)

    assert result.returncode == 2
    (line,) = result.stderr.splitlines()
    assert message in line
    assert wrapper.calls("docker run") == [] and wrapper.calls("docker volume") == []
    assert wrapper.calls("dev.sh") == []


def test_a_second_signal_during_the_removal_leaves_it_to_finish(wrapper):
    run = wrapper.popen(STUB_COMPARE_SLEEP="30", STUB_RM_SLEEP="1")
    wrapper.wait_for(lambda: wrapper.calls("dev.sh"))
    os.killpg(run.pid, signal.SIGTERM)
    wrapper.wait_for(wrapper.mark.exists)
    os.kill(run.pid, signal.SIGTERM)

    assert run.wait(timeout=30) == 143
    assert wrapper.left() == []


def test_the_next_run_removes_what_a_killed_run_left(wrapper):
    run = wrapper.popen(STUB_COMPARE_SLEEP="30")
    wrapper.wait_for(lambda: wrapper.calls("dev.sh"))
    os.killpg(run.pid, signal.SIGKILL)
    run.wait(timeout=30)
    assert wrapper.left() == STARTED + [
        "volume-tp-parity-django",
        "volume-tp-parity-php",
    ]

    result = wrapper()

    assert result.returncode == 0, result.stderr
    assert wrapper.left() == []
