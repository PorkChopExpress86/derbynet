# Upgrade from the PHP server

Earlier versions of DerbyNet ran on PHP, in Docker, on Debian or a Raspberry Pi, on a Mac, or on Windows with the one-click download. This page moves the events of such a server into the new server, which runs in Docker (D3), and says how to go back to the old server if the move goes wrong.

## Before you start

- Do not upgrade in the week before a race. Move after a race, and try the new server out before the next one.
- The move is one way. The new server imports the old server's events, and nothing goes back. The old server's files are only read, so a rollback opens its events as they were before the move, and every change made in the new server after the import is lost.
- The import brings every event folder of the old server, and makes the event the old server had open the active one. It brings the roles and their passwords, the racer and car photos, the videos and timer logs, and the imagery and slides.
- It does not bring custom kiosk pages, since kiosk pages are built in only (D10): the import lists each one, and a kiosk that showed one shows the identify page. A database that is not SQLite is not imported (D4).
- When the old server locked its settings, set `DERBYNET_LOCK_SETTINGS=1` on the new server after the import, not before: the import refuses to run while it is set (D163).
- Stop racing on the new server first, if it already has an event open: the import refuses while a heat is racing, since it makes the old server's open event the active one.

Where each install of the old server keeps its files:

| Install | Settings folder | Data folder |
|---|---|---|
| Docker | `/var/lib/derbynet` in the container | the same folder |
| Debian and Raspberry Pi | `/var/www/html/derbynet/local` | `/var/lib/derbynet` |
| Mac | `/Library/WebServer/Documents/derbynet/local` | the DerbyNet folder in your Public folder, ~/Public/DerbyNet |
| Windows one-click | `www\local` in the web server's folder of the one-click download | the `Data` folder beside the web server's folder |

The settings folder holds the database settings and the roles. The data folder holds a folder for each event, with its database and its photos.

The move has the same five steps on every install: back up the old server's folders, install the new server, import, check, and keep the old server ready to roll back. Each install's section below gives them.

## Docker

The new server starts on a copy of the old container's data folder, never on the folder itself.

Find the old container's name, in the last column of:

```sh
docker ps
```

Give it a name these steps can use, in place of `eager_turing` here, and stop it:

```sh
docker rename eager_turing php-derbynet
docker stop php-derbynet
```

Back up its data folder into a file, `derbynet-php.tgz`. The command reads the folder through the old container, so it works the same for a folder on the computer and for a Docker volume. On Windows, run this in WSL or in PowerShell 7.4 or later, as [Back up and restore](install-docker.md#back-up-and-restore) says:

```sh
docker run --rm --volumes-from php-derbynet:ro --entrypoint tar ghcr.io/porkchopexpress86/derbynet_server -C /var/lib/derbynet -czf - . > derbynet-php.tgz
```

Make a folder for the new server, with its `compose.yaml` and `.env`, as [Start DerbyNet](install-docker.md#start-derbynet) says, but do not start it yet. Create its containers, copy the old data folder into the new server's volume, and start it:

```sh
docker compose create
docker run --rm --volumes-from php-derbynet:ro -v derbynet_data:/to --entrypoint cp ghcr.io/porkchopexpress86/derbynet_server -a /var/lib/derbynet/. /to/
docker compose up -d
```

See what the import will do, then import:

```sh
docker compose exec -u derbynet server python manage.py migrate_from_php /var/lib/derbynet --dry-run
docker compose exec -u derbynet server python manage.py migrate_from_php /var/lib/derbynet
```

The old event folders stay in the volume beside the imported events. Then [check the import](#check-the-import).

To roll back, stop the new server and start the old container again. Its folder was only read:

```sh
docker compose stop
docker start php-derbynet
```

When the old container is gone, start the last PHP image, tagged LAST-PHP-TAG (a placeholder until the last PHP release is tagged), on the old folder, or on a new volume restored from `derbynet-php.tgz` as [Back up and restore](install-docker.md#back-up-and-restore) restores one.

## Debian and Raspberry Pi

**Do not upgrade or remove the old DerbyNet package with `apt`.** Its removal script deletes the database settings and the roles from `/var/www/html/derbynet/local` on every upgrade, before the new version installs, and the roles' passwords are then lost. There is no new DerbyNet package (D3): the new server runs in Docker. Back up first, and leave the package installed for a rollback.

Stop the old server, which runs in nginx, and keep it from starting again after a reboot. Any other web site on that nginx stops too:

```sh
sudo systemctl stop nginx
sudo systemctl disable nginx
```

Back up the two folders into a file, `derbynet-php.tgz`. Then, in a folder that has no `php` folder yet, copy them into a new folder named `php`, for the import, and make the copy yours:

```sh
sudo tar -czf derbynet-php.tgz /var/www/html/derbynet/local /var/lib/derbynet
mkdir php
sudo cp -a /var/www/html/derbynet/local php/local
sudo cp -a /var/lib/derbynet php/data
sudo chown -R "$(id -u):$(id -g)" php
```

A Raspberry Pi cannot run the new server (D21). Copy the `php` folder to the computer that will, such as on a USB drive.

Install Docker and start the new server, as [Install DerbyNet with Docker](install-docker.md) says. Then, from the folder that holds its `compose.yaml` and the `php` folder, [import the `php` folder](#import-the-php-folder).

To roll back, stop the new server, and start nginx again:

```sh
docker compose stop
sudo systemctl enable --now nginx
```

When `/var/www/html/derbynet/local` was lost after all, put both folders back from the backup, with their owners:

```sh
sudo tar -xzf derbynet-php.tgz -C /
```

When the package itself is gone, install the last PHP release, tagged LAST-PHP-TAG (a placeholder until it is tagged), then put the folders back the same way.

## Mac

Install Docker Desktop, as [What you need](install-docker.md#what-you-need) says. The old server ran in the Mac's own web server, Apache, or in MAMP. Quit MAMP, or stop Apache, so the new server can take ports 80 and 443:

```sh
sudo apachectl stop
```

Back up the two folders into a file, `derbynet-php.tgz`. Then, in a folder that has no `php` folder yet, copy them into a new folder named `php`, for the import, and make the copy yours:

```sh
sudo tar -czf derbynet-php.tgz /Library/WebServer/Documents/derbynet/local ~/Public/DerbyNet
mkdir php
sudo cp -a /Library/WebServer/Documents/derbynet/local php/local
sudo cp -a ~/Public/DerbyNet php/data
sudo chown -R "$(id -u):$(id -g)" php
```

Start the new server, as [Start DerbyNet](install-docker.md#start-derbynet) says. Then, from the folder that holds its `compose.yaml` and the `php` folder, [import the `php` folder](#import-the-php-folder).

Docker Desktop cannot pass a USB timer into a container (D3), so connect the timer through the browser timer, as [Connect the timer](install-docker.md#connect-the-timer) says.

To roll back, stop the new server and start Apache, or MAMP, again:

```sh
docker compose stop
sudo apachectl start
```

The old folders were only read. When one was lost after all, put both back from the backup with `sudo tar -xzf derbynet-php.tgz -C /`.

## Windows one-click

Install Docker Desktop, as [What you need](install-docker.md#what-you-need) says. Stop the old server's Apache in the one-click's controller, and close the controller, so the new server can take ports 80 and 443.

In File Explorer, make a folder named `php`. Copy into it the `local` folder, from `www` in the one-click's web server folder, and the `Data` folder beside the web server folder. Rename the copy of `Data` to `data`. Copy the `php` folder somewhere safe too, such as a USB drive: that is the backup.

Start the new server, as [Start DerbyNet](install-docker.md#start-derbynet) says. Then, in PowerShell, from the folder that holds its `compose.yaml` and the `php` folder, [import the `php` folder](#import-the-php-folder).

Docker Desktop cannot pass a USB timer into a container (D3), so connect the timer through the browser timer, as [Connect the timer](install-docker.md#connect-the-timer) says.

To roll back, stop the new server, then start Apache again in the one-click's controller:

```sh
docker compose stop
```

## Import the php folder

The Debian, Mac and Windows sections end here. From the folder that holds the new server's `compose.yaml` and the `php` folder, copy the folder into the server's container, see what the import will do, and import:

```sh
docker compose cp php server:/tmp/php
docker compose exec -u derbynet server python manage.py migrate_from_php /tmp/php/local --data-dir /tmp/php/data --dry-run
docker compose exec -u derbynet server python manage.py migrate_from_php /tmp/php/local --data-dir /tmp/php/data
docker compose exec server rm -r /tmp/php
```

The `-u derbynet` runs the import as the server's own user (D103). The dry run lists each event folder, the event that will be active, the roles, and each photo, video and log folder with the count of its files, and writes nothing. A photo folder it lists as not found was outside the old data folder, such as on a USB drive: copy it into the event's folder in the data folder of `php`, as `racers` for racer photos or `cars` for car photos, and copy the `php` folder in again. A second run imports only the events the first did not.

Under the `postgres` profile, pass `--profile postgres` to each `docker compose` command.

Then [check the import](#check-the-import).

## Check the import

- The import prints, for each event, the rows it read and the rows it imported, and a line for each photo it did not find.
- Open the new server, and log in with the old server's RaceCoordinator password: the roles came across.
- Open Set-Up, then "Events: copy, switch, archive, export": each old event is there, and the one the old server had open is active.
- Open the standings of an event you know well, and compare them with the old server's.

Developers can compare one event's standings and award winners in the two servers with `server/tools/event-parity.sh`, which [the server's README](../server/README.md) describes (#764).

## Move one event with a snapshot

When you cannot reach the old server's folders, such as on a hosted server, but the old server still runs, move each event as a snapshot. A snapshot holds one event, the active one on the old server, with its photos.

On the old server, make the event active. Then save its snapshot with its photos, with your old server's address in place of `192.168.1.20`:

```sh
curl -o pack42.xml "http://192.168.1.20/action.php?query=snapshot.get&photos"
```

On Windows, type `curl.exe` in PowerShell. Then bring the file into the new server in one of two ways:

- In the browser, through Set-Up's "Snapshots", as [the database guide](database.md#a-snapshot) says. This replaces all the data of the new server's active event with the snapshot's. The server saves a snapshot of the event as it was first (D78). With `DERBYNET_LOCK_SETTINGS` set, Set-Up hides the snapshot import and refuses it (D163).
- As a new event, with the importer:

```sh
docker compose cp pack42.xml server:/tmp/pack42.xml
docker compose exec -u derbynet server python manage.py import_derbynet /tmp/pack42.xml --event "Pack 42 2025"
```

A snapshot leaves out the number of trophies of each class and rank, racer notes, check-in times, videos (D65), and the photos no racer points at. The old server's roles stay behind too: set the new server's passwords, as [Roles and passwords](roles-and-passwords.md) says.

## What was tried

The Docker section, the import, and the snapshot's export and import ran as written against a PHP server and the new server in Docker on Linux, with other container and volume names (#789). The Debian section's backup, copy and restore ran in a Debian container holding a PHP server's folders, each `sudo` command as root. Not tried yet:

- the `systemctl` commands, which need a Debian computer running nginx;
- the Mac section, on a Mac;
- the Windows section, and the commands in PowerShell;
- the Set-Up snapshot import in a browser, which [the database guide](database.md#a-snapshot) describes;
- a rollback to the last PHP release, which is not tagged yet.
