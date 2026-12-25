# Running a race

This guide walks through one race day from start to finish. The pack races two classes, Scouts and Outlaws. Each class races a first round, then a final for its top 4 (D11). One coordinator runs the whole day from a phone, and the pictures show the phone at 390 by 844. Pages that lay out differently on a computer have a second picture at 1280 by 800.

The pictures come from `server/tools/race_day_screens.py`, which plays this race day against a real server. Quoted words are the labels on the screen. [Quick reference](quick-reference.md) lists where to find each task.

## Before race day

Do these steps a day or more before the race. You need the server, but not the track or the timer. [Installing DerbyNet with Docker](install-docker.md) sets up the server.

### Start the event

Open the server's address in a browser. A new server opens Set-Up, at "Create or open an event". Type the event's name under "New event's name", and press "Start a new event".

![Set-Up on a new server, with no event yet](img/running-a-race/setup-new-event.png)

Starting the first event logs this browser in as RaceCoordinator. Each event keeps its own racers, results and photos. Set-Up, then "Events: copy, switch, archive, export", starts a later event, and can copy this one's settings, classes and awards (D14). It also switches between events, and archives or exports one (see [After the race](#after-the-race)).

### Log in, and change the passwords

The login page lists the roles for people: RaceCrew and RaceCoordinator. "Show all roles" adds the roles for devices. The buttons below them turn the browser into a kiosk, a replay kiosk or a camera.

![The login page](img/running-a-race/login.png)

Until each default password is changed, a yellow banner says so on every page. "Change passwords" in the banner opens Roles and passwords. Type a new password for Photo, RaceCrew and RaceCoordinator, and press "Change password" under each. [Roles and passwords](roles-and-passwords.md) says what each role may do.

![Roles and passwords](img/running-a-race/roles.png)

### Set the lanes

Set-Up's "Before race day" list opens the pages the next steps use.

![Set-Up, the Before race day list](img/running-a-race/setup-links.png)

Open Settings from Set-Up. Under "Track", type the number of lanes in "Lanes on the track". It saves as you leave the field. "Lanes in use" leaves a damaged lane out of new schedules.

![Settings, the Track section](img/running-a-race/settings-track.png)

### Import the roster

Set-Up, then "Import roster". Choose a spreadsheet or a `.csv` file with one racer per row. The page reads the first row as the column names, and picks a field for each column. Check each one under "Match the columns". This roster has a column for the class, which becomes the den.

![Import Roster, matching the columns](img/running-a-race/import-map.png)

Press "Preview" to see the rows and the new dens. Then press "Import".

![The import is done](img/running-a-race/import-done.png)

A racer who comes late is added at check-in, so the roster need not be complete. To practice with made-up racers instead, use Set-Up, then "Fake roster".

### Check the racing groups

Set-Up, then "Racing groups". Under "How racers are grouped", "By Den" makes each den race as its own group. Here that gives a Scouts group and an Outlaws group. "Speed trophies" sets how many speed awards go to the pack and to each den.

![Racing Groups on a phone](img/running-a-race/groups.png)

![Racing Groups on a computer](img/running-a-race/groups-desktop.png)

Tap a group's name to rename it. Drag a handle, or use the row's menu, to reorder the groups. "One group" and "Custom" are the other rules. Under them, each new den makes its own subgroup (D95).

### Set up the weigh-in

Settings, then "Weigh-in". Each den weighs its cars one of three ways: "No weigh-in", "Pass or fail", or "Recorded weight" (D8). Here the Scouts record each weight in ounces, with a 5 oz maximum. Press "Save" under the den. A car over the maximum still checks in, with a warning.

![Settings, the Weigh-in section](img/running-a-race/settings-weigh-in.png)

### Add the awards

The speed trophies need no setup. For a design award, open Judging, then "Edit awards", then "New award". Give it a name and a type, and press "Add award". Set-Up, then "Import awards", reads a list of awards from a file instead.

![The Awards Editor](img/running-a-race/awards-editor.png)

![The Awards Editor on a computer](img/running-a-race/awards-editor-desktop.png)

Here the pack adds "Best Design", which the families vote on (see [Online balloting](balloting.md)).

### Plan the rounds

Set-Up, then "Rounds playlist". The playlist is the order the rounds race in. Tap each round under "Rounds to add" to add it. A round 2 is a final: "How many racers go to this final?" sets how many of the round before it go on. Here each class sends its top 4.

![Adding the Scouts final](img/running-a-race/playlist-final-sheet.png)

Each round after the first has "Wait for operator" turned on. The playlist then holds between rounds, while the kiosks show the leaders, until you start the next round (D12). That pause is the intermission. "And then" can also change the kiosks' scene when a round ends.

![The playlist: Scouts round 1, the Scouts final, Outlaws round 1, the Outlaws final](img/running-a-race/playlist.png)

![The Rounds Playlist on a computer](img/running-a-race/playlist-desktop.png)

"Runs per lane", in a round's sheet, sets how many times each racer runs in each lane. Under "Scheduling", below the playlist, "Scheduling method and lanes" sets how heats are made, and which lanes they use.

## Set up on race day

### The network

Every phone, tablet, kiosk and the timer computer must reach the server. Bring your own Wi-Fi router, rather than rely on the building's network. The live camera at check-in, the browser timer and replay need the server's HTTPS address (see [Secure contexts](secure-contexts.md)).

### The timer

Plug the timer into a computer, and connect it with the browser timer. [Timer operation](timer-operation.md) covers the timer, the timer test, and the fake timer for practice. The race dashboard shows "Timer: CONNECTED" once it reports.

### Kiosks

A kiosk is any screen that shows the race: a TV, a projector, a second monitor. On that screen's browser, open `/kiosk.php`, or "Be a Kiosk" on the login page. No login is needed. Each kiosk appears on the Kiosk Dashboard.

Use one browser for each kiosk screen. One browser runs at most five kiosk pages, its tabs and windows counted together, on the server's `http://` address, which kiosks use ([Secure contexts](secure-contexts.md)). Chrome's address bar shows "Not secure" there in place of `http://`. The server's own `https://` address did not show this limit.

- If the kiosks say "Lost contact with the server: 0 (likely timeout). Trying again." and no page of the server loads in that browser, close one kiosk page. The other kiosks and the race dashboard come back within a few seconds. In Chrome, reloading a page does not help.
- For more than five on one computer, open the others in a private window: Chrome calls it Incognito. All of Chrome's private windows together run five more. So does a second Chrome profile, or another browser.
- A kiosk page counts wherever it opens: from "New kiosk window" or "Preview" on the Kiosk Dashboard, as Slideshow or Racers On Deck, and in the replay kiosk. The dashboards do not count.

The message comes about 20 seconds after the sixth page opens. A race dashboard in that browser stops updating too, and does not say so. The reason is that each open kiosk page keeps a connection to the server, and a browser opens only six at a time to one `http://` address.

![The Kiosk Dashboard on a phone](img/running-a-race/kiosks.png)

Tap a kiosk's "Name" and pick a name, such as Main. The scenes reach only named kiosks. A scene, such as Welcome or Racing, sets the page of every named kiosk at once. "Page" sets one kiosk's page by hand.

![Naming a kiosk](img/running-a-race/kiosk-name-sheet.png)

![The Kiosk Dashboard on a computer](img/running-a-race/kiosks-desktop.png)

### Replay

The replay kiosk records the finish line with a camera, and plays each heat back after it finishes. On the computer beside the track, log in as RaceCoordinator, and press "Replay Kiosk" on the login page. Choose the camera, then press "Proceed". Click the kiosk to come back to the setup. Right-click it to replay now.

![The replay setup on a computer](img/running-a-race/replay-setup-desktop.png)

Test the camera before racing. "Test this setting" records with the chosen camera, resolution and frame rate for a few seconds, and the table shows what arrived. "Find the best setting" tries 1920 × 1080 and 1280 × 720 at 60 fps, then 1920 × 1080, 1280 × 720 and 640 × 480 at 30 fps. It keeps the first that passes every check and remembers it. A setting passes when the camera sends its size and at least 90 percent of its frame rate, the computer records 90 percent of that rate, and the replay clip fits in the computer's memory. For the Remote Camera, the link must also lose under 1 percent of its packets and drop under 2 percent of the frames. The video goes straight from the phone to the replay computer, so the link measured is that path, not the server. With the Remote Camera, each setting connects again and waits up to 40 seconds for the picture to reach its size, and a setting that does not get there fails, so the whole test can take four minutes. The table's "Camera limited by" column says what held the phone back: CPU means its encoder could not keep up, and bandwidth means the link could not carry the video.

For moving cars, frame rate matters more than resolution: a replay plays at half speed by default, so a 60 fps clip shows 30 frames a second and a 30 fps clip 15. Motion blur comes from the camera's shutter time, so more light on the finish line gives sharper cars.

"Be a Camera" on the login page makes a phone the replay camera instead. "Replay settings" on the dashboard sets the replay's length, how many times it shows, and its playback speed. Settings, then "Replay", has the same settings. "Trigger Replay" on the dashboard plays the last heat again.

![Replay settings on the dashboard](img/running-a-race/dashboard-replay-settings.png)

## Check-in

The check-in crew logs in as RaceCrew on their phones, and opens Race Check-In. Find a racer by name or car number in the search field. The filters narrow the list by den, status and weigh-in.

![Race Check-In on a phone](img/running-a-race/checkin.png)

![Race Check-In on a computer](img/running-a-race/checkin-desktop.png)

For each racer, in the order the station works (D6):

1. Weigh the car. Type the weight beside "Weight" and press "Save". The card shows it, and the den's maximum.
2. Tap the car tile to take the car's photo. [Photo upload](photo-upload.md) shows the photo steps.
3. "Capture and check in" saves the photo and passes the racer at once. The "Passed" switch on the card does the same alone.

![A weighed car](img/running-a-race/checkin-weighed.png)

![The racer, passed, with the car photo](img/running-a-race/checkin-passed.png)

Tap a racer's name to change the name, the car name, the class or the car number. The sheet also weighs the car and takes the photos.

![A racer's sheet](img/running-a-race/checkin-racer-sheet.png)

A racer missing from the roster is added with "New racer". Choose the class first: the car number fills in with the class's next number. Press "Add racer".

![Adding a late racer](img/running-a-race/checkin-new-racer.png)

Other tools on the page:

- "Bulk" checks in a whole den at once, renumbers the cars, or changes award eligibility.
- "Phone QR" shows a code for a second phone to scan. That phone then checks racers in for 60 minutes, with no login.
- "Voting code" on each card is the racer's ballot (see [Online balloting](balloting.md)).

![Bulk changes](img/running-a-race/checkin-bulk.png)

![The QR code for a second phone](img/running-a-race/checkin-phone-qr.png)

Only passed racers are scheduled. When every car is in, the count at the top of the list reads "17 of 17 passed".

![Every racer passed](img/running-a-race/checkin-all-passed.png)

## Photos

The car photos are taken at check-in. Racer photos taken before the race, or by a photographer, go up in a batch on Racer Photos: press "Upload photos", then tap each photo and then its racer (D95). [Photo upload](photo-upload.md) shows each way, with pictures.

## Racing

The coordinator races from the Race Dashboard.

![The dashboard before the first heat](img/running-a-race/dashboard-ready.png)

### Start the playlist

Press "Start Playlist". The first round is scheduled, and its first heat is staged for the timer. The heat card shows each lane's racer.

![Scouts round 1, heat 1](img/running-a-race/dashboard-racing.png)

![The dashboard on a computer](img/running-a-race/dashboard-racing-desktop.png)

### Each heat

The starter drops the gate. The timer reports the times, the dashboard shows them, and the next heat is staged. The coordinator presses nothing.

![The first heat's times](img/running-a-race/dashboard-heat-result.png)

### The intermission

When a round ends, the playlist holds before the next one. The intermission card shows the round's leaders, and "Up next" names the next round. Present the leaders, then press "Start next round". The final takes the round's top 4.

![The intermission after Scouts round 1](img/running-a-race/dashboard-intermission.png)

The same card holds after the Scouts final, and after Outlaws round 1. The playlist ends after the Outlaws final.

![The last heat of the day](img/running-a-race/dashboard-done.png)

### Racing without the playlist

The playlist is optional. Under "Rounds", each round's card has "Schedule". Its sheet sets "Times each racer runs in each lane". "Schedule Only" then makes the round's heats, and "Schedule + Race" makes them and starts racing at once. A scheduled round that has not raced has "Unschedule". After a round, "Add New Rounds" makes a final or another round by hand.

![Scheduling a round from the dashboard](img/running-a-race/dashboard-schedule-sheet.png)

### When something goes wrong

- A car jumped the track: run the heat again. Once the heat has times, the button reads "Re-Run This Heat". When the next heat is already staged, it reads "Re-Run Previous". Either one discards the heat's results and races it again, and then reads "Reinstate Heat", which puts the results back.
- The timer missed a heat: "Manual results", type each lane's time (its place, when the race is scored by points), and press "Save results".
- A lane breaks: "Close a lane" reschedules the heats still to race on the open lanes.
- A racer arrives late: their card at check-in has "Add to round…". Or on the dashboard, "Not in the schedule", then "Preview and add".
- A round must race again: "Repeat Round" on its card. It deletes the round's results.
- "Previous" and "Next heat" move between heats. The switch on the heat card turns racing off and on.

![Manual results for a heat](img/running-a-race/dashboard-manual-results.png)

## Results

Results By Racer shows every racer's time in each heat and lane, with both photos. Anyone may open it, with no login (D5).

![Results By Racer](img/running-a-race/results.png)

Standings ranks the racers by average time. "Standings for" picks the pack, a den, or one round. Standings needs no login either.

![Standings](img/running-a-race/standings.png)

![Standings on a computer](img/running-a-race/standings-desktop.png)

## Awards

### Judging

Judging lists the awards and the racers. Tap an award to see the racers who can win it, then tap the winner (D95). Or tap a racer to give them an award.

![Judging](img/running-a-race/judging.png)

![Judging on a computer](img/running-a-race/judging-desktop.png)

![Choosing the winner of Most Creative](img/running-a-race/judging-award-sheet.png)

"Manage ballot" opens the vote on the design awards. [Online balloting](balloting.md) walks through it.

### Present the awards

Give one kiosk the "Award presentations" page on the Kiosk Dashboard. Then open Present Awards. Tap an award to put it on the kiosk, hidden. Tap "Reveal" to show the winner, and "Next award" to move on. "Clear the kiosk" leaves the kiosk empty.

![Present Awards](img/running-a-race/present.png)

![The winner, revealed](img/running-a-race/present-revealed.png)

![Present Awards on a computer](img/running-a-race/present-desktop.png)

![The award on the kiosk](img/running-a-race/kiosk-award-tv.png)

## After the race

Export Results downloads the roster, every result, each standings view and the awards. "Everything as .xlsx" and "Everything as .ods" give one sheet each. Each sheet also downloads alone as `.csv`, and the same data comes as JSON for other programs.

![Export Results](img/running-a-race/export.png)

Set-Up, then "Snapshots", then "Snapshot, complete", saves the whole event in one file. To bring one back, choose it under "Snapshot to import" and press "Import snapshot…". That replaces all of the event's data with the snapshot's.

![Set-Up, the Snapshots section](img/running-a-race/setup-snapshots.png)

Events, from Set-Up, lists every event. "Make active" switches to one, "Archive" puts one away, and "Export zip" saves one to move to another server.

![Events](img/running-a-race/events.png)

Retrospective lists the day's events in order, and checks the track for lane bias.

![Retrospective](img/running-a-race/retrospective.png)
