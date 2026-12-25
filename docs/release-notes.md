# Release notes for the Django server

This release replaces DerbyNet's PHP server with a new server built on Django. These notes are for anyone moving from the PHP server: what stays the same, what changed on purpose, and what is gone.

Each change names the decision behind it in parentheses. An ADR number is one of the architecture decisions in the repository's `server/docs/adr/` folder, a D number is a row of the owner decisions in `plan/owner-decisions.md`, and a number such as #56 is a ticket in the project's issue tracker.

Do not upgrade in the week before a race. Move to the new server when you have time to try a practice heat on it first.

## What stays the same

- The legacy contract stays, with no end date, at `/` and under `/derbynet/` (ADR-02). `/action.php`, `photo.php`, `slide.php`, `image.php`, `kiosk.php`, `post-timer-log.php`, the `timer-message` XML protocol, `index.php` and `timer.php` take the same request and response shapes; [the answers that differ](#for-authors-of-scripts-and-other-clients) are listed below.
- `derby-timer.jar` and the browser timer work as before, and every documented timer message is part of the contract (ADR-11, D17). The timer reads the role list before it logs in, so that list stays open to anyone (D23).
- An existing photo stand checks racers in and uploads photos through the same endpoints, and its `barcode` parameters still work (D13, D139).
- The Raspberry Pi kiosk and timer scripts reach the server through the same URLs (ADR-02, D63).
- Roles still share one password per role, with the same permission bits (ADR-07). Existing role passwords keep working after the move.
- The snapshot stays the same JSON-in-XML format, so a PHP snapshot loads into the new server (D57, D65).
- CSV roster import stays, and old DerbyNet SQLite event files import into the new server (D4).

## How you install and run it

- Docker is the only way to install DerbyNet, and the Debian server package, the Mac installer and the Windows one-click build are retired (ADR-14, D3). See [the install guide](install-docker.md).
- The image runs Python 3.14 and no other runtime: there is no PHP in it (ADR-03).
- The image is published at `ghcr.io/porkchopexpress86/derbynet_server` on each release tag (D89).
- SQLite is the default database, and Postgres works through a Compose profile (ADR-05, D1).
- One server holds every racing group and other events, one active at a time (D12). There is no hosted multi-group mode (D11).
- In the Compose install a Caddy container serves HTTPS, with its own certificate for the address in `DERBYNET_ADDRESS`, or one from Let's Encrypt when `DERBYNET_DOMAIN` is set (D107, D116). Kiosks, `derby-timer.jar` and Pi scripts keep using plain HTTP on port 80, which never redirects (D117).
- An old Docker volume's certificate files are served unchanged, so phones that trusted the old server need not trust it again (D107, D119).
- Behind a proxy of your own, set `DERBYNET_TRUSTED_PROXIES` to the address the proxy reaches the container from, so kiosks and ballots record each client's address rather than the proxy's (D118).
- The container runs as the host user that owns the data folder, so the files stay yours. `DERBYNET_UID` and `DERBYNET_GID` set it by hand, both or neither, from 1 to 2147483647 (D106, D108, D152).
- With `DERBYNET_UID` and `DERBYNET_GID` unset, a data folder whose group is 0, as `sudo mkdir` followed by `sudo chown $USER` leaves it, gets the image's own group, not yours (D109).
- With both unset, the container stops at start with one line naming that range when the data folder's owner, which it would take, has an id above 2147483647 (D162, D164).
- The server's time zone comes from the `DERBYNET_TIME_ZONE` or `TZ` environment variable, and no page sets it (D56).
- An upload can be up to 100M by default, so the server takes a 20 to 30 MB phone photo from the photo stand. `MAX_UPLOAD_SIZE` changes it (D90).
- The set-up health checks warn when the upload limit is too small for the photo stand's 30,000,000-byte file (D134).
- The image's management commands, such as `manage.py migrate_from_php`, refuse to run as root. Run them with `docker exec -u derbynet` (D103).
- A full backup is a copy of the data volumes, taken with the server stopped (D65, D120).

## Moving from the PHP server

- `manage.py migrate_from_php` moves a PHP install's events, roles and photos into the new server, and its dry run shows what it would do first. The move is one way: changes made in the new server do not go back to PHP (ADR-04).
- An event folder that links reach twice is imported once (D166).
- The `settings.lock` file is replaced by the `DERBYNET_LOCK_SETTINGS` setting, which `migrate_from_php` names when it finds the file (D163). With it set, the photo and video folders cannot be changed, and event management and snapshot import are hidden and refused, with a locked note in the set-up wizard's event step (D163, D165).
- New events keep their folders under `events/<slug>` in the data folder, not under a year and a name (D57).
- Loading a snapshot replaces the event of the same name with a new copy, so its ids change (D57). The snapshot leaves out videos, lane closures, allowed racers, the timer audit, racer notes, check-in times and trophy counts, and the restore page says so (D65).
- Before a purge, a Re-Initialize or a snapshot import, the server saves a snapshot of the event first, and keeps every one (D78).

## What is gone

- MS Access, ODBC data sources and every link to GPRM are removed. CSV roster import stays (ADR-06, D4).
- The Raspberry Pi timer and photo stand container images are dropped (D139). A Pi is not supported as the server (D21).
- Custom kiosk pages from the config folder no longer load. Only the built-in kiosk pages run (ADR-10, D10).
- Printables are removed: racer cards, labels, certificates and barcode car tags (D6). Check-in no longer scans barcodes, so find a racer by name or car number (D13).
- The XML replay-message protocol is gone, so external replay apps no longer connect. Only the browser replay page and the remote camera are supported (D9).
- The old operator URLs answer with a permanent redirect to the new pages (D20), and `/quickref.pdf` goes to the quick reference guide (D94).

## Logins and security

- Role passwords are stored hashed in the database (ADR-07). A race coordinator changes any role's password on [the roles page](roles-and-passwords.md), and the change applies to every event (D79).
- Every page warns while a role keeps its default password (D16).
- The replay page, the remote camera and the timer test page, which PHP left open to anyone, now need a login (D5, #15). The kiosk pages, standings, results by racer, the vote page and these guides stay open, as [the default roles](roles-and-passwords.md#the-default-roles) list in full (D5, D70, D86, D92).
- Standings no longer check a permission at all, so a pack can no longer hide them by taking the results permission from the anonymous role (D5, D24).
- The replay page, the remote camera, replay upload and the race dashboard need a login with racing control, as RaceCoordinator has (D9, D16).
- The security holes in the PHP server are closed: permission checks on every action, protection against forged requests from other sites, and no passwords in the server logs (#15).
- Ids are never reused. A deleted round, class or racer's id stays retired, so a new one gets a new number (ADR-12).
- On a phone the race dashboard and check-in have their own layouts, with a bottom menu fixed per role (D20, D64). The Photo role's menu holds More alone (D68).

## Check-in and the roster

- A check-in station can weigh each car. Each partition sets its weigh-in to none, pass or fail, or a recorded weight in grams, ounces or pounds, with an optional maximum (D8, D54).
- Car numbers are whole numbers, and the new pages show them padded to three digits, such as 042 (D47, D60).
- Each partition can have its own car number ranges, and check-in suggests the next free number. When every range is full, check-in asks for another range (D48).
- A racer's partition is picked from the existing partitions at registration and check-in (D34).
- A new partition makes its own subgroup, so there is no separate add-subgroup control (D95).
- Under the by-partition rule, renaming a subgroup also renames its group and its partition (D49). The pages hide the partition layer under that rule, since a group, its subgroup and its partition are the same thing there (D50).
- When a racer passes check-in while their group's round is running, check-in asks whether to add the car to the round (D36).
- A roster, award or results file imports all or nothing, and the page names each row that failed (D69). A results file's columns are matched by their header names (D71).
- Photo upload, assigning a photo and judging use taps instead of drag and drop (D95).

## Photos

- Photos are shown the right way up, from the camera's EXIF orientation, and the uploaded file is kept byte for byte with its rotation stored beside it (D61, #8).
- An upload must be an image with an image extension, within a size and pixel limit (D61).

## The timer

- Log the race-day timer laptop in as RaceCoordinator: the browser timer shows its Timer settings button only to a role with racing control (D53).
- A browser without Web Serial is sent to `/timer/no-serial/`, which says to use desktop Chrome or Edge. The old timer test page is split into the status page `/timer/` and the test page `/timer/test/` (D72).
- The fake timer page, `/timer/fake/`, opens for the Timer role, and shows its links to the race dashboard and the timer test only to a role that can open them (D96, D98).

## Racing

- A reschedule never changes the running heat or the staged heat (D34, D39).
- When every car in the running or the staged heat is taken off the roster, that heat stays in the schedule, and the race crew runs or skips it by hand (D39). It is let go once the race crew moves to another round and its own round has no heat after it (D40).
- A late racer joins a running round through check-in, or when the race coordinator presses Add to schedule after a preview. The car is fitted into the remaining heats (D32, D36, D39).
- A car keeps racing all its heats after its racer goes home. A car leaves its heats only when it is taken off the roster or its check-in is undone (D36, D37).
- The race coordinator can close a damaged lane during a round, which drops its times in that round and moves the remaining heats to the open lanes. The closure carries into later rounds until it is reopened (D36, D37, D45).
- A car with no time from the timer did not finish, and gets 9.999 seconds. The heat counts as run, so racing goes on (D42).
- Points racing scores each round out of the lanes it races on, so first place on a 4-lane track with one lane unused gets 3 points (D46).
- The timer sets the lane count only while no heats are scheduled. After that the dashboard shows the timer's count beside the race's (D74).
- Adjust schedule can now put a late or moved racer into an empty lane in a round's first heat, so some adjusted schedules have one heat fewer (D19, #65).
- When the timer reports zero for every lane that has a car, racing stops for a person to check, even when the empty lanes report nothing (#65).
- Once a heat of a final has run, the results of the round before it are locked for everyone but the race coordinator (D32, D41).

## Finals, the playlist and intermissions

- The playlist can wait for the race coordinator before a step, by default between rounds (D12). [Running a race](running-a-race.md) shows the intermission this makes.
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
- Kiosks switch scene together, within a second of the change (D21, ADR-15). A kiosk that misses the change shows it up to 5 seconds later, as PHP's kiosks do.
- Open at most five kiosk pages in one browser, counting its tabs and windows together, when the address starts with `http://`. With a sixth, no page of the server loads in that browser any more, the race dashboard included.
- The kiosk dashboard shows a thumbnail of each kiosk's page (D84).
- On the kiosk dashboard, the timer status card and the photo racer list, a tap that spans a refresh still taps its button (D102, D125, D156).
- On the kiosk dashboard, focus stays on the control after a refresh, and a held Enter taps its button once (D126, D127). A held Space taps on release only when released within one poll interval, and taps nothing after a longer hold (D131).
- In every sheet, such as the kiosk dashboard's and the scene editor's, an Enter or Space held down as the sheet opens or closes does nothing where the focus lands (D132).
- The on-deck page takes its lane count from the race's lane count (D73).

## Replay and the camera

- Replay needs a login, and each replay station picks its camera, size and frame rate with a live preview, and the browser remembers the choice for next time (D9).
- A replay clip starts a moment before the heat starts, ends a moment after the last car finishes, and is at most 12 seconds by default (D18, D159).
- The replay setup tests the camera and recommends a setting (D158, D160).
- The remote camera stops sending to a replay page that closes it, so the camera test can step down to a smaller size (D157).
- The remote camera works on a LAN with no internet when the replay STUN or TURN servers setting is left empty (D76).
- A camera's RTMP livestream can feed the replay page through the server (D161). See [live streaming](live-streaming.md).

## Events, settings and voting

- Events have their own management page, and a past event stays read-only until it is reopened (D81). A new event can copy settings, classes, awards, kiosk names and scenes from another, but never racers, results or photos (D14).
- Copying award definitions to a new event needs its classes and ranks copied too, and the events page says so (D81). Under `DERBYNET_LOCK_SETTINGS` the page hides the controls that create, switch, archive and reopen an event, and the server refuses them (D81, D163).
- The set-up wizard replaces the old set-up status list, and the settings page refuses a number outside its field's range (D80).
- Voting works through a voting code for each racer, shown as a QR code at check-in, and every phone that opens the same code edits the same one ballot (D86, D87, D93). The ballot password no longer gates voting; see [balloting](balloting.md).
- The vote page swaps between open and closed within its 5 s poll without reloading, and a refused vote shows a message that names the reason (D77).

## For authors of scripts and other clients

These answers on the legacy contract differ from the PHP server's.

- `stats` needs a login, where PHP answered anyone, and gives `race_info` only to a role with set-up rights, with its secrets left out (D16).
- A car number that is not a whole number, such as `A12`, is refused with `invalid-carnumber` (D60). When every car number range is full, check-in gets `range-full` with the partition id (D48).
- On a read-only event, every action a person takes answers `event-read-only`, and an event switch while racing answers `racing` (D81).
- For a racer id that names no racer, `racer.edit`, `photo.assign` and `photo.upload` answer `noracer` and `racer.pass` answers `notunique`, where PHP answered success. With no current heat, `classid` and `heat` read null, not -1 (D51).
- A failed `result.write` answers as JSON, and `poll.results` has no leading space and no numbered columns (D51).
- A pack-wide award lists `classid` and `rankid` as 0, never null, and `award.edit` refuses a `class_and_rank` that names no group or subgroup of the event (D58). Deleting a scene clears the playlist step and racing scene that named it (D58).
- A photo asked for at a size outside the allowed list gets the nearest allowed size, and an unknown photo repository fails (D61). `settings.list` reports `db-connection` as an empty string (D67).
- `timer-message`'s `IDENTIFIED` takes a `lane_count` from 1 to 32767 only, and ignores any other value with the same success reply (D99). Reading the timer state writes nothing: the 60-second timeout is written by the timer's next message (D100).
- `snapshot.get` writes every setting under its legacy key, and the racers' voting tokens as an extra column (D82, D87). Ids that settings and kiosks hold are mapped to the new rows on import (D83).
- A `message.send` payload is capped at 64 KiB (D59).

## Still to come before release

This section lists the work still open as these notes are written. The owner removes it at release.

- In the Docker image the kiosks do not switch scene together yet: each one shows a change up to 5 seconds later (D21, ADR-15), ticket #819.
- The upgrade guide for PHP users, with its snapshot path: ticket #789.
- Apple's browsers: the iPhone check in ticket #299 (D88, D147), and the paths Playwright's WebKit run skips, on a real Safari, in ticket #569.
- In ticket #52, the owner's look at every kiosk page on a real kiosk laptop, beside its recording (D170). In ticket #58, `derby-timer.jar` racing a heat against the container, a `GUNICORN_WORKERS` setting sized from the load run, and the developer set-up followed on a clean machine.
- Owner checks in other tickets: the browser timer racing three heats with a real serial timer (ticket #50, D147), and the install guide followed on a clean Linux machine, Mac and Windows machine (ticket #61). Ticket #37 holds the 30-minute load run and one run of the hardware checklist in `plan/notes/37-hardware-checklist.md`.
- In ticket #62: tagging the last PHP release and publishing its image, then deleting the PHP server, its installers, build targets and CI job, and the old websocket server. Before that come the rehearsal on five past-event databases, the rollback check with the tagged release, a Debian install that keeps its custom role passwords after the move, and each section of the upgrade guide followed by someone other than its author.
- The release candidate's final checks in ticket #62, among them these on real hardware: the browser timer over Web Serial racing a full round (D3), `derby-timer.jar` with a real timer, a kiosk laptop showing now racing (D63), the photo stand, replay from a phone camera, and a race day run from the playlist with an intermission (D12).
