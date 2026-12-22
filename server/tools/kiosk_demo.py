"""Runs a command beside a race: 82 racers with photos, awards, slides, and a
heat every 18 s, for recordings of the kiosk pages (#52, #812 retro).

    kiosk_demo.py BASE COMMAND [ARGUMENT ...]

It erases the event's database (`testing/reset-database.sh`), imports the
roster of `testing/import-roster.sh`, and fills the event so that each kiosk
page has something to show: a photo of each racer and car, four awards,
every sixth racer left to check in, three slides, and every den's first
round scheduled, three of them raced. Then, until COMMAND ends, it races a
heat every 18 s and presents an award every 14 s, revealed after 5 s. It
exits with COMMAND's status, or 1 when a request of its own fails.

To record all 15 pages with `tools/kiosk_screens.py`, from server/, on a
server and a database of their own:

    DERBYNET_DEBUG=1 DERBYNET_DATA_DIR=var/kiosk-demo/data \\
      tools/with-server.sh bash -c 'uv run python tools/kiosk_demo.py \\
        "$SERVER_URL" uv run python tools/kiosk_screens.py "$SERVER_URL" \\
        --video --out var/kiosk-demo/shots'

The racers' photos are drawn, not taken from `testing/data/headshots`, so a
recording shows no real child's face, as in the guides (#61). The slides go
into the event's folder under DERBYNET_DATA_DIR, so a server on another
machine shows its title slide alone.
"""

import argparse
import http.cookiejar
import json
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "server"))

from accounts.defaults import DEFAULT_ROLES  # noqa: E402
from tools.race_day_screens import COLOURS, placeholders  # noqa: E402

PASSWORDS = {name: password for name, password, _, _ in DEFAULT_ROLES}
AWARDS = ("Best Paint Job", "Most Aerodynamic", "Scout's Choice", "Funniest Car")
SLIDES = ("Welcome Racers", "Snacks in the Gym", "Trophies at 3 pm")
LANES = 4
ROUNDS_RACED = 3
HEAT_EVERY = 18
AWARD_EVERY = 14
REVEAL_AFTER = 5


class Session:
    """A role logged in to the legacy API."""

    def __init__(self, base: str, role: str):
        self.url = f"{base.rstrip('/')}/action.php"
        cookies = urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        self.opener = urllib.request.build_opener(cookies)
        self.post(action="role.login", name=role, password=PASSWORDS[role])

    def send(self, what: str, body: bytes, headers: dict[str, str]) -> None:
        request = urllib.request.Request(self.url, body, headers)
        reply = self.opener.open(request, timeout=60).read().decode()
        if '"summary": "success"' not in reply and "<success" not in reply:
            raise SystemExit(f"kiosk_demo: {what}: {reply[:400]}")

    def post(self, **fields) -> None:
        self.send(str(fields), urllib.parse.urlencode(fields).encode(), {})

    def photo(self, path: Path, **fields) -> None:
        boundary = uuid.uuid4().hex
        part = f'--{boundary}\r\nContent-Disposition: form-data; name="%s"%s\r\n\r\n'
        body = "".join(part % (k, "") + f"{v}\r\n" for k, v in fields.items())
        body += part % ("photo", f'; filename="{path.name}"')
        self.send(
            path.name,
            body.encode() + path.read_bytes() + f"\r\n--{boundary}--\r\n".encode(),
            {"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )

    def query(self, name: str) -> dict:
        reply = self.opener.open(f"{self.url}?query={name}", timeout=60)
        return json.loads(reply.read())


class Race:
    """The coordinator and the timer. Each car keeps a pace of its own."""

    def __init__(self, base: str):
        self.coordinator = Session(base, "RaceCoordinator")
        self.timer = Session(base, "Timer")
        self.timer.post(action="timer-message", message="HELLO")
        self.timer.post(action="timer-message", message="IDENTIFIED", lane_count=LANES)
        self.random = random.Random(52)
        self.pace: dict[int, float] = {}

    def rounds(self) -> list[dict]:
        return self.coordinator.query("poll.coordinator")["rounds"]

    def select(self, roundid: int) -> None:
        self.coordinator.post(action="heat.select", roundid=roundid, now_racing=1)

    def heat(self, run: float = 0) -> bool:
        """Races the current heat, `run` seconds long. False when none is
        racing."""
        now = self.coordinator.query("poll.coordinator")
        if not now["current-heat"].get("now_racing"):
            return False
        times = {}
        for racer in now["racers"]:
            pace = self.pace.setdefault(
                racer["carnumber"], self.random.uniform(2.9, 3.7)
            )
            times[f"lane{racer['lane']}"] = f"{self.random.gauss(pace, 0.05):.4f}"
        self.timer.post(action="timer-message", message="STARTED")
        time.sleep(run)
        self.timer.post(action="timer-message", message="FINISHED", **times)
        return True


def slides(folder: Path) -> None:
    from PIL import Image, ImageDraw, ImageFont

    folder.mkdir(parents=True, exist_ok=True)
    for i, text in enumerate(SLIDES):
        image = Image.new("RGB", (1600, 900), COLOURS[i])
        font = ImageFont.load_default(size=130)
        ImageDraw.Draw(image).text((800, 450), text, "#fff", font, anchor="mm")
        image.save(folder / f"slide{i + 1}.png")


def slides_folder() -> Path | None:
    """The event's slides folder, when the server's data folder holds one
    event."""
    data = Path(os.environ.get("DERBYNET_DATA_DIR") or REPO / "server/var/data")
    events = list(data.glob("events/*/"))
    return events[0] / "slides" if len(events) == 1 else None


def import_roster(base: str) -> None:
    """Runs the two scripts from a folder of links to `testing/`: each keeps
    its cookies beside itself, so two demos run from one checkout would log
    each other out."""
    with tempfile.TemporaryDirectory() as work:
        for path in (REPO / "testing").iterdir():
            if path.suffix != ".curl":
                (Path(work) / path.name).symlink_to(path)
        for script in ("reset-database.sh", "import-roster.sh"):
            done = subprocess.run(
                ["bash", f"{work}/{script}", base], capture_output=True, text=True
            )
            if done.returncode:
                raise SystemExit(f"{script}: {done.stdout[-800:]}{done.stderr[-800:]}")


def fill(base: str) -> None:
    import_roster(base)
    race = Race(base)
    crew = race.coordinator
    crew.post(
        action="settings.write",
        **{"n-lanes": LANES, "photos-on-now-racing": "head", "track-length": 40},
    )
    racers = crew.query("racer.list")["racers"]
    cars = sorted((REPO / "testing/data/carphotos").glob("Car-*.jpg"))
    photo = Session(base, "Photo")
    with tempfile.TemporaryDirectory() as work, ThreadPoolExecutor(6) as pool:
        names = [(r["firstname"], r["lastname"]) for r in racers]
        heads = placeholders(Path(work), names)
        sent = [
            pool.submit(
                photo.photo,
                path,
                action="photo.upload",
                repo=repo,
                racerid=racer["racerid"],
            )
            for i, racer in enumerate(racers)
            for repo, path in (("head", heads[i]), ("car", cars[i % len(cars)]))
        ]
        for upload in sent:
            upload.result()
    for i, name in enumerate(AWARDS):
        crew.post(
            action="award.import",
            awardname=name,
            awardtype="Design Trophy",
            carnumber=racers[i * 7 + 3]["carnumber"],
        )
    crew.post(action="racer.bulk", what="checkin", who="all", value=1)
    for racer in racers[::6]:
        crew.post(action="racer.pass", racer=racer["racerid"], value=0)
    if folder := slides_folder():
        slides(folder)
    else:
        print("kiosk_demo: no event folder here, so no slides", file=sys.stderr)
    for den in race.rounds():
        crew.post(action="schedule.generate", roundid=den["roundid"])
    for den in race.rounds()[:ROUNDS_RACED]:
        race.select(den["roundid"])
        for _ in range(den["heats_scheduled"]):
            race.heat()


def heats(base: str, over: threading.Event) -> None:
    race = Race(base)
    while not over.is_set():
        started = time.monotonic()
        if race.heat(run=3.5):
            over.wait(HEAT_EVERY - (time.monotonic() - started))
            continue
        left = [r for r in race.rounds() if r["heats_run"] < r["heats_scheduled"]]
        if not left:
            print("kiosk_demo: every heat is raced", file=sys.stderr)
            return
        race.select(left[0]["roundid"])
        over.wait(8)


def awards(base: str, over: threading.Event) -> None:
    crew = Session(base, "RaceCoordinator")
    keys = [f"award-{award['awardid']}" for award in crew.query("award.list")["awards"]]
    while True:
        for key in keys:
            crew.post(action="award.present", key=key, reveal=0)
            if over.wait(REVEAL_AFTER):
                return
            crew.post(action="award.present", reveal=1)
            if over.wait(AWARD_EVERY - REVEAL_AFTER):
                return


def beside(play, base: str, over: threading.Event) -> None:
    """Runs `play`, and says at once when it fails: COMMAND goes on, a long
    recording among them, with nothing left to show."""
    try:
        play(base, over)
    except BaseException as error:
        print(f"kiosk_demo: {play.__name__} stopped: {error}", file=sys.stderr)
        raise


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("base", help="the server, such as http://127.0.0.1:8000")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    if not args.command:
        parser.error("give a COMMAND to run beside the race")
    fill(args.base)
    over = threading.Event()
    with ThreadPoolExecutor(2) as pool:
        playing = [
            pool.submit(beside, play, args.base, over) for play in (heats, awards)
        ]
        try:
            status = subprocess.run(args.command).returncode
        finally:
            over.set()
    for play in playing:
        play.result()
    return status


if __name__ == "__main__":
    sys.exit(main())
