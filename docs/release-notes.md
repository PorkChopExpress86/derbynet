# Release notes for the Django server

This release replaces DerbyNet's PHP server with a new server built on Django. These notes are for anyone moving from the PHP server: what stays the same, what changed on purpose, and what is gone. Each change names the decision behind it in parentheses: an ADR number is one of the architecture decisions in the repository's `server/docs/adr/` folder, and a D number is a row of the owner decisions in `plan/owner-decisions.md`.

Don't upgrade in the week before a race. Move to the new server when you have time to try a practice heat on it first.

## What stays the same

- The legacy contract stays, with no end date (ADR-02). `/action.php`, `photo.php`, `slide.php`, `image.php`, `kiosk.php`, `post-timer-log.php`, the `timer-message` XML protocol, `index.php` and `timer.php` take the same requests and give the same answers, at `/` and under `/derbynet/`.
- `derby-timer.jar` and the browser timer work as before (ADR-11). The timer reads the role list before it logs in, so that list stays open to anyone (D23). Every documented timer message is part of the contract (D17).
- An existing photo stand checks racers in and uploads photos through the same endpoints, and its `barcode` parameters still work (D13, D139).
- The Raspberry Pi kiosk and timer scripts reach the server through the same URLs (ADR-02, D63).
- Roles still share one password per role, with the same permissions (ADR-07). Existing role passwords keep working after the move.
- The snapshot stays the same JSON-in-XML format, so a PHP snapshot loads into the new server (D57, D65).
- CSV roster import stays, and old DerbyNet SQLite event files import into the new server (D4).

## How you install and run it

- Docker is the only way to install DerbyNet. The Debian server package, the Mac installer and the Windows one-click build are retired (ADR-14, D3). See [the install guide](install-docker.md).
- The image runs Python 3.14 and nothing else: there is no PHP in it (ADR-03).
- The image is published at `ghcr.io/porkchopexpress86/derbynet_server` on each release tag (D89).
- SQLite is the default database, and Postgres works through a Compose profile (ADR-05, D1).
- One server holds every racing group and other events, one active at a time (D12). There is no hosted multi-group mode (D11).
- HTTPS comes from a Caddy container in the Compose install. On a LAN it makes its own certificate for the address in `DERBYNET_ADDRESS`, and with `DERBYNET_DOMAIN` set it gets one from Let's Encrypt (D107, D116). Kiosks, `derby-timer.jar` and Pi scripts keep using plain HTTP on port 80, which never redirects (D117).
- An old Docker volume's certificate files are served unchanged, so phones that trusted the old server need not trust it again (D107, D119).
- The container runs as the host user that owns the data folder, so the files stay yours. `DERBYNET_UID` and `DERBYNET_GID` set it by hand, both or neither, from 1 to 2147483647 (D106, D108, D152).
- The server's time zone comes from the `DERBYNET_TIME_ZONE` or `TZ` environment variable, and no page sets it (D56).
- An upload can be up to 100M by default, so the server takes a 20 to 30 MB phone photo from the photo stand. `MAX_UPLOAD_SIZE` changes it (D90).
- The image's management commands, such as `manage.py migrate_from_php`, refuse to run as root. Run them with `docker exec -u derbynet` (D103).
- A full backup is a copy of the data volumes, taken with the server stopped (D65, D120).

## Moving from the PHP server

- `manage.py migrate_from_php` moves a PHP install's events, roles and photos into the new server, and its dry run shows what it would do first. The move is one way: changes made in the new server don't go back to PHP (ADR-04).
- An event folder that links reach twice is imported once (D166).
- The `settings.lock` file is replaced by the `DERBYNET_LOCK_SETTINGS` setting, which keeps the hosted settings lock. With it set, the photo and video folders can't be changed, and event management and snapshot import are hidden and refused (D163, D165). `migrate_from_php` says so when it finds a `settings.lock`.
- New events keep their folders under `events/<slug>` in the data folder, not under a year and a name (D57).
- Loading a snapshot replaces the event of the same name with a new copy, so its ids change (D57). The snapshot leaves out videos, lane closures, allowed racers, the timer audit, racer notes, check-in times and trophy counts, and the restore page says so (D65).
- Before a purge, a Re-Initialize or a snapshot import, the server saves a snapshot of the event first, and keeps every one (D78).

## What is gone

- MS Access, Windows data sources and every link to GPRM are removed. CSV roster import stays (ADR-06, D4).
- The Raspberry Pi timer and photo stand container images are dropped (D139). A Pi is not supported as the server (D21).
- Custom kiosk pages from the config folder no longer load. Only the built-in kiosk pages run (ADR-10, D10).
- Printables are removed: racer cards, labels, certificates and barcode car tags (D6). Check-in no longer scans barcodes; find a racer by name or car number instead (D13).
- The XML replay-message protocol is gone, so external replay apps no longer connect. Only the browser replay page and the remote camera are supported (D9).
- The old operator URLs answer with a permanent redirect to the new pages (D20), and `/quickref.pdf` goes to the quick reference guide (D94).

## Logins and security

- Role passwords are stored hashed in the database (ADR-07). A race coordinator changes any role's password on the roles page, and the change applies to every event (D79). See [roles and passwords](roles-and-passwords.md).
- Every page warns while a role keeps its default password (D16).
- Most pages now need a login. The kiosk pages, standings, results by racer, the vote page, these guides and the data they fetch stay open (D5, D70, D86, D92). Standings are now public (D5, D24). [Roles and passwords](roles-and-passwords.md#the-default-roles) lists every open page.
- The replay page, the remote camera, replay upload and the race dashboard need a login with racing control, as RaceCoordinator has (D9, D16).
- The security holes in the PHP server are closed: permission checks on every action, protection against forged requests from other sites, and no passwords in the server logs (#15).
- Ids are never reused. A deleted round, class or racer's id stays retired, so a new one gets a new number (ADR-12).

## Check-in and the roster

- A check-in station can weigh each car. Each partition sets its weigh-in to none, pass or fail, or a recorded weight in grams, ounces or pounds, with an optional maximum (D8, D54).
- Car numbers are whole numbers, and the new pages show them padded to three digits, such as 042 (D47, D60).
- Each partition can have its own car number ranges, and check-in suggests the next free number. When every range is full, check-in asks for another range (D48).
- A racer's partition is picked from the existing partitions at registration and check-in (D34).
- When a racer passes check-in while their group's round is running, check-in asks whether to add the car to the round (D36).
- A roster, award or results file imports all or nothing, and the page names each row that failed (D69). A results file's columns are matched by their header names (D71).
- Photo upload, assigning a photo and judging use taps instead of drag and drop (D95).

## Photos

- Photos are shown the right way up, from the camera's EXIF orientation, and the uploaded file is kept byte for byte. A rotation is stored beside it (D61, #8).
- An upload must be an image with an image extension, within a size and pixel limit (D61).

## Racing

- A reschedule never changes the running heat or the staged heat (D34, D39).
- A late racer joins a running round through check-in, or when the race coordinator presses Add to schedule after a preview. The car is fitted into the remaining heats (D32, D36, D39).
- A car keeps racing all its heats after its racer goes home. A car leaves its heats only when it is taken off the roster or its check-in is undone (D36, D37).
- The race coordinator can close a damaged lane during a round. Its times in that round are dropped, the remaining heats move to the open lanes, and the closure carries into later rounds until it is reopened (D36, D37, D45).
- A car with no time from the timer did not finish, and gets 9.999 seconds. The heat counts as run, so racing goes on (D42).
- Points racing scores each round out of the lanes it races on, so first place on a 4-lane track with one lane unused gets 3 points (D46).
- The timer sets the lane count only while no heats are scheduled. After that the dashboard shows the timer's count beside the race's (D74).
- Adjust schedule can now put a late or moved racer into an empty lane in a round's first heat, so some adjusted schedules have one heat fewer (D19, #65).
- When the timer reports zero for every lane that has a car, racing stops for a person to check, even when the empty lanes report nothing (#65).
- Once a heat of a final has run, the results of the round before it are locked for everyone but the race coordinator (D32, D41).

## Finals, the playlist and intermissions

- The playlist can wait for the race coordinator between steps, by default between rounds, while the kiosks show the leaders (D12).
- Setting up a final always asks how many racers go to it (D43).
- A racer who missed round 1 can ask at check-in for a place in the final, and the race coordinator allows or declines (D32, D44).
- A waiting final with no heat run is rebuilt from the standings whenever the results of the round before it change (D27, D135, D141, D144).
- A final with fewer than 2 racers keeps the intermission open with a message, and the race coordinator skips the final or changes the cut (D28).
- The first result on a waiting final closes the intermission (D136, D143).
- A timer test during an intermission leaves the intermission open and racing off (D142, D145).

## Awards

- Each racer has two award settings: not eligible for any award, and the new not eligible for speed awards. A racer who is not eligible shows on the standings with their times, marked, and gets no place number (D33, D35).
- Every award lists the partitions it can go to, all partitions by default, so a Parents or Siblings partition can be left out of fastest in the pack (D35, D38).
- A final's cut skips a racer who cannot win that group's speed awards (D34).

## Kiosks

- The built-in kiosk pages are rebuilt with new looks and animations (ADR-10, D10, D62, D66).
- The kiosk dashboard shows a thumbnail of each kiosk's page (D84).
- The on-deck page takes its lane count from the race's lane count (D73).

## Replay and the camera

- Replay needs a login, and each replay station picks its camera, size and frame rate with a live preview and remembers the choice (D9).
- A replay clip starts a moment before the heat starts, ends a moment after the last car finishes, and is at most 12 seconds by default (D18, D159).
- The replay setup tests the camera and recommends a setting (D158, D160).
- The remote camera works on a LAN with no internet when the replay STUN or TURN servers setting is left empty (D76).
- A camera's RTMP livestream can feed the replay page through the server (D161). See [live streaming](live-streaming.md).

## Events, settings and voting

- Events have their own management page. A past event stays read-only until it is reopened, and a new event can copy settings, classes, awards, kiosk names and scenes from another, but never racers, results or photos (D14, D81).
- The set-up wizard replaces the old set-up status list, and the settings page refuses a number outside its field's range (D80).
- Voting works through a voting code for each racer, shown as a QR code at check-in. Every phone that opens the same code edits the same one ballot, and the ballot password no longer gates voting (D86, D87, D93). See [balloting](balloting.md).

## For authors of scripts and other clients

These changes show on the legacy contract. The decision named on each line gives the details.

- `query=standings` answers anyone, with no login (D24).
- A car number that is not a whole number, such as `A12`, is refused with `invalid-carnumber` (D60).
- A new range-full answer, `range-full` with the partition id, comes from check-in when every car number range is full (D48).
- On a read-only event, every action a person takes answers `event-read-only`, and an event switch while racing answers `racing` (D81).
- Accepted wire differences in racers, schedules, results and polls (D51), awards and scenes (D58), photos and slides (D61), database admin and settings (D67), and the timer's `IDENTIFIED` lane count (D99).
- Reading the timer state writes nothing. The 60-second timeout is written by the timer's next message (D100).
- `snapshot.get` writes every setting under its legacy key, and the racers' voting tokens as an extra column (D82, D87). Ids that settings and kiosks hold are mapped to the new rows on import (D83).
- Kiosk and scene parameters are stored as the text the client sent, and a `message.send` payload is capped at 64 KiB (D59).
- `stats` needs a login (D16). `poll.coordinator` stays open to anyone (D52).

## Still to come before release

- Kiosks that switch scenes together within a second, through push updates (D21, ADR-15), wait on #56. Until then each kiosk polls the server. #62 deletes the old websocket server, extras/websocket/ws-server.js.
- #52 and #58 stay open for their checks on real hardware: recordings of every kiosk page on a kiosk laptop (D63), and `derby-timer.jar` racing a heat against the container.
