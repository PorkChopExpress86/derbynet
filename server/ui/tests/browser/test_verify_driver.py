"""The verify skill's Playwright driver, `.claude/skills/verify/bin/drive.py`
(#552), run as bin/drive runs it in the dev image: a script logs in to a live
server and shoots a page at the browser tests' two sizes, and a console or
page error fails the run and is printed, after a crash too. With --kiosk
(#554) it runs once, in a window that fills a 1920x1080 screen."""

import json
import struct
import subprocess
import sys
from pathlib import Path

from ui.tests.browser.conftest import SIZES

ROOT = Path(__file__).resolve().parents[4]
DRIVER = ROOT / ".claude" / "skills" / "verify" / "bin" / "drive.py"


def drive(tmp_path, base, body, *options):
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
        "    page.goto('/kiosk.php?address=driver-test')\n"
        "    shot('kiosk')\n"
        "    print('seen', page.evaluate('JSON.stringify([innerWidth, innerHeight,"
        ' screen.width, screen.height, matchMedia("(display-mode: fullscreen)")'
        ".matches])'))\n",
        "--kiosk",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    log = (evidence / "drive.log").read_text().splitlines()
    # What the script prints is in the log.
    seen = [
        json.loads(line.split(" ", 1)[1]) for line in log if line.startswith("seen ")
    ]
    assert seen == [[1920, 1080, 1920, 1080, True]]
    assert [line for line in log if line.endswith(": 1920x1080")] == [
        "kiosk: 1920x1080"
    ]
    assert png_size(evidence / "kiosk-kiosk.png") == (1920, 1080)
    assert sorted(p.name for p in evidence.glob("*.png")) == ["kiosk-kiosk.png"]
    assert log[-1] == "drive: ok, 0 errors"
