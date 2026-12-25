# #569: iPhone Safari checklist

For the owner, on the owner's iPhone. Each path is one Playwright's WebKit run skips (`chromium_only` in `server/ui/tests/browser/`). Post each result as a comment on #569 with a screenshot or short recording, then open a ticket for each failure, with the steps and what PHP does on the same phone. This runs in one sitting with #299's check, and both can run now (D177).

## Set up (on the computer)

Run from a regular clone with the finished Django pages. `VERIFY_RUN` and `VERIFY_PORT` are examples.

```bash
VERIFY_RUN=s1 VERIFY_PORT=8091 VERIFY_SERVER=django .claude/skills/verify/bin/launch
VERIFY_RUN=s1 VERIFY_PORT=8091 VERIFY_SERVER=django .claude/skills/verify/bin/seed
VERIFY_RUN=s1 VERIFY_PORT=8091 VERIFY_SERVER=django VERIFY_SUDO="sudo -A" VERIFY_PHONE_HTTP=1 .claude/skills/verify/bin/phone
```

The phone must be on the tailnet. `phone` prints `https://<host>.ts.net/`, and with `VERIFY_PHONE_HTTP=1` a second line for plain HTTP. It starts beside the `tailscale serve` of another program and leaves that one as it is, unless it is on port 443 or 80: then `phone` names the port, starts nothing, and exits 1. When it cannot check an address from the computer, it prints `phone-unchecked https://<host>.ts.net/` instead, with the reason and what listens on that port, and leaves the serve on. Open that address on the phone, and post the line in a comment on #569 with what the phone showed, with `<host>` in place of the computer's tailnet name, which the line can hold twice. Log in on the phone as RaceCoordinator (`doyourbest`). Clean up afterwards with `bin/cleanup` and the same variables.

To compare with PHP, run a second run with `VERIFY_SERVER=php` and its own `VERIFY_RUN` and `VERIFY_PORT`. `phone` serves Django only, so ask for a PHP address separately.

### Plain HTTP

Paths 1 to 3 need a plain-HTTP page on a name that is not localhost. Add `VERIFY_PHONE_HTTP=1` to the `phone` command above. It also serves `http://<host>.ts.net/` on port 80, prints `phone-http http://<host>.ts.net/` (or `phone-http-unchecked http://<host>.ts.net/`, to open and post as above), and trusts that origin, so logging in over plain HTTP passes CSRF. `bin/cleanup` turns both serves off.

## Paths

Each path says what Chromium's test asserts, so the same thing is looked for on Safari.

### Plain HTTP (the `phone-http` address)

1. **Check-in photo over plain HTTP** (`test_checkin.py::test_a_photo_over_plain_http_uploads_crops_and_shows`). Open the `phone-http` address and log in as RaceCrew (`murphy`), open check-in, tap a racer's car photo.
   - No live camera is offered (no live view).
   - "Capture and check in" and "Capture only" are disabled until a photo is picked.
   - The sheet fits the screen with no sideways scroll.
   - Pick a photo from the library. The crop sheet opens, Crop works, the racer shows a car thumbnail and is checked in.
   - Try a photo over 8 MB. It uploads (downscaled in the browser).
2. **Replay and replay camera over plain HTTP** (`test_replay.py::test_plain_http_away_from_localhost_links_to_https`, both `/replay/` and `/replay/camera/`). Open each page.
   - A warning reads "Access to cameras is blocked."
   - Its link goes to `https://<host>/replay/` or `https://<host>/replay/camera/`, no port. Tap it and the page loads over HTTPS.
3. **Timer page over plain HTTP** (`test_timer.py::test_plain_http_away_from_localhost_links_to_https`). Open `http://<host>/timer.php`.
   - It moves to `/timer/no-serial/` (Safari has no Web Serial).
   - The page says Web Serial needs a secure connection, and its link is `https://<host>/timer.php`.

### Over HTTPS (the address `phone` printed)

4. **Remote replay camera stream** (`test_replay.py`, the `REMOTE_STREAM` tests). You need two devices on the tailnet: the iPhone as the camera, any laptop browser as the replay page.
   - On the iPhone, open `/replay/camera/?debug`, allow the camera. The page shows a size like `640 × 480`.
   - On the laptop, open `/replay/?debug`, choose Camera: Remote Camera.
   - "Waiting for remote" goes away within 20 s, the stream shows a size greater than 0x0, and the log has `ontrack`.
   - Reverse the roles if Safari is also to be the receiver: the replay page on the iPhone, the camera on the laptop. The failing case in WebKit was the receiver.
5. **Replay clip upload** (`test_replay.py::test_a_heat_replays_with_the_clip_window_and_uploads[uploads]`, `test_a_slow_upload_fits_the_upload_limit`). The replay page runs on the iPhone.
   - Turn replay uploads on in Settings, open `/replay/` with a camera, drive a heat (the fake timer at `/timer/fake/` sends the messages).
   - A clip is recorded and uploaded under the heat's name, which the Replay settings or the server's video folder shows.
   - If the page says "This browser does not support MediaRecorder", record that, with the iOS version.
6. **Touch held across a kiosk board swap** (`test_kiosks.py`, three tests: a touch across a swap waits for its click, a cancelled press applies only the newest held board, a second finger keeps the hold). On the iPhone, open `/kiosk-dashboard.php` as RaceCoordinator, with one kiosk open on another device.
   - Rename that kiosk from another tab while a finger rests on a scene button. The board does not swap under the finger. On lift, the scene is posted (the button shows pressed) and the board then shows the new name.
   - Press a scene button, drag off it and lift. No scene is posted, and the board swaps.
   - Press with one finger, press a second button with another finger, lift both. No scene is posted, and the board swaps once.

## Record

For each path: pass or fail, the iOS and Safari version (Settings, General, About), a screenshot or recording, and for a failure a link to the new ticket.

| Path | Result | iOS | Evidence | Ticket |
|---|---|---|---|---|
| 1 Check-in photo, plain HTTP | | | | |
| 2 Replay and camera, plain HTTP | | | | |
| 3 Timer, plain HTTP | | | | |
| 4 Remote camera stream | | | | |
| 5 Replay clip upload | | | | |
| 6 Touch across a board swap | | | | |
