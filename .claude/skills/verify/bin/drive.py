"""Runs a verify script in Chromium at the two sizes of the browser tests, a
desktop at 1280x800 and a touch phone at 390x844 (`SIZES` in
server/ui/tests/browser/conftest.py), and logs to the evidence folder's
drive.log (#552). bin/drive runs it in the dev image against the run's
server by its name on the run's network.

The script defines `drive(page, shot)`. `page` starts blank in a fresh
context at one size, with `base_url` the server, so `page.goto("/login/?all")`
works; `shot(name)` saves `<name>-<size>.png` in the evidence folder. A
script logs in with `from drive import log_in`, as the browser tests' own
`log_in()` does.

A console error or a page error fails the run, as in the browser tests: the
listeners go on before the script's first `goto`, and what they caught is
printed when the run ends, after a crash too. It exits 1 then, or when the
script raises at either size, and 0 otherwise.
"""

import argparse
import importlib.util
import sys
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
PASSWORDS = {name: password for name, password, _, _ in DEFAULT_ROLES if name}
# Playwright's action and navigation timeout, in ms.
TIMEOUT = 15_000


def log_in(page, role):
    """Log in through the login page: tap the role, type the password, press
    Enter, and wait for the URL to end in `/`."""
    page.goto("/login/?all")
    page.locator(f'button[data-role="{role}"]').click()
    password = page.get_by_label("Password")
    password.fill(PASSWORDS[role])
    password.press("Enter")
    page.wait_for_url(lambda url: url.endswith("/"))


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
    parser.add_argument("script", type=Path)
    args = parser.parse_args(argv)
    args.evidence.mkdir(parents=True, exist_ok=True)
    with open(args.evidence / "drive.log", "a") as log:

        def say(line):
            print(line, flush=True)
            log.write(line + "\n")
            log.flush()

        say(f"HEAD {args.head}")
        say(f"drive {args.script} against {args.base}")
        errors = []
        try:
            module = load(args.script)
            with sync_playwright() as playwright:
                # The run's server is http:// on a name, which Chromium
                # treats as insecure, and the camera pages need a secure one.
                browser = playwright.chromium.launch(
                    args=[f"--unsafely-treat-insecure-origin-as-secure={args.base}"]
                )
                for size, options in SIZES.items():
                    context = browser.new_context(**options, base_url=args.base)
                    context.set_default_timeout(TIMEOUT)
                    page = context.new_page()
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
                    try:
                        module.drive(page, shot)
                    except Exception:
                        errors.append(f"{size} raised:\n{traceback.format_exc()}")
                    finally:
                        context.close()
                browser.close()
        except Exception:
            errors.append(f"the run raised:\n{traceback.format_exc()}")
        finally:
            for error in errors:
                say(f"ERROR {error}")
            say(f"drive: {'FAIL' if errors else 'ok'}, {len(errors)} errors")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
