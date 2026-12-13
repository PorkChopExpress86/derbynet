"""Compares one past event in the PHP server and in the Django server (#764).

`tools/event-parity.sh` starts both images with the event's database and
runs this in the dev image:

    event_parity.py control DATABASE
    event_parity.py compare --php URL --django URL --php-database PATH --event NAME

`control` swaps the finish times and places of two cars of one completed
heat whose times differ, in DATABASE, and prints the round, the heat and
the two car numbers. The script runs it on the Django side's copy only.

`compare` opens the event on each server: PHP's copy through `setup.nodata`
and `connection_string`, then `update-schema`, as
`transfer/tests/fixtures/legacy/build.sh` does in its checks step, and the
Django import through `setup.nodata&ez-old`. It logs in as RaceCoordinator
on both with `testing/default.passwords`, reads `racer.list`, `standings`,
`award.list`, `stats`, `poll&values=rounds` and `poll.results&details` for
each round, and translates each side's ids, which the import renumbers: a
racer is its car number and its first and last name, a round its class name
and round number, a class and a subgroup their names. It prints one line per
comparison with both sides' counts, and one line starting `DIFFERS` per
difference, naming the ladder, award or round and the car numbers. It never
prints a racer's name. It exits 0 when nothing differs and 1 when anything
does, or when a server refuses a step.
"""

import argparse
import http.cookiejar
import json
import re
import sqlite3
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path

PASSWORDS = Path(__file__).resolve().parents[2] / "testing" / "default.passwords"
ROLE = "RaceCoordinator"
READY_SECONDS = 120


class Failed(Exception):
    """A step the comparison needs failed; the run exits 1 saying which."""


# ----- reading both servers -----


def password(role):
    for line in PASSWORDS.read_text().splitlines():
        name, sep, value = line.partition(":")
        if sep and name == role:
            return value
    raise Failed(f"{PASSWORDS} has no password for {role}")


class Server:
    def __init__(self, side, url):
        self.side = side
        self.url = url.rstrip("/")
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def _json(self, request):
        with self.opener.open(request, timeout=120) as reply:
            # PHP's poll.results starts with a space (R8), which json skips.
            return json.loads(reply.read())

    def get(self, query, **params):
        query = urllib.parse.urlencode({"query": query, **params})
        return self._json(f"{self.url}/action.php?{query}")

    def post(self, action, **params):
        body = urllib.parse.urlencode({"action": action, **params}).encode()
        answer = self._json(urllib.request.Request(f"{self.url}/action.php", body))
        outcome = answer.get("outcome") or {}
        if outcome.get("summary") != "success":
            raise Failed(
                f"{self.side}: {action} failed: {outcome.get('code')}:"
                f" {outcome.get('description')}"
            )
        return answer

    def wait(self):
        deadline = time.monotonic() + READY_SECONDS
        while True:
            try:
                self.opener.open(f"{self.url}/index.php", timeout=10).close()
                return
            except OSError:
                if time.monotonic() > deadline:
                    raise Failed(
                        f"{self.side}: no answer at {self.url} in {READY_SECONDS} s"
                    ) from None
                time.sleep(1)

    def login(self):
        self.post("role.login", name=ROLE, password=password(ROLE))


def open_php(server, database):
    server.wait()
    server.post(
        "setup.nodata", connection_string=f"sqlite:{database}", dbuser="", dbpass=""
    )
    server.login()
    server.post("database.execute", script="update-schema")


def open_django(server, event):
    server.wait()
    server.login()
    server.post("setup.nodata", **{"ez-old": event})


def answers(server):
    """Everything `compare` reads from one server."""
    got = {q: server.get(q) for q in ("racer.list", "standings", "award.list", "stats")}
    got["rounds"] = server.get("poll", values="rounds")
    got["results"] = {
        str(r["roundid"]): server.get("poll.results", roundid=r["roundid"], details="")
        for r in got["rounds"]["rounds"]
    }
    return got


# ----- translating ids into names -----


def ident(value):
    """An id as text, or None for PHP's and Django's ways of saying none."""
    return None if value in (None, "", 0, "0") else str(value)


def number(value):
    return None if value in (None, "") else round(float(value), 6)


class Names:
    """One side's ids, by what the other side calls the same thing."""

    def __init__(self, got):
        racers = got["racer.list"]["racers"]
        self.racer = {
            ident(r["racerid"]): (str(r["carnumber"]), r["firstname"], r["lastname"])
            for r in racers
        }
        self.keys = Counter(self.racer.values())
        self.klass, self.rank = {}, {}
        for r in racers:
            self.klass[ident(r["classid"])] = r["class"]
            self.rank[ident(r["rankid"])] = r["rank"]
        for c in got["award.list"].get("classes", []):
            self.klass[ident(c["classid"])] = c["name"]
            for s in c.get("subgroups", []):
                self.rank[ident(s["rankid"])] = s["name"]
        self.round = {
            ident(r["roundid"]): f"{r['class']} round {r['round']}"
            for r in got["rounds"]["rounds"]
        }

    def car(self, racerid):
        """The racer's key: car number, first and last name."""
        key = self.racer.get(ident(racerid))
        return key if key else ("racerid " + str(racerid), "", "")

    def ladder(self, key):
        found = re.fullmatch(r"st-(r|rr|q)(\d+)(?:-(\d+))?|st-ff", key)
        if found is None:
            return f"ladder {key}"
        kind, first, second = found.groups()
        if kind is None:
            return "full field"
        if kind == "q":
            return f"{self._name(self.klass, first, 'classid')} qualifying"
        where = self._name(self.round, first, "roundid")
        if kind == "rr":
            return f"{where} subgroup {self._name(self.rank, second, 'rankid')}"
        return where

    def group(self, classid, rankid):
        where = []
        if ident(classid):
            where.append(self._name(self.klass, classid, "classid"))
        if ident(rankid):
            where.append("subgroup " + self._name(self.rank, rankid, "rankid"))
        return " ".join(where) or "overall"

    @staticmethod
    def _name(names, id_, what):
        # An id that names nothing keeps its number, which the other side's
        # renumbered id never matches, so it shows as a difference.
        return names.get(ident(id_)) or f"{what} {id_}"


def event(got):
    """One side's answers, with every id translated."""
    names = Names(got)
    stats = got["stats"]
    out = {
        "names": names,
        "racers": stats["racers"]["total"],
        "passed": stats["racers"]["passed"],
        "scheduled": stats["heats"]["scheduled"],
        "raced": stats["heats"]["raced"],
        "rounds": {},
        "results": {},
        "standings": {},
        "awards": {},
        "speed": {},
    }
    for r in got["rounds"]["rounds"]:
        label = names.round[ident(r["roundid"])]
        out["rounds"][label] = (r["heats_scheduled"], r["heats_run"])
        rows = {}
        for row in got["results"][str(r["roundid"])]["results"]:
            # poll.results also answers other rounds' rows completed in the
            # last 5 minutes, so a round's rows are those with its roundid.
            if ident(row["roundid"]) != ident(r["roundid"]):
                continue
            time_, place = number(row["finishtime"]), row["finishplace"]
            place = None if place in (None, "") else int(place)
            if time_ is None and place is None:
                continue
            heat_lane = (int(row["heat"]), int(row["lane"]))
            rows[heat_lane] = (names.car(row["racerid"]), time_, place)
        out["results"][label] = rows
    for key, ladder in got["standings"]["standings"].items():
        out["standings"][names.ladder(key)] = [
            sorted(names.car(racerid) for racerid in rung) for rung in ladder
        ]
    seen = Counter()
    for award in got["award.list"]["awards"]:
        label = (
            f"{award['awardname']} ({names.group(award['classid'], award['rankid'])})"
        )
        # Awards of one name and group are told apart by their order.
        seen[label] += 1
        if seen[label] > 1:
            label += f" #{seen[label]}"
        winner = ident(award["racerid"])
        out["awards"][label] = names.car(winner) if winner else None
    for award in got["award.list"]["speed-awards"]:
        tie = re.match(r"speed-\d+([a-z]?)", award["key"]).group(1)
        where = names.group(award.get("classid"), award.get("rankid"))
        out["speed"][f"place {award['place']}{tie} {where}"] = names.car(
            award["racerid"]
        )
    return out


# ----- the comparison -----


def cars(keys):
    return ", ".join(key[0] for key in keys) or "none"


def car(key):
    return "none" if key is None else f"car {key[0]}"


def result(row):
    if row is None:
        return "no result"
    key, time_, place = row
    return f"car {key[0]} time {time_} place {place}"


class Report:
    def __init__(self):
        self.lines = []
        self.differs = False

    def line(self, text):
        self.lines.append(text)

    def differ(self, text):
        self.differs = True
        self.lines.append(f"DIFFERS {text}")

    def count(self, what, php, django):
        shown = ["-" if n is None else n for n in (php, django)]
        self.line(f"{what}: PHP {shown[0]}, Django {shown[1]}")
        if php != django:
            self.differ(f"{what}: PHP {shown[0]}, Django {shown[1]}")


def compare(php_answers, django_answers):
    """The report on both sides' answers."""
    php, django = event(php_answers), event(django_answers)
    report = Report()
    sides = {"PHP": php, "Django": django}

    report.count("racers", php["racers"], django["racers"])
    report.count("racers passed", php["passed"], django["passed"])
    report.count(
        "racers by car number and name",
        sum(php["names"].keys.values()),
        sum(django["names"].keys.values()),
    )
    for side, found in sides.items():
        for key, n in sorted(found["names"].keys.items()):
            if n > 1:
                report.differ(
                    f"racers: {n} racers on {side} share car {key[0]} and one name,"
                    " so they cannot be told apart"
                )
    only = php["names"].keys - django["names"].keys
    for key in sorted(only):
        report.differ(f"racer car {key[0]}: on PHP only")
    for key in sorted(django["names"].keys - php["names"].keys):
        report.differ(f"racer car {key[0]}: on Django only")

    report.count("heats scheduled in all", php["scheduled"], django["scheduled"])
    report.count("heats raced in all", php["raced"], django["raced"])
    for label in sorted(php["rounds"].keys() | django["rounds"].keys()):
        a, b = php["rounds"].get(label), django["rounds"].get(label)
        report.count(f"heats scheduled in {label}", a and a[0], b and b[0])
        report.count(f"heats raced in {label}", a and a[1], b and b[1])

    for label in sorted(php["results"].keys() | django["results"].keys()):
        a, b = php["results"].get(label), django["results"].get(label)
        report.line(
            f"result rows in {label}: PHP {'-' if a is None else len(a)},"
            f" Django {'-' if b is None else len(b)}"
        )
        a, b = a or {}, b or {}
        for heat, lane in sorted(a.keys() | b.keys()):
            x, y = a.get((heat, lane)), b.get((heat, lane))
            if x != y:
                report.differ(
                    f"result in {label} heat {heat} lane {lane}: PHP {result(x)},"
                    f" Django {result(y)}"
                )

    report.count("standings ladders", len(php["standings"]), len(django["standings"]))
    for label in sorted(php["standings"].keys() | django["standings"].keys()):
        a, b = php["standings"].get(label), django["standings"].get(label)
        report.line(
            f"standings {label}: PHP {'-' if a is None else len(a)} rungs,"
            f" Django {'-' if b is None else len(b)} rungs"
        )
        if a is None or b is None:
            report.differ(
                f"standings {label}: on {'Django' if a is None else 'PHP'} only"
            )
            continue
        for i in range(max(len(a), len(b))):
            x = a[i] if i < len(a) else None
            y = b[i] if i < len(b) else None
            if x != y:
                report.differ(
                    f"standings {label} rung {i + 1}: PHP cars"
                    f" {'-' if x is None else cars(x)}, Django cars"
                    f" {'-' if y is None else cars(y)}"
                )

    for kind, what in (("awards", "award"), ("speed", "speed award")):
        a, b = php[kind], django[kind]
        report.count(f"{what}s", len(a), len(b))
        for label in sorted(a.keys() | b.keys()):
            if label not in a or label not in b:
                side = "PHP" if label in a else "Django"
                report.line(f"{what} {label}: on {side} only")
                report.differ(f"{what} {label}: on {side} only")
                continue
            x, y = a[label], b[label]
            report.line(f"{what} {label}: PHP {car(x)}, Django {car(y)}")
            if x != y:
                report.differ(f"{what} {label}: PHP {car(x)}, Django {car(y)}")
    return report


# ----- the control -----


def control(path):
    """Swaps the finish times and places of the first two cars, by round,
    heat and lane, of a completed heat whose times differ, and says which."""
    db = sqlite3.connect(path)
    found = db.execute(
        "SELECT a.resultid, b.resultid, a.finishtime, a.finishplace,"
        " b.finishtime, b.finishplace, a.heat, ra.carnumber, rb.carnumber,"
        " Classes.class, Rounds.round"
        " FROM RaceChart a"
        " JOIN RaceChart b ON b.roundid = a.roundid AND b.heat = a.heat"
        "  AND b.lane > a.lane"
        " JOIN RegistrationInfo ra ON ra.racerid = a.racerid"
        " JOIN RegistrationInfo rb ON rb.racerid = b.racerid"
        " JOIN Rounds ON Rounds.roundid = a.roundid"
        " JOIN Classes ON Classes.classid = Rounds.classid"
        " WHERE a.completed IS NOT NULL AND b.completed IS NOT NULL"
        "  AND a.finishtime IS NOT NULL AND b.finishtime IS NOT NULL"
        "  AND a.finishtime <> b.finishtime"
        " ORDER BY a.roundid, a.heat, a.lane, b.lane LIMIT 1"
    ).fetchone()
    if found is None:
        raise Failed("--control: no completed heat has two cars whose times differ")
    a, b, a_time, a_place, b_time, b_place, heat, a_car, b_car, klass, round_ = found
    update = "UPDATE RaceChart SET finishtime = ?, finishplace = ? WHERE resultid = ?"
    db.execute(update, (b_time, b_place, a))
    db.execute(update, (a_time, a_place, b))
    db.commit()
    db.close()
    print(
        f"control: swapped the finish times and places of cars {a_car} and {b_car}"
        f" in {klass} round {round_} heat {heat}, in the Django side's copy only"
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    swap = commands.add_parser("control")
    swap.add_argument("database")
    both = commands.add_parser("compare")
    both.add_argument("--php", required=True)
    both.add_argument("--django", required=True)
    both.add_argument("--php-database", required=True)
    both.add_argument("--event", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "control":
            control(args.database)
            return 0
        php, django = Server("PHP", args.php), Server("Django", args.django)
        open_php(php, args.php_database)
        open_django(django, args.event)
        return outcome(compare(answers(php), answers(django)))
    except Failed as failure:
        print(f"event-parity: {failure}", file=sys.stderr)
        return 1


def outcome(report):
    """Prints the report and returns the exit code."""
    print("\n".join(report.lines))
    print(
        "event-parity: " + ("differences found" if report.differs else "no differences")
    )
    return 1 if report.differs else 0


if __name__ == "__main__":
    sys.exit(main())
