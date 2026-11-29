"""Runs a verify script in Chromium at the two sizes of the browser tests, a
desktop at 1280x800 and a touch phone at 390x844 (`SIZES` in
server/ui/tests/browser/conftest.py), and logs to the evidence folder's
drive.log (#552). bin/drive runs it in the dev image against the run's
server by its name on the run's network.

With --kiosk it runs once instead, as a kiosk laptop shows a kiosk (#554):
headed Chromium started with the flags `extras/scripts/kiosk.sh` gives it,
`--kiosk` among them, on a 1920x1080 Xvfb screen that openbox manages, as a
laptop's desktop would. With no window manager the `--kiosk` window does not
fill the screen. Its page is the browser's first window, with no viewport
set, so the window's size is the page's.

The script defines `drive(page, shot)`. `page` starts blank in a fresh
context at one size, with `base_url` the server, so `page.goto("/login/?all")`
works; `shot(name)` saves `<name>-<size>.png` in the evidence folder. A
script logs in with `from drive import log_in`, as the browser tests' own
`log_in()` does. What the script prints goes to drive.log too.

A console error or a page error fails the run, as in the browser tests: the
listeners go on before the script's first `goto`, and what they caught is
printed when the run ends, after a crash too. It exits 1 then, or when the
script raises at either size, and 0 otherwise.
"""

import argparse
import contextlib
import importlib.util
import os
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

from playwright.sync_api import sync_playwright

SERVER = Path(__file__).resolve().parents[4] / "server"
sys.path.insert(0, str(SERVER))
from accounts.defaults import DEFAULT_ROLES  # noqa: E402

SIZES = {
    "phone": {
        "viewport": {"width": 390, "height": 844},
        "has_touch": True,
        "is_mobile": True,
        "device_scale_factor": 2,
    },
    "desktop": {"viewport": {"width": 1280, "height": 800}},
}
PASSWORDS = {name: password for name, password, _, _ in DEFAULT_ROLES}
# Playwright's action and navigation timeout, in ms.
TIMEOUT = 15_000
# --kiosk: a kiosk laptop's screen, the 1920x1080 of #52's recordings box.
KIOSK_SCREEN = {"width": 1920, "height": 1080}
# The flags extras/scripts/kiosk.sh:108-113 starts Chromium with, less its
# last, `–incognito`, whose en dash makes it no flag.
KIOSK_ARGS = [
    "--noerrdialogs",
    "--no-default-browser-check",
    "--disable-session-crashed-bubble",
    "--disable-infobars",
    "--kiosk",
]
# Xvfb has no GPU. Without this Chromium starts a GPU process, which quits
# to fall back to SwiftShader, and a screenshot taken meanwhile fails with
# "Unable to capture screenshot" (CI's runner, #554). A kiosk laptop has a
# GPU; this draws the same page in software.
NO_GPU = ["--disable-gpu"]
# How long openbox gets to take the screen, and each of Xvfb and openbox
# to stop, in s.
WM_WAIT = 10
STOP_WAIT = 5


def log_in(page, role):
    """Log in through the login page: tap the role, type the password, press
    Enter, and wait for the URL to end in `/`."""
    page.goto("/login/?all")
    page.locator(f'button[data-role="{role}"]').click()
    password = page.get_by_label("Password")
    password.fill(PASSWORDS[role])
    password.press("Enter")
    page.wait_for_url(lambda url: url.endswith("/"))


@contextlib.contextmanager
def kiosk_display(folder):
    """Yields the environment of an Xvfb screen of KIOSK_SCREEN's size, once
    openbox manages it: openbox runs its --startup command when it has
    taken the screen. A failure to start either says why, with what it
    wrote to stderr."""
    read, write = os.pipe()
    screen = f"{KIOSK_SCREEN['width']}x{KIOSK_SCREEN['height']}x24"
    xvfb_log = folder / "xvfb.log"
    wm_log = folder / "openbox.log"
    with xvfb_log.open("w") as stderr:
        xvfb = subprocess.Popen(
            ["Xvfb", "-displayfd", str(write), "-screen", "0", screen]
            + ["-nolisten", "tcp"],
            pass_fds=(write,),
            stderr=stderr,
        )
    os.close(write)
    started = [xvfb]
    try:
        with os.fdopen(read) as displayfd:
            number = displayfd.readline().strip()
        if not number:
            raise RuntimeError(
                f"Xvfb exited {xvfb.wait()} with no display: {xvfb_log.read_text()}"
            )
        env = {**os.environ, "DISPLAY": f":{number}"}
        ready = folder / "openbox-ready"
        with wm_log.open("w") as stderr:
            wm = subprocess.Popen(
                ["openbox", "--startup", f"touch {ready}"],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=stderr,
            )
        started.append(wm)
        deadline = time.monotonic() + WM_WAIT
        while not ready.exists():
            if wm.poll() is not None:
                raise RuntimeError(
                    f"openbox exited {wm.returncode}: {wm_log.read_text()}"
                )
            if time.monotonic() > deadline:
                raise RuntimeError(f"openbox took no screen in {WM_WAIT} s")
            time.sleep(0.1)
        yield env
    finally:
        for process in reversed(started):
            process.terminate()
            try:
                process.wait(timeout=STOP_WAIT)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def load(script):
    spec = importlib.util.spec_from_file_location("verify_script", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", required=True)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--head", required=True)
    parser.add_argument("--kiosk", action="store_true")
    parser.add_argument("script", type=Path)
    args = parser.parse_args(argv)
    args.evidence.mkdir(parents=True, exist_ok=True)
    with open(args.evidence / "drive.log", "a") as log:
        stdout = sys.stdout

        def say(line):
            print(line, file=stdout, flush=True)
            log.write(line + "\n")
            log.flush()

        class Printed:
            """The script's prints, a line at a time, through say()."""

            def __init__(self):
                self.line = ""

            def write(self, text):
                self.line += text
                *lines, self.line = self.line.split("\n")
                for line in lines:
                    say(line)
                return len(text)

            def flush(self):
                pass

        say(f"HEAD {args.head}")
        say(f"drive {args.script} against {args.base}")
        errors = []
        try:
            module = load(args.script)
            with (
                sync_playwright() as playwright,
                tempfile.TemporaryDirectory() as folder,
                contextlib.ExitStack() as stack,
            ):
                if args.kiosk:
                    env = stack.enter_context(kiosk_display(Path(folder)))
                    passes = {"kiosk": {"viewport": KIOSK_SCREEN}}
                else:
                    browser = playwright.chromium.launch()
                    stack.callback(browser.close)
                    passes = SIZES
                for size, options in passes.items():
                    if args.kiosk:
                        context = playwright.chromium.launch_persistent_context(
                            Path(folder) / "profile",
                            headless=False,
                            args=KIOSK_ARGS + NO_GPU,
                            no_viewport=True,
                            base_url=args.base,
                            env=env,
                        )
                        page = context.pages[0]
                    else:
                        context = browser.new_context(**options, base_url=args.base)
                        page = context.new_page()
                    context.set_default_timeout(TIMEOUT)
                    page.on(
                        "pageerror",
                        lambda e, s=size: errors.append(f"{s} pageerror: {e}"),
                    )
                    page.on(
                        "console",
                        lambda m, s=size: (
                            m.type == "error"
                            and errors.append(f"{s} console: {m.text}")
                        ),
                    )

                    def shot(name, page=page, size=size):
                        path = args.evidence / f"{name}-{size}.png"
                        page.screenshot(path=path)
                        say(f"{size} shot {path} at {page.url}")

                    viewport = options["viewport"]
                    say(f"{size}: {viewport['width']}x{viewport['height']}")
                    printed = Printed()
                    try:
                        with contextlib.redirect_stdout(printed):
                            module.drive(page, shot)
                    except Exception:
                        errors.append(f"{size} raised:\n{traceback.format_exc()}")
                    finally:
                        if printed.line:
                            say(printed.line)
                        context.close()
        except Exception:
            errors.append(f"the run raised:\n{traceback.format_exc()}")
        finally:
            for error in errors:
                say(f"ERROR {error}")
            say(f"drive: {'FAIL' if errors else 'ok'}, {len(errors)} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
