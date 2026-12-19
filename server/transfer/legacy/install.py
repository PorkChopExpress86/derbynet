"""Reading a PHP DerbyNet install without running PHP (#763).

A PHP install keeps `config-database.inc` and `config-roles.inc` in its
config dir, and each event in a folder under its data dir. The folders may
be mounted at new paths here, so `match_active()` finds the event the PHP
server had open by the tail of the path PHP wrote, and `OldRoot` moves a
folder PHP named under the old data dir to the same place under the new one.
"""

import errno
import functools
import os
import re
from dataclasses import dataclass
from pathlib import Path


class InstallError(Exception):
    """The install cannot be read; the message is one line."""


# PHP's string escapes, from a sweep of PHP's own reading
# (tests/fixtures/php-strings). A single-quoted string knows two.
_SINGLE = re.compile(r"'((?:[^'\\]|\\.)*)'", re.S)
_DOUBLE = re.compile(r'"((?:[^"\\]|\\.)*)"', re.S)
_DOUBLE_PART = re.compile(
    r"""
      \\(?P<octal>[0-7]{1,3})
    | \\[xX](?P<hex>[0-9A-Fa-f]{1,2})
    | \\u\{(?P<code>[0-9A-Fa-f]+)\}
    | (?P<bad_code>\\u\{)
    | \\(?P<escape>[ntrvef\\$"])
    | (?P<variable>\$[A-Za-z_\x80-\U0010ffff{]|\{\$)
    | (?P<other>.)
    """,
    re.S | re.X,
)
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "v": "\v", "e": "\x1b", "f": "\f"}


def php_string(literal: str) -> str:
    """The value of one PHP string literal, as PHP reads it, its bytes held as
    `os.fsdecode()` gives them. A double-quoted string that interpolates a
    variable, or does not parse, is refused."""
    single = _SINGLE.fullmatch(literal)
    if single:
        return re.sub(r"\\([\\'])", r"\1", single[1])
    double = _DOUBLE.fullmatch(literal)
    if not double:
        raise InstallError(f"{literal!r} is not one string")
    value = bytearray()
    for part in _DOUBLE_PART.finditer(double[1]):
        kind = part.lastgroup
        text = part[kind]
        if kind == "octal":
            value.append(int(text, 8) & 0xFF)
        elif kind == "hex":
            value.append(int(text, 16))
        elif kind == "code" and int(text, 16) <= 0x10FFFF:
            value += chr(int(text, 16)).encode("utf-8", "surrogatepass")
        elif kind == "escape":
            value += _ESCAPES.get(text, text).encode()
        elif kind == "other":
            value += os.fsencode(text)
        else:
            raise InstallError(f"{literal!r} is not a constant string")
    return os.fsdecode(bytes(value))


_TOKEN = re.compile(
    r"""
      (?P<skip>\s+|<\?php|\?>|//[^\n]*|\#[^\n]*|/\*.*?\*/)
    | (?P<string>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")
    | (?P<variable>\$[A-Za-z_]\w*)
    | (?P<word>\w+)
    | (?P<punct>::|->|=>|[=(),;\[\].|])
    """,
    re.S | re.X,
)


def _tokens(text):
    tokens, pos = [], 0
    while pos < len(text):
        match = _TOKEN.match(text, pos)
        if not match:
            raise InstallError(f"unexpected {text[pos : pos + 20]!r}")
        pos = match.end()
        if match.lastgroup != "skip":
            tokens.append(match.group())
    return tokens


def _connection_string(tokens):
    """The literal `$db_connection_string` is set to, or else the one `new
    PDO(` is given: the forms `write_database_config_file()`
    (`website/inc/write-config-files.inc:24-43`) and its earlier versions
    wrote (#763)."""
    found = None
    for i in range(len(tokens)):
        window = [t.lower() for t in tokens[i : i + 5]]
        literal = [t[:1] in ("'", '"') for t in tokens[i + 2 : i + 4]]
        if window[:2] == ["$db_connection_string", "="] and window[3:4] == [";"]:
            if literal[0]:
                found = tokens[i + 2]
        elif window[:3] == ["new", "pdo", "("] and window[4:5] == [","]:
            if literal[1]:
                found = tokens[i + 3]
    if found is None:
        raise InstallError("it gives the database no connection string")
    return php_string(found)


def read_sqlite_path(path: Path) -> str:
    """The SQLite file `config-database.inc` at `path` opens, as PHP wrote it.
    A file this cannot read, or a database that is not SQLite (D4), stops
    the import."""
    try:
        connection = _connection_string(
            _tokens(path.read_bytes().decode("utf-8", "surrogateescape"))
        )
    except (OSError, InstallError) as error:
        why = error.strerror if isinstance(error, OSError) else str(error)
        raise InstallError(f"cannot read {path}: {why}") from None
    # `parse_connection_string()` (`website/inc/parse-connection-string.inc:23-25`).
    if not connection.startswith("sqlite:"):
        raise InstallError(
            f"{path} names the database {connection!r}, which is not sqlite:."
            " MS Access and ODBC databases are not imported (D4)."
        )
    return connection[len("sqlite:") :]


@dataclass(frozen=True)
class FoundEvent:
    """An event folder under the data dir, as `is_standard_config()` counts
    one (`website/inc/standard-configs.inc:56-74`): its path below the data
    dir, and its SQLite file."""

    relpath: tuple[str, ...]
    database: Path

    @property
    def folder(self) -> Path:
        return self.database.parent

    @property
    def tail(self) -> tuple[str, ...]:
        """The SQLite file's path below the data dir."""
        return (*self.relpath, self.database.name)


def _database_names(folder: Path) -> list[Path]:
    return [folder / "derbynet.sqlite3", folder / f"{folder.name}.sqlite3"]


def _database_file(folder: Path) -> Path | None:
    """`has_database_file()` (`website/inc/standard-configs.inc:6-19`): a
    readable `derbynet.sqlite3`, or else `<folder name>.sqlite3`."""
    for path in _database_names(folder):
        if os.access(path, os.R_OK):
            return path
    return None


def _has_subdirectory(folder: Path, names) -> bool:
    """`has_subdirectory()` (`website/inc/standard-configs.inc:23-31`)."""
    return any(
        os.access(folder / name, os.R_OK) and (folder / name).is_dir() for name in names
    )


def _compare_by_relpath(lhs: FoundEvent, rhs: FoundEvent) -> int:
    """`compare_by_relpath()` (`website/inc/standard-configs.inc:35-50`):
    decreasing year, then increasing group, and other depths as text."""

    def strcmp(a, b):
        return (a > b) - (a < b)

    left, right = lhs.relpath, rhs.relpath
    if len(left) >= 2 and len(left) == len(right):
        if left[-2] == right[-2]:
            return strcmp(left[-1], right[-1])
        return -strcmp(left[-2], right[-2])
    return strcmp("/".join(left), "/".join(right))


def find_events(data_dir: Path) -> list[FoundEvent]:
    """`list_standard_configs()` (`website/inc/standard-configs.inc:77-109`):
    each event folder under `data_dir`, at any depth, below which nothing
    more is looked for, in `compare_by_relpath()` order. A folder it walks,
    which is `data_dir` and every folder under it except those inside an
    event folder, that this server's user cannot list, or can list but not
    search, raises a `PermissionError` that names it, where PHP leaves it
    out (D168). So does a database file that is there and cannot be read,
    in a folder with `racers` and `cars` and no database it can read
    (#802). A folder with no `racers` or `cars` folder it can read, or whose
    database names are missing or a link to nothing, is no event and is
    walked on, as PHP's is, with no line for the folder itself: a `racers`
    folder it cannot read is walked in turn and raises, naming `racers`. A
    folder is walked once, so an event that links reach twice is found once
    and a link loop ends, where PHP follows links with no such guard (D166).
    """
    found, seen = [], set()

    def walk(folder: Path, relpath):
        if (
            relpath
            and _has_subdirectory(folder, ("Racers", "racers"))
            and _has_subdirectory(folder, ("Cars", "cars"))
        ):
            database = _database_file(folder)
            if database:
                found.append(FoundEvent(relpath, database))
                return
            there = [path for path in _database_names(folder) if path.exists()]
            if there:
                # #802, where `has_database_file()` reads it as no event.
                raise PermissionError(
                    errno.EACCES, os.strerror(errno.EACCES), str(there[0])
                )
        try:
            # D166: each folder once.
            real = folder.resolve()
            if real in seen:
                return
            seen.add(real)
            entries = sorted(os.scandir(folder), key=lambda entry: entry.name)
        except PermissionError:
            # D168, where PHP tests `is_readable()`: for the data dir at
            # `website/inc/standard-configs.inc:98`, below it at
            # `website/inc/standard-configs.inc:82`. Raised ahead of the
            # OSError a file gives.
            raise
        except OSError:
            return
        if not os.access(folder, os.X_OK):
            # D168: listed, but no name in it can be read.
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(folder))
        for entry in entries:
            # A file's scandir fails, so it is walked no further.
            walk(Path(entry.path), (*relpath, entry.name))

    walk(Path(data_dir), ())
    return sorted(found, key=functools.cmp_to_key(_compare_by_relpath))


def _split(path: str) -> list[str]:
    return [part for part in re.split(r"[\\/]", path) if part]


def is_windows_path(path: str) -> bool:
    return re.match(r"[A-Za-z]:[\\/]|\\\\", path) is not None


@dataclass(frozen=True)
class OldRoot:
    """The data dir the PHP server wrote its paths under, as components."""

    parts: tuple[str, ...]
    windows: bool

    def relocate(self, written: str, data_dir: Path) -> Path | None:
        """Where a path PHP wrote under the old data dir is under `data_dir`,
        or None for a path outside it."""
        parts = _split(written)
        head = parts[: len(self.parts)]
        if self.windows:
            same = [p.casefold() for p in head] == [p.casefold() for p in self.parts]
        else:
            same = tuple(head) == self.parts
        return data_dir.joinpath(*parts[len(self.parts) :]) if same else None


@dataclass(frozen=True)
class Match:
    event: FoundEvent
    how: str
    old_root: OldRoot


def match_active(sqlite_path: str, events: list[FoundEvent]) -> Match:
    """The found event whose SQLite file `config-database.inc` names: the file
    itself when it exists as written, or else the event whose SQLite file's
    path below the data dir is the longest tail of the path, compared in
    any case for a Windows path. Stops when none or several match."""
    windows = is_windows_path(sqlite_path)
    parts = _split(sqlite_path)
    written = Path(sqlite_path)
    if written.is_file():
        for event in events:
            if os.path.samefile(written, event.database):
                old = tuple(parts[: len(parts) - len(event.tail)])
                return Match(event, "the path exists as written", OldRoot(old, False))

    def fold(names):
        return [name.casefold() for name in names] if windows else list(names)

    matches = [
        event for event in events if fold(parts[-len(event.tail) :]) == fold(event.tail)
    ]
    longest = max((len(event.tail) for event in matches), default=0)
    best = [event for event in matches if len(event.tail) == longest]
    if not best:
        raise InstallError(
            f"the SQLite file {sqlite_path!r} that config-database.inc names is"
            " none of the event folders found"
        )
    if len(best) > 1:
        raise InstallError(
            f"the SQLite file {sqlite_path!r} that config-database.inc names"
            " matches several event folders: "
            + ", ".join("/".join(event.relpath) for event in best)
        )
    [event] = best
    old = tuple(parts[: len(parts) - len(event.tail)])
    return Match(event, f"by the tail {'/'.join(event.tail)}", OldRoot(old, windows))
