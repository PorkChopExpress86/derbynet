# #58 and #50: a real timer on the Docker image

For the owner, at the track, with the timer, a few cars and a laptop. One sitting fills the two hardware boxes still open:

- #58: `derby-timer.jar` races one heat at `http://<address>/` and one at `http://<address>/derbynet/`. That is [part A](#part-a-derby-timerjar-58).
- #50: the browser timer races three heats over HTTPS on a laptop. That is [part B](#part-b-the-browser-timer-50).

A9 and B7 are optional, for #61. `37-hardware-checklist.md` races the jar at a development server. This file uses the image a race runs, behind Caddy (D107).

#827's PR ran the commands below twice on Linux, with the jar's simulated timer in place of a real one, and part B in Chromium, with the fake timer page. **Unproven** marks what no run has shown, and says why. Where your timer, laptop or browser differs from the words here, go by what it shows, and write that down.

You need:

- **The server computer**: Linux with Docker, git and bash, and a regular clone of master, not a worktree. The timer plugs into it in part A.
- **The laptop**: Chrome or Edge, on the same network. The timer plugs into it in part B. It may be the server computer itself.
- A car for each lane. The racers are made up, so any car will do.

Do the set-up at home, since the builds need the internet. At the track the computer has another address, so do ["At the track"](#at-the-track) there.

## Set up (on the server computer)

Run each command in bash, in the root of the clone. Copy each one whole. Each names `timer-check`, so none touches a race's install, whose project is `derbynet`. In another folder, or before S2 has passed, each `docker compose` line stops with "couldn't find env file".

If a `docker compose` line, or S2, prints the name of a setting, such as `COMPOSE_FILE=`, it stopped there: this terminal holds the settings of another install, which count for more than this checklist's. Go on in a terminal without them.

**S1. Write the settings** into a folder git ignores. All that this checklist writes to disk goes there.

```bash
mkdir -p server/var/timer-check
cat > server/var/timer-check/settings.env <<EOF
DERBYNET_ADDRESS=$(hostname -I | cut -d' ' -f1)
DERBYNET_HTTP_PORT=8098
DERBYNET_HTTPS_PORT=8458
DERBYNET_RTMP_PORT=19360
DERBYNET_WEBRTC_PORT=18199
TRACK_LANES=4
TIMER_DEVICE=/dev/ttyUSB0
TIMER_OPTIONS=""
EOF
```

Open the file, and put your track's number of lanes in `TRACK_LANES`. With fewer cars than lanes, put the number of cars, and race on the lanes from 1 up. The last two lines are for part A.

**S2. Check them.** The commands below read the checked copy this makes, so do S2 again after each change to the file.

```bash
(cd server/var/timer-check && rm -f checked.env && source ./settings.env &&
  : "${DERBYNET_ADDRESS:?}" "${DERBYNET_HTTP_PORT:?}" "${DERBYNET_HTTPS_PORT:?}" "${DERBYNET_RTMP_PORT:?}" "${DERBYNET_WEBRTC_PORT:?}" "${TRACK_LANES:?}" "${TIMER_DEVICE:?}" "${TIMER_OPTIONS?}" &&
  ! env | grep -oE '^(DERBYNET|COMPOSE)_[A-Z_]*=' &&
  { ss -Hlntu | grep -E ":($DERBYNET_HTTP_PORT|$DERBYNET_HTTPS_PORT|$DERBYNET_RTMP_PORT|$DERBYNET_WEBRTC_PORT) " || echo "the four ports are free"; } &&
  cp settings.env checked.env &&
  echo "checked: $TRACK_LANES lanes, http://$DERBYNET_ADDRESS:$DERBYNET_HTTP_PORT/ and https://$DERBYNET_ADDRESS:$DERBYNET_HTTPS_PORT/")
```

- The last line gives the two addresses of this server. The steps call the part between `//` and `:` the `<address>`. The laptop must reach it, such as `192.168.1.20`. If it is another, as with a VPN, `hostname -I` lists them all: put the right one in the file.
- If it says "parameter null or not set", the file lacks that setting: do S1 again.
- If a line names a port in place of "the four ports are free", that port is taken. Put another number in the file. If this server already runs, the ports are its own.
- If you change 8098 or 8458, use your number in every address below.

**S3. Build the image** from this checkout, under a name of its own, so a race's image stays as it is.

```bash
! env | grep -oE '^(DERBYNET|COMPOSE)_[A-Z_]*=' && DERBYNET_IMAGE=timer-check-server docker compose -p timer-check -f server/docker/compose.yaml --env-file server/var/timer-check/checked.env build server
```

To check a test release instead, take one newer than v0.1.0-rc3, which is older than the compose file. Run this in place of S3, with the release's tag in both lines. **Unproven:** there was no newer release to run it with.

```bash
docker pull ghcr.io/porkchopexpress86/derbynet_server:v0.1.0-rc4 &&
  docker tag ghcr.io/porkchopexpress86/derbynet_server:v0.1.0-rc4 timer-check-server
```

**S4. Start it.** The command ends once the server is healthy. While it runs, anyone on your network can log in with the default passwords, so stop it when the set-up is done, as in ["Until the track day"](#until-the-track-day).

```bash
! env | grep -oE '^(DERBYNET|COMPOSE)_[A-Z_]*=' && DERBYNET_IMAGE=timer-check-server docker compose -p timer-check -f server/docker/compose.yaml --env-file server/var/timer-check/checked.env up -d --wait --wait-timeout 300
```

**S5. Fill it** with 82 made-up racers and no photos, and a round of 17 heats, with heat 1 up and racing on. The first time, this also builds the image the project's tools run in.

```bash
DERBYNET_TEST_PREFIX=timer-check server/tools/dev.sh --network host bash -e -o pipefail -c '
  source server/var/timer-check/checked.env
  : "${DERBYNET_ADDRESS:?}" "${DERBYNET_HTTP_PORT:?}" "${TRACK_LANES:?}"
  BASE_URL=http://$DERBYNET_ADDRESS:${1:-$DERBYNET_HTTP_PORT}
  reply=$(curl -sS --retry 60 --retry-all-errors --retry-delay 1 -d "action=setup.nodata&ez-new=timer-check" $BASE_URL/action.php)
  echo "$reply"
  grep -q "\"summary\": \"success\"" <<<"$reply"
  testing/reset-database.sh $BASE_URL
  testing/import-roster.sh $BASE_URL
  source testing/common.sh
  curl_postj action.php "action=settings.write&n-lanes=$TRACK_LANES" | check_jsuccess
  curl_postj action.php "action=racer.bulk&what=checkin&who=c$(classid_of Lions)" | check_jsuccess
  curl_postj action.php "action=schedule.generate&roundid=$(roundid_of Lions 1)" | check_jsuccess
  curl_postj action.php "action=heat.select&roundid=$(roundid_of Lions 1)&heat=1&now_racing=1" | check_jsuccess
  echo "ready: the race dashboard is $BASE_URL/dashboard/"
' testing/timer-check
```

It ends with `ready: the race dashboard is http://<address>:8098/dashboard/`. On a server that already has an event it stops at its first request, with "notauthorized", and changes nothing there. If it stops later, empty the server with the line below, then do S4 and S5 again. The line also deletes the server's certificate, so the laptop has to trust the next one.

```bash
! env | grep -oE '^(DERBYNET|COMPOSE)_[A-Z_]*=' && DERBYNET_IMAGE=timer-check-server docker compose -p timer-check -f server/docker/compose.yaml --env-file server/var/timer-check/checked.env down --volumes
```

**S6. Build `derby-timer.jar`** from this checkout. It is built and run in the harness image, so the computer needs no Java.

```bash
DERBYNET_TEST_PREFIX=timer-check testing/docker/run-suite.sh harness &&
  rm -rf server/var/timer-check/jar && mkdir -p server/var/timer-check/jar &&
  docker run --rm --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -v "$PWD:/derbynet:ro" -v "$PWD/server/var/timer-check/jar:/tree" timer-check-harness \
    bash testing/build-timer-without-website.sh /tree &&
  ls -l server/var/timer-check/jar/timer/dist/lib/derby-timer.jar
```

It ends with a line that names the jar.

### Practice at home, with no timer

The jar can act as a timer. Put these two lines in `settings.env`, with your number of lanes after `-lanes`. Do S2, then take A2 to A8 with no cars. The jar starts each heat by itself, 10 seconds after the one before, so stop it with Ctrl-C after one heat.

```text
TIMER_DEVICE=/dev/null
TIMER_OPTIONS="-simulate-timer -lanes 4 -pace 10"
```

After the practice, go back to an empty log folder, a server with no heat run, and the timer's settings:

1. Run this. It deletes only the logs of a simulated timer and the copies of A8, and puts the two lines back as S1 wrote them.

   ```bash
   (cd server/var/timer-check && rm -rf public &&
     { grep -lZ $'\t-simulate-timer$' log-*/timer-*.log | xargs -0r rm -v; } &&
     sed -i -e 's#^TIMER_DEVICE=.*#TIMER_DEVICE=/dev/ttyUSB0#' -e 's#^TIMER_OPTIONS=.*#TIMER_OPTIONS=""#' settings.env &&
     tail -n 2 settings.env)
   ```

2. Do S2.
3. Empty the server with the line after S5.
4. Do S4 and S5. Heat 1 is up again, with none run.

### Until the track day

Stop the server. It keeps the event and the certificate, and does not start again with the computer.

```bash
! env | grep -oE '^(DERBYNET|COMPOSE)_[A-Z_]*=' && DERBYNET_IMAGE=timer-check-server docker compose -p timer-check -f server/docker/compose.yaml --env-file server/var/timer-check/checked.env stop
```

If you set up your own proxy too, stop its server with `docker stop timer-check-proxy`.

### At the track

1. Join the computer and the laptop to one network. If there is none, use one computer for both parts.
2. Do S1, S2 and S4 again. S1 writes the new address. Put your own numbers back in the file before S2. S4 starts the server with them, and keeps the event and the certificate the laptop trusts.
3. S3, S5 and S6 need not be done again.
4. If you set up your own proxy, start its server with `docker start timer-check-proxy`. It keeps its event.
5. Clean up when you are done. To stop for the day first, use the line in "Until the track day".

## Part A: derby-timer.jar (#58)

**A1. Find the timer.** With the timer unplugged, run this line. Plug the timer in, turn it on, and run it again. The new line is the timer, and ends in its device name, such as `ttyUSB0`. **Unproven:** no timer was plugged in.

```bash
ls -l /dev/serial/by-id/
```

- "No such file or directory" means that the computer sees no serial device at all.
- If the name is not `ttyUSB0`, put yours in `TIMER_DEVICE`, such as `/dev/ttyACM0`, and do S2 again. Never put another device's name there: the jar sends the port one timer command after another.

**A2. Open the race dashboard.** In a browser on either computer, open `http://<address>:8098/dashboard/`. Tap "RaceCoordinator", type `doyourbest`, and tap "Log in". It shows "Lions & Tigers, Round 1", "Heat 1 of 17", "Racing" turned on, and "Timer: NOT CONNECTED".

**A3. Start the jar at the root address.** The command keeps the terminal: Ctrl-C stops the jar.

```bash
(source server/var/timer-check/checked.env && : "${DERBYNET_ADDRESS:?}" "${DERBYNET_HTTP_PORT:?}" "${TIMER_DEVICE:?}" &&
  mkdir -p server/var/timer-check/log-root &&
  docker run --rm --name timer-check-jar --network host \
    --device "$TIMER_DEVICE" --group-add "$(stat -c %g "$TIMER_DEVICE")" \
    --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -v "$PWD/server/var/timer-check/jar:/tree:ro" -v "$PWD/server/var/timer-check/log-root:/logs" timer-check-harness \
    java -jar /tree/timer/dist/lib/derby-timer.jar -x -t -r -logdir /logs $TIMER_OPTIONS \
    "http://$DERBYNET_ADDRESS:$DERBYNET_HTTP_PORT/")
```

- "Successful login" shows that it reached the server. "Identified as a(n)" and a name show that it found the timer. The dashboard then says "Timer: Staging" while the jar waits for a heat.
- A FastTrack P-series, and a NewBold DT, TURBO or DerbyStick, never answer, so name yours: put `TIMER_OPTIONS="-d FastTrackPSeries"` or `TIMER_OPTIONS="-d NewBold"` in `settings.env`, do S2, and start the jar again. It then says "Assuming FastTrackPSeries, because positive identification is not possible.", or the same with NewBold, and the dashboard says "Timer: UNCONFIRMED". That is right for these timers.
- If it says "Connection refused", the server is not up: do S4 again.
- If it says "No such file or directory", the timer is not plugged in, or has another name: do A1 again.
- **Unproven:** no real timer was scanned for. If none is identified after a minute, check its power and cable.
- If the dashboard says the timer reports another number of lanes than the race has, note it and go on.

**A4. Race heat 1.** Put a car in each lane the dashboard lists, whichever car it is. Close the gate, wait for "Timer: Staging", and let them go. **Unproven** with cars: the simulated timer raced this heat.

- For a timer that never answers, do not wait for "Timer: Staging". The dashboard says "Timer: UNCONFIRMED" until the first heat's times come. Race the heat at "UNCONFIRMED": its times are the proof that the timer is heard. If none come, the timer in `TIMER_OPTIONS` is not yours, or its cable is bad.
- The dashboard says "Results of heat 1. The next heat is staging.", with the time of each lane, and after a few seconds shows heat 2. The times are those on the timer's display, to three decimals. Write them down for the record.
- Under "Rounds", "Lions & Tigers, Round 1" says "17 heats scheduled, 1 run."
- If a car leaves the track, "Re-Run Previous" on the dashboard races the heat again.
- Before you race another heat with the same jar running, such as a re-run, wait ten seconds after the last times. The dashboard says "Timer: Staging" at once, but until then the jar drops the times of the next heat, and says nothing.

**A5. Stop the jar** with Ctrl-C, before the next heat. While one runs, Docker refuses to start a second: "The container name "/timer-check-jar" is already in use".

**A6. Start it at `/derbynet/`,** race heat 2, and stop it with Ctrl-C. Look for the same as in A3 and A4, with "2 run".

```bash
(source server/var/timer-check/checked.env && : "${DERBYNET_ADDRESS:?}" "${DERBYNET_HTTP_PORT:?}" "${TIMER_DEVICE:?}" &&
  mkdir -p server/var/timer-check/log-derbynet &&
  docker run --rm --name timer-check-jar --network host \
    --device "$TIMER_DEVICE" --group-add "$(stat -c %g "$TIMER_DEVICE")" \
    --user "$(id -u):$(id -g)" -e HOME=/tmp \
    -v "$PWD/server/var/timer-check/jar:/tree:ro" -v "$PWD/server/var/timer-check/log-derbynet:/logs" timer-check-harness \
    java -jar /tree/timer/dist/lib/derby-timer.jar -x -t -r -logdir /logs $TIMER_OPTIONS \
    "http://$DERBYNET_ADDRESS:$DERBYNET_HTTP_PORT/derbynet/")
```

**A7. Look at both logs.** They are `server/var/timer-check/log-root/timer-<date>-<time>.log` and `server/var/timer-check/log-derbynet/timer-<date>-<time>.log`, with the time in UTC.

```bash
grep -E 'Connection established|Identified as|Assuming|message=IDENTIFIED|message=FINISHED' server/var/timer-check/log-*/timer-*.log
```

For each log it prints the address the jar used, the timer's name, and the times of each heat it sent. A timer that never answers has "Assuming" in place of "Identified as". The address in `log-derbynet` ends in `/derbynet/`. If it does not, the jar fell back to the root address: that is a failure of A6.

**A8. Make the copies to post.** A log holds the server's address and everything in `TIMER_OPTIONS`, passwords too. The copies take only the lines the record needs, chosen by their kind: the versions, the connection with its address cut, what the timer and the jar said to each other, and each heat's times. The options, the server's answers and the errors stay out.

```bash
(cd server/var/timer-check && rm -rf public && mkdir public && for log in log-*/timer-*.log; do
    sed -nE -e 's/^(\+[0-9:.]+I\t(Started at|derby-timer.jar version|os.name = ).*)$/\1/p' \
      -e 's#^(\+[0-9:.]+I\t(Attempting connection to|Trying URL variation|Connection established to) )[a-z]+://[^/]+(/(derbynet/)?)$#\1http://<address>\3#p' \
      -e '/^\+[0-9:.]+S\t/p' -e '/^\+[0-9:.]+H\t\t\t--> message=(IDENTIFIED|STARTED|FINISHED)(&|$)/p' "$log" > "public/${log/\//-}" || exit
  done &&
  { grep -nwF -e "$(hostname)" -e "$(id -un)" public/*.log || { echo "ready to post:" && ls public/*.log; }; })
```

- "ready to post:" and the names of the copies: attach the one of heat 1 and the one of heat 2 to the comment on #58, never the logs themselves. They are in `server/var/timer-check/public/`. If a folder has more than one log, A7 shows which has the heat: its line says `message=FINISHED`.
- A line with a number in it is a line to look at. If it names the computer or you, cut that in the copy.
- The copies still name the timer as it names itself, with its version, and for some timers a serial number.
- If a heat failed, look at the error in the log itself, and put it in your own words in the comment.

**A9. The jar's window (optional, #61).** This needs a computer with a screen and Java. If it says "java: command not found", install Java there or leave this out.

```bash
mkdir -p server/var/timer-check/log-window
(cd server/var/timer-check/log-window && java -jar ../jar/timer/dist/lib/derby-timer.jar)
```

A window opens. Compare it with `docs/timer-operation.md`, "derby-timer.jar", which says: type the server's address on the left, press "Connect", and pick the timer's port on the right. Type `http://<address>:8098/` in "Server URL": once it is connected, the left side says "Connected". Write down each difference. A picture of this window shows the address, so cut that before you post one. Close the window after. **Unproven** on the right side: the window ran with no serial port to pick.

## Part B: the browser timer (#50)

Unplug the timer from the server computer, and plug it into the laptop. The jar must be stopped.

Two routes give HTTPS. Take one:

- **Caddy**, from the compose file: B1 on. This is the route #827's PR ran.
- **Your own proxy** (D63), such as Nginx Proxy Manager: ["With your own proxy"](#with-your-own-proxy) below.

**B1. Trust the server's certificate,** on the laptop. There are two ways.

- Install the file. In Chrome, open `http://<address>:8098/derbynet-ca.crt`, which saves it. Open `chrome://certificate-manager`, press "Installed by you", then "Import" beside "Trusted Certificates", and choose the file. The list then shows "Caddy Local Authority" with a code. This was run in Chromium on Linux. **Unproven** on Windows, on a Mac and in Edge, which were not at hand: there, `docs/secure-contexts.md`, "Install it on a laptop", has the steps.
- Or accept the warning. Open `https://<address>:8458/`. Chrome says "Your connection is not private": press "Advanced", then "Proceed to". The browser timer works this way too.

If you installed it, print the start of its code on the server computer, and write it down. A race's own server has a certificate of the same name, and the clean-up must not delete that one.

```bash
(! env | grep -oE '^(DERBYNET|COMPOSE)_[A-Z_]*=' && root=$(DERBYNET_IMAGE=timer-check-server docker compose -p timer-check -f server/docker/compose.yaml --env-file server/var/timer-check/checked.env exec -T caddy cat /data/caddy/pki/authorities/local/root.crt) && [ -n "$root" ] &&
  sed '/-----/d' <<<"$root" | base64 -d | sha256sum | cut -c1-12)
```

It prints 12 letters and digits. If it prints words instead, the server is not up, or you are in another folder.

**B2. Open the browser timer.** On the laptop, type `https://<address>:8458/timer.php`. Log in as RaceCoordinator, with `doyourbest`. The page says "Please click to start scanning serial ports:".

- Type the address, with `https` and its port. The `http` page only says that this browser cannot connect a timer, and its link has the wrong port for this server.
- If the `https` page says so too, the browser is not Chrome or Edge.

**B3. Find the timer.** Press "Start Scanning". The browser lists the serial ports. Choose the timer's, and press "Connect". The page tries each kind of timer on it. The port and the timer that answers turn green, and the page says "OK". **Unproven** with a real port: a stand-in port in the page took the place of the browser's list.

- The browser's list names the server's address, so take no picture of it.
- A FastTrack P-series, and a NewBold DT, TURBO or DerbyStick, never answer: click the timer's name in the page's list. It turns green. Until its first times come, the page shows a yellow "?" in place of "OK", and the dashboard says "Timer: UNCONFIRMED". That is right for these timers.
- If the browser's list is empty, check the cable. "New Port" asks again.
- If it says "Another timer interface is running and competing with this window", the jar still runs. Stop it, and reload the page.
- If the port's line turns red, with "Failed to open serial port" below the box, the browser could not open the port. Another program holds the port, or on a Linux laptop it belongs to a group you are not in: `ls -l /dev/ttyUSB0` names the group, often `dialout`. **Unproven:** no real port was refused.

**B4. Race three heats** as in A4, with the browser timer's window in view. The page says "Last result: Lions & Tigers, heat" and the heat's number, with each lane's time. **Unproven** with cars: the fake timer page and the stand-in port raced heats here.

- For a timer that never answers, race the first heat at "Timer: UNCONFIRMED", as in A4. Once its times come, the dashboard says "Timer: Staging" for the next one.
- After each heat's times, wait ten seconds before you open the gate. The dashboard says "Timer: Staging" at once, but until then the browser timer drops the times of the next heat, and says nothing.
- If a heat's times do not show, put the cars back, close the gate, and race it again.

**B5. Check that the three results landed.**

1. On the race dashboard, "Lions & Tigers, Round 1" says "17 heats scheduled, 5 run.", or three more than before B4.
2. Open `https://<address>:8458/racer-results.php`. Each car of the three heats has a line such as "Heat 3 · Lane 1" with its time. The times are those on the timer's display, to three decimals.

**B6. Read the timer's model.** Open `https://<address>:8458/timer/`. "Timer" is its name, and "Identifier" what it says of itself, such as its version. For a timer that never answers, "Identifier" is `true`: write the model from its label. Write both into the record.

**B7. The window out of sight (optional, #61).** Race one more heat. Before the gate opens, bring another window in front, so that the browser timer's is wholly covered. Leave it there until the cars are down. **Unproven:** it needs a real desktop and a timer. Write down whether the dashboard shows the heat's times, and how long they took. Then try once more with the window minimized.

### With your own proxy

This runs the image on its own, beside the compose one, with an event of its own. It follows `docs/install-docker.md`, "Use your own proxy" and "Nginx Proxy Manager" (D63, D107), and is for a proxy on the server computer. **Unproven** from step 4 on: a stand-in proxy in Docker passed the login and opened the browser timer, but Nginx Proxy Manager and a real host name were not at hand.

1. Pick a host name for this check alone, such as `timer-check.example.org`, that reaches your proxy. Leave the race's own name and its Proxy Host as they are. This server has the default passwords, so use a name that only your own network can reach. If yours can be reached from the internet, change the passwords on "Roles and passwords" after step 3 and before step 4, and log in with yours in B2.
2. On the server computer, start the server on port 8099, with your host name in the first line:

   ```bash
   site=https://timer-check.example.org &&
     gateway=$(docker network inspect bridge -f '{{(index .IPAM.Config 0).Gateway}}') &&
     docker run -d --restart unless-stopped --name timer-check-proxy -p 8099:80 -v timer-check-proxy:/var/lib/derbynet \
       -e DERBYNET_TRUSTED_PROXIES="$gateway" -e DERBYNET_CSRF_TRUSTED_ORIGINS="$site" timer-check-server &&
     echo "forward to $gateway, port 8099"
   ```

   Run it once. If Docker says that the name "/timer-check-proxy" is already in use, the server is there: start it with `docker start timer-check-proxy`. To make it anew, with another host name or empty, first run `docker rm -f timer-check-proxy` and `docker volume rm timer-check-proxy`.

3. Fill it: run S5 with its last line changed to `' testing/timer-check 8099`.
4. In Nginx Proxy Manager, add a Proxy Host for the name. Scheme `http`, the address and port that step 2 printed, and a certificate for the name.
5. Take B2 to B7 with `https://<your host name>` in place of `https://<address>:8458`. The certificate needs no B1. The count in B5 starts at 0.

## Record

Before you post, look at each picture and each log for the server's address, your host name and the computer's name. Cut the browser's address bar off a picture. The blocks have no address in them: keep them so.

Paste this into a comment on #58, with the two copies of A8 attached:

```text
derby-timer.jar and a real timer on the Docker image (plan/notes/58-image-checklist.md)
Date:
Tester:
Image (git rev-parse --short HEAD, or the release's tag):
Timer's model and version:
A3 The jar connects at http://<address>/:             pass / fail
A4 One heat races there, with the timer's times:      pass / fail
A6 The jar connects at http://<address>/derbynet/:    pass / fail
A6 One heat races there, with the timer's times:      pass / fail
A7 The second log's address ends in /derbynet/:       pass / fail
A8 Copies of both logs attached:                      yes / no
A9 The window is as docs/timer-operation.md says (#61, optional):  yes / no / not run
   What differs:
Tickets for failures:
```

Paste this into a comment on #50:

```text
The browser timer and a real timer over HTTPS (plan/notes/58-image-checklist.md)
Date:
Tester:
Image (git rev-parse --short HEAD, or the release's tag):
Laptop and its system:
Browser and version:
HTTPS route:                                          Caddy / own proxy
B1 Certificate:                                       file installed / warning accepted / proxy's
B3 The timer is found:                                by the scan / by its name / fail
B4 Three heats race:                                  pass / fail
B5 Three results landed, with the timer's times:      pass / fail  (heats run before:  after: )
B6 Timer's model (Timer and Identifier):
B7 A heat lands with the window out of sight (#61, optional):  covered: yes / no   minimized: yes / no / not run
Tickets for failures:
```

## Clean up

**On the laptop:** if you installed the certificate, open `chrome://certificate-manager`, then "Installed by you". Delete the "Caddy Local Authority" whose code starts as you wrote down in B1, and no other. Delete the file `derbynet-ca.crt` too. If you installed it elsewhere, delete it there.

**On the server computer:** do this last, once the logs are posted. It deletes the server's event and certificate, the images, and the files `testing/` keeps of S5, with its login cookie.

```bash
docker rm -f timer-check-jar timer-check-proxy
docker volume rm -f timer-check-proxy
! env | grep -oE '^(DERBYNET|COMPOSE)_[A-Z_]*=' && DERBYNET_IMAGE=timer-check-server docker compose -p timer-check -f server/docker/compose.yaml --env-file server/var/timer-check/checked.env down --volumes
docker image rm timer-check-server timer-check-harness
server/tools/remove-prefix.sh timer-check
rm -f testing/output.curl testing/debug.curl testing/cookies.curl
```

"No such container" and "No such image" are fine: that part was not used, or is gone already. If it says "couldn't find env file", you are in another folder, or S2 has not passed: go to the root of the clone, do S1 and S2, and run it again.

Then check that nothing of it is left:

```bash
all=$(docker ps -a --format 'container {{.Names}}' && docker volume ls --format 'volume {{.Name}}' &&
  docker network ls --format 'network {{.Name}}' && docker images --format 'image {{.Repository}}') &&
  { grep -E ' timer-check([-_]|$)' <<<"$all" || { echo "nothing is left" && rm -rf server/var/timer-check; }; }
```

- "nothing is left" also removes the settings, the jar and the logs. If a line names something instead, run the first block again.
- The `caddy` and `mediamtx` images stay, since a race's install uses the same ones. So does a test release you pulled.
- With your own proxy, delete its Proxy Host too.
