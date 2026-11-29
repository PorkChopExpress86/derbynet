"""The verify skill's Playwright driver, `.claude/skills/verify/bin/drive.py`
(#552), run as bin/drive runs it in the dev image: a script logs in to a live
server and shoots a page at the browser tests' two sizes, and a console or
page error fails the run and is printed, after a crash too. With --kiosk
(#554) it runs once, in a window that fills a 1920x1080 screen."""

import json
import os
import struct
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ui.tests.browser.conftest import SIZES

ROOT = Path(__file__).resolve().parents[4]
DRIVER = ROOT / ".claude" / "skills" / "verify" / "bin" / "drive.py"


def drive(tmp_path, base, body, *options, env=None):
    script = tmp_path / "script.py"
    script.write_text(body)
    evidence = tmp_path / "evidence"
    result = subprocess.run(
        [
            sys.executable,
            str(DRIVER),
            "--base",
            base,
            "--evidence",
            str(evidence),
            "--head",
            "abc123",
            *options,
            str(script),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        env=env,
    )
    return result, evidence


def png_size(path):
    width, height = struct.unpack(">II", path.read_bytes()[16:24])
    return width, height


def test_a_script_logs_in_and_shoots_at_both_sizes(tmp_path, live_server, event):
    result, evidence = drive(
        tmp_path,
        live_server.url,
        "from drive import log_in\n"
        "def drive(page, shot):\n"
        "    log_in(page, 'RaceCoordinator')\n"
        "    page.evaluate(\"console.log('fine'); console.warn('careful')\")\n"
        "    shot('home')\n"
        "    print('seen', page.evaluate('JSON.stringify([innerWidth, innerHeight,"
        " navigator.maxTouchPoints > 0, devicePixelRatio])'))\n",
    )

    # A console log or warning is no error.
    assert result.returncode == 0, result.stdout + result.stderr
    # The phone's device scale factor is 2.
    assert png_size(evidence / "home-desktop.png") == (1280, 800)
    assert png_size(evidence / "home-phone.png") == (780, 1688)
    # Each pass opens at one of the browser tests' sizes, touch included.
    seen = [
        json.loads(line.split(" ", 1)[1])
        for line in result.stdout.splitlines()
        if line.startswith("seen ")
    ]
    wanted = [
        [
            o["viewport"]["width"],
            o["viewport"]["height"],
            o.get("has_touch", False),
            o.get("device_scale_factor", 1),
        ]
        for o in SIZES.values()
    ]
    assert seen == wanted
    log = (evidence / "drive.log").read_text().splitlines()
    assert log[0] == "HEAD abc123"
    # The script's `from drive import log_in` runs no second pass.
    assert [line for line in log if line.startswith("HEAD ")] == ["HEAD abc123"]
    assert log[-1] == "drive: ok, 0 errors"
    assert any(line.startswith("desktop shot ") and line.endswith("/") for line in log)
    # Each print ended its line, and the log holds no blank one.
    assert "" not in log


def test_a_console_or_page_error_fails_the_run_and_is_printed(tmp_path):
    result, _ = drive(
        tmp_path,
        "http://127.0.0.1:9",
        "def drive(page, shot):\n"
        "    page.set_content(\"<script>console.error('boom');"
        " setTimeout(() => { throw new Error('bang'); });</script>\")\n"
        "    page.wait_for_timeout(200)\n",
    )

    assert result.returncode == 1
    for size in SIZES:
        assert f"ERROR {size} console: boom" in result.stdout
        assert f"ERROR {size} pageerror: bang" in result.stdout
    assert result.stdout.splitlines()[-1] == "drive: FAIL, 4 errors"


def test_a_script_that_raises_fails_and_still_prints_what_was_caught(tmp_path):
    result, _ = drive(
        tmp_path,
        "http://127.0.0.1:9",
        "def drive(page, shot):\n"
        "    page.set_content(\"<script>console.error('boom')</script>\")\n"
        "    raise RuntimeError('the script broke')\n",
    )

    assert result.returncode == 1
    assert "ERROR desktop console: boom" in result.stdout
    assert "RuntimeError: the script broke" in result.stdout
    assert result.stdout.splitlines()[-1] == "drive: FAIL, 4 errors"


def test_kiosk_runs_once_in_a_window_that_fills_the_screen(
    tmp_path, live_server, event
):
    result, evidence = drive(
        tmp_path,
        live_server.url,
        "def drive(page, shot):\n"
        "    page.set_content('<h1>first frame</h1>')\n"
        "    shot('first')\n"
        "    page.goto('/kiosk.php?address=driver-test')\n"
        "    shot('kiosk')\n"
        "    print('seen', page.evaluate('JSON.stringify([innerWidth, innerHeight,"
        ' screen.width, screen.height, matchMedia("(display-mode: fullscreen)")'
        ".matches])'))\n"
        "    print('last words', end='')\n",
        "--kiosk",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    log = (evidence / "drive.log").read_text().splitlines()
    # What the script prints is in the log.
    seen = [
        json.loads(line.split(" ", 1)[1]) for line in log if line.startswith("seen ")
    ]
    assert seen == [[1920, 1080, 1920, 1080, True]]
    # A last print with no newline is logged too, and nothing else is.
    assert log[-2] == "last words"
    assert "" not in log
    assert [line for line in log if line.endswith(": 1920x1080")] == [
        "kiosk: 1920x1080"
    ]
    assert png_size(evidence / "kiosk-kiosk.png") == (1920, 1080)
    # A shot at once, as Chromium falls back from a GPU process Xvfb can't
    # start to SwiftShader, failed on CI's runner (#554).
    assert sorted(p.name for p in evidence.glob("*.png")) == [
        "first-kiosk.png",
        "kiosk-kiosk.png",
    ]
    assert log[-1] == "drive: ok, 0 errors"


def stand_in(tmp_path, name, body):
    """The environment of a run that finds `name` as a script of `body`."""
    folder = tmp_path / "bin"
    folder.mkdir(exist_ok=True)
    script = folder / name
    script.write_text(f"#! /bin/sh\n{body}\n")
    script.chmod(0o755)
    return {**os.environ, "PATH": f"{folder}:{os.environ['PATH']}"}


NOTHING = "def drive(page, shot):\n    pass\n"


@pytest.mark.parametrize(
    "name, body, message, under",
    [
        (
            "Xvfb",
            "echo no screen here >&2; exit 1",
            "Xvfb exited 1 with no display: no screen here",
            5,
        ),
        (
            "openbox",
            "echo openbox broke >&2; exit 3",
            "openbox exited 3: openbox broke",
            5,
        ),
        ("openbox", "exec sleep 60", "openbox took no screen in 10 s", 20),
    ],
    ids=["no-display", "wm-exits", "wm-never-ready"],
)
def test_kiosk_says_why_its_screen_did_not_start(tmp_path, name, body, message, under):
    """--kiosk fails, naming the cause with what it wrote to stderr, when
    Xvfb gives no display or openbox exits or never takes the screen; an
    exit fails at once, not after openbox's 10 s (drive.py `WM_WAIT`)."""
    env = stand_in(tmp_path, name, body)
    started = time.monotonic()
    result, _ = drive(tmp_path, "http://127.0.0.1:9", NOTHING, "--kiosk", env=env)

    assert result.returncode == 1
    assert message in result.stdout
    assert time.monotonic() - started < under
