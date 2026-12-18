# #37: hardware checklist

For the owner, on the race-day desktop (D63) with a real track timer and a kiosk laptop. It covers #37's two hardware checks: a real timer on `derby-timer.jar` races three heats against Django, and a kiosk laptop's browser registers in `poll.kiosk.all`. Paste the block under Record into a comment on #37, attach the timer's log, and open a ticket for each failure with its steps.

## Set up (on the desktop)

Run from a regular clone of master. `DERBYNET_TEST_PREFIX`, `VERIFY_RUN` and `VERIFY_PORT` are examples. Choose a port nothing else listens on (`ss -ltn` lists those in use), because `launch` refuses one in use.

```bash
export DERBYNET_TEST_PREFIX=hw1
VERIFY_RUN=h1 VERIFY_PORT=8091 VERIFY_SERVER=django .claude/skills/verify/bin/launch
VERIFY_RUN=h1 VERIFY_PORT=8091 VERIFY_SERVER=django .claude/skills/verify/bin/seed
```

`launch` prints `ready http://127.0.0.1:8091`. `seed` makes the event `Verify` with 4 lanes and racers in Lions (cars 101-104) and Tigers (201-204), all checked in. Log in on the desktop's browser at `http://127.0.0.1:8091/` as RaceCoordinator (`doyourbest`).

Build `derby-timer.jar` in the harness image, as `testing/README.md` ("Race a round with derby-timer.jar") does:

```bash
testing/docker/run-suite.sh harness            # builds the image hw1-harness
tree="$HOME/derbynet-timer"; mkdir -p "$tree" "$tree/logs"
git archive HEAD timer lib templates server/ui/static/timer | tar -x -C "$tree"
docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -v "$PWD:/derbynet:ro" -v "$tree:/tree" hw1-harness \
    bash testing/build-timer-without-website.sh /tree
```

The jar is `$tree/timer/dist/lib/derby-timer.jar`.

The kiosk laptop reaches the server over the tailnet, as #569's checklist serves the iPhone. The laptop must be on the tailnet:

```bash
VERIFY_RUN=h1 VERIFY_PORT=8091 VERIFY_SERVER=django VERIFY_PHONE_HTTP=1 .claude/skills/verify/bin/phone
```

It asks for `sudo` (its `VERIFY_SUDO` default) to start `tailscale serve`, and prints `phone https://<host>.ts.net/` and `phone-http http://<host>.ts.net/`. It refuses while `tailscale serve` serves anything it did not start (`bin/phone`, lines 26 to 36), so check `tailscale serve status` first and turn any other serve off for the check. On race day the laptop reaches the server through the desktop's reverse proxy on a domain instead (D63). This checklist does not set that route up.

Clean up afterwards: `bin/cleanup` with the same `VERIFY_*` variables, then `docker rmi hw1-harness` and `rm -rf "$tree"` once the log is attached.

## Steps

### Timer

1. **Connect the timer.** Plug the timer into the desktop. `ls /dev/serial/by-id/` shows it, and the name it links to (for example `/dev/ttyUSB0`) is the device below. Start the jar against the run's server, in the harness image on the run's network:

   ```bash
   dev=/dev/ttyUSB0
   docker run --rm --name hw1-timer --network verify-h1-net \
       --device "$dev" --group-add "$(stat -c %g "$dev")" \
       --user "$(id -u):$(id -g)" -e HOME=/tmp \
       -v "$tree:/tree:ro" -v "$tree/logs:/logs" hw1-harness \
       java -jar /tree/timer/dist/lib/derby-timer.jar -x -t -r -logdir /logs \
       http://verify-h1-server:8000
   ```

   - It prints `Starting log file /logs/timer-<yyyyMMdd-HHmm>.log`, then `*** Identified as a(n) <timer>`, `Successful login` and `Sending HELLO`. The log's name uses the container's clock, which is UTC.
   - The Race Dashboard (`/dashboard/`) shows `Timer: CONNECTED`.
   - If no timer is identified, stop the jar with `docker stop hw1-timer`, then add `-n "$dev"` (the port to use) or `-d <timer>` (the timer type) before the URL.
2. **Race three heats.** On the Race Dashboard, click `Schedule` in the `Lions, Round 1` card, keep `1` in `Times each racer runs in each lane` and click `Schedule + Race`. Run cars down the track for three heats.
   - After each heat the dashboard shows each lane's `Time` and moves on to the next heat.
   - `http://127.0.0.1:8091/action.php?query=poll.coordinator`, opened in the logged-in browser, shows `"heats_run": 3` for `Lions, Round 1` after the third heat.
   - The times match the timer's display.
3. **Keep the log.** Stop the jar with `docker stop hw1-timer`. The log is under `$tree/logs/`. Attach it to the comment on #37.

### Kiosk laptop

4. **Open the kiosk.** On the laptop, open `http://<host>.ts.net/kiosk.php?address=laptop-1` (the `phone-http` address) in Chrome or Chromium, full screen (F11). `extras/scripts/kiosk.sh` opens `kiosk.php?address=<id>` in Chromium with `--kiosk` when it finds it.
   - The page shows its identify screen: a large random name and the address `laptop-1`.
5. **Find it in `poll.kiosk.all`.** With the kiosk page still open, open `http://127.0.0.1:8091/action.php?query=poll.kiosk.all` in the desktop's logged-in browser. The Kiosk Dashboard (`/kiosk-dashboard.php`, which opens `/kiosks/`) lists the same kiosks.
   - `kiosks` holds an entry with `"address": "laptop-1"`, its random name as `madlib`, and `age` (seconds since its last poll) under 10. The kiosk polls every 5 s.
   - The list shows only kiosks heard from in the last 60 s (`kiosks/services.py`, `listed_kiosks`). Read it while the page is open.
   - The query needs a role with Present Awards, such as RaceCoordinator. Without a login it answers `notauthorized` (S27).

## Record

Paste this into a comment on #37, with the timer log attached:

```text
Hardware checklist (plan/notes/37-hardware-checklist.md)
Date:
Tester:
Commit (bin/launch's doctor line):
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
