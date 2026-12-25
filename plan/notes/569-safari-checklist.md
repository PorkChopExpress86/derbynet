# #569: iPhone Safari checklist

For the owner, on the owner's iPhone. Each path is one Playwright's WebKit run skips (`chromium_only` in `server/ui/tests/browser/`). Post each result as a comment on #569 with a screenshot or short recording, then open a ticket for each failure, with the steps and what PHP does on the same phone. This runs in one sitting with #299's check, and both can run now (D177). #299's steps are [the last section](#299s-five-steps-on-the-docker-image-over-https). Do them first: their server also serves paths 1, 4, 5 and 6 below. Look at each picture or recording before you post it, and crop out the computer's address and tailnet name. They show in Safari's bar, in the links of paths 2 and 3, and in the "Kiosk" box of `/replay/`. Post nothing of a page opened with `?debug`: its log can show your home's internet address.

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

### Plain HTTP (the `phone-http` address, or #299's server for path 1)

1. **Check-in photo over plain HTTP** (`test_checkin.py::test_a_photo_over_plain_http_uploads_crops_and_shows`). Open the `phone-http` address and log in as RaceCrew (`murphy`), open check-in, tap a racer's car photo.
   - No live camera is offered (no live view).
   - "Capture and check in" and "Capture only" are disabled until a photo is picked.
   - The sheet fits the screen with no sideways scroll.
   - Pick a photo from the library. The crop sheet opens, Crop works, the racer shows a car thumbnail and is checked in.
   - Try a photo over 8 MB. It uploads (downscaled in the browser).
   - Tap "Take car photo" and take one photo of a car with the phone held upright, then one for another racer with the phone held sideways (#865). Each shows upright in the crop sheet, and again in the list after "Crop". It is wrong if the car lies on its side or stands on its head, or if it looks squeezed: its wheels are no longer round. No run here has shown how a real Safari scales a turned photo.
2. **Replay and replay camera over plain HTTP** (`test_replay.py::test_plain_http_away_from_localhost_links_to_https`, both `/replay/` and `/replay/camera/`). Open each page.
   - A warning reads "Access to cameras is blocked."
   - Its link goes to `https://<host>/replay/` or `https://<host>/replay/camera/`, no port. Tap it and the page loads over HTTPS.
3. **Timer page over plain HTTP** (`test_timer.py::test_plain_http_away_from_localhost_links_to_https`). Open `http://<host>/timer.php`.
   - It moves to `/timer/no-serial/` (Safari has no Web Serial).
   - The page says Web Serial needs a secure connection, and its link is `https://<host>/timer.php`.

### Over HTTPS (the address `phone` printed, or #299's server)

4. **Remote replay camera stream** (`test_replay.py`, the `REMOTE_STREAM` tests). You need two devices that reach the server, over the tailnet with `phone` or on the computer's network with #299's: the iPhone as the camera, any laptop browser as the replay page.
   - On the iPhone, open `/replay/camera/`, allow the camera. The page shows a size like `640 × 480`.
   - On the laptop, open `/replay/`, choose Camera: Remote Camera.
   - "Waiting for remote" goes away within 20 s, and the stream shows a size greater than 0x0. Take the picture now.
   - Then open both pages again with `?debug` at the end, and choose Remote Camera again. Note in words, with no picture: whether the replay page's log has `ontrack`, and which kinds the camera's log names in brackets, such as `(host)`, `(srflx)` or `(relay)`. A `(srflx)` line holds your home's internet address.
   - Reverse the roles if Safari is also to be the receiver: the replay page on the iPhone, the camera on the laptop. The failing case in WebKit was the receiver.
5. **Replay clip upload** (`test_replay.py::test_a_heat_replays_with_the_clip_window_and_uploads[uploads]`, `test_a_slow_upload_fits_the_upload_limit`). The replay page runs on the iPhone.
   - Turn replay uploads on in Settings, open `/replay/` with a camera, drive a heat (the fake timer at `/timer/fake/` sends the messages).
   - A clip is recorded and uploaded under the heat's name, which the Replay settings or the server's video folder shows.
   - If the page says "This browser does not support MediaRecorder", record that, with the iOS version.
6. **Touch held across a kiosk board swap** (`test_kiosks.py`, three tests: a touch across a swap waits for its click, a cancelled press applies only the newest held board, a second finger keeps the hold). On the iPhone, open `/kiosk-dashboard.php` as RaceCoordinator, with one kiosk open on another device, at `/kiosk.php?address=tv`. Without `address=tv` the board shows that device's own address.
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

## #299's five steps, on the Docker image over HTTPS

The steps run on the image a race runs. Caddy stands in front of it with a certificate authority of its own for each install (D107), so the phone shows what a family's phone shows at a race. `bin/phone` cannot show that, since its certificate comes from tailscale. #828's PR ran each command below and drove each page in Playwright at 390x844, with the certificate check off and a drawn picture for the camera.

**Phone only** marks what no run has shown, so it is unproven: the certificate pages, Safari's camera prompt, the photo picker and the code scan. The words there come from `docs/secure-contexts.md` and Apple's pages on [profiles](https://support.apple.com/guide/iphone/iph6c493b19/ios) and [trusting a certificate](https://support.apple.com/102390), and iOS changes its menus. Where the phone differs, the phone is right: note what it says.

Your screenshots go on a public page, and the computer's address must not. Crop out Safari's address bar. Safari's warning and its camera prompt may name the address too, so write down their words and take no picture of them. Look at each picture once more for the address before you post it. Point the camera at a toy car, never at a person.

### Set up (on the computer)

The phone joins the same network as the computer. Run each command in bash, in the root of a checkout.

Each command names `iphone-check`, so none touches a race's install, whose project is `derbynet`. Copy each `docker compose` line whole: without its names it can reach that install, and in another folder it stops with "couldn't find env file".

**1. Write the settings** into a file git ignores.

```bash
mkdir -p server/var
cat > server/var/iphone-check.env <<EOF
DERBYNET_ADDRESS=$(hostname -I | cut -d' ' -f1)
DERBYNET_HTTP_PORT=8088
DERBYNET_HTTPS_PORT=8448
DERBYNET_RTMP_PORT=19350
DERBYNET_WEBRTC_PORT=18189
EOF
```

**2. Check** the address and the four ports.

```bash
(source server/var/iphone-check.env &&
  : "${DERBYNET_ADDRESS:?}" "${DERBYNET_HTTP_PORT:?}" "${DERBYNET_HTTPS_PORT:?}" "${DERBYNET_RTMP_PORT:?}" "${DERBYNET_WEBRTC_PORT:?}" &&
  echo "the computer's address: $DERBYNET_ADDRESS" &&
  { ss -Hlntu | grep -E ":($DERBYNET_HTTP_PORT|$DERBYNET_HTTPS_PORT|$DERBYNET_RTMP_PORT|$DERBYNET_WEBRTC_PORT) " || echo "the four ports are free"; })
```

- The address is the one phones reach, such as `192.168.1.20`. The steps call it `<LAN address>`. If it is another, as with a VPN, `hostname -I` lists them all: put the right one in the file.
- If it says "parameter null or not set", the file lacks that setting: write it again, as in 1.
- If a line names a port in place of "the four ports are free", that port is taken. Put another number in the file, such as one higher.
- If this server already runs, the ports are its own. To start over, do the clean-up first.
- After an edit, check again. If you change 8088 or 8448, use your number in every address below.

**3. Build the image** from this checkout, under a name of its own, so a race's image stays as it is. This takes some minutes.

```bash
DERBYNET_IMAGE=iphone-check-server docker compose -p iphone-check -f server/docker/compose.yaml --env-file server/var/iphone-check.env build server
```

**4. Start it.** The command ends once the server is healthy. If Docker names a port as taken, change it as in 2 and run this again. While it runs, anyone on your network can log in with the default passwords, so clean up the same day.

```bash
DERBYNET_IMAGE=iphone-check-server docker compose -p iphone-check -f server/docker/compose.yaml --env-file server/var/iphone-check.env up -d --wait --wait-timeout 300
```

**5. Fill it** with 82 made-up racers and no photos, 17 of them checked in, one award with balloting open, and a round of 17 heats with heat 1 up next. The first time, this also builds the image the project's tools run in, which takes some minutes more.

```bash
DERBYNET_TEST_PREFIX=iphone-check server/tools/dev.sh --network host bash -e -o pipefail -c '
  source server/var/iphone-check.env
  : "${DERBYNET_ADDRESS:?}" "${DERBYNET_HTTP_PORT:?}" "${DERBYNET_HTTPS_PORT:?}"
  BASE_URL=http://$DERBYNET_ADDRESS:$DERBYNET_HTTP_PORT
  reply=$(curl -sS -d "action=setup.nodata&ez-new=iphone-check" $BASE_URL/action.php)
  echo "$reply"
  grep -q "\"summary\": \"success\"" <<<"$reply"
  testing/reset-database.sh $BASE_URL
  testing/import-roster.sh $BASE_URL
  source testing/common.sh
  curl_postj action.php "action=settings.write&n-lanes=4" | check_jsuccess
  curl_postj action.php "action=racer.bulk&what=checkin&who=c$(classid_of Lions)" | check_jsuccess
  curl_postj action.php "action=award.import&awardname=Best Design&awardtype=Design Trophy" | check_jsuccess
  curl_postj action.php "action=award.edit&awardid=$(awardid_of "Best Design")&sort=1&ballot_depth=2" | check_jsuccess
  curl_postj action.php "action=ballot.open&state=open" | check_jsuccess
  curl_postj action.php "action=schedule.generate&roundid=$(roundid_of Lions 1)" | check_jsuccess
  curl_postj action.php "action=heat.select&roundid=$(roundid_of Lions 1)&heat=1&now_racing=0" | check_jsuccess
  echo "ready: open https://$DERBYNET_ADDRESS:$DERBYNET_HTTPS_PORT/ on the phone"
' testing/iphone-check
```

It ends with `ready: open https://<LAN address>:8448/ on the phone`. On a server that already has an event it stops at its first request, with "notauthorized", and changes nothing there. If it stops later, empty the server with the line below, then do 4 and 5 again. The line also deletes the server's certificate, and the next one has the same name: if the phone holds the old one, remove it first, as in "Clean up".

```bash
DERBYNET_IMAGE=iphone-check-server docker compose -p iphone-check -f server/docker/compose.yaml --env-file server/var/iphone-check.env down --volumes
```

### The certificate, both ways (phone only)

The taps come from `docs/secure-contexts.md`, which is their source. They stand here so that you have them in hand.

There are two ways: install the server's certificate file on the phone, which the guide calls the root, or accept Safari's warning. Do the file first. Safari may not warn again once you have accepted the warning, and then the file would prove nothing.

**Install the certificate file**

1. In Safari, open `http://<LAN address>:8088/derbynet-ca.crt`. This one is `http`. Safari asks whether to allow a configuration profile. Tap "Allow".
   - If the page does not load, the phone is on another network, or a firewall on the computer holds the port.
2. Open Settings. Tap "Profile Downloaded", then "Install", and enter the passcode.
   - If Settings shows no such line, look in General, VPN & Device Management.
3. In Settings, open General, About, Certificate Trust Settings. Turn on "Caddy Local Authority". Take a screenshot.
4. In Safari, open `https://<LAN address>:8448/`. The page "Home" opens with no warning. Take a screenshot.
   - If Safari warns, write down its words and go on with the next part.

**Accept the warning**

1. In Settings, open General, About, Certificate Trust Settings. Turn "Caddy Local Authority" off.
2. In Safari, close the tab, and open `https://<LAN address>:8448/` in a new one. Safari says "This Connection Is Not Private". Write down its words, and take no screenshot.
   - If it does not warn, close Safari in the app switcher and open the address again. If it still does not, note that and go on.
3. Tap "Show Details", then "visit this website". If Safari asks once more, tap "Visit Website". The page "Home" opens. Take a screenshot.

Leave "Caddy Local Authority" off for the five steps, since #299 asks for the photo after the warning is accepted. If a camera does not start in step 2 or 5, turn it on, open the page again, and note both results.

### The five steps

Take them in Safari. If a page looks wrong, take a screenshot, note it, and go on: each step opens its own address. When Safari asks for the camera, write down its words.

**Step 1: log in**

1. Open `https://<LAN address>:8448/login/`. It says "Please choose a role:".
2. Tap "RaceCoordinator". A sheet asks for the password.
3. Type `doyourbest` and tap "Log in". "Home" opens, with "RaceCoordinator" at the top. The yellow line about default passwords belongs there.
4. Take screenshot 1.

**Step 2: check a racer in, with a photo**

1. Open `https://<LAN address>:8448/checkin/`.
2. Type `202` in "Name or car number". One racer stays, Angelo Alas, not passed.
3. Tap the round "AA" beside his name. The sheet "Racer photo · 202 Angelo Alas" opens.
4. Tap "Use the live camera". **Phone only:** Safari asks to use the camera. Tap "Allow". The camera's picture shows in the sheet.
   - If "Use the live camera" is missing, the page is not on `https`.
5. Point the phone at a toy car. If the picture shows you, choose another camera in "Camera". Scroll down and tap "Capture".
6. Scroll down and tap "Capture and check in". The sheet turns into "Crop racer photo", with a green line, "Racer photo saved for Angelo Alas. No face detected for autocrop. Passed." A toy has no face, so that is right.
7. Take screenshot 2.
8. Tap "Crop". The list shows the photo beside his name, and "Passed" is on.
9. Tap the photo, then "Take racer photo". **Phone only:** note whether the phone opens its camera or offers its photo library. Then cancel.

**Step 3: vote with a voting code**

1. On the computer, open `https://<LAN address>:8448/checkin/` in a browser. Do not use `localhost`: the code's link takes its host from the page's address.
2. Accept the computer's warning. In Chrome that is "Advanced", then "Proceed to". In Firefox it is "Advanced", then "Accept the Risk and Continue".
3. Log in there as RaceCoordinator, as in step 1. The check-in page opens.
4. Type `101` in "Name or car number", and press "Voting code". A QR code shows, with its link below.
5. On the phone, open the Camera app and point it at the code. **Phone only:** a link shows on the screen. Tap it. Safari opens "Vote for the design awards".
   - If no link shows, type the link below the code into Safari, and note that the scan failed.
   - If Safari warns about the certificate again, note that, and accept it.
6. Tap "Best Design". The cars show with their numbers and no photos.
7. Tap car 106, then "Vote for this car". The button now reads "Voted. Tap to remove".
8. Take screenshot 3, of the phone and not of the code, which anyone could vote with.

**Step 4: the race dashboard**

1. Open `https://<LAN address>:8448/dashboard/`. It shows "Lions & Tigers", cut off at the phone's width, "Heat 1 of 17" and four racers. "Timer: NOT CONNECTED" belongs there.
2. Take screenshot 4.

**Step 5: the replay camera**

This is the replay page. The other camera page, `/replay/camera/`, is path 4 of #569.

1. Open `https://<LAN address>:8448/replay/`. **Phone only:** Safari asks to use the camera. Tap "Allow". The picture shows under "Camera setup", and "Recording at" gives its size.
2. In "Camera", choose another camera than the one it shows. If the picture now shows you, turn the phone round, so that this camera sees the toy car.
3. In "Resolution", choose another size than the one it shows. The size after "Recording at" changes too.
4. Take screenshot 5, once the picture shows the toy car and no person. Keep the "Kiosk" box further down out of it: its URL holds the address.
5. Reload the page. Allow the camera if Safari asks again. "Camera" and "Resolution" still show your choices. Take a screenshot. In Playwright's WebKit the first grant once replaced the remembered camera (PR #566), and no real Safari has been checked.
   - If a red line shows, or a box that names "MediaRecorder" or "VideoEncoder", take a screenshot of it.

### The window's size

1. Open `https://<LAN address>:8448/kiosk.php?address=iphone`. A dark page, "DerbyNet Kiosk", shows the size under a made-up name, such as "390 x 844".
2. Note the size, and whether Safari's address bar shows, at the top or the bottom. The height changes with it.
3. Hide the bar if you can, wait a second, and note the size again.
4. Take a screenshot.

### Which of #569's paths this server serves

| Path | Server |
|---|---|
| 1 Check-in photo, plain HTTP | This one, at `http://<LAN address>:8088/`. |
| 2 Replay and camera, plain HTTP | `bin/phone` with `VERIFY_PHONE_HTTP=1`. The page's link to `https` leaves out the port, so it needs port 443. |
| 3 Timer, plain HTTP | `bin/phone` with `VERIFY_PHONE_HTTP=1`. The page's link keeps the port of the `http` address, so it opens only with the ports 80 and 443. |
| 4 Remote camera stream | This one, at `https://<LAN address>:8448/`, with the laptop on the same network. |
| 5 Replay clip upload | This one, at the same address. |
| 6 Touch across a board swap | This one, at the same address. |

For the paths on this server, put its address where the path has the `phone` one. Its `http` and `https` pages share one login. Path 1 logs in as RaceCrew, so log in as RaceCoordinator again before 4, 5 and 6.

### Record for #299

Copy this into a comment on #299, fill it in, and drop the screenshots into it. It has no address in it: keep it so.

```markdown
iPhone model:            iOS version:
Server: the Docker image at commit (`git rev-parse --short HEAD`):

| Check | Pass or fail | What the phone showed | Screenshot |
|---|---|---|---|
| Certificate: the file installs, and the page opens with no warning (#61) | | | |
| Certificate: the warning shows, and accepting it opens the page (#61) | | | |
| Certificate: menus that differ from docs/secure-contexts.md (#61) | | | |
| Step 1: log in | | | |
| Step 2: check in with a photo, after accepting the certificate | | | |
| Step 2: the camera prompt, and "Caddy Local Authority" off or on | | | |
| Step 2: "Take racer photo" opens the camera, or the library | | | |
| Step 3: the code scans | | | |
| Step 3: vote with the code | | | |
| Step 4: the race dashboard | | | |
| Step 5: the replay camera starts | | | |
| Step 5: the camera and the size stay after a reload | | | |
| Window size with Safari's address bar (top or bottom) | | | |
| Window size without the bar | | | |
| The certificate file is off the phone | | | |
```

### Clean up

**On the phone (phone only):**

1. In Settings, open General, VPN & Device Management. Tap "Caddy Local Authority", then "Remove Profile" or "Delete Profile".
2. Open General, About, Certificate Trust Settings. "Caddy Local Authority" is gone.
3. In Safari, close the tabs of this server.

**On the computer:** do this last, once #569's paths are done too. It deletes the server's event, photos and certificate, the two images, and the files `testing/` keeps of the set-up, with its login cookie.

```bash
DERBYNET_IMAGE=iphone-check-server docker compose -p iphone-check -f server/docker/compose.yaml --env-file server/var/iphone-check.env down --volumes
docker image rm iphone-check-server
server/tools/remove-prefix.sh iphone-check
rm -f testing/output.curl testing/debug.curl testing/cookies.curl
```

Then check that nothing of it is left:

```bash
all=$(docker ps -a --format 'container {{.Names}}' && docker volume ls --format 'volume {{.Name}}' &&
  docker network ls --format 'network {{.Name}}' && docker images --format 'image {{.Repository}}') &&
  { grep -E ' iphone-check[-_]' <<<"$all" || { echo "nothing is left" && rm -f server/var/iphone-check.env; }; }
```

- "nothing is left" also removes the settings. If a line names something instead, run the first block again.
- The `caddy` and `mediamtx` images stay, since a race's install uses the same ones.
