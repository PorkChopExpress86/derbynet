---
name: verify
description: Drive DerbyNet's web UI, PHP or the Django port, in a real browser to prove a change works, as a race crew would. Use after changing a page, an action.php handler, or a kiosk, before reporting UI work as done, and to serve the Django port to a real phone or tablet over Tailscale.
---

# Verify DerbyNet

DerbyNet is a pinewood derby race manager served over HTTP: manager pages (setup, check-in, race dashboard, standings) and kiosk pages for TVs. Today the server is PHP (`website/`). The Django port under `server/` must pass the same journeys.

Drive a Django run with `bin/drive`, a scripted Playwright driver that runs in the dev image ([Drive](#drive)); the host needs only `docker`, `bash`, `git` and `gh` (D146). The Playwright MCP browser tools (`mcp__plugin_playwright_playwright__browser_*`) are optional, and drive the same server at its published port. Seed preconditions with the legacy API; drive the feature under test through the browser.

## Launch

`VERIFY_SERVER` picks the server: `php` (the default) or `django`. Verify a page or endpoint of the Django port with `VERIFY_SERVER=django`, the PHP behavior it copies with `php`. Pass the same variables to every helper of a run.

PHP runs from a regular clone (not a git worktree). Each run gets its own container, volume, and port:

```bash
VERIFY_RUN=v1 VERIFY_PORT=8090 .claude/skills/verify/bin/launch   # prints "ready http://127.0.0.1:8090"
VERIFY_RUN=v1 VERIFY_PORT=8090 .claude/skills/verify/bin/seed     # baseline below
```

`launch` builds the PHP image from this checkout with `testing/docker/run-suite.sh` (minutes the first time, seconds after) and refuses a name or port already in use. A fresh instance redirects every page to `setup.php` until `seed` creates the event.

`VERIFY_SERVER=django` runs `server/` from this checkout, a worktree too, in a container of the dev image (`server/tools/dev.sh --detach`, #552). The container is `verify-<VERIFY_RUN>-server` on the network `verify-<VERIFY_RUN>-net`, and its cache, with the venv in it, is the volume `verify-<VERIFY_RUN>-dev-cache`, which a first launch syncs in about 15 s. Its runserver listens on port 8000 of every address of the container, so the run's network reaches it at `http://verify-<VERIFY_RUN>-server:8000/`, and Docker publishes it on `127.0.0.1:$VERIFY_PORT` of the host for the Playwright MCP and `bin/phone`. `launch` refuses a port another container publishes, naming it, and docker refuses one another program listens on. `VERIFY_PORT=0` lets Docker pick a free port: `launch` prints it, and every helper reads it back with `docker port`. `VERIFY_RUN` takes lower-case letters, digits and `-`, since the server's name is a Host header. Its database and settings live in `server/var/verify-<VERIFY_RUN>/`, and its log in the evidence folder as `server.log`. It runs with DEBUG off, as on race day, so `runserver --insecure` serves the static files. `seed` runs in the dev image on the run's network, so its cookie jar names the server by that name, and `/login.php` redirects to the Django login page.

The Django server keeps the code and templates it started with. After each edit under `server/`, run `VERIFY_RUN=v1 VERIFY_PORT=8090 VERIFY_SERVER=django .claude/skills/verify/bin/restart` before driving again; the database, seed included, stays. A restart keeps the host port too: `restart` stops runserver inside the running container and the container's loop (`bin/serve`) starts it again, while a `docker restart` would publish a Docker-picked port under a new number and leave `bin/phone`'s proxy pointing at nothing.

Baseline after `seed`: event `Verify`, 4 lanes, racers `Ava`..`Hal Verify` in dens `Lions` (cars 101-104) and `Tigers` (201-204), all checked in. Role passwords: RaceCoordinator `doyourbest`, RaceCrew `murphy`, Photo `flashbulb`.

`seed --intermission` then races Lions Round 1 through a two-step playlist whose final waits, so the Django run opens a heat intermission; PHP has none and races the same round ([features/timer.md](features/timer.md)).

Never drive `derbynet-local` on port 8080: that is the owner's own instance.

## Real phone

Ticket evidence comes from Chromium's phone mode at 390x844, and no ticket waits on a real device. The browser tests also run under Playwright's WebKit with `--browser webkit` (`server/README.md`, #553, D147); the owner's iPhone check runs once, in #299 (D88). When the owner checks a page on their own phone or tablet, serve a Django run on the tailnet with `bin/phone` after `launch` and `seed`:

```bash
VERIFY_RUN=v1 VERIFY_PORT=8090 VERIFY_SERVER=django VERIFY_SUDO="sudo -A" .claude/skills/verify/bin/phone   # prints "phone https://<host>.ts.net/"
```

It restarts the server trusting the tailnet origin, so logins and forms posted from the phone pass Django's CSRF check, and fails, before it serves anything, unless the login page and `static/ui/app.css` answer 200 on this computer. It then starts `tailscale serve` on port 443 (root, through `VERIFY_SUDO`) and checks that this run's server is what answers at that URL. Send the owner the URL it prints. `cleanup` turns the serve off: a path that another program serves beside this run's stays, and when another program has the port by then, `cleanup` says so and leaves it. Only a serve that takes this run's place between `cleanup`'s last read of the serves and its `off` is turned off with it.

`phone` starts beside the serves of other programs, and leaves them as they are. When one of them is on a port it needs, it names the port and what is served there, starts nothing, and exits 1. It reads the serves once more after `VERIFY_SUDO` has its password, just before it starts one; a serve that comes between that read and the start is replaced, so start no two runs of `phone` at once. When it stops while a serve of this run is on, it says so, with the `cleanup` command that turns it off. When something other than this run's server answers this computer at the URL, or nothing does, it leaves the serve on, prints `phone-unchecked https://<host>.ts.net/ (<why>; <what listens on the port>)` and exits 3. A web server of this computer on port 443 does that, and whether the phone reaches the serve is then unknown: send the owner that line, to open the address on the phone. The computer's tailnet name can stand in the line twice, since curl's reason can repeat it: put `<host>` for each before posting it.

For a page a browser shows only over plain HTTP on a name that is not localhost (the insecure-context camera and timer warnings, #569), add `VERIFY_PHONE_HTTP=1`. `phone` then also runs `tailscale serve --http=80`, trusts the `http://<host>.ts.net` origin beside the https one, checks it the same way, and prints a second line, `phone-http http://<host>.ts.net/` or `phone-http-unchecked http://<host>.ts.net/ (...)`. Without the variable `phone` starts nothing on port 80; running `phone` again with it adds port 80 to a serve the run already started, and `cleanup` turns off each port it started.

## Doctor

```bash
VERIFY_RUN=v1 VERIFY_PORT=8090 .claude/skills/verify/bin/doctor
```

Requires `doctor: ok`: the run's container is running and publishes port 8090, `index.php` answers, and it prints the checked-out commit. A port another container publishes fails, naming that container. For Django it asks the server inside its container and also checks that `static/ui/app.css` loads. Run it first whenever a page behaves unexpectedly.

## Drive

On Django, write a Python script that defines `drive(page, shot)`, inside the checkout (the evidence folder is git-ignored), and run it with `bin/drive`:

```python
# .claude/verify-evidence/v1/pages.py
import re
from playwright.sync_api import expect
from drive import log_in

def drive(page, shot):
    log_in(page, "RaceCoordinator")
    page.goto("/dashboard/")
    expect(page.locator("[data-intermission]")).to_contain_text("Up next: Lions, Round 2")
    shot("dashboard")
    page.context.clear_cookies()
    page.goto("/kiosk.php")
    expect(page).to_have_url(re.compile(r"address="))
    shot("kiosk")
```

```bash
VERIFY_RUN=v1 VERIFY_SERVER=django .claude/skills/verify/bin/drive .claude/verify-evidence/v1/pages.py
```

It runs the script in the dev image on the run's network, against `http://verify-v1-server:8000/`, twice: on a touch phone at 390x844 and on a desktop at 1280x800, the browser tests' sizes. Each pass gets a fresh context whose `base_url` is the server. `shot(name)` saves `<name>-phone.png` or `<name>-desktop.png` in the evidence folder, and `drive.log` there starts with the head commit and lists each shot. A console error or a page error fails the run, which prints what it caught after a crash too, and exits 1. The steps below are the same for the MCP tools, which reach the server at `http://127.0.0.1:$VERIFY_PORT/`.

1. Log in through the UI. On PHP: open `/login.php`, click the role button (`RaceCoordinator`), type the password in the textbox, press Enter; the page moves to `/index.php`. On Django, do what `log_in()` in `server/ui/tests/browser/conftest.py` does: open `/login/?all` (it lists every role, not only the interactive ones), click `button[data-role="RaceCoordinator"]`, fill the field labelled `Password`, press Enter, and wait for the URL to end in `/`.
2. Open the feature's page and use `browser_snapshot` refs for clicks. Stable handles are listed per feature in `features/`.
3. Accept the PHP `confirm()` and `alert()` dialogs with `browser_handle_dialog`.
4. Check phone layout with `browser_resize` to 390x844, desktop at 1280x800.
5. Headless background tabs are throttled: select a tab (`browser_tabs`) before acting in it, as with the fake timer beside the race dashboard.

`bin/drive --kiosk SCRIPT` runs the script once instead, as a kiosk laptop shows a kiosk (#554): headed Chromium started with the flags of `extras/scripts/kiosk.sh`, `--kiosk` among them, in a window that fills a 1920x1080 Xvfb screen managed by openbox. Its shots end in `-kiosk.png`. Under the window manager the `--kiosk` window fills the screen, and with none it stays at 945x1060; headless Chromium reports an 800x600 screen. What a script prints goes to `drive.log` too. `checks/kiosk_laptop.py` is #52's kiosk laptop check: the kiosk registers, follows a `scene.apply` within one 5 s poll, and reloads on `kiosk.reload`, with the window's size logged on each page:

```bash
VERIFY_RUN=v1 VERIFY_SERVER=django .claude/skills/verify/bin/drive --kiosk .claude/skills/verify/checks/kiosk_laptop.py
```

Read [features/README.md](features/README.md) and the matching feature file before driving.

## Evidence

Save proof under `.claude/verify-evidence/<VERIFY_RUN>/` (git-ignored, kept by cleanup):

- A screenshot after the action: `shot("<feature>-<step>")` in a `bin/drive` script, or `browser_take_screenshot` with `filename: .claude/verify-evidence/v1/<feature>-<step>.png`.
- A second, read-only view of the stored state: the legacy API, with the cookie jar `seed` logged in as RaceCoordinator. On Django the jar names the server by its network name, so ask from the dev image on the run's network: `server/tools/dev.sh --network verify-v1-net curl -sS -b .claude/verify-evidence/v1/cookies.txt -o .claude/verify-evidence/v1/racer-list-after.json 'http://verify-v1-server:8000/action.php?query=racer.list'`, run from the checkout's root. On PHP: `curl -s -b .claude/verify-evidence/v1/cookies.txt 'http://127.0.0.1:8090/action.php?query=racer.list' > .claude/verify-evidence/v1/racer-list-after.json`. Django answers most queries only after a login (D5).
- Console errors: `bin/drive` fails on any, and with the MCP tools `browser_console_messages` with `level: error`. Any error fails the proof.

Exercise the real user path; the API is for seeding and for the second view only.

## Cleanup

```bash
VERIFY_RUN=v1 VERIFY_PORT=8090 .claude/skills/verify/bin/cleanup
```

Removes the run's containers, network, volumes and images, and its Django database, and keeps `.claude/verify-evidence/v1/`. On Django every container, network and volume of the run carries the label `derbynet.verify.run=v1`, and cleanup removes by that label, so run `v1-2`'s objects, whose names also start `verify-v1-`, stay. It then checks that `docker ps -a`, `docker volume ls` and `docker network ls` list nothing with the label, and fails naming what is left. Close an MCP browser with `browser_close`.

## Changing the helpers

`server/tests/test_verify_helpers.py` runs each helper against a stand-in `docker` and `dev.sh`, and `server/ui/tests/browser/test_verify_driver.py` runs `drive.py`. Each `bin/` script fails out loud. Every `curl` runs with `-sS` or ends in `|| fail "..."`, which `server/tests/test_silent_curl.py` checks for a captured reply. Every loop has a bound. A success line prints only after a check of the end state it reports. #537's first seed raced on with no bound while a heat stayed current, and on PHP it printed `intermission: none` and exited 0 without checking that Round 1 ran (#537 retro).
