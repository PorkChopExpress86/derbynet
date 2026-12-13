"""PHP installs for the `migrate_from_php` tests (#763), built in `tmp_path`
from the legacy fixtures.

Each layout keeps its config dir and data dir as the installer sets them
(`DERBYNET_CONFIG_DIR`, `DERBYNET_DATA_DIR`), with the paths PHP wrote under
its own data dir: the Docker image's are where they were, and the others
were written on another machine, a Windows one with backslashes.
"""

import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .legacy import legacy_folder

# The paths v10.sql holds, from the server that recorded it.
V10_FOLDER = "/var/lib/derbynet/2026/testdb"


@dataclass(frozen=True)
class Layout:
    old_data_dir: str | None  # None: the paths are where PHP wrote them
    separator: str
    shared_dir: bool  # the config dir is the data dir


LAYOUTS = {
    "docker": Layout(None, "/", True),
    "debian": Layout("/var/lib/derbynet", "/", False),
    "mac": Layout("/Users/den/Public/Derbynet", "/", False),
    "windows": Layout("C:\\DerbyNet\\Data", "\\", False),
}

WRITE_CONFIG_FILES = (
    Path(__file__).resolve().parents[3] / "website" / "inc" / "write-config-files.inc"
)


def config_roles():
    """The `config-roles.inc` PHP's setup writes: the heredoc of
    `write_config_roles_file()`."""
    text = WRITE_CONFIG_FILES.read_text()
    body = text[text.index("function write_config_roles_file") :]
    heredoc = body[body.index("<<<END\n") + len("<<<END\n") : body.index("\nEND;")]
    return heredoc.replace("\\$", "$")


def var_export(value):
    """PHP's `var_export()` of a string or `false`."""
    if value is False:
        return "false"
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def config_database(sqlite_path, homedir):
    """`write_database_config_file()`'s text; with `homedir` None, the form
    written before 2022, with no `$homedir` line."""
    lines = ["<?php"]
    if homedir is not None:
        lines.append(f"$homedir = {var_export(homedir)};")
    lines += [
        f"$db_connection_string = {var_export('sqlite:' + sqlite_path)};",
        "$db = new PDO($db_connection_string, '', '',",
        "               array (\n));",
        "",
        "$db->setAttribute(PDO::ATTR_CASE, PDO::CASE_LOWER);",
        "?>",
    ]
    return "\n".join(lines)


@dataclass
class Install:
    config_dir: Path
    data_dir: Path
    layout: Layout
    tmp_path: Path

    def written(self, *parts):
        """A path under the data dir as PHP wrote it."""
        root = self.layout.old_data_dir or str(self.data_dir)
        return self.layout.separator.join([root, *parts])

    def add_event(self, *relpath, photos_outside=None, extra_sql=()):
        """An event folder at `relpath` from the v10 fixture, its `RaceInfo`
        folders and photo paths written as this layout's PHP wrote them: the
        videos in `<data dir>/videos/<relpath>`, outside the event folder,
        and the logs on a drive that is gone. Returns the folder."""
        database = legacy_folder(
            self.data_dir, "v10", folder="/".join(relpath), sql=extra_sql
        )
        folder = database.parent
        photos = self.written(*relpath, "racers")
        if photos_outside is not None:
            photos = str(photos_outside)
            shutil.copytree(folder / "racers", photos_outside)
            shutil.rmtree(folder / "racers")
            (folder / "racers").mkdir()
        sep = self.layout.separator
        gone = "E:\\logs" if sep == "\\" else "/mnt/old-usb/logs"
        connection = sqlite3.connect(database)
        for key, value in [
            ("photo-directory", photos),
            ("car-photo-directory", self.written(*relpath, "cars")),
            ("video-directory", self.written("videos", *relpath)),
            ("logs-directory", gone),
        ]:
            connection.execute(
                "UPDATE RaceInfo SET itemvalue = ? WHERE itemkey = ?", (value, key)
            )
        for column, old, new in [
            ("imagefile", f"{V10_FOLDER}/racers", photos),
            ("carphoto", f"{V10_FOLDER}/cars", self.written(*relpath, "cars")),
        ]:
            for racerid, path in connection.execute(
                f"SELECT racerid, {column} FROM RegistrationInfo"
                f" WHERE {column} LIKE '{V10_FOLDER}/%'"
            ).fetchall():
                rest = path[len(old) :].replace("/", sep)
                connection.execute(
                    f"UPDATE RegistrationInfo SET {column} = ? WHERE racerid = ?",
                    (new + rest, racerid),
                )
        connection.commit()
        connection.close()
        name = relpath[-1]
        videos = self.data_dir.joinpath("videos", *relpath)
        videos.mkdir(parents=True)
        (videos / f"{name} heat 1.mkv").write_bytes(f"video of {name}".encode())
        # The event folder's own videos/, which the RaceInfo folder wins over.
        (folder / "videos").mkdir()
        (folder / "videos" / "older.mkv").write_bytes(b"not the video folder's")
        (folder / "logs").mkdir()
        (folder / "logs" / "timer.log").write_text(f"timer log of {name}")
        (folder / "imagery").mkdir()
        (folder / "imagery" / "emblem.png").write_bytes(f"emblem of {name}".encode())
        (folder / "slides").mkdir()
        (folder / "slides" / "01-welcome.jpg").write_bytes(f"slide of {name}".encode())
        return folder

    def write_config_database(self, *relpath, homedir=True):
        sqlite_path = self.written(*relpath, "derbynet.sqlite3")
        text = config_database(sqlite_path, self.written(*relpath) if homedir else None)
        (self.config_dir / "config-database.inc").write_text(text)


def php_install(tmp_path, layout_name, *, homedir=True, roles=True):
    """A PHP install of the layout: the open event `2023/Pack 1`, a past one
    `2022/Webelos`, PHP's `config-roles.inc`, and shared images and slides."""
    layout = LAYOUTS[layout_name]
    root = tmp_path / f"php-{layout_name}"
    data_dir = root / "data"
    config_dir = data_dir if layout.shared_dir else root / "local"
    config_dir.mkdir(parents=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    install = Install(config_dir, data_dir, layout, tmp_path)
    install.add_event("2023", "Pack 1")
    install.add_event("2022", "Webelos")
    install.write_config_database("2023", "Pack 1", homedir=homedir)
    if roles:
        (config_dir / "config-roles.inc").write_text(config_roles())
    (config_dir / "imagery").mkdir()
    (config_dir / "imagery" / "shared.png").write_bytes(b"shared image")
    (config_dir / "slides").mkdir()
    (config_dir / "slides" / "shared-01.jpg").write_bytes(b"shared slide")
    return install
