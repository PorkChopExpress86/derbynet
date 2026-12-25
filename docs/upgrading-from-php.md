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
| Docker | `/var/lib/derbynet` in the container, for images built since 2022-05-29; `/var/www/html/local` in the container for older ones | `/var/lib/derbynet` in the container, a folder of the computer or a Docker volume |
| Debian and Raspberry Pi | `/var/www/html/derbynet/local` | `/var/lib/derbynet` |
| Mac | `/Library/WebServer/Documents/derbynet/local` | the DerbyNet folder in your Public folder, ~/Public/DerbyNet |
| Windows one-click | `www\local` in the web server's folder of the one-click download | the `Data` folder beside the web server's folder |

The settings folder holds the database settings and the roles. The data folder holds a folder for each event, with its database and its photos.

The move has the same five steps on every install: back up the old server's folders, install the new server, import, check, and keep the old server ready to roll back. Read the section for your install below; the Debian, Mac and Windows sections end in [Start the new server and import](#start-the-new-server-and-import).

## Docker

The new server starts on a copy of the old server's data folder, never on the folder itself. Keep the old container, stopped, until the import is checked and the new server has run a race, and do not delete it with `docker rm`: older images keep the roles inside the container, and a Docker volume left with no container goes with the next `docker volume prune`.

On Windows, run every command of this section in WSL, from the first one, as [Back up and restore](install-docker.md#back-up-and-restore) says: the parentheses, `chmod`, `ls`, `tar` and `<` are WSL's, and PowerShell fails on them. There a folder such as C:\Users\pat\DerbyNet is /mnt/c/Users/pat/DerbyNet. Until the first full release, the new image has no `latest` tag: put the tag of the newest test release, such as `:v0.1.0-rc3`, after its name in these commands, as [Start DerbyNet](install-docker.md#start-derbynet) says.

The old guide's other setup, a container published on 127.0.0.1:8000, the computer's own address only, behind your own web site, is not covered here. Its steps are the same, but its snapshot address is your site's path for DerbyNet, and its rollback publishes `-p 127.0.0.1:8000:80` again, as it did, in place of `-p 80:80 -p 443:443`, so the old server stays off the network.

### Find the old container and its data folder

List every container, running or stopped, newest first. The old server's shows the PHP image in the IMAGE column, when it was made in the CREATED column, and its name in the last column:

```sh
docker ps -a
```

The old guide's `docker run` makes a new container each time, so the list may show several. Do not delete any of them until the import is checked. Which ones you need depends on where each kept its data, which its mounts, below, show:

- Containers started with the same `-v` folder of the computer share that one data folder: use the newest. With an image older than 2022-05-29, each container also kept its own roles, and the newest holds the ones you set last.
- Containers started with no `-v` each have a Docker volume of their own, holding only the events run in that container. Back up every one, and import them together, as [Several volumes](#several-volumes) says.

When the list has none, the container was deleted, as the old guide's way of stopping it does. Write down the old image, with `docker image ls --digests` below, and skip the rest of this step. With an image older than 2022-05-29, the roles went with the container, and the import brings the events without them.

- With a `-v` folder, such as `-v ~/Public/DerbyNet:/var/lib/derbynet`, the data is in that folder: follow [Back up a data folder of the computer](#back-up-a-data-folder-of-the-computer), without its `docker stop`.
- With no `-v`, each deleted container left its Docker volume behind, with no name but a long number, and `docker volume prune` deletes such volumes: do not run it until every volume you need is imported and checked. List them, and follow [Several volumes](#several-volumes) for each one that holds DerbyNet's folders:

```sh
docker volume ls -f dangling=true
```

When the list shows the old container, give the newest one a name these steps use, with its own name in place of `OLD-CONTAINER`, and print its mounts. Print the others' mounts too, with their names in place of `php-derbynet`:

```sh
docker rename OLD-CONTAINER php-derbynet
docker inspect -f '{{json .Mounts}}' php-derbynet
```

The mount whose Destination is /var/lib/derbynet is the data folder. With `"Type":"bind"`, its Source is a folder of the computer, and your backup is [Back up a data folder of the computer](#back-up-a-data-folder-of-the-computer). With `"Type":"volume"`, its Name is a Docker volume: for one container, your backup is [Back up a container you kept](#back-up-a-container-you-kept); for several containers with different volumes, it is [Several volumes](#several-volumes). Before any of them, do the next two steps.

Write down the old image's line in this list, its REPOSITORY, TAG, DIGEST and IMAGE ID, for a rollback:

```sh
docker image ls --digests
```

Then copy the old container's settings folder out, from a folder that has no `derbynet-local` yet, beside where you will keep the backup. An image built from the project's sources before 2022-05-29 kept the database settings and the roles there, inside the container, not in the data folder. Which published image tags are that old is not known here. The copy holds the roles' passwords, and `docker cp` gives it the container's open modes, so the `chmod` keeps it to you:

```sh
docker cp php-derbynet:/var/www/html/local derbynet-local
chmod -R go-rwx derbynet-local
ls derbynet-local
```

The `ls` shows whether the folder holds config-database.inc, which picks the import below. A newer image leaves the folder empty, or has none, when `docker cp` says it cannot find it, and keeps the settings in the data folder.

### Back up a data folder of the computer

Stop the old container, if there is one, and keep it. When a backup command fails, start it again with `docker start php-derbynet` until you have fixed the failure. Then back up the folder into a file, `derbynet-php.tgz`, with your folder in place of ~/Public/DerbyNet. The `umask 077` keeps the file to you, since it holds the roles' passwords, and stays inside the parentheses, so the commands after it make files as usual:

```sh
docker stop php-derbynet
( umask 077; tar -czf derbynet-php.tgz -C ~/Public/DerbyNet . )
```

Then go on to [Start the new server on the copy](#start-the-new-server-on-the-copy).

### Back up a container you kept

Stop the old container, and back up its data folder into a file, `derbynet-php.tgz`. When the backup command fails, start the container again with `docker start php-derbynet` until you have fixed the failure. The command reads the folder through the old container, so it works the same for a folder on the computer and for a Docker volume. The `umask 077` works as in the section before:

```sh
docker stop php-derbynet
( umask 077; docker run --rm --volumes-from php-derbynet:ro --entrypoint tar ghcr.io/porkchopexpress86/derbynet_server -C /var/lib/derbynet -czf - . > derbynet-php.tgz )
```

### Several volumes

Here every volume is backed up into a file of its own, and all of them are unpacked into one folder for a single import, so that every year's events come across. Two events of the same name in different years are then imported as two, with the year added to the name; in separate imports, the second would be skipped as already there.

The order matters, and nothing warns when it is wrong: the volume unpacked last gives the import its roles, its active event and its server address, so the newest must go last. The `imagery` and `slides` folders of every volume come together, and where two hold a file of the same name, the last one's copy is kept. Newest here means the volume Docker made last: when you started an older container again and used it after a newer one, put that older one's volume last instead, and in every case check the active event and the roles after the import, as [Check the import](#check-the-import) says. Print when Docker made each volume, with the volume's Name, from its container's mounts, or its number, from `docker volume ls`, in place of `VOLUME`, and number them from 1 for the oldest:

```sh
docker volume inspect -f '{{.CreatedAt}}' VOLUME
```

Stop the old container that `docker ps` shows running. For each volume, list its events' database files, most as /data/YEAR/EVENT/derbynet.sqlite3, and an event made by hand as /data/YEAR/EVENT/EVENT.sqlite3, then back it up into its own file, with its number in place of the 1 of `derbynet-php-1.tgz`. A volume that lists none holds no event. The `umask 077` works as in [Back up a data folder of the computer](#back-up-a-data-folder-of-the-computer). When a backup command fails, start the container you stopped again, with `docker start` and its name, until you have fixed the failure. Every old container publishes ports 80 and 443, so only one runs at a time:

```sh
docker run --rm -v VOLUME:/data:ro --entrypoint find ghcr.io/porkchopexpress86/derbynet_server /data -name '*.sqlite3'
( umask 077; docker run --rm -v VOLUME:/data:ro --entrypoint tar ghcr.io/porkchopexpress86/derbynet_server -C /data -czf - . > derbynet-php-1.tgz )
```

When two volumes list the same YEAR and EVENT, they hold two different events in one folder name, and unpacking both would mix their files. Leave that one folder out of the volume you do not need it from, with `--exclude` and the folder as the file lists it, such as ./2026/Pinewood, in the unpacking below, as the first `tar` line there shows; a file's other events still come. Do not leave a whole file out for this: that leaves out every event in it, and the dry run does not say so. To keep the other event too, start the old image on its volume, as [Roll back from Docker](#roll-back-from-docker) says, and move it with a snapshot, as [Move one event with a snapshot](#move-one-event-with-a-snapshot) says.

With an image older than 2022-05-29, each container kept its own settings and roles in its settings folder. Copy the newest container's out as `derbynet-local`, as [Find the old container and its data folder](#find-the-old-container-and-its-data-folder) says: the import reads that one. Copy the others' too, with their names in place of `php-derbynet` and a folder of their own, such as `derbynet-local-1`, to keep their roles. The settings of a deleted container are gone.

Then start the new server, as [Start DerbyNet](install-docker.md#start-derbynet) says, and put the files beside its `compose.yaml`. List each file's event folders in the form `--exclude` takes:

```sh
tar -tzf derbynet-php-1.tgz | grep sqlite3
```

Unpack the files, in order, oldest first, into one new folder named `php`, with one `tar` line for each file. The first `tar` line here leaves out one event folder, ./2026/Pinewood of the first file; the second unpacks a file whole. Copy the block whole, since each `&&` runs the next command only when the one before it worked:

```sh
mkdir -m 700 php &&
( umask 077; tar --no-same-owner --no-same-permissions --exclude ./2026/Pinewood -xzf derbynet-php-1.tgz -C php ) &&
( umask 077; tar --no-same-owner --no-same-permissions -xzf derbynet-php-2.tgz -C php )
```

Only you can enter the folder that `mkdir -m 700` makes, since the files in it hold the roles' passwords. The `umask 077` and the two `--no-same` options keep it so, where a plain `tar` can give it the open mode of the old data folder. When `mkdir` says the folder exists, from an earlier try, nothing was unpacked. When `tar` stops, such as on a full disk, the folder is incomplete. Either way, rename the folder, and run the block again.

Then follow [If the new server already has events](#if-the-new-server-already-has-events) from its `docker compose cp php server:/tmp/php` on, without the block before it, which unpacks one file. A server that has never started has no events to back up first. Compare the events its dry run lists with the ones the volumes listed, and stop before the real import when one is missing.

### Start the new server on the copy

These commands need a new server that has never started, since the copy goes into its data volume, `derbynet_data`, and replaces what the volume holds under the same names. For a new server that already has events, skip to [If the new server already has events](#if-the-new-server-already-has-events).

Make a folder for the new server, with its `compose.yaml` and `.env`, as [Start DerbyNet](install-docker.md#start-derbynet) says, and put `derbynet-php.tgz` in it, and `derbynet-local` if you made one, but do not start the server yet. Create its containers, copy the backup into the new server's volume, and start it:

```sh
docker compose create
docker run --rm -i -v derbynet_data:/data --entrypoint tar ghcr.io/porkchopexpress86/derbynet_server -C /data -xzf - < derbynet-php.tgz
docker compose up -d
```

Then import, in one of two ways, by whether `derbynet-local` holds config-database.inc. Run only the one that fits: a first import of the events makes a second one leave the roles, and every event, as the first left them. Before the real import, read the dry run's roles line, as [Check the roles before the import](#check-the-roles-before-the-import) says.

When `derbynet-local` holds config-database.inc, copy it into the server's container, give it to the server's user, see what the import will do with it as the settings folder, import, and remove the copy:

```sh
docker compose cp derbynet-local server:/tmp/derbynet-local
docker compose exec server chown -R derbynet /tmp/derbynet-local
docker compose exec -u derbynet server python manage.py migrate_from_php /tmp/derbynet-local --data-dir /var/lib/derbynet --dry-run
docker compose exec -u derbynet server python manage.py migrate_from_php /tmp/derbynet-local --data-dir /var/lib/derbynet
docker compose exec server rm -r /tmp/derbynet-local
```

Otherwise, when there is no `derbynet-local`, or it holds no config-database.inc, see what the import will do, then import:

```sh
docker compose exec -u derbynet server python manage.py migrate_from_php /var/lib/derbynet --dry-run
docker compose exec -u derbynet server python manage.py migrate_from_php /var/lib/derbynet
```

The old event folders stay in the volume beside the imported events. Then [check the import](#check-the-import).

### Check the roles before the import

The dry run says what happens to the roles, in one line:

- "roles from", then the old roles, one a line: the import replaces the new server's roles with these.
- "keeping the roles this server has": the folder holds no config-roles.inc, and the import keeps the new server's roles.
- "roles left as they are", with an event's name: the new server has an event of that name, and keeps its own roles.

When the server's user cannot read the folder, the dry run stops with exit code 1 and a line that starts "CommandError: this server's user cannot read", and the import stops the same way, before it writes anything. The line names the first file the import tried, which the folder may not hold, then the folder to fix. The same line stops the import, inside a folder it can read, at a config-url, a file in imagery or slides, or an event's only database file that it cannot read, and at a folder such as kiosks, imagery, slides or a year folder that it cannot list or cannot search, or an event folder that it cannot search, and names that file or folder both times. It stops the same way at a photo, video or log folder an event names when it cannot search a folder above that folder, as at mode 644, and names the photo, video or log folder, then the first folder on the way to it that it cannot search, which can be several folders up or, through a link, a folder the link leads into, as in "CommandError: this server's user cannot read /root/photos: check the owner and mode of /root and of the folders above it". The `chown` and `chmod` steps below reach only /var/lib/derbynet and the copy under /tmp: for a folder outside them, whoever owns it, run `docker compose exec server chmod a+x` with the folder the line names, such as `docker compose exec server chmod a+x /root`, which lets every user search it, and run the dry run again. When it stops on the next folder down, do the same for that one, until the dry run counts the files of the photo, video or log folder, or lists it as not found, and the import goes on. A folder that is not there, as on a drive that is gone, the dry run lists as not found, and the import goes on. The folders it looks through for events are the data folder and every folder under it except those inside an event folder. Two folders do not always stop it: an event folder it can search but not list, as at mode 300, imports as one it can read, and a kiosks folder it can list but not search, as at mode 644, stops the import only where the config folder is the data folder, as /var/lib/derbynet is, and elsewhere the import goes on. For a copy under /tmp, run again the `chown -R derbynet` line that gives that copy, /tmp/derbynet-local or /tmp/php, to the server's user, check that it printed no error, and run the dry run again. An import from /var/lib/derbynet has no `chown` line, since `docker compose up -d` gives the files in the server's volume to the server's user, whichever user the backup kept them for. A backup unpacked into the volume after that start keeps its owner. When the server's user then cannot search /var/lib/derbynet itself, as with a backup whose top folder has mode 700, the dry run stops with exit code 1 before the import reads a file, after a traceback whose last line is "django.core.exceptions.ImproperlyConfigured: this server's user finds no secret_key it can read in /var/lib/derbynet and cannot write one there: check the owner and mode of /var/lib/derbynet and of the folders above it". When it can search that folder but cannot read what the backup put in it, as with a top folder at mode 755, the dry run stops with exit code 1 and a line that names the first folder it cannot open, such as "CommandError: this server's user cannot read /var/lib/derbynet/2022: check the owner and mode of /var/lib/derbynet/2022 and of the folders above it". Either way, run `docker compose exec server chown -R derbynet /var/lib/derbynet`, then the dry run again. The line says to check the owner and the mode: `chown` gives the files to the server's user and leaves their modes, so when the dry run stops on the same line after it, the mode keeps even the owner out, as with a file at mode 000. Then run `docker compose exec server chmod -R u+rwX` with the same folder, /var/lib/derbynet or the copy under /tmp, and the dry run again.

When an import has run without the roles after all, set the new server's passwords on its roles page, as [Roles and passwords](roles-and-passwords.md) says, or start again. For a server with nothing on it but this import, `docker compose down --volumes` deletes all of the new server's volumes: `data`, with the import, `caddy`, with Caddy's certificate authority, and, with `--profile postgres`, `postgres`, its database. The new server then makes a new authority, so each phone and laptop that installed the old one must install the new one, as [HTTPS and the certificate](install-docker.md#https-and-the-certificate) says. The backup files and the old container stay, so the import can run again: go back to `docker compose create`. For a server that already had events, restore the backup you made before the import, as [Back up and restore](install-docker.md#back-up-and-restore) says, then import again.

```sh
docker compose down --volumes
```

### If the new server already has events

Back the new server up first, as [Back up and restore](install-docker.md#back-up-and-restore) says. Then unpack the old server's backup into a new folder named `php`, beside the new server's `compose.yaml`. Copy the block whole, since each `&&` runs the next command only when the one before it worked:

```sh
mkdir -m 700 php &&
( umask 077; tar --no-same-owner --no-same-permissions -xzf derbynet-php.tgz -C php )
```

Only you can enter the folder that `mkdir -m 700` makes, since the files in it hold the roles' passwords. The `umask 077` and the two `--no-same` options keep it so, where a plain `tar` can give it the open mode of the old data folder. When `mkdir` says the folder exists, from an earlier try, nothing was unpacked. When `tar` stops, such as on a full disk, the folder is incomplete. Either way, rename the folder, and run the block again.

Copy the folder into the server's container, and give the copy to the server's user. The import keeps the new server's own imagery, slides and server address where the old server has the same ones:

```sh
docker compose cp php server:/tmp/php
docker compose exec server chown -R derbynet /tmp/php
```

Then import, in one of two ways, by whether `derbynet-local` holds config-database.inc, and run only the one that fits, as in [Start the new server on the copy](#start-the-new-server-on-the-copy), reading the dry run's roles line first. When it does, import with it as the settings folder, then remove both copies:

```sh
docker compose cp derbynet-local server:/tmp/derbynet-local
docker compose exec server chown -R derbynet /tmp/derbynet-local
docker compose exec -u derbynet server python manage.py migrate_from_php /tmp/derbynet-local --data-dir /tmp/php --dry-run
docker compose exec -u derbynet server python manage.py migrate_from_php /tmp/derbynet-local --data-dir /tmp/php
docker compose exec server rm -r /tmp/derbynet-local /tmp/php
```

Otherwise, import from `php`, then remove the copy:

```sh
docker compose exec -u derbynet server python manage.py migrate_from_php /tmp/php --dry-run
docker compose exec -u derbynet server python manage.py migrate_from_php /tmp/php
docker compose exec server rm -r /tmp/php
```

Then [check the import](#check-the-import).

### Roll back from Docker

The old data folder was only read. Stop the new server, and start the old container again. The kept container still holds its own settings folder, so this brings back an old image's roles too:

```sh
docker compose stop
docker start php-derbynet
```

A kept container with a folder of the computer serves that folder as it is now. When the folder was lost, put it back from the backup first, with your folder in place of ~/Public/DerbyNet, then start the container. When `mkdir` says the folder exists, part of it is left: look at what it holds first, since the restore writes the backup's files over those of the same name, and move it aside, such as to ~/Public/DerbyNet-left, before running `mkdir` again. The `tar` runs as root in the container, so the files come back with the owners and modes they had:

```sh
mkdir ~/Public/DerbyNet
docker run --rm -i -v ~/Public/DerbyNet:/data --entrypoint tar ghcr.io/porkchopexpress86/derbynet_server -C /data -xzf - < derbynet-php.tgz
```

When the old container had been deleted before the move, start the old image on its folder again, as the old guide did, with your folder in place of ~/Public/DerbyNet, and the image you wrote down in place of `OLD-IMAGE`:

```sh
docker run -d -p 80:80 -p 443:443 -v ~/Public/DerbyNet:/var/lib/derbynet -v /etc/localtime:/etc/localtime:ro OLD-IMAGE
```

For `OLD-IMAGE`, put the IMAGE ID you wrote down, while `docker image ls` still lists it. Otherwise put the REPOSITORY, an `@` and the DIGEST, which names the same image wherever a registry still holds it. Failing both, put the REPOSITORY, a `:` and the TAG you wrote down, which names whatever image the registry holds under that tag now, or LAST-PHP-TAG in place of the TAG, a placeholder for the tag the last PHP image is published under, with the last PHP release. For a volume a deleted container left, put the volume's number in place of ~/Public/DerbyNet. Like the old guide, these commands give the old server no `--restart`, so start it again after a reboot.

With an image older than 2022-05-29, the settings went with the deleted container, so this new one opens on PHP's setup page, as the old server did on its first start. Set the database up there again, with the event's folder in the data folder. This was not tried.

When the old data folder is lost, and the kept container with it, restore the backup into a new volume, and make a container of the old image on that, under a new name, `php-derbynet-restored`:

```sh
docker volume create php-derbynet-restored
docker run --rm -i -v php-derbynet-restored:/data --entrypoint tar ghcr.io/porkchopexpress86/derbynet_server -C /data -xzf - < derbynet-php.tgz
docker create --name php-derbynet-restored -p 80:80 -p 443:443 -v php-derbynet-restored:/var/lib/derbynet -v /etc/localtime:/etc/localtime:ro OLD-IMAGE
```

A new container of an image older than 2022-05-29 has an empty settings folder. When `derbynet-local` holds config-database.inc, copy its files in before the container starts:

```sh
docker cp derbynet-local/. php-derbynet-restored:/var/www/html/local
```

Then start the container. For an image older than 2022-05-29, open the copied files to the old web server's user right after, as that image made the folder: until the `chmod`, it cannot read them and shows its setup page. The `chmod` makes the files readable by every user inside the container, as the image's own folder, made with `mkdir -m 777`, had them; nothing outside the container reaches them, since the folder is not a volume:

```sh
docker start php-derbynet-restored
docker exec php-derbynet-restored chmod -R a+rwX /var/www/html/local
```

## Debian and Raspberry Pi

**Do not upgrade the old DerbyNet package with `apt`, and do not remove it before the last step, [Remove the old package](#remove-the-old-package).** Its removal script deletes the database settings and the roles from `/var/www/html/derbynet/local` on every upgrade, before the new version installs, and the roles' passwords are then lost. There is no new DerbyNet package (D3): the new server runs in Docker. Back up first, and leave the package installed for a rollback.

Write down the old package's name and version, which this prints:

```sh
dpkg-query -W -f '${Package} ${Version}\n' | grep -i derbynet
```

The list can show more than one package, such as the timer's. Hold the one that installed the web pages, which this prints before a colon, so that no upgrade, an automatic one included, runs its removal script, which deletes the database settings and the roles. Its name is `derbynet-server` in the packages built from DerbyNet's sources since September 2017; when the line shows another, such as `derbynet` from an older package, hold the one it shows, and when it shows two, separated by a comma, hold both. When it says no path is found, the old server was installed from a copy of DerbyNet's sources rather than a package, and there is nothing to hold. Put the name in place of `PACKAGE`. This ran with a `derbynet-server` package; the older name and a line with two names are read from the packages' scripts, not run:

```sh
dpkg -S /var/www/html/derbynet
sudo apt-mark hold PACKAGE
```

Stop the old server, which runs in nginx, and keep it from starting again after a reboot. Any other web site on that nginx stops too:

```sh
sudo systemctl disable --now nginx
```

Make a new, empty folder, and go into it. The block below backs up the two folders into a file, `derbynet-php.tgz`, copies them into a new folder named `php`, for the import, and makes the copy yours. Copy it whole, since each `&&` runs the next command only when the one before it worked:

```sh
( umask 077; set -C; sudo tar -czf - /var/www/html/derbynet/local /var/lib/derbynet > derbynet-php.tgz ) &&
tar -tzf derbynet-php.tgz > /dev/null &&
mkdir -m 700 php &&
sudo cp -a /var/www/html/derbynet/local php/local &&
sudo cp -a /var/lib/derbynet php/data &&
sudo chown -R "$(id -u):$(id -g)" php &&
echo "The backup and php are complete." || echo "The block stopped. Read below it on the page what to do."
```

Both hold the roles' passwords, which every user of the computer can read on the old server. The `umask 077` closes the backup file to the other users, and `mkdir -m 700` the folder. The `set -C` stops the block when `derbynet-php.tgz` is there already. The parentheses keep both settings away from your later commands.

The block ends with "The backup and php are complete." When it ends with "The block stopped", or with neither, as after Ctrl-C, test the backup file there, by listing it:

```sh
tar -tzf derbynet-php.tgz
```

The backup is good when the list holds the files of both folders and ends with no error. Keep a good one, above all one from an earlier try, which may be better than a new one. With an error, an empty list or only one of the folders, the file is from a stopped try: delete it with `rm derbynet-php.tgz`.

When the earlier try ended as complete, go on with its backup and its `php`. Otherwise fix the cause, such as a full disk, and run the block again in another new, empty folder. Then delete the `php` of the stopped try, in the folder where it stopped, with `sudo rm -r php`, since some of its files may not be yours yet.

`ls -l derbynet-php.tgz` starts with `-rw-------`. When it starts with anything else, as in a folder with access rules of its own, run `chmod 600 derbynet-php.tgz`. The backup keeps each file's owner.

A Raspberry Pi cannot run the new server (D21). Copy the `php` folder to the computer that will, such as on a USB drive. On that computer, unless it runs Windows, run `chmod 700 php` beside the copy, since a drive may not keep the folder's mode, and every user could then read the passwords. Once the import is checked, delete the copy on the drive, since whoever holds the drive can read them too. The backup is `derbynet-php.tgz`, which stays on the Pi. Then [start the new server and import](#start-the-new-server-and-import).

### Roll back on Debian

To go back to the old server, stop the new server, in the folder that holds its `compose.yaml`:

```sh
docker compose stop
```

Then start nginx again, on the old server's computer:

```sh
sudo systemctl enable --now nginx
```

Open the old server. When it shows your event and takes your password, the rollback is done. When something was lost, go on with the part below that names it. Run its commands in the folder that holds `derbynet-php.tgz`.

**The settings folder was lost.** An upgrade of the package empties it, and the old server then opens its setup page. When the upgrade ended with an error, finish it first, with `sudo dpkg --configure -a`. Then put the settings folder back. The events stay as they are now:

```sh
sudo tar -xzf derbynet-php.tgz -C / var/www/html/derbynet/local
```

Hold the package again, with its name in place of `PACKAGE`, or the next upgrade empties the folder once more:

```sh
sudo apt-mark hold PACKAGE
```

The old server now has the settings of the day of the backup: it opens the event that was open then, and takes the passwords that were set then. An event you made on it since then is still there: log in, open Set-Up, press "Choose Database", pick it from the list, and press "Submit".

**The events were lost too.** Only when `/var/lib/derbynet` no longer holds your events, put both folders back, after the two steps above. This takes each event back to the day of the backup, and what the old server raced since then is lost:

```sh
sudo tar -xzf derbynet-php.tgz -C /
```

**The package itself was removed.** Install the version you wrote down again, with its name and version in place of `PACKAGE` and `VERSION`, and answer `y` if `apt` asks. This works only while the package's apt repository still carries that version:

```sh
sudo apt install PACKAGE=VERSION
```

When nginx is stopped, this ends with "E: Sub-process /usr/bin/dpkg returned an error code (1)", since the package's install script reloads nginx last. Then start nginx, and finish the install:

```sh
sudo systemctl enable --now nginx &&
sudo dpkg --configure -a
```

The events stayed when the package was removed. Put back only the settings folder, and hold the package again, since a package installed again is not held:

```sh
sudo tar -xzf derbynet-php.tgz -C / var/www/html/derbynet/local &&
sudo apt-mark hold PACKAGE
```

### Remove the old package

Do this last, when the import is checked, the new server has run a race, and you will not roll back. It deletes the old server's web pages, its database settings, and its roles with their passwords. The events in `/var/lib/derbynet` stay, and so does your backup.

Release the hold and remove the package in one go, with its name in place of `PACKAGE`, and answer `y` when `apt` asks:

```sh
sudo apt-mark unhold PACKAGE &&
sudo apt remove PACKAGE
```

## Mac

The old server ran in one of two web servers, from the DerbyNet installer's own scripts:

- the Mac's own Apache, on macOS 11 and earlier, serving DerbyNet under `/derbynet/` (`installer/mac/webserver/scripts/postinstall`);
- MAMP, on later versions, which have no PHP: "Configure MAMP for DerbyNet" sets MAMP's Apache to port 80, serving the DerbyNet folder at the top of the address.

Both read the settings folder and the data folder from `DERBYNET_` lines of their configuration, which this prints, each after the name of its file:

```sh
grep DERBYNET_ /private/etc/apache2/derbynet/derbynet.conf /Applications/MAMP/conf/apache/httpd.conf
```

Read the lines of the file of the server you ran: `derbynet.conf` for Apache, `httpd.conf` for MAMP, or, when both print lines, the one you ran last. Its DERBYNET_DATA_DIR line names the data folder, and its DERBYNET_CONFIG_DIR line the settings folder, /Library/WebServer/Documents/derbynet/local in both installers. A "No such file or directory" line for the other server's file is expected. The Apache install names the data folder Public/Derbynet, and MAMP Public/DerbyNet: on a Mac disk that ignores case, as the usual one does, the two are the same folder.

Quit MAMP, or turn Apache off, so the new server can take ports 80 and 443. For Apache, these two commands, from the installer's own `installer/mac/extras/maintenance/stop-apache.sh`, keep it off after a restart too, then stop it:

```sh
sudo launchctl disable system/org.apache.httpd &&
sudo apachectl stop
```

The installer also leaves a start-up job, `/Library/LaunchDaemons/org.jeffpiazza.derbynet.after-macos-upgrade.plist`, meant to re-apply DerbyNet's Apache settings after a macOS upgrade, ending with `apachectl restart` (`installer/mac/extras/maintenance/after-macos-upgrade.sh`). As the sources read, it names its script in /Applications/maintenance/DerbyNet, while the installer puts the script in /Applications/DerbyNet/maintenance, so it likely never runs. This was read, not run on a Mac: if port 80 is taken after a macOS upgrade all the same, run the two commands again.

Make a new, empty folder, and go into it. Put your own folders into the block below: the data folder of the DERBYNET_DATA_DIR line in place of ~/Public/DerbyNet, and the settings folder of the DERBYNET_CONFIG_DIR line in place of /Library/WebServer/Documents/derbynet/local, if it names another. Then copy the block whole. It backs up the two folders into `derbynet-php.tgz`, and copies them into a new `php` folder, and closes both to the Mac's other users, as the Debian section explains. When it does not end with "The backup and php are complete.", do as that section says:

```sh
( umask 077; set -C; sudo tar -czf - /Library/WebServer/Documents/derbynet/local ~/Public/DerbyNet > derbynet-php.tgz ) &&
tar -tzf derbynet-php.tgz > /dev/null &&
mkdir -m 700 php &&
sudo cp -a /Library/WebServer/Documents/derbynet/local php/local &&
sudo cp -a ~/Public/DerbyNet php/data &&
sudo chown -R "$(id -u):$(id -g)" php &&
echo "The backup and php are complete." || echo "The block stopped. Read below it on the page what to do."
```

Then [start the new server and import](#start-the-new-server-and-import).

To roll back, stop the new server. The old folders were only read. When the settings folder was lost after all, put it back alone, with `sudo tar -xzf derbynet-php.tgz -C / Library/WebServer/Documents/derbynet/local`, the settings folder you backed up without its first `/`. Only when the data folder was lost, put both back, with `sudo tar -xzf derbynet-php.tgz -C /`: this takes each event back to the day of the backup, and what the old server raced since then is lost.

```sh
docker compose stop
```

Then start MAMP again, for a MAMP install. For an Apache install only, turn Apache on again, as the installer did on macOS 11 and earlier. Not for MAMP: on later versions the installer turned Apache off, and Apache at every restart would take port 80 from MAMP.

```sh
sudo launchctl enable system/org.apache.httpd &&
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
docker compose exec server chown -R derbynet /tmp/php
docker compose exec -u derbynet server python manage.py migrate_from_php /tmp/php/local --data-dir /tmp/php/data --dry-run
docker compose exec -u derbynet server python manage.py migrate_from_php /tmp/php/local --data-dir /tmp/php/data
docker compose exec server rm -r /tmp/php
```

Before the real import, read the dry run's roles line, as [Check the roles before the import](#check-the-roles-before-the-import) says. The `chown` gives the copy to the server's own user, which `-u derbynet` runs the import as (D103): `docker compose cp` keeps the computer's owner, which on a Mac or Windows is not the server's. The dry run lists each event folder, the event that will be active, the roles, and each photo, video and log folder with the count of its files, and writes nothing. A photo folder it lists as not found was outside the old data folder, such as on a USB drive: copy it into the event's folder in the data folder of `php`, as `racers` for racer photos or `cars` for car photos. Then, before the real import, copy the `php` folder in again. The first command removes the copy in the server's container, `/tmp/php`, and leaves your own `php` folder as it is. Without that command, the new copy would land inside the first one, and the import would read the old files. The dry run then still lists the old photo folder as not found, and counts the photos in the line that starts with "racers/:" or "cars/:". Run:

```sh
docker compose exec server rm -r /tmp/php
docker compose cp php server:/tmp/php
docker compose exec server chown -R derbynet /tmp/php
docker compose exec -u derbynet server python manage.py migrate_from_php /tmp/php/local --data-dir /tmp/php/data --dry-run
```

After it, run the real import and the last command of the first block, which removes the copy, since it holds the roles' passwords too. A second import brings only the events the first did not.

Then [check the import](#check-the-import).

## Check the import

- The import prints, for each event, the rows it read and the rows it imported, and a line for each photo it did not find.
- Open the new server, and log in with the old server's RaceCoordinator password: the roles came across.
- Open Set-Up, then "Events: copy, switch, archive, export": each old event is there, and the one the old server had open is active.
- Open the standings of an event you know well, and compare them with the old server's.

When all of that is right, delete the `php` folder, if your steps made one, since it holds the old roles' passwords.

**After the [Windows one-click](#windows-one-click) steps**, the copy of the `php` folder that you put somewhere safe, such as on a USB drive, is your only backup. Check that it is there, and keep it. Delete only the `php` folder beside the new server's `compose.yaml`.

**After all other steps**, keep the backup file, `derbynet-php.tgz`, or `derbynet-php-1.tgz` and the others of [Several volumes](#several-volumes), and `derbynet-local`, if you made one. A rollback needs them, and deleting `php` leaves them as they are.

Run this in the folder that holds the new server's `compose.yaml`. It deletes the folder named `php` there and nothing else, and when there is none, it says so and deletes nothing:

```sh
rm -r php
```

After the Debian or Mac steps, or those of the Docker section, other copies of `php` may be left: beside the backup file, from an earlier try, or on a USB drive that carried the folder. Check that you have the backup file, then delete them too.

## Move one event with a snapshot

When you cannot reach the old server's folders, such as on a hosted server, but the old server still runs, move each event as a snapshot. A snapshot holds one event, the active one on the old server, with its photos.

On the old server, make the event active. Then save its snapshot with its photos, with your old server's address in place of `192.168.1.20`. Try the top of the address first. The Docker image, the Windows one-click and a Mac's MAMP serve DerbyNet there:

```sh
curl -f -o pack42.xml "http://192.168.1.20/action.php?query=snapshot.get&photos"
```

When curl stops with error 22, try `/derbynet/`. Debian, the Raspberry Pi and a Mac's own Apache serve DerbyNet there:

```sh
curl -f -o pack42.xml "http://192.168.1.20/derbynet/action.php?query=snapshot.get&photos"
```

On Windows, type `curl.exe` in PowerShell. With the wrong address, `-f` makes curl stop with an error instead of saving the error page. A good snapshot is a large file whose first line is `<?xml version="1.0" encoding="UTF-8"?>` and whose second starts `<snapshot>`; a text editor shows them. Then bring the file into the new server in one of two ways:

- In the browser, through Set-Up's "Snapshots", as [the database guide](database.md#a-snapshot) says. This replaces all the data of the new server's active event with the snapshot's. The server saves a snapshot of the event as it was first (D78). With `DERBYNET_LOCK_SETTINGS` set, Set-Up hides the snapshot import and refuses it (D163).
- As a new event, with the importer:

```sh
docker compose cp pack42.xml server:/tmp/pack42.xml
docker compose exec server chown derbynet /tmp/pack42.xml
docker compose exec -u derbynet server python manage.py import_derbynet /tmp/pack42.xml --event "Pack 42 2025"
```

A snapshot leaves out the number of trophies of each class and rank, racer notes, check-in times, videos (D65), and the photos no racer points at. The old server's roles stay behind too: set the new server's passwords, as [Roles and passwords](roles-and-passwords.md) says.

## What was tried

Ran as written against a PHP server and the new server in Docker on Linux, with other container, folder and volume names, and other ports (#789): the Docker section for a data folder of the computer with two old containers, for a container kept, and for two volumes of containers run with no `-v`, one of them deleted, ordered by `docker volume inspect` and imported together, with events named Pinewood in two years, one of them in both volumes and left out of the older one's unpacking with `--exclude`, each keeping its own photo folders, each with the old container stopped and kept and the backup made under `umask 077`; the copy of the settings folder and the import with it, on a new server and beside an event of its own; the import of a `php` folder in a shell left at `umask 077`, with a server given no `DERBYNET_UID`, as on a Mac or Windows; the dry run's roles line with and without the `chown`, and the fresh start after an import without the roles; the rollbacks, by `docker start`, on a lost folder put back from the backup, with the old image's IMAGE ID, onto a deleted container's volume, and into a restored volume with the settings folder copied back; and the snapshot's export at the top of the address, its error 22 at `/derbynet/` there, and its import. The Debian section (#826) ran in a Debian 12 container with systemd, by a user with `sudo`, on a `derbynet-server` package built from the project's sources, with a newer version in a local apt repository: the backup, after a change of the RaceCoordinator password; the hold; the rollback, and each loss it names, with a racer added after the backup; and the package's removal. The steps up to the backup, and the restore from it, ran again (#855) in Debian 12 and Debian 13 containers, where another user could read neither the backup file nor `php`; so did the backup block a second time, and stopped by a full disk. The two blocks that unpack the Docker section's backups ran there too, with a kept PHP container's backup, a second time, and stopped by a full disk. Copying a mended `php` folder in again ran on a new server under Docker Compose, after a dry run that did not find the photos. The deletion of `php` ran after two imports, a second time, and in a folder with no `php`. The import of the Debian section's `php` folder, which `docker cp` brought over in place of a USB drive, and the login with the changed password ran on a new server under Docker Compose on Linux. An old image with its settings in the container was stood in for by moving the settings of a current one there, and pointing its web server at them. Not tried yet:

- the Debian section on a real computer or a Raspberry Pi, on another Debian release but for the steps up to the backup and the restore from it, or with an older package, such as one named `derbynet`;
- Several volumes with an image older than 2022-05-29, with its settings folders;
- an event made by hand, with a database named after its folder;
- `docker compose down --volumes` under `--profile postgres`;
- an old image's setup page after its deleted container is started again, and setting its database up there;
- the `/derbynet/` snapshot address on Debian and a Mac, and the top one on MAMP, read from their installers' web server settings;
- the Docker section's commands on Windows, and the old guide's setup on 127.0.0.1:8000;
- the Mac section, on a Mac: its commands are read from the installer's scripts, not run, and its backup's `umask`, `mkdir -m` and `sudo` ran on Debian only;
- the Windows section, and the commands in PowerShell;
- the Set-Up snapshot import in a browser, which [the database guide](database.md#a-snapshot) describes;
- the old image named by REPOSITORY@DIGEST, and the last PHP image under LAST-PHP-TAG, which is not published yet.
