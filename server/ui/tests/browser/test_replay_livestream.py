"""A camera's RTMP livestream on the replay page (#736), through a real
media service: mediamtx, the binary of the image the compose files pin,
asks the live server about each publish and read (`/livestream/auth`), and
ffmpeg publishes a test pattern to it as H.264 High profile with no
B-frames and a keyframe each second, as #736's Risks records the owner's
camera's stream. The dev image ships both
(server/docker/dev/Dockerfile), and CI's ui job copies them out of the same
images; a run without them fails, never skips.

- The page lists Livestream, waits for the stream, shows it, shows the
  waiting text again when it stops, plays it again when it comes back with
  no reload, and replays a heat from it.
- A publish to another path than the key's is refused.
- While no camera publishes, the page keeps asking, at most once each
  `RETRY_MS`.
- The choice is remembered, and a page whose key was cleared falls back to
  a camera of its own.
- The camera test measures the livestream and offers no ladder.
- The camera test takes the livestream's size, not the Resolution
  picker's, which shows that size and is disabled (#742).
"""

import re
import shutil
import socket
import subprocess
import time
from pathlib import Path

import pytest
from playwright.sync_api import expect

from core.models import RaceSettings
from ui.tests.browser.test_replay import (
    TIMER_EARLY_MS,
    fast_replays,
    open_replay,
    proceed,
    replay_state,
    stream_info,
    timer,
)
from ui.tests.browser.test_replay import post as legacy_post
from ui.tests.race import race_setup, scheduled

KEY = "gate-cam-k3y-0001"
SECRET = "media-s3cr3t"
WIDTH, HEIGHT, FPS = 640, 480, 30
# livestream.js's LIVESTREAM_RETRY_MS.
RETRY_MS = 2000
# How long the page may take to show the waiting text once the camera stops:
# 6.4 s in each of 5 runs at PR 737's fbeb9076 (the connection goes
# `disconnected`, then the page shows the text at once), with room for a
# loaded machine.
STOPPED_MS = 10000
# The window the page's offers are counted over while no camera publishes.
WINDOW_MS = 7000
WAITING = "Waiting for the livestream to start..."

# The media service of the compose files, on this machine's free ports. The
# compose files set the same through MTX_ variables.
MEDIAMTX_CONFIG = """\
logLevel: info
rtsp: no
hls: no
srt: no
moq: no
rtmpAddress: 127.0.0.1:{rtmp}
webrtcAddress: 127.0.0.1:{whep}
webrtcLocalUDPAddress: :{udp}
authMethod: http
authHTTPAddress: {auth}
paths:
  all_others:
"""


def wait_for_log(media, text: str, timeout_s: float = 10, page=None):
    """Waits for the media service to log `text`. With a page open it waits
    through the page, since a WebKit page made no offer while the test
    slept in time.sleep."""
    deadline = time.monotonic() + timeout_s
    while text not in media.log.read_text():
        assert time.monotonic() < deadline, media.log.read_text()
        if page is None:
            time.sleep(0.1)
        else:
            page.wait_for_timeout(100)


def free_port(kind=socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def tool(name: str) -> str:
    found = shutil.which(name)
    assert found, (
        f"{name} is not on PATH: the livestream's tests need it; the dev image"
        " and CI's ui job install it (#736)"
    )
    return found


class Media:
    def __init__(self, folder: Path, auth_url: str):
        self.rtmp, self.whep = free_port(), free_port()
        while self.whep == self.rtmp:
            self.whep = free_port()
        config = folder / "mediamtx.yml"
        config.write_text(
            MEDIAMTX_CONFIG.format(
                rtmp=self.rtmp,
                whep=self.whep,
                udp=free_port(socket.SOCK_DGRAM),
                auth=auth_url,
            )
        )
        self.log = folder / "mediamtx.log"
        with self.log.open("w") as out:
            self.process = subprocess.Popen(
                [tool("mediamtx"), str(config)], stdout=out, stderr=subprocess.STDOUT
            )
        # Its own log, since another process's listener answers a connect too.
        started = f"[WebRTC] started with listeners on 127.0.0.1:{self.whep} "
        deadline = time.monotonic() + 10
        while started not in self.log.read_text():
            if self.process.poll() is not None or time.monotonic() >= deadline:
                self.stop()
                raise AssertionError(self.log.read_text())
            time.sleep(0.1)

    def url(self, key: str) -> str:
        return f"rtmp://127.0.0.1:{self.rtmp}/live/{key}"

    def stop(self):
        self.process.terminate()
        self.process.wait(10)


@pytest.fixture
def media(settings, live_server, tmp_path):
    # The secret in the auth address's user info, as the compose files
    # give it: mediamtx sends it as HTTP Basic authentication.
    server = live_server.url.removeprefix("http://")
    found = Media(tmp_path, f"http://media:{SECRET}@{server}/livestream/auth")
    settings.LIVESTREAM_MEDIA_URL = f"http://127.0.0.1:{found.whep}"
    settings.LIVESTREAM_MEDIA_SECRET = SECRET
    yield found
    found.stop()


def pick_first(monkeypatch, *ports: int):
    """`free_port` gives `ports` first, in that order, then real picks. They
    run out, so a loop that never stops picking fails instead of hanging."""
    real, picks = free_port, iter([*ports, *[None] * 20])

    def pick(kind=socket.SOCK_STREAM):
        port = next(picks)
        return real(kind) if port is None else port

    monkeypatch.setitem(globals(), "free_port", pick)


class Clock:
    """`time` as `Media` reads it while it starts: each sleep moves it on by
    what was asked, and really sleeps until `skips()` is true. The sleeps run
    out, so a wait with no end fails instead of hanging."""

    def __init__(self, monkeypatch, skips=lambda: False):
        self.now, self.slept, self.skips = 0.0, 0.0, skips
        self.sleeps = iter([time.sleep] * 200)
        monkeypatch.setitem(globals(), "time", self)

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float):
        self.now += seconds
        really_sleep = next(self.sleeps)
        if not self.skips():
            self.slept += seconds
            really_sleep(seconds)


def test_the_media_service_starts_when_both_picks_give_one_port(monkeypatch, tmp_path):
    """#817: `free_port` closes its socket before it returns, so the WHEP
    pick now and then gave the RTMP port again, and mediamtx's WebRTC
    listener then failed on the port its RTMP listener held."""
    port = free_port()
    pick_first(monkeypatch, port, port)
    found = Media(tmp_path, "http://unasked.test/")
    try:
        assert found.rtmp == port
        assert found.whep != port
    finally:
        found.stop()


@pytest.mark.parametrize("taken", ["rtmp", "whep"])
def test_a_media_service_whose_port_is_taken_raises_with_its_log(
    monkeypatch, tmp_path, taken
):
    """`Media` raises once mediamtx has exited, before its limit of 10 s.
    Another listener on the RTMP port once passed for mediamtx's own
    (#817)."""
    with socket.create_server(("127.0.0.1", 0)) as other:
        port = other.getsockname()[1]
        ports = {"rtmp": [port], "whep": [free_port(), port]}[taken]
        pick_first(monkeypatch, *ports)
        clock = Clock(monkeypatch)
        with pytest.raises(AssertionError) as raised:
            Media(tmp_path, "http://unasked.test/").stop()
    error = f"listen tcp 127.0.0.1:{port}: bind: address already in use"
    assert error in str(raised.value)
    assert clock.now < 10


def test_a_media_service_that_opens_no_whep_port_is_ended(monkeypatch, tmp_path):
    """With WebRTC off, mediamtx opens the RTMP port and keeps running.
    `Media` gives up after 10 s, which the clock skips once the RTMP listener
    is up, and ends the process, which no fixture could stop (#817)."""
    monkeypatch.setitem(globals(), "MEDIAMTX_CONFIG", "webrtc: no\n" + MEDIAMTX_CONFIG)
    log = tmp_path / "mediamtx.log"
    rtmp_up = "[RTMP] started with listener on"
    clock = Clock(monkeypatch, skips=lambda: rtmp_up in log.read_text())
    # Kept here, since a Media that raises is assigned to nothing.
    found = object.__new__(Media)
    try:
        with pytest.raises(AssertionError) as raised:
            found.__init__(tmp_path, "http://unasked.test/")
        assert rtmp_up in str(raised.value)
        # One sleep of 0.1 s past the limit at most.
        assert 10 <= clock.now < 10.2
        assert clock.slept < clock.now
        assert found.process.poll() is not None
    finally:
        found.stop()


# x264's rate control at most 1 Mbps over a 200 kbit buffer keeps each frame
# under 32 KiB (`ffmpeg()`).
FRAME_CAP = ["-maxrate", "1M", "-bufsize", "200k"]


def ffmpeg(
    url: str,
    *,
    seconds: float | None = None,
    bframes: int = 0,
    size: tuple[int, int] = (WIDTH, HEIGHT),
    rate: int = FPS,
) -> list[str]:
    """ffmpeg publishing a test pattern of `size` at `rate`, H.264 High with
    no B-frames unless `bframes` says otherwise, each frame under 32 KiB
    (`FRAME_CAP`): this ffmpeg sends RTMP through librtmp, whose RTMP_Write
    takes a short write when a video tag of 32754 to 32757 bytes puts its
    trailer across ffmpeg's 32768-byte flush, then refuses the few bytes
    left, and the publish ends (#742's CI run at 9e4b789e)."""
    length = ["-t", str(seconds)] if seconds else []
    return [
        tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-re",
        "-f", "lavfi", "-i", f"testsrc2=size={size[0]}x{size[1]}:rate={rate}",
        *length,
        "-c:v", "libx264", "-profile:v", "high", "-preset", "ultrafast",
        "-bf", str(bframes), "-g", str(rate), *FRAME_CAP, "-pix_fmt", "yuv420p",
        "-f", "flv", url,
    ]  # fmt: skip


class Camera:
    """A camera's app streaming to the media service, as ffmpeg."""

    def __init__(self, url: str):
        self.url = url
        self.process = None

    def start(
        self, bframes: int = 0, size: tuple[int, int] = (WIDTH, HEIGHT), rate: int = FPS
    ):
        self.process = subprocess.Popen(
            ffmpeg(self.url, bframes=bframes, size=size, rate=rate),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(10)
        self.process = None


@pytest.fixture
def camera(media):
    found = Camera(media.url(KEY))
    yield found
    found.stop()


@pytest.fixture
def keyed(event):
    RaceSettings.objects.filter(event=event).update(replay_livestream_key=KEY)
    return event


# Seen at #736's first run under `--browser webkit`: the stream's size
# stayed unknown and the camera test measured no frame, as the Remote
# Camera's stream does there (test_replay.py's REMOTE_STREAM).
WEBKIT_WEBRTC_SIZE = (
    "a WebRTC stream's size and the frames of its clones: in Playwright's "
    "WebKit the ring and the camera test get none from the livestream's "
    "track, as from the Remote Camera's (test_replay.py REMOTE_STREAM)"
)


def picker(page):
    return page.get_by_label("Camera", exact=True)


def waiting(page):
    return page.locator("#waiting-for-remote")


# The preview shows frames of the livestream's size that keep coming: its
# time moves on from one frame to the next, within a second.
SHOWS_LIVE = """([w, h]) => new Promise((resolve) => {
  const v = document.getElementById('preview');
  if (v.videoWidth != w || v.videoHeight != h || v.paused) return resolve(false);
  const t = v.currentTime;
  v.requestVideoFrameCallback(() => resolve(v.currentTime > t));
  setTimeout(() => resolve(false), 1000);
})"""


def shows_live(page, timeout_s: float = 20):
    """Waits until the preview shows the livestream live. page.evaluate
    awaits SHOWS_LIVE's promise, where wait_for_function took the promise
    itself as a truthy answer.

    The stream info reads the livestream's size alone once the page has
    given the livestream to the ring and the preview, in the same task
    (open_remote_camera). A local camera's reads its frame rate too, and a
    camera being closed none, while its frames, of the livestream's size
    too, stay in the preview until its ring has ended (close_camera): the
    preview alone passed on them, with no ring to replay from (#780)."""
    deadline = time.monotonic() + timeout_s
    expect(stream_info(page)).to_have_text(
        f"{WIDTH}x{HEIGHT}", timeout=timeout_s * 1000
    )
    while not page.evaluate(SHOWS_LIVE, [WIDTH, HEIGHT]):
        assert time.monotonic() < deadline, "the preview shows no live livestream"
        page.wait_for_timeout(100)


def choose_livestream(page):
    page.get_by_label("Resolution").select_option(f"{WIDTH}x{HEIGHT}")
    picker(page).select_option("livestream")


@pytest.mark.chromium_only(reason=WEBKIT_WEBRTC_SIZE)
@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_livestream_plays_stops_comes_back_and_replays_a_heat(camera, login, keyed):
    """Acceptance: the page lists Livestream and shows the waiting text
    until the camera publishes; it then shows the stream live. When the
    stream stops it shows the waiting text again within `STOPPED_MS`, and
    once the camera publishes again it plays the stream with no reload. A
    heat then replays from it. The camera is set up before the page, so the
    page closes first."""
    roll_ms = 1000
    fast_replays(keyed, replay_pre_roll_ms=roll_ms, replay_post_roll_ms=roll_ms)
    wolves = scheduled(race_setup(keyed, groups=(("Wolves", 4),))["Wolves"], race=False)
    page = login("RaceCoordinator")
    open_replay(page)
    expect(picker(page).locator("option[value=livestream]")).to_have_text("Livestream")

    choose_livestream(page)
    expect(waiting(page)).to_have_text(WAITING)
    expect(waiting(page)).to_be_visible()
    camera.start()
    expect(waiting(page)).to_be_hidden(timeout=20000)
    expect(stream_info(page)).to_have_text(f"{WIDTH}x{HEIGHT}")
    shows_live(page)
    page.evaluate("window.__loaded_once = true")

    camera.stop()
    expect(waiting(page)).to_be_visible(timeout=STOPPED_MS)
    expect(waiting(page)).to_have_text(WAITING)
    camera.start()
    expect(waiting(page)).to_be_hidden(timeout=20000)
    shows_live(page)
    # one read: a reload would have cleared it
    assert page.evaluate("window.__loaded_once") is True

    proceed(page)
    page.wait_for_timeout(2500)
    legacy_post(
        page, action="heat.select", roundid=str(wolves.pk), heat="1", now_racing="1"
    )
    timer(page, "HELLO")
    timer(page, "IDENTIFIED", lane_count="4", timer="Test", human="Test Timer")
    timer(page, "STARTED")
    page.wait_for_timeout(1000)
    timer(page, "FINISHED", lane1="2.1", lane2="2.2", lane3="2.3", lane4="2.4")
    expect(replay_state(page)).to_have_attribute(
        "data-replay-state", "playing", timeout=10000
    )
    # one read: the clip's frames are set in the task that drew `playing`
    clip = page.evaluate(
        "({root: g_last_clip.root, first: g_last_clip.first,"
        " last: g_last_clip.last, choice: g_choice.deviceId})"
    )
    assert clip["root"] == "Wolves_Round1_Heat01"
    assert clip["choice"] == "livestream"
    # The clip runs from the pre-roll before RACE_STARTS to the post-roll
    # after the finish, which came later still: longer than the two rolls.
    assert clip["last"] - clip["first"] > 2 * roll_ms, clip


def test_a_publish_to_another_path_than_the_keys_is_refused(keyed, media):
    """Acceptance: the media service asks the server and refuses a publish
    to any path but `live/<key>`; the key's path takes one."""
    refused = subprocess.run(
        ffmpeg(media.url("wrong"), seconds=1), capture_output=True, timeout=60
    )
    assert refused.returncode != 0, refused.stderr
    taken = subprocess.run(
        ffmpeg(media.url(KEY), seconds=3), capture_output=True, timeout=60
    )
    assert taken.returncode == 0, taken.stderr
    log = media.log.read_text()
    refusals = [line for line in log.splitlines() if "failed to authenticate" in line]
    assert refusals, log
    assert all(r.endswith("server replied with code 401") for r in refusals), log
    assert f"[path live/{KEY}] stream is available" in log, log
    assert SECRET not in log, log
    assert "[path live/wrong]" not in log, log


def test_the_keys_stream_is_not_played_over_rtmp(keyed, camera, media):
    """Anyone who knows the key may not play the stream over RTMP: the
    media service asks the server, which allows a read over WebRTC only."""
    camera.start()
    wait_for_log(media, f"[path live/{KEY}] stream is available")
    played = subprocess.run(
        [tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-i", media.url(KEY)]
        + ["-t", "1", "-f", "null", "-"],
        capture_output=True,
        timeout=60,
    )
    assert played.returncode != 0, played.stderr
    log = media.log.read_text()
    reads = [line for line in log.splitlines() if "failed to authenticate" in line]
    assert reads, log
    assert all(r.endswith("server replied with code 401") for r in reads), log


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_while_no_camera_publishes_the_page_asks_every_two_seconds(media, login, keyed):
    """The page asks again `RETRY_MS` after each answer with no stream, so
    in `WINDOW_MS` it sends at most `WINDOW_MS // RETRY_MS + 1` offers, and
    more than one shows it keeps asking."""
    page = login("RaceCoordinator")
    errors = []
    page.on("pageerror", lambda error: errors.append(error))
    open_replay(page)
    offers = []
    page.on(
        "request",
        lambda r: offers.append(r.method) if r.url.endswith("/livestream/whep") else 0,
    )
    choose_livestream(page)
    page.wait_for_timeout(WINDOW_MS)
    # one read: the offers counted over the window
    assert 1 < len(offers) <= WINDOW_MS // RETRY_MS + 1, offers
    assert set(offers) == {"POST"}
    expect(waiting(page)).to_be_visible()
    # Another choice between two offers closes a livestream with no
    # connection.
    picker(page).select_option("remote")
    expect(waiting(page)).to_have_text("Waiting for remote camera to connect...")
    assert errors == []


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_livestream_choice_is_remembered_while_its_key_is_set(camera, login, keyed):
    """Scope: the choice is remembered as the Remote Camera's is. With the
    key cleared the page lists no Livestream and opens its own camera.
    Choosing another source ends the WHEP session the offer opened, and
    the page sends no DELETE but a session's."""
    camera.start()
    page = login("RaceCoordinator")
    deletes = []
    page.on("request", lambda r: deletes.append(r.url) if r.method == "DELETE" else 0)
    open_replay(page)
    with page.expect_response(
        lambda r: r.url.endswith("/livestream/whep") and r.status == 201
    ) as offered:
        choose_livestream(page)
    shows_live(page)

    with page.expect_request(lambda r: r.method == "DELETE") as ended:
        picker(page).select_option("remote")
    assert ended.value.url.endswith(offered.value.headers["location"]), ended.value.url
    assert ended.value.response().status == 204
    # The Remote Camera's choice is remembered beside the livestream's.
    page.reload()
    expect(picker(page)).to_have_value("remote")
    picker(page).select_option("livestream")
    shows_live(page)

    page.reload()
    expect(picker(page)).to_have_value("livestream")
    shows_live(page)

    # The key is cleared with the replay page closed: an offer of its
    # livestream out then got 401 or 404, which the page logged (16 of 25
    # runs on Postgres under load at PR 737's c12695d6).
    page.goto("/settings/")
    RaceSettings.objects.filter(event=keyed).update(replay_livestream_key="")
    open_replay(page)
    expect(picker(page).locator("option[value=livestream]")).to_have_count(0)
    expect(picker(page)).not_to_have_value("livestream")
    expect(picker(page)).not_to_have_value("remote")
    assert all(re.search(r"/livestream/whep/[^/]+$", url) for url in deletes), deletes


def measured_row(page, size: tuple[int, int], least: int) -> dict[str, str]:
    """The camera test's row once the test has ended, its texts by field,
    for a stream of `size` with the Frame rate picker at 15 fps. It holds for
    that rate alone, whose 90 percent, 13.5, lies halfway between two shown
    rates, so the rounded figure tells whether the page's check passed.

    Its Result is what its own Recorded and Dropped figures give: every
    check passed, or one or both of the failures a loaded computer gives a
    page that is right (#854). A row with any other failure is refused, and
    so is one that names either failure where its figures do not show it, and
    one far worse than the rows #817's loaded runs gave: under half the
    picker's rate recorded, or half of the frames dropped.

    Delivered is at least `least` fps, and too low for a page that counts
    each frame twice. The page rounds the rate, so one it shows as `least`
    is up to half a frame lower, and twice that shows as `2 * least - 1`."""
    drawn = page.locator("#camera-test-results tbody tr")
    expect(drawn).to_have_count(1, timeout=30000)
    # one read: `draw_camera_results` puts a row in the table once every cell
    # is in it, and never writes to it again
    row = drawn.evaluate(
        """(tr) => Object.fromEntries([...tr.cells].map(
          (cell) => [cell.dataset.field, cell.textContent]
        ).concat([['data-result', tr.dataset.result]]))"""
    )
    # Joined, since pytest shortens a dict in a failure message.
    said = " | ".join(row.values())
    (width, height), rate = size, 15
    assert row["setting"] == f"{width} × {height}, {rate} fps", said
    delivered = re.fullmatch(rf"{width} × {height}, (\d+) fps", row["delivered"])
    assert delivered, said
    assert least <= int(delivered[1]) < 2 * least - 1, said
    recorded = re.fullmatch(r"(\d+) fps", row["ring_rate"])
    frames = re.fullmatch(r"(\d+) of (\d+) frames", row["dropped"])
    assert recorded and frames, said
    assert int(recorded[1]) >= rate / 2, said
    assert int(frames[1]) < int(frames[2]) / 2, said
    failures = []
    if int(recorded[1]) < 0.9 * rate:
        failures.append("This station recorded under 90 percent of the frame rate.")
    if int(frames[1]) >= 0.02 * int(frames[2]):
        failures.append("This station dropped 2 percent of the frames or more.")
    assert row["result"] == (" ".join(failures) or "Passed every check."), said
    assert row["data-result"] == ("fail" if failures else "pass"), said
    return row


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_camera_tests_row_may_fail_only_what_a_loaded_computer_fails(login, event):
    """#854: `measured_row` takes a row that fails the ring's rate, the
    dropped frames or both, and refuses one with a third failure, naming the
    row. The page draws each row from the measurement given here.

    The lowest rate the page passes, 13.5 fps, shows as 14, and counted twice
    as 27, which is refused. With `least` at 20 the lowest taken is 19.5,
    which shows as 20, and counted twice as 39, which is refused."""
    page = login("RaceCoordinator")
    open_replay(page)
    rate = 15

    def row(least=14, picker=rate, **changes):
        link = {"bitrate": 1e6, "round_trip_ms": 1, "frames_dropped": 0}
        link |= {"frames_decoded": 100, "packets_lost": 0, "packets_received": 1000}
        link |= {key: changes.pop(key) for key in link.keys() & changes.keys()}
        # one read: the page draws the row in this call
        page.evaluate(
            """([setting, measurement]) => draw_camera_results(
              recommend([{setting, measurement}]).rows, true)""",
            [
                {"width": WIDTH, "height": HEIGHT, "frameRate": picker},
                {"width": WIDTH, "height": HEIGHT, "frame_rate": rate}
                | {"frame_rate_measured": True, "settle_waited": False}
                | {"ring_rate": rate, "ring_rate_measured": True, "ring_bytes": 0}
                | {"link": link, "camera": None}
                | changes,
            ],
        )
        return measured_row(page, (WIDTH, HEIGHT), least)

    slow = "This station recorded under 90 percent of the frame rate."
    dropped = "This station dropped 2 percent of the frames or more."
    both = {"ring_rate": 13.4, "frames_dropped": 2}
    passed = "Passed every check."
    size = f"{WIDTH} × {HEIGHT}"
    for changes, shown, result in [
        ({}, 15, passed),
        ({"ring_rate": 13.5, "frames_dropped": 1}, 15, passed),
        ({"ring_rate": 13.4}, 15, slow),
        ({"ring_rate": 7.5}, 15, slow),
        ({"frames_dropped": 2}, 15, dropped),
        ({"frames_dropped": 49}, 15, dropped),
        (both, 15, f"{slow} {dropped}"),
        ({"frame_rate": 13.5}, 14, passed),
        ({"frame_rate": 26.4}, 26, passed),
        ({"least": 20, "frame_rate": 19.5}, 20, passed),
        ({"least": 20, "frame_rate": 38.4}, 38, passed),
    ]:
        taken = row(**changes)
        assert taken["delivered"] == f"{size}, {shown} fps"
        assert taken["result"] == result

    for changes, named in [
        (both | {"packets_lost": 10}, "The link lost 1 percent of its packets"),
        (
            both | {"frame_rate": 13.6, "width": 320},
            "The camera sent a different size.",
        ),
        (both | {"frame_rate": 13.4}, "The camera sent under 90 percent"),
        ({"packets_lost": 10}, "The link lost 1 percent of its packets"),
        ({"ring_rate_measured": False}, "15 fps (not measured)"),
        ({"link": None}, "| – |"),
        ({"picker": 14}, f"{size}, 14 fps"),
        ({"ring_rate": 0}, "| 0 fps |"),
        ({"ring_rate": 7.4}, "| 7 fps |"),
        ({"frames_dropped": 60, "frames_decoded": 60}, "60 of 60 frames"),
        ({"frames_dropped": 100, "frames_decoded": 2}, "100 of 2 frames"),
        ({"frames_dropped": 50}, "50 of 100 frames"),
        ({"frame_rate": 2 * 13.5}, f"{size}, 27 fps"),
        ({"least": 20, "frame_rate": 19.4}, f"{size}, 19 fps"),
        ({"least": 20, "frame_rate": 2 * 19.5}, f"{size}, 39 fps"),
    ]:
        with pytest.raises(AssertionError) as refused:
            row(**changes)
        assert named in str(refused.value)


@pytest.mark.chromium_only(reason=WEBKIT_WEBRTC_SIZE)
@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_camera_test_measures_the_livestream_and_offers_no_ladder(
    camera, login, keyed
):
    """Scope: the camera test measures the livestream's frame rate as it
    measures the Remote Camera's, with the link's figures, and offers no
    ladder, since the camera's app sets the size and frame rate. The
    stream passes every check (#742), but for the two a loaded computer
    fails (`measured_row`, #854). It comes at 15 fps, the Frame rate
    picker's lowest, as #742's Risks allows for a loaded machine, so the
    least rate that passes the page's check shows as 14 fps."""
    rate = 15
    camera.start(rate=rate)
    page = login("RaceCoordinator")
    open_replay(page)
    choose_livestream(page)
    page.get_by_label("Frame rate").select_option(str(rate))
    shows_live(page)
    expect(page.locator("#camera-test-ladder")).to_be_disabled()

    page.locator("#camera-test-one").click()
    row = measured_row(page, (WIDTH, HEIGHT), least=14)
    assert row["bitrate"].endswith("Mbps"), row["bitrate"]
    expect(page.locator("#camera-test-livestream-note")).to_be_visible()
    expect(page.locator("#camera-test-remote-note")).to_be_hidden()


@pytest.mark.chromium_only(reason=WEBKIT_WEBRTC_SIZE)
@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_camera_test_takes_the_livestreams_size_not_the_pickers(
    camera, login, keyed
):
    """Acceptance (#742): a livestream at another size than the Resolution
    picker's passes the camera test, but for the two checks a loaded
    computer fails (`measured_row`, #854), and the row's Setting names the
    size the stream delivers, for a test started before the stream's first
    frame and for one started while it plays. With Livestream picked the
    picker is disabled: until the first frame it shows the size it showed,
    and then the size the stream delivers alone. The Frame rate picker
    says 15 fps, its lowest, as #742's Risks allows for a loaded machine,
    and the camera sends 320 × 240 at 30 fps, faster than that, so frames
    to spare keep the ring over 90 percent of the picker's rate on a
    loaded runner, where a 1280 × 720 stream sent at 15 fps fell under
    (#750)."""
    (width, height), rate, sent = (320, 240), 15, FPS
    page = login("RaceCoordinator")
    open_replay(page)
    choose_livestream(page)
    page.get_by_label("Frame rate").select_option(str(rate))
    resolution = page.get_by_label("Resolution")
    expect(waiting(page)).to_be_visible()
    expect(resolution).to_be_disabled()
    expect(resolution).to_have_value(f"{WIDTH}x{HEIGHT}")

    test_one = page.locator("#camera-test-one")
    status = page.locator("#camera-test-status")
    test_one.click()
    camera.start(size=(width, height), rate=sent)
    # 20 fps or more, from `sent`: #750's probe saw 28 to 31 fps delivered
    # of 30 on a loaded runner, and 14 to 17 of 15.
    measured_row(page, (width, height), least=20)
    expect(resolution.locator("option")).to_have_text([f"{width} × {height}"])
    expect(resolution).to_have_value(f"{width}x{height}")
    expect(resolution).to_be_disabled()

    test_one.click()
    expect(status).to_have_text(f"Testing {width} × {height}, {rate} fps...")
    # The end of this test, so that the row read is not the first test's.
    passed = "This setting passed every check."
    failed = "This setting failed a check; the table says which."
    ended = re.compile(f"^({re.escape(passed)}|{re.escape(failed)})$")
    expect(status).to_have_text(ended, timeout=30000)
    row = measured_row(page, (width, height), least=20)
    expect(status).to_have_text(passed if row["data-result"] == "pass" else failed)

    picker(page).select_option("remote")
    expect(resolution).to_be_enabled()


def encode(path: Path, size: tuple[int, int], rate: int, seconds: float):
    """Encodes `seconds` of the test pattern at `size` to `path`, as
    `ffmpeg()` publishes it."""
    subprocess.run(
        [
            tool("ffmpeg"), "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"testsrc2=size={size[0]}x{size[1]}:rate={rate}",
            "-t", str(seconds),
            "-c:v", "libx264", "-profile:v", "high", "-preset", "ultrafast",
            "-bf", "0", "-g", str(rate), *FRAME_CAP, "-pix_fmt", "yuv420p",
            "-f", "mpegts",
            str(path),
        ],
        check=True,
        timeout=120,
    )  # fmt: skip


@pytest.mark.chromium_only(reason=WEBKIT_WEBRTC_SIZE)
@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_livestream_that_changes_size_mid_test_fails_its_size_check(
    media, login, keyed, tmp_path
):
    """#742's Out of scope: the test goes by the size it read when it
    started. One publish sends 1280 x 720 for `first_s`, then 960 x 540;
    the test, started before the publish with its window stretched to
    `window_ms`, measures from the first frame, so its Setting names
    1280 x 720 and it fails "The camera sent a different size.", the
    window's last frames being 960 x 540.

    Slack: the first frame must come within `first_s` of the publish,
    which the stream info line showing 1280x720 asserts, and the window,
    which starts at that frame, must outlast `first_s`, which `window_ms`
    does whenever the first frame comes in time."""
    rate, first_s, window_ms = 15, 8, 15000
    first, second = tmp_path / "first.ts", tmp_path / "second.ts"
    encode(first, (1280, 720), rate, first_s)
    encode(second, (960, 540), rate, 30)
    page = login("RaceCoordinator")
    open_replay(page)
    choose_livestream(page)
    page.get_by_label("Frame rate").select_option(str(rate))
    page.evaluate(f"CAMERA_TEST_MS = {window_ms}")
    page.locator("#camera-test-one").click()
    publish = subprocess.Popen(
        [tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-re"]
        + ["-i", f"concat:{first}|{second}", "-c", "copy", "-f", "flv"]
        + [media.url(KEY)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        expect(stream_info(page)).to_have_text("1280x720", timeout=first_s * 1000)
        row = page.locator("#camera-test-results tbody tr")
        expect(row).to_have_attribute(
            "data-result", "fail", timeout=first_s * 1000 + window_ms + 20000
        )
        expect(row.locator("[data-field=setting]")).to_have_text(
            f"1280 × 720, {rate} fps"
        )
        expect(row.locator("[data-field=delivered]")).to_have_text(
            re.compile(r"^960 × 540, ")
        )
        expect(row.locator("[data-field=result]")).to_contain_text(
            "The camera sent a different size."
        )
    finally:
        publish.terminate()
        publish.wait(10)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_camera_test_that_gets_no_livestream_names_the_pickers_size(
    media, login, keyed
):
    """A livestream that sends no frame has no size to name: the camera test
    names the Resolution picker's size, as before #742, and the setting
    fails its size check, which a size of 0 × 0 would pass.

    Slack: the page's wait for a first frame is cut to 1 s, and the test
    waits 30 s for the row, as the camera tests beside it wait for theirs,
    which leaves 29 s."""
    rate = 15
    page = login("RaceCoordinator")
    open_replay(page)
    choose_livestream(page)
    page.get_by_label("Frame rate").select_option(str(rate))
    page.evaluate("CAMERA_FIRST_FRAME_MS = 1000")
    page.locator("#camera-test-one").click()
    row = page.locator("#camera-test-results tbody tr")
    expect(row).to_have_attribute("data-result", "fail", timeout=30000)
    expect(row.locator("[data-field=setting]")).to_have_text(
        f"{WIDTH} × {HEIGHT}, {rate} fps"
    )
    expect(row.locator("[data-field=delivered]")).to_have_text("0 × 0, 0 fps")
    expect(row.locator("[data-field=result]")).to_contain_text(
        "The camera sent a different size."
    )


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_a_stream_with_b_frames_comes_back_to_the_waiting_text(
    camera, login, keyed, media
):
    """docs/install-docker.md: the media service closes the session at the
    stream's first B-frame, which WebRTC cannot carry, and the page shows
    the waiting text again within `STOPPED_MS`, as for a stream that
    stopped."""
    camera.start(bframes=3)
    wait_for_log(media, f"[path live/{KEY}] stream is available")
    page = login("RaceCoordinator")
    open_replay(page)
    choose_livestream(page)
    closed = "WebRTC doesn't support H264 streams with B-frames"
    wait_for_log(media, closed, timeout_s=STOPPED_MS / 1000, page=page)
    expect(waiting(page)).to_have_text(WAITING, timeout=STOPPED_MS)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_an_answer_that_comes_after_another_choice_ends_its_session(
    camera, login, keyed, media
):
    """An answer that arrives once the operator chose another camera opens
    nothing: the page ends the session the answer gave."""
    camera.start()
    wait_for_log(media, f"[path live/{KEY}] stream is available")
    page = login("RaceCoordinator")
    open_replay(page)
    held = []
    page.route("**/livestream/whep", lambda route: held.append(route))
    picker(page).select_option("livestream")
    deadline = time.monotonic() + 10
    while not held:
        assert time.monotonic() < deadline
        page.wait_for_timeout(50)
    picker(page).select_option("remote")

    with page.expect_request(lambda r: r.method == "DELETE") as ended:
        answer = held[0].fetch()
        held[0].fulfill(response=answer)
    assert answer.status == 201
    assert ended.value.url.endswith(answer.headers["location"]), ended.value.url
    assert ended.value.response().status == 204
    expect(waiting(page)).to_have_text("Waiting for remote camera to connect...")


def live_replay_page(login, keyed, camera, before_choice="() => {}", **fields):
    """The replay page with the camera's livestream live and `fields` set,
    which runs `before_choice` before the livestream is chosen."""
    fast_replays(keyed, **fields)
    camera.start()
    page = login("RaceCoordinator")
    open_replay(page)
    page.evaluate(before_choice)
    choose_livestream(page)
    shows_live(page)
    return page


@pytest.mark.chromium_only(reason=WEBKIT_WEBRTC_SIZE)
@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize("delay_ms", [0, 2000], ids=["no-delay", "delay"])
def test_a_livestream_heat_replays_its_window_the_delay_later(
    camera, login, keyed, delay_ms
):
    """Acceptance (#744): with `replay-livestream-delay` at 2 s, a heat
    raced through the timer's STARTED and FINISHED replays from the
    pre-roll before RACE_STARTS plus 2 s to the post-roll after the finish
    plus 2 s, each 2 s later than with the delay at 0, and recording stops
    the post-roll plus 2 s after the finish.

    Slack: the window's ends are sums of the clip's own times, so they are
    asserted exactly. Recording stops at the page's timer, which can fire up
    to `TIMER_EARLY_MS` (1 ms) early, and the bound gives it `slack_ms`
    (1000 ms) late, as test_replay.py's
    `test_race_starts_times_out_and_the_late_replay_is_ignored` gives its
    timer."""
    pre_roll_ms, post_roll_ms, slack_ms = 1000, 1000, 1000
    page = live_replay_page(
        login,
        keyed,
        camera,
        replay_pre_roll_ms=pre_roll_ms,
        replay_post_roll_ms=post_roll_ms,
        replay_max_clip_ms=12000,
        replay_livestream_delay_ms=delay_ms,
    )
    wolves = scheduled(race_setup(keyed, groups=(("Wolves", 4),))["Wolves"], race=False)
    proceed(page)
    # More than the pre-roll in the ring before RACE_STARTS.
    page.wait_for_timeout(2500)
    legacy_post(
        page, action="heat.select", roundid=str(wolves.pk), heat="1", now_racing="1"
    )
    timer(page, "HELLO")
    timer(page, "IDENTIFIED", lane_count="4", timer="Test", human="Test Timer")
    timer(page, "STARTED")
    page.wait_for_timeout(1000)
    timer(page, "FINISHED", lane1="2.1", lane2="2.2", lane3="2.3", lane4="2.4")
    page.wait_for_function(
        "g_last_clip !== null && g_last_clip.frames !== undefined", timeout=15000
    )
    # one read: the clip's window is set at the finish, and its stop before
    # its frames, which the wait above saw
    clip = page.evaluate(
        "({race_start: g_last_clip.race_start, finish: g_last_clip.finish,"
        " start: g_last_clip.start, end: g_last_clip.end,"
        " stopped_at: g_last_clip.stopped_at, frames: g_last_clip.frames})"
    )
    assert clip["race_start"] is not None, clip
    assert clip["start"] == clip["race_start"] - pre_roll_ms + delay_ms, clip
    assert clip["end"] == clip["finish"] + post_roll_ms + delay_ms, clip
    stopped = clip["stopped_at"] - clip["finish"]
    assert (
        post_roll_ms + delay_ms - TIMER_EARLY_MS
        <= stopped
        < post_roll_ms + delay_ms + slack_ms
    )
    assert clip["frames"] > 0, clip


@pytest.mark.chromium_only(reason=WEBKIT_WEBRTC_SIZE)
@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize(
    "before_choice",
    [
        "() => {}",
        """() => {
          const end = g_recorder.end_stream;
          g_recorder.end_stream = () =>
            end().then(() => new Promise((r) => setTimeout(r, 3000)));
        }""",
    ],
    ids=["prompt-close", "slow-close"],
)
def test_a_livestream_replay_with_no_race_starts_moves_the_delay_later(
    camera, login, keyed, before_choice
):
    """Scope (#744): the whole window moves, so a REPLAY with no
    RACE_STARTS, which plays from the command's `skipback` before the
    finish (D18), runs from 3 s before the finish plus 2 s to the post-roll
    after it plus 2 s.

    The command comes as soon as `shows_live` returns. In `slow-close` the
    ring of the camera the page opened first, of the livestream's size too,
    takes 3000 ms longer to end, so the preview keeps that camera
    (close_camera) while the page has no ring: `shows_live` waits past it,
    where before #780 it took that camera for the livestream and the REPLAY
    made no clip, CI's failure. `prompt-close` runs a script that does
    nothing."""
    delay_ms = 2000
    page = live_replay_page(
        login,
        keyed,
        camera,
        before_choice=before_choice,
        replay_post_roll_ms=1000,
        replay_max_clip_ms=12000,
        replay_livestream_delay_ms=delay_ms,
    )
    # one read: the window is set in the call that handles the command
    clip = page.evaluate(
        "() => { handle_replay_message('REPLAY 3000 1 100');"
        " return {race_start: g_last_clip.race_start, finish: g_last_clip.finish,"
        " start: g_last_clip.start, end: g_last_clip.end}; }"
    )
    assert clip["race_start"] is None, clip
    assert clip["start"] == clip["finish"] - 3000 + delay_ms, clip
    assert clip["end"] == clip["finish"] + 1000 + delay_ms, clip


@pytest.mark.chromium_only(reason=WEBKIT_WEBRTC_SIZE)
@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
def test_the_race_starts_timeout_from_a_livestream_waits_the_delay_too(
    camera, login, keyed
):
    """Scope (#744): from the livestream, the replay RACE_STARTS sets when
    no finish comes waits `LONGEST_HEAT_MS` plus the post-roll plus the
    delay, and the longest clip still cuts the window's start from its
    end, the post-roll plus the delay after that replay.

    `LONGEST_HEAT_MS` is cut to 2000 ms, so the replay comes
    `2000 + 500 + 2000 = 4500 ms` after the RACE_STARTS call. Slack: the
    page's timer can fire up to `TIMER_EARLY_MS` (1 ms) early, and the bound
    gives it `slack_ms` (1000 ms) late, as test_replay.py's
    `test_race_starts_times_out_and_the_late_replay_is_ignored` gives its
    own. The 3000 ms longest clip cuts the start,
    which without the cut would be the 2000 ms pre-roll before RACE_STARTS
    plus the delay."""
    delay_ms, slack_ms = 2000, 1000
    page = live_replay_page(
        login,
        keyed,
        camera,
        replay_pre_roll_ms=2000,
        replay_post_roll_ms=500,
        replay_max_clip_ms=3000,
        replay_livestream_delay_ms=delay_ms,
    )
    # one read: the time taken just before the RACE_STARTS call, in the call
    # that makes it
    before = page.evaluate(
        "() => { LONGEST_HEAT_MS = 2000;"
        " handle_replay_message('START Wolves_Round1_Heat02');"
        " const before = performance.now();"
        " handle_replay_message('RACE_STARTS 3000 1 100');"
        " return before; }"
    )
    page.wait_for_function("g_last_clip !== null", timeout=15000)
    # one read: the window is set once, as the timeout's replay starts
    clip = page.evaluate(
        "({root: g_last_clip.root, race_start: g_last_clip.race_start,"
        " finish: g_last_clip.finish, start: g_last_clip.start,"
        " end: g_last_clip.end})"
    )
    assert clip["root"] == "Wolves_Round1_Heat02"
    waited = clip["finish"] - before
    assert (
        2000 + 500 + delay_ms - TIMER_EARLY_MS
        <= waited
        < 2000 + 500 + delay_ms + slack_ms
    )
    assert clip["end"] == clip["finish"] + 500 + delay_ms, clip
    assert clip["start"] == clip["end"] - 3000, clip
    assert clip["start"] > clip["race_start"] - 2000 + delay_ms, clip
