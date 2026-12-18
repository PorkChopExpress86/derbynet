# Upgrade from the PHP server

Earlier versions of DerbyNet ran on PHP, in Docker, on Debian or a Raspberry Pi, on a Mac, or on Windows with the one-click download. This page moves the events of such a server into the new server, which runs in Docker (D3), and says how to go back to the old server if the move goes wrong.

## Before you start

- Do not upgrade in the week before a race. Move after a race, and try the new server out before the next one.
- The move is one way. The new server imports the old server's events, and nothing goes back. The old server's files are only read, so a rollback opens its events as they were before the move, and every change made in the new server after the import is lost.
- The import brings every event folder of the old server, and makes the event the old server had open the active one. It brings the roles and their passwords, the racer and car photos, the videos and timer logs, and the imagery and slides.
- It does not bring custom kiosk pages, since kiosk pages are built in only (D10): the import lists each one, and a kiosk that showed one shows the identify page. A database that is not SQLite is not imported (D4).
- When the old server locked its settings, set `DERBYNET_LOCK_SETTINGS=1` on the new server after the import, not before: the import refuses to run while it is set (D163).
- The steps start a new server. On a new server that already has events, back it up first, as [Back up and restore](install-docker.md#back-up-and-restore) says, and stop racing on it: the import refuses while a heat is racing, since it makes the old server's open event the active one, and it replaces the new server's roles with the old server's, unless the new server already has an event named as one of the old server's, when it leaves the roles as they are.
- Under the `postgres` profile, pass `--profile postgres` to each `docker compose` command on this page.

Where each install of the old server keeps its files:

| Install | Settings folder | Data folder |
|---|---|---|
| Docker | `/var/lib/derbynet` in the container | the same folder |
| Debian and Raspberry Pi | `/var/www/html/derbynet/local` | `/var/lib/derbynet` |
| Mac | `/Library/WebServer/Documents/derbynet/local` | the DerbyNet folder in your Public folder, ~/Public/DerbyNet |
| Windows one-click | `www\local` in the web server's folder of the one-click download | the `Data` folder beside the web server's folder |

The settings folder holds the database settings and the roles. The data folder holds a folder for each event, with its database and its photos.

The move has the same five steps on every install: back up the old server's folders, install the new server, import, check, and keep the old server ready to roll back. Read the section for your install below; the Debian, Mac and Windows sections end in [Start the new server and import](#start-the-new-server-and-import).

## Docker

The new server starts on a copy of the old server's data folder, never on the folder itself.

The old guide started the PHP image with `docker run`, with a folder of the computer as its data folder, such as `-v ~/Public/DerbyNet:/var/lib/derbynet`, and stopped it by deleting the container. Write down that folder. Then write down the old image's line in this list: its REPOSITORY, TAG, DIGEST and IMAGE ID. A rollback needs them:

```sh
docker image ls --digests
```

On Windows, run the commands below that write `derbynet-php.tgz` with `>`, or read it with `<`, in WSL, as [Back up and restore](install-docker.md#back-up-and-restore) says. In PowerShell, a `>` keeps the file byte for byte only in version 7.4 or later, and there is no `<`: restore with the `-v "${PWD}:/backup:ro"` form that section gives instead. Until the first full release, the new image has no `latest` tag: put the tag of the newest test release, such as `:v0.1.0-rc3`, after its name in these commands, as [Start DerbyNet](install-docker.md#start-derbynet) says.

### Back up a data folder of the computer

This is for an old server started as the old guide says, with `-v` naming a folder of the computer. If `docker ps` lists its container, delete the container, with its name from the last column in place of `eager_turing`. The folder stays:

```sh
docker ps
docker rm -f eager_turing
```

Back up the folder into a file, `derbynet-php.tgz`, with your folder in place of ~/Public/DerbyNet. Then go on to [Start the new server on the copy](#start-the-new-server-on-the-copy):

```sh
tar -czf derbynet-php.tgz -C ~/Public/DerbyNet .
```

### Back up a container you kept

This is for an old container you kept, stopped or running, that `docker ps -a` lists, such as one with a Docker volume as its data folder. Give it a name these steps can use, in place of `eager_turing` here, and stop it:

```sh
docker ps -a
docker rename eager_turing php-derbynet
docker stop php-derbynet
```

Back up its data folder into a file, `derbynet-php.tgz`. The command reads the folder through the old container, so it works the same for a folder on the computer and for a Docker volume:

```sh
docker run --rm --volumes-from php-derbynet:ro --entrypoint tar ghcr.io/porkchopexpress86/derbynet_server -C /var/lib/derbynet -czf - . > derbynet-php.tgz
```

### Start the new server on the copy

These commands need a new server that has never started, since the copy goes into its data volume, `derbynet_data`, and replaces what the volume holds under the same names. For a new server that already has events, skip to [If the new server already has events](#if-the-new-server-already-has-events).

Make a folder for the new server, with its `compose.yaml` and `.env`, as [Start DerbyNet](install-docker.md#start-derbynet) says, and put `derbynet-php.tgz` in it, but do not start the server yet. Create its containers, copy the backup into the new server's volume, and start it:

```sh
docker compose create
docker run --rm -i -v derbynet_data:/data --entrypoint tar ghcr.io/porkchopexpress86/derbynet_server -C /data -xzf - < derbynet-php.tgz
docker compose up -d
```

See what the import will do, then import:

```sh
docker compose exec -u derbynet server python manage.py migrate_from_php /var/lib/derbynet --dry-run
docker compose exec -u derbynet server python manage.py migrate_from_php /var/lib/derbynet
```

The old event folders stay in the volume beside the imported events. Then [check the import](#check-the-import).

### If the new server already has events

Back the new server up first, as [Back up and restore](install-docker.md#back-up-and-restore) says. Then unpack the old server's backup into a new folder named `php`, beside the new server's `compose.yaml`, and import it from there. The import keeps the new server's own imagery, slides and server address where the old server has the same ones:

```sh
mkdir php
tar -xzf derbynet-php.tgz -C php
docker compose cp php server:/tmp/php
docker compose exec -u derbynet server python manage.py migrate_from_php /tmp/php --dry-run
docker compose exec -u derbynet server python manage.py migrate_from_php /tmp/php
docker compose exec server rm -r /tmp/php
```

Then [check the import](#check-the-import).

### Roll back from Docker

The old data folder was only read. Stop the new server, then start the old server again. For a container you kept:

```sh
docker compose stop
docker start php-derbynet
```

For a data folder of the computer, start the old image on it again, as the old guide did, with your folder in place of ~/Public/DerbyNet, and in place of `OLD-IMAGE` the image you wrote down, as the next paragraph says:

```sh
docker run -d -p 80:80 -p 443:443 -v ~/Public/DerbyNet:/var/lib/derbynet -v /etc/localtime:/etc/localtime:ro OLD-IMAGE
```

For `OLD-IMAGE`, put the IMAGE ID you wrote down, while `docker image ls` still lists it. Otherwise put the REPOSITORY, an `@` and the DIGEST, which names the same image wherever a registry still holds it. Failing both, put the REPOSITORY, a `:` and the TAG you wrote down, which names whatever image the registry holds under that tag now, or LAST-PHP-TAG in place of the TAG, a placeholder for the tag the last PHP image is published under, with the last PHP release. Like the old guide, these commands give the old server no `--restart`, so start it again after a reboot.

When the old data folder is lost, restore the backup into a new volume, and start the old image on that:

```sh
docker volume create php-derbynet
docker run --rm -i -v php-derbynet:/data --entrypoint tar ghcr.io/porkchopexpress86/derbynet_server -C /data -xzf - < derbynet-php.tgz
docker run -d --name php-derbynet -p 80:80 -p 443:443 -v php-derbynet:/var/lib/derbynet -v /etc/localtime:/etc/localtime:ro OLD-IMAGE
```

## Debian and Raspberry Pi

**Do not upgrade or remove the old DerbyNet package with `apt`.** Its removal script deletes the database settings and the roles from `/var/www/html/derbynet/local` on every upgrade, before the new version installs, and the roles' passwords are then lost. There is no new DerbyNet package (D3): the new server runs in Docker. Back up first, and leave the package installed for a rollback.

Write down the old package's name and version, which this prints:

```sh
dpkg-query -W -f '${Package} ${Version}\n' | grep -i derbynet
```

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

The backup file belongs to root, since `sudo` wrote it, and keeps each file's owner. List what it holds with `sudo tar -tzf derbynet-php.tgz`.

A Raspberry Pi cannot run the new server (D21). Copy the `php` folder to the computer that will, such as on a USB drive. Then [start the new server and import](#start-the-new-server-and-import).

To roll back, stop the new server, and start nginx again:

```sh
docker compose stop
sudo systemctl enable --now nginx
```

When `/var/www/html/derbynet/local` was lost after all, put both folders back from the backup, with their owners:

```sh
sudo tar -xzf derbynet-php.tgz -C /
```

When the package itself is gone, install the version you wrote down again, with its name and version in place of `PACKAGE` and `VERSION`, then put the folders back the same way. This works only while the package's apt repository still carries that version:

```sh
sudo apt install PACKAGE=VERSION
```

## Mac

The old server ran in the Mac's own web server, Apache, or in MAMP. Quit MAMP, or turn Apache off, so the new server can take ports 80 and 443. On macOS 11 and earlier, the DerbyNet installer set Apache to start after every restart (`launchctl enable`); on later versions it turned Apache off, since they have no PHP, and the old server ran in MAMP. These two commands, from the installer's own `installer/mac/extras/maintenance/stop-apache.sh`, keep Apache off after a restart too, then stop it:

```sh
sudo launchctl disable system/org.apache.httpd
sudo apachectl stop
```

Back up the two folders, and copy them into a new `php` folder, as the Debian section does, with the Mac's folders. The backup file belongs to root there too:

```sh
sudo tar -czf derbynet-php.tgz /Library/WebServer/Documents/derbynet/local ~/Public/DerbyNet
mkdir php
sudo cp -a /Library/WebServer/Documents/derbynet/local php/local
sudo cp -a ~/Public/DerbyNet php/data
sudo chown -R "$(id -u):$(id -g)" php
```

Then [start the new server and import](#start-the-new-server-and-import).

To roll back, stop the new server and turn Apache on again, or start MAMP. The old folders were only read; when one was lost after all, put both back with `sudo tar -xzf derbynet-php.tgz -C /`, as on Debian.

```sh
docker compose stop
sudo launchctl enable system/org.apache.httpd
sudo apachectl start
```

## Windows one-click

Stop the old server's Apache in the one-click's controller, and close the controller, so the new server can take ports 80 and 443.

In File Explorer, make a folder named `php`. Copy into it the `local` folder, from `www` in the one-click's web server folder, and the `Data` folder beside the web server folder. Rename the copy of `Data` to `data`. Copy the `php` folder somewhere safe too, such as a USB drive: that is the backup.

Then [start the new server and import](#start-the-new-server-and-import), with the commands in PowerShell.

To roll back, stop the new server, then start Apache again in the one-click's controller:

```powershell
docker compose stop
```

## Start the new server and import

The Debian, Mac and Windows sections end here, with a `php` folder that holds `local` and `data`.

Install Docker, or Docker Desktop on a Mac or Windows, as [What you need](install-docker.md#what-you-need) says, and start the new server, as [Start DerbyNet](install-docker.md#start-derbynet) says. On a Mac or Windows, Docker Desktop cannot pass a USB timer into a container (D3), so connect the timer through the browser timer, as [Connect the timer](install-docker.md#connect-the-timer) says.

Put the `php` folder beside the new server's `compose.yaml`. From that folder, copy it into the server's container, see what the import will do, and import:

```sh
docker compose cp php server:/tmp/php
docker compose exec -u derbynet server python manage.py migrate_from_php /tmp/php/local --data-dir /tmp/php/data --dry-run
docker compose exec -u derbynet server python manage.py migrate_from_php /tmp/php/local --data-dir /tmp/php/data
docker compose exec server rm -r /tmp/php
```

The `-u derbynet` runs the import as the server's own user (D103). The dry run lists each event folder, the event that will be active, the roles, and each photo, video and log folder with the count of its files, and writes nothing. A photo folder it lists as not found was outside the old data folder, such as on a USB drive: copy it into the event's folder in the data folder of `php`, as `racers` for racer photos or `cars` for car photos, and copy the `php` folder in again. A second run imports only the events the first did not.

Then [check the import](#check-the-import).

## Check the import

- The import prints, for each event, the rows it read and the rows it imported, and a line for each photo it did not find.
- Open the new server, and log in with the old server's RaceCoordinator password: the roles came across.
- Open Set-Up, then "Events: copy, switch, archive, export": each old event is there, and the one the old server had open is active.
- Open the standings of an event you know well, and compare them with the old server's.

## Move one event with a snapshot

When you cannot reach the old server's folders, such as on a hosted server, but the old server still runs, move each event as a snapshot. A snapshot holds one event, the active one on the old server, with its photos.

On the old server, make the event active. Then save its snapshot with its photos, with your old server's address in place of `192.168.1.20`. The Docker image and the Windows one-click serve DerbyNet at the top of the address:

```sh
curl -f -o pack42.xml "http://192.168.1.20/action.php?query=snapshot.get&photos"
```

Debian, the Raspberry Pi and the Mac serve it under `/derbynet/`:

```sh
curl -f -o pack42.xml "http://192.168.1.20/derbynet/action.php?query=snapshot.get&photos"
```

On Windows, type `curl.exe` in PowerShell. With the wrong address, `-f` makes curl stop with an error instead of saving the error page. A good snapshot is a large file whose first line is `<?xml version="1.0" encoding="UTF-8"?>` and whose second starts `<snapshot>`; a text editor shows them. Then bring the file into the new server in one of two ways:

- In the browser, through Set-Up's "Snapshots", as [the database guide](database.md#a-snapshot) says. This replaces all the data of the new server's active event with the snapshot's. The server saves a snapshot of the event as it was first (D78). With `DERBYNET_LOCK_SETTINGS` set, Set-Up hides the snapshot import and refuses it (D163).
- As a new event, with the importer:

```sh
docker compose cp pack42.xml server:/tmp/pack42.xml
docker compose exec -u derbynet server python manage.py import_derbynet /tmp/pack42.xml --event "Pack 42 2025"
```

A snapshot leaves out the number of trophies of each class and rank, racer notes, check-in times, videos (D65), and the photos no racer points at. The old server's roles stay behind too: set the new server's passwords, as [Roles and passwords](roles-and-passwords.md) says.

## What was tried

The Docker section, for a data folder of the computer and for a container kept, its rollbacks with the old image's IMAGE ID, the import, and the snapshot's export at the top of the address and import ran as written against a PHP server and the new server in Docker on Linux, with other container, folder and volume names, and other ports (#789). The Debian section's backup, copy and restore ran in a Debian container holding a PHP server's folders, each `sudo` command as root. Not tried yet:

- the `systemctl` and `apt install` commands, which need a Debian computer with the old package, and the `/derbynet/` snapshot address of Debian and the Mac, read from their installers' web server settings;
- the Docker section's commands on Windows;
- the Mac section, on a Mac; its `launchctl` commands are read from the installer's scripts, not run;
- the Windows section, and the commands in PowerShell;
- the Set-Up snapshot import in a browser, which [the database guide](database.md#a-snapshot) describes;
- the old image named by REPOSITORY@DIGEST, and the last PHP image under LAST-PHP-TAG, which is not published yet.
