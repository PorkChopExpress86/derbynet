# #37: hardware checklist

For the owner, on the race-day desktop (D63) with a real track timer and a kiosk laptop. It covers #37's two hardware checks: a real timer on `derby-timer.jar` races three heats against Django, and a kiosk laptop's browser registers in `poll.kiosk.all`. The laptop also shows the 15 kiosk pages for #52's last box (D170), so one sitting does both. Paste the two blocks under Record into comments on #37 and #52, attach the timer's log to #37's, and open a ticket for each failure with its steps.

For the Docker image that a race runs, and for the browser timer (#58, #50), use [58-image-checklist.md](58-image-checklist.md) instead.

## Set up (on the desktop)

Run every block below in one terminal, in order: later blocks use the variables the first one sets, and `$tree` and `$dev`. In a new terminal, run the first block again. The values are examples. Choose a port nothing else listens on (`ss -ltn` lists those in use), because `launch` refuses one in use.

```bash
cd "$(git rev-parse --show-toplevel)"   # the top of a regular clone of master
export VERIFY_RUN=h1 VERIFY_PORT=8091 VERIFY_SERVER=django
export DERBYNET_TEST_PREFIX=hw1         # names run-suite.sh's image, hw1-harness; the verify helpers set their own
tree="$HOME/derbynet-timer"
.claude/skills/verify/bin/launch
.claude/skills/verify/bin/seed
```

`launch` prints `ready http://127.0.0.1:8091` (your `VERIFY_PORT`). `seed` makes the event `Verify` with 4 lanes and racers in Lions (cars 101-104) and Tigers (201-204), all checked in. Log in on the desktop's browser at `http://127.0.0.1:8091/` as RaceCoordinator (`doyourbest`).

Build `derby-timer.jar` in the harness image, as `testing/README.md` ("Race a round with derby-timer.jar") does:

```bash
testing/docker/run-suite.sh harness
mkdir -p "$tree"
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -v "$PWD:/derbynet:ro" -v "$tree:/tree" "$DERBYNET_TEST_PREFIX-harness" \
    bash testing/build-timer-without-website.sh /tree && mkdir -p "$tree/logs"
```

The jar is `$tree/timer/dist/lib/derby-timer.jar`. The build takes only an empty `$tree`: a second run prints `fatal: destination path '/tree' already exists and is not an empty directory.`, builds nothing and leaves the first jar there. To build again, first move the folder away with the logs in it, `mv "$tree" "$tree-$(date +%H%M%S)"`, then run the block again. The cleanup below leaves the moved folder for you to delete.

The kiosk laptop reaches the server over the tailnet, as #569's checklist serves the iPhone. The laptop must be on the tailnet. **This step is unproven:** it was checked by reading `bin/phone` and was not run for this checklist. `bin/phone` starts beside the serves of other programs and leaves them as they are, such as the two the desktop had on ports 8443 and 8444 on 2026-12-21. When one of them is on port 443 or 80, `bin/phone` names the port and what is served there, starts nothing, and exits 1. That serve belongs to another service, so ask before changing it. Run this once, and paste what it printed into the comment on #37:

```bash
VERIFY_PHONE_HTTP=1 .claude/skills/verify/bin/phone
```

It asks for `sudo` (its `VERIFY_SUDO` default) to start `tailscale serve`, and should print `phone https://<host>.ts.net/` and `phone-http http://<host>.ts.net/`. When it cannot check an address from the desktop, it prints `phone-unchecked https://<host>.ts.net/` or `phone-http-unchecked http://<host>.ts.net/` instead, with the reason and what listens on that port, and leaves the serve on. Open that address on the laptop, and post the line with what the laptop showed, with `<host>` in place of the computer's tailnet name, which the line can hold twice. On race day the laptop reaches the server through the desktop's reverse proxy on a domain instead (D63). This checklist does not set that route up.

Clean up afterwards: `.claude/skills/verify/bin/cleanup` in the same terminal, then `docker rmi "$DERBYNET_TEST_PREFIX-harness"`, `rm -f testing/{cookies,debug,output}.curl` (step 6 writes them), and `rm -rf "$tree"` once the log is attached.

## Steps

### Timer

1. **Connect the timer.** Plug the timer into the desktop. `ls /dev/serial/by-id/` shows it, and the name it links to (for example `/dev/ttyUSB0`) is the device below. Start the jar against the run's server, in the harness image on the run's network, and watch what it prints:

   ```bash
   dev=/dev/ttyUSB0
   docker run -d --rm --name "$DERBYNET_TEST_PREFIX-timer" --network "verify-$VERIFY_RUN-net" \
       --device "$dev" --group-add "$(stat -c %g "$dev")" \
       --user "$(id -u):$(id -g)" -e HOME=/tmp \
       -v "$tree:/tree:ro" -v "$tree/logs:/logs" "$DERBYNET_TEST_PREFIX-harness" \
       java -jar /tree/timer/dist/lib/derby-timer.jar -x -t -r -logdir /logs \
       "http://verify-$VERIFY_RUN-server:8000"
   docker logs -f "$DERBYNET_TEST_PREFIX-timer"   # Ctrl-C stops the watching, not the jar
   ```

   - It prints `Starting log file /logs/timer-<yyyyMMdd-HHmm>.log`. The log's name uses the container's clock, which is UTC. Once it finds the timer it prints `*** Identified as a(n) <timer>`, and `Successful login` shows it reached the server.
   - The Race Dashboard (`/dashboard/`) shows `Timer: CONNECTED`.
   - If no timer is identified, stop the jar with `docker stop "$DERBYNET_TEST_PREFIX-timer"`, then add `-n "$dev"` (the port to use) or `-d <timer>` (the timer type) before the URL.
2. **Race three heats.** On the Race Dashboard, click `Schedule` in the `Lions, Round 1` card, keep `1` in `Times each racer runs in each lane` and click `Schedule + Race`. Run cars down the track for three heats.
   - `http://127.0.0.1:8091/action.php?query=poll.coordinator` (your `VERIFY_PORT`), opened in the logged-in browser, shows `"heats_run": 3` for `Lions, Round 1` after the third heat.
   - The times match the timer's display.
3. **Keep the log.** Stop the jar with `docker stop "$DERBYNET_TEST_PREFIX-timer"`. The log is under `$tree/logs/`. Attach it to the comment on #37.

### Kiosk laptop

4. **Open the kiosk.** On the laptop, open `http://<host>.ts.net/kiosk.php?address=laptop-1` (the `phone-http` address) in Chrome or Chromium, full screen (F11). `extras/scripts/kiosk.sh` opens `kiosk.php?address=<id>` in Chromium with `--kiosk` when it finds it.
   - The page shows its identify screen: a large random name and the address `laptop-1`.
5. **Find it in `poll.kiosk.all`.** With the kiosk page still open, open `http://127.0.0.1:8091/action.php?query=poll.kiosk.all` (your `VERIFY_PORT`) in the desktop's logged-in browser. The Kiosk Dashboard (`/kiosk-dashboard.php`, which opens `/kiosks/`) lists the same kiosks.
   - `kiosks` holds an entry with `"address": "laptop-1"`, its random name as `madlib`, and `age` (seconds since its last poll) under 10. The kiosk polls every 5 s.
   - The list shows only kiosks heard from in the last 60 s (`kiosks/services.py`, `listed_kiosks`). Read it while the page is open.
   - The query needs a role with Present Awards, such as RaceCoordinator. Without a login it answers `notauthorized`.

### Kiosk pages (#52)

Do these after steps 1 to 5 are written down: the demo in step 6 replaces the event. Stop the timer's jar first (step 3), since the demo posts its own heat times. Keep the laptop on the page of step 4, full screen, and compare each page with its recording on #52: https://github.com/PorkChopExpress86/derbynet/issues/52#issuecomment-7927415262. The racers and times can differ from the recording. The layout, the fonts and the motion should not.

6. **Watch the demo.** In the terminal of the set-up, on the desktop:

   ```bash
   DERBYNET_TEST_PREFIX="verify-$VERIFY_RUN" server/tools/dev.sh \
       --network "verify-$VERIFY_RUN-net" --label "derbynet.verify.run=$VERIFY_RUN" \
       testing/demo.sh "http://verify-$VERIFY_RUN-server:8000"
   ```

   Compare each page here except `Award presentations`, which shows only the award's name in the demo (step 7 reveals its winner). The demo loads a roster with photos, races heats, and gives the laptop seven pages in turn: `Please check in`, `Slideshow`, `On deck`, `Now racing`, `Results by racer`, `Award presentations` and `DerbyNet logo`. One pass takes about five minutes, the first page over a minute of it while the photos load. Press Ctrl-C within 30 s of the DerbyNet logo showing. After that the demo starts over and clears the event, so let it run to the logo again.
7. **Reveal the award, then show the other eight pages.** In the desktop's browser, log in again as RaceCoordinator if asked, and open the Kiosk Dashboard (`/kiosks/`). `Page` on the laptop's card picks the page the laptop shows, about 5 s later.
   - Tap `Award presentations`, and wait until the laptop shows the award's name. Then open Present Awards (`/awards/present/`), where the demo's award is still picked, and press `Reveal`. The winner and the confetti show on the laptop. Pressed before the laptop shows the award, `Reveal` plays no confetti. To see it again, press `Hide the winner`, then `Reveal`.
   - Open the Fake timer (`/timer/fake/`), turn on `Auto mode` and leave its window visible. On the Race Dashboard (`/dashboard/`), press `Race` on the `Wolves, Round 1` card. The fake timer then races heat after heat for about 3 minutes, so go to the two column pages at once.
   - Tap `Now racing, in columns`, then `Now racing, in columns, reversed`. Watch each through a whole heat.
   - Tap `Standings` and watch until it scrolls, up to about a minute, since every row appears first.
   - Tap `Scale MPH`, `Welcome`, `Flag` and `Identify`.
   - Tap `QR code`, which is blank until it is set. Press `Configure` on the laptop's card, fill in `Page title` and `QR code`, and press `Save`.
8. **On every page, look for:**
   - No scrollbar, no text cut off, nothing drawn over other text. One exception is expected. A list that scrolls (on deck, results by racer, standings) shows a row partly off its top or bottom edge.
   - Motion as smooth as in the recording: lanes and places land on now racing, the on-deck chart glides to the next heat, results by racer and standings scroll, slides crossfade, the winner fades in with confetti at `Reveal`, the scale-MPH car drives across, and the flag waves.

## Record

Paste this into a comment on #37, with the timer log attached:

```text
Hardware checklist (plan/notes/37-hardware-checklist.md)
Date:
Tester:
Commit (bin/launch's doctor line):
bin/phone output:
Timer model and firmware:
Timer device (/dev/...):
Laptop and OS:
Browser and version:
1 Timer connects:            pass / fail
2 Three heats recorded:      pass / fail  (heats_run =  )
3 Timer log attached:        yes / no
4 Kiosk page opens:          pass / fail
5 Listed in poll.kiosk.all:  pass / fail  (age =  )
Tickets for failures:
```

Paste this into a comment on #52. Name each page that differs from its recording, and what differs:

```text
Kiosk pages on a kiosk laptop (plan/notes/37-hardware-checklist.md, D170)
Date:
Tester:
Commit (bin/launch's doctor line):
Laptop, OS and screen size:
Browser and version:
6 Demo's pages:              pass / fail
7 Award and other eight:     pass / fail
8 Motion as smooth:          pass / fail
Pages that differ:
Tickets for failures:
```

## Polling vs. push on the Docker image (#56, #830)

Run on the race-day desktop after the steps above (requires only `docker`, `bash`, and `git`):

```bash
server/tools/push-report.sh 15
```

1. **Wait for the push leg prompt.** The command runs 15 minutes of polling first, then prints `PUSH RUN STARTING (15 min): open on any kiosk laptop now:` with a `http://<host-ip>:<port>/kiosk.php?address=laptop-1` address.
2. **Open the kiosk laptop.** Once that line prints, open the printed address on the kiosk laptop in Chrome or Chromium. Confirm in DevTools Network (or EventStream) that `/events` stays open (`200`, `text/event-stream`) across scene switches — this satisfies #56's `EventSource` browser check.
3. **Paste the report on #56.** When the command finishes, paste `server/var/push-report-<time>/push-report.md` into a comment on #56, along with the laptop browser and version.
