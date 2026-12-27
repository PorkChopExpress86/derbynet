"""Reading a legacy DerbyNet database: a SQLite file or a `snapshot.get` file.

Both become a `Source`: every table as a list of row dicts, with table and
column names in lower case, as PHP reads them through `PDO::CASE_LOWER`.
"""

import json
import os
import shlex
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from . import values

SQLITE_MAGIC = b"SQLite format 3\0"


class SourceError(Exception):
    """The file is neither a readable DerbyNet database nor a snapshot."""


@dataclass(frozen=True)
class SnapshotPhoto:
    """One photo that `snapshot.get&photos` carried for a racer.

    `column` is `imagefile` or `carphoto`. `original` is the uncropped photo,
    present only when the racer showed a cropped one.
    """

    racerid: int
    column: str
    basename: str
    displayed: bytes
    original: bytes | None


@dataclass(frozen=True)
class Source:
    path: Path
    kind: str  # "sqlite" or "snapshot"
    tables: dict[str, list[dict]]
    photos: list[SnapshotPhoto] = field(default_factory=list)

    @property
    def version(self):
        """The legacy schema version: the `schema` key, or 1 without one."""
        rows = sorted(
            (
                row
                for row in self.tables.get("raceinfo", [])
                if row.get("itemkey") == "schema"
            ),
            key=lambda row: values.id_order(row.get("raceinfoid")),
        )
        try:
            return int(rows[-1]["itemvalue"]) if rows else 1
        except TypeError, ValueError:
            raise SourceError(
                f"unreadable schema version {rows[-1]['itemvalue']!r}"
            ) from None


def read_source(path):
    path = Path(path)
    try:
        with path.open("rb") as f:
            head = f.read(len(SQLITE_MAGIC))
    except OSError as error:
        raise SourceError(f"cannot read {path}: {error.strerror}") from None
    if head == SQLITE_MAGIC:
        return Source(path, "sqlite", _read_sqlite(path))
    tables, photos = _read_snapshot(path)
    return Source(path, "snapshot", tables, photos)


def _file_stamp(file_path: Path):
    """Size, modification time and inode of `file_path`, or None if absent.

    `os.lstat` checks presence without following a link, so a dangling,
    looping or unsearchable symlink still triggers `os.stat` and raises.
    """
    try:
        os.lstat(file_path)
    except FileNotFoundError:
        return None
    st = os.stat(file_path)
    return (st.st_size, st.st_mtime_ns, st.st_ino)


def _read_sqlite(path):
    """Read a private copy of the database and its -wal and -journal files.

    Opening the source itself would write a -shm next to a WAL database, and
    fails in a read-only folder. Of a database that is a link, SQLite keeps
    the two files beside the file it leads to (#872). Checking each file's
    stamp before and after copying refuses a database that changed mid-copy
    (#894).
    """
    changed = (
        f"{path} changed while it was being copied:"
        " stop the PHP server and import again."
    )
    with tempfile.TemporaryDirectory(prefix="derbynet-import-") as private:
        copy = Path(private) / "source.sqlite3"
        try:
            real = path.resolve(strict=True)
            files = (
                real,
                real.with_name(real.name + "-wal"),
                real.with_name(real.name + "-journal"),
            )
            before = {f: _file_stamp(f) for f in files}
            shutil.copyfile(real, copy)
            for suffix, side in zip(("-wal", "-journal"), files[1:], strict=True):
                if before[side] is not None:
                    try:
                        shutil.copyfile(side, copy.with_name(copy.name + suffix))
                    except FileNotFoundError:
                        raise SourceError(changed) from None
            after = {f: _file_stamp(f) for f in files}
            if after != before:
                raise SourceError(changed)
        except OSError as error:
            raise SourceError(f"cannot copy {path}: {error}") from None
        return _read_tables(path, real, copy)


def _read_tables(path, real, copy):
    try:
        # Read-only, so a hot journal is refused rather than rolled back.
        connection = sqlite3.connect(f"{copy.as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as error:
        raise SourceError(f"cannot open {path}: {error}") from None
    # Legacy text is not always UTF-8, for example names typed on Windows.
    # Postgres refuses NUL characters, which SQLite text can hold.
    connection.text_factory = lambda raw: raw.decode("utf-8", "replace").replace(
        "\x00", ""
    )
    try:
        names = [
            name
            for (name,) in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name NOT LIKE 'sqlite_%'"
            )
        ]
        tables = {}
        for name in names:
            cursor = connection.execute(f'SELECT * FROM "{name}"')
            columns = [column[0].lower() for column in cursor.description]
            tables[name.lower()] = [
                dict(zip(columns, row, strict=True)) for row in cursor
            ]
        return tables
    except sqlite3.Error as error:
        if error.sqlite_errorname == "SQLITE_READONLY_ROLLBACK":
            raise SourceError(
                f"{path} has an unfinished write in {real}-journal: the PHP server"
                f" crashed or is still running. Stop it, back up the folder"
                f" {real.parent}, roll the write back, as root or as the folder's"
                " owner, with: python -m sqlite3"
                f" {shlex.quote(str(real))} 'SELECT count(*) FROM sqlite_master'"
                " and import again."
            ) from None
        raise SourceError(f"cannot read {path}: {error}") from None
    finally:
        connection.close()


def _strip_bookends(text, start, stop):
    """As `remove_bookends()` in `action.snapshot.put.inc`."""
    begin, end = text.find(start), text.rfind(stop)
    if begin == -1 or end == -1:
        return text
    return text[begin + len(start) : end]


def _strip_nul(value):
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [_strip_nul(item) for item in value]
    return value


def _without_nul(pairs):
    """A JSON object with NUL characters removed, which Postgres refuses."""
    return {_strip_nul(key): _strip_nul(value) for key, value in pairs}


def _read_snapshot(path):
    text = path.read_text(encoding="utf-8", errors="replace")
    text = _strip_bookends(text, "<snapshot>", "</snapshot>")
    text = _strip_bookends(text, "<![CDATA[", "]]>")
    try:
        entries = json.loads(text, object_pairs_hook=_without_nul)
    except json.JSONDecodeError as error:
        raise SourceError(
            f"{path} is neither a SQLite database nor a snapshot: {error}"
        ) from None
    if not isinstance(entries, list):
        raise SourceError(f"{path} is not a snapshot: the JSON is not a list")
    tables, photos = {}, []
    for entry in entries:
        if not isinstance(entry, dict):
            raise SourceError(f"{path} has a snapshot entry that is not an object")
        if "table" in entry:
            tables[str(entry["table"]).lower()] = [
                {str(column).lower(): value for column, value in row.items()}
                for row in entry.get("rows", [])
            ]
        elif "racerid" in entry:
            photos += _snapshot_photos(path, entry)
    return tables, photos


def _snapshot_photos(path, entry):
    photos = []
    for column in ("imagefile", "carphoto"):
        photo = entry.get(column)
        if not photo:
            continue
        try:
            photos.append(
                SnapshotPhoto(
                    # PHP binds it into SQL (action.snapshot.put.inc:120-123),
                    # so it reads as the RegistrationInfo column does.
                    racerid=values.integer(entry["racerid"]),
                    column=column,
                    basename=str(photo["basename"]),
                    displayed=bytes.fromhex(photo.get("displayed", "")),
                    original=(
                        bytes.fromhex(photo["original"])
                        if "original" in photo
                        else None
                    ),
                )
            )
        except (KeyError, TypeError, ValueError) as error:
            raise SourceError(
                f"{path} has an unreadable {column} for racer {entry.get('racerid')!r}:"
                f" {error}"
            ) from None
    return photos
