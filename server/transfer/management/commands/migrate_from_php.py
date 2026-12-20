"""Move a PHP DerbyNet install into this server (#763).

The command reads the PHP config dir and data dir (`transfer.legacy.install`),
prints what it found, and imports each event folder with `import_derbynet`
(#14), the roles with `import_roles` (#16), and the files PHP kept beside
them. An event is named after its folder, or its path below the data dir
when two folders share a name, and a folder whose name an event already
has is skipped, so a second run imports only what the first did not. Each
folder of the data dir is walked once, where PHP follows links with no
guard (D166).
"""

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.events import EventRefused, make_active
from core.models import Event, RaceSettings, RaceState, SiteState
from core.services import event_dir
from kiosks.pages import from_legacy
from transfer.importer import (
    EVENT_MEDIA,
    RECORDINGS,
    ImportFailed,
    copy_tree,
    import_derbynet,
    tree_files,
)
from transfer.legacy import values
from transfer.legacy.install import (
    FoundEvent,
    InstallError,
    OldRoot,
    find_events,
    match_active,
    read_sqlite_path,
)
from transfer.legacy.photos import CAR_PHOTOS, HEADSHOTS, basename
from transfer.legacy.raceinfo import latest_values
from transfer.legacy.report import Kind
from transfer.legacy.source import SourceError, read_source

# The `RaceInfo` folder keys. The photo folders go to the importer's photo
# search (`photos_dir`), which falls back to the event folder's `racers/` and
# `cars/`, and are then copied whole beside the event folder's own; a
# recording folder found nowhere falls back to the event folder's own.
# Each photo key's `RaceSettings` field, and the event folder's own photo
# folders as `is_standard_config()` names them
# (`website/inc/standard-configs.inc:62-67`).
PHOTO_KEYS = {
    "photo-directory": ("photo_directory", HEADSHOTS.sibling_folders),
    "car-photo-directory": ("car_photo_directory", CAR_PHOTOS.sibling_folders),
}
RECORDING_KEYS = dict(
    zip(("video-directory", "logs-directory"), RECORDINGS, strict=True)
)


@dataclass
class Folder:
    """One `RaceInfo` folder: as PHP wrote it, and where it is read here."""

    key: str
    written: str
    path: Path | None
    how: str


@dataclass
class Planned:
    found: FoundEvent
    name: str
    exists: bool
    active: bool = False
    folders: dict[str, Folder] = field(default_factory=dict)
    custom_scenes: list[str] = field(default_factory=list)


class Command(BaseCommand):
    help = (
        "Import a PHP DerbyNet install: every event folder under its data dir,"
        " the event it had open as the active one, its roles, photos, videos,"
        " logs, and its custom images and slides. A second run skips the"
        " events an earlier run imported. A folder that links reach twice is"
        " walked once (D166)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "config_dir",
            type=Path,
            help="The PHP server's DERBYNET_CONFIG_DIR, which holds"
            " config-database.inc and config-roles.inc.",
        )
        parser.add_argument(
            "--data-dir",
            type=Path,
            help="The PHP server's DERBYNET_DATA_DIR, which holds the event"
            " folders. Default: the config dir, as in the Docker image.",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Print what was found and what would be imported, and write nothing.",
        )

    def handle(self, *args, config_dir, data_dir, dry_run, **options):
        if settings.LOCK_SETTINGS:
            raise CommandError(
                "DERBYNET_LOCK_SETTINGS is set, and the settings lock refuses"
                " importing events (D163)."
            )
        self.config_dir = config_dir
        self.data_dir = data_dir or config_dir
        try:
            plans = self._survey()
        except (InstallError, SourceError) as error:
            raise CommandError(str(error)) from None
        self._refuse_while_racing(plans)
        own_config = _same_folder(config_dir, settings.CONFIG_DIR)
        self._show_roles(plans, dry_run)
        self._show_shared(own_config)
        if dry_run:
            self.stdout.write("Dry run: nothing was written.")
            return
        self._import_roles(plans)
        for plan in plans:
            self._import_event(plan)
        if not own_config:
            self._copy_shared()

    # What is there ------------------------------------------------------

    def _survey(self):
        config = self.config_dir / "config-database.inc"
        # Before find_events: where the config dir is the data dir and its
        # user cannot search it, the stop names config-database.inc (#796).
        has_config = _found(config)
        try:
            found = find_events(self.data_dir)
        except PermissionError as error:
            raise _cannot_open(error) from None
        self.stdout.write(
            f"PHP config dir {self.config_dir}, data dir {self.data_dir}:"
            f" {len(found)} event folders"
        )
        old_root = active = None
        if has_config:
            sqlite_path = read_sqlite_path(config)
            match = match_active(sqlite_path, found)
            active, old_root = match.event, match.old_root
            self.stdout.write(
                f"active event: {'/'.join(active.relpath)}, the SQLite file"
                f" {sqlite_path!r} that config-database.inc names, matched {match.how}"
            )
        else:
            self.stdout.write(
                f"no {config}: importing every event folder, and marking none"
                " active beyond the first event on an empty server"
            )
        custom_pages = self._custom_pages()
        names = _event_names(found)
        plans = []
        for event in sorted(found, key=lambda e: e is not active):
            name = names[event]
            plan = Planned(
                event,
                name,
                exists=Event.objects.filter(name=name).exists(),
                active=event is active,
            )
            tables = read_source(event.database).tables
            rows = tables.get("raceinfo", [])
            self._plan_folders(plan, rows, old_root)
            plan.custom_scenes = _custom_scenes(tables, custom_pages)
            self._show_event(plan)
            plans.append(plan)
        for page in custom_pages:
            self.stdout.write(
                f"custom kiosk page {self.config_dir / 'kiosks' / page}: not"
                " imported, since kiosk pages are built in only (D10)"
            )
        return plans

    def _plan_folders(self, plan, rows, old_root):
        raceinfo = latest_values(rows)
        written = {
            key: raceinfo.get(key) or "" for key in (*PHOTO_KEYS, *RECORDING_KEYS)
        }
        if _car_photo_folder_unset(rows):
            written["car-photo-directory"] = written["photo-directory"]
        for key, path in written.items():
            folder = self._locate(key, path, old_root)
            if folder.path is None and key in RECORDING_KEYS:
                own = plan.found.folder / RECORDING_KEYS[key]
                if own.is_dir():
                    folder.path, folder.how = (
                        own,
                        f"{folder.how}; the event folder's own",
                    )
            plan.folders[key] = folder

    def _locate(self, key, written, old_root: OldRoot | None) -> Folder:
        """The folder as written, else under the data dir. A place that a
        folder above it keeps this server's user from searching stops the
        run there, before a later place is tried, as #805 asks
        (`test_a_raceinfo_folder_under_one_it_cannot_search_stops_and_writes_nothing`,
        `test_a_path_as_written_it_cannot_reach_stops_though_the_data_dir_has_it`)."""
        if not written:
            return Folder(key, written, None, "not set")
        path = Path(written)
        places = [(path, "as written")] if path.is_absolute() else []
        moved = old_root.relocate(written, self.data_dir) if old_root else None
        if moved is not None:
            places.append((moved, "under the data dir"))
        for place, how in places:
            found = _found(place)
            if found and stat.S_ISDIR(found.st_mode):
                return Folder(key, written, place, how)
        return Folder(key, written, None, "not found")

    def _custom_pages(self):
        """`all_kiosk_pages()`'s pages in `<configdir>/kiosks/`
        (`website/inc/kiosks.inc:262-267`)."""
        folder = self.config_dir / "kiosks"
        if not folder.is_dir():
            return []
        try:
            names = [p.name for p in folder.iterdir()]
        except PermissionError:
            raise _cannot_read(folder, folder) from None
        return sorted(name for name in names if name.endswith(".kiosk"))

    def _show_event(self, plan):
        action = (
            f"an event named {plan.name!r} already exists; skipped"
            if plan.exists
            else "import"
        )
        active = ", active" if plan.active else ""
        self.stdout.write(
            f"event {plan.name!r}{active}: {plan.found.database}: {action}"
        )
        for folder in plan.folders.values():
            where = (
                f"{folder.path}, {_count_files(folder.path)} files"
                if folder.path
                else "nothing to copy"
            )
            self.stdout.write(
                f"  {folder.key} {folder.written!r}: {folder.how}: {where}"
            )
        own_photos = [name for _, names in PHOTO_KEYS.values() for name in names]
        for media in (*own_photos, *EVENT_MEDIA):
            source = plan.found.folder / media
            if source.is_dir():
                self.stdout.write(f"  {media}/: {source}, {_count_files(source)} files")
        for scene in plan.custom_scenes:
            self.stdout.write(f"  {scene}")

    def _show_roles(self, plans, dry_run):
        roles = self.config_dir / "config-roles.inc"
        if not _found(roles):
            self.stdout.write(f"no {roles}: keeping the roles this server has")
            return
        earlier = next((plan.name for plan in plans if plan.exists), None)
        if earlier is not None:
            self.stdout.write(
                f"{roles}: roles left as they are, since an event named"
                f" {earlier!r} already exists"
            )
            return
        if dry_run:
            self.stdout.write(f"roles from {roles}:")
            call_command("import_roles", str(roles), "--dry-run", stdout=self.stdout)

    def _show_shared(self, own_config):
        if own_config:
            self.stdout.write(
                f"{self.config_dir} is this server's config dir: its config-url,"
                " imagery/ and slides/ stay where they are"
            )
        for media in EVENT_MEDIA:
            source = self.config_dir / media
            if source.is_dir():
                self.stdout.write(
                    f"shared {media}/: {source}, {_count_files(source)} files"
                )
        url = self.config_dir / "config-url"
        if _found(url) and url.is_file():
            try:
                text = url.read_text()
            except PermissionError:
                raise _cannot_read(url, url) from None
            self.stdout.write(f"config-url: {text.strip()!r}")
        if _found(self.config_dir / "settings.lock"):
            self.stdout.write(
                "settings.lock: found. Set DERBYNET_LOCK_SETTINGS=1 in this"
                " server's environment to lock the settings, as it did."
            )

    def _refuse_while_racing(self, plans):
        """`make_active()` refuses while the active event is racing, so the
        run stops before writing anything."""
        state = SiteState.objects.filter(pk=1).first()
        if state is None or not any(p.active and not p.exists for p in plans):
            return
        if RaceState.objects.filter(event=state.active_event, racing=True).exists():
            raise CommandError(
                f"{state.active_event.name} is racing. Stop racing before"
                " importing, since the PHP install's open event is made the"
                " active one."
            )

    # What is written ----------------------------------------------------

    def _import_roles(self, plans):
        roles = self.config_dir / "config-roles.inc"
        if _found(roles) and not any(plan.exists for plan in plans):
            self.stdout.write(f"roles from {roles}:")
            call_command("import_roles", str(roles), stdout=self.stdout)

    def _import_event(self, plan):
        if plan.exists:
            return
        folders = plan.folders
        try:
            report = import_derbynet(
                plan.found.database,
                event_name=plan.name,
                photos_dir=folders["photo-directory"].path,
                car_photos_dir=folders["car-photo-directory"].path,
            )
        except (ImportFailed, SourceError) as error:
            raise CommandError(f"{plan.found.folder}: {error}") from None
        self.stdout.write(report.summary())
        for finding in report.findings:
            if finding.kind == Kind.MISSING_PHOTO:
                self.stdout.write(f"missing photo: {finding.detail}")
        event = Event.objects.get(pk=report.event["id"])
        if plan.active:
            self._make_active(event)
        race_settings = RaceSettings.for_event(event)
        self._copy_photo_folders(plan, race_settings)
        for key, target in (
            ("video-directory", race_settings.video_directory),
            ("logs-directory", race_settings.logs_directory),
        ):
            source = folders[key].path
            if source is None:
                self.stdout.write(
                    f"{plan.name!r}: no {key} folder found for {folders[key].written!r}"
                )
                continue
            copied = copy_tree(source, Path(target))
            self.stdout.write(
                f"{plan.name!r}: {copied} files from {source} to {target}"
            )
        for media in EVENT_MEDIA:
            target = event_dir(event.slug) / media
            copied = copy_tree(plan.found.folder / media, target)
            self.stdout.write(f"{plan.name!r}: {copied} files to {target}")

    def _copy_photo_folders(self, plan, race_settings):
        """The photos no racer points at, which the import leaves behind:
        each `RaceInfo` photo folder whole, then the event folder's own
        `racers/` and `cars/`, where a file already there stays."""
        for key, (field_name, own) in PHOTO_KEYS.items():
            target = Path(getattr(race_settings, field_name))
            sources = [plan.folders[key].path]
            sources += [plan.found.folder / name for name in own]
            for source in dict.fromkeys(s for s in sources if s and s.is_dir()):
                copied = copy_tree(source, target, keep=True)
                self.stdout.write(
                    f"{plan.name!r}: {copied} more photo files from {source} to"
                    f" {target}"
                )

    def _make_active(self, event):
        try:
            with transaction.atomic():
                switched = make_active(event)
        except EventRefused as error:
            raise CommandError(error.description) from None
        replaced = (
            f"; {switched.replaced.name!r} is now read-only"
            if switched.replaced
            else ""
        )
        self.stdout.write(f"{event.name!r} is the active event{replaced}")

    def _copy_shared(self):
        """The config dir's files `media.slides` and `ui.server_urls` read,
        where a file this server has already stays."""
        for media in EVENT_MEDIA:
            source = self.config_dir / media
            target = settings.CONFIG_DIR / media
            copied = copy_tree(source, target, keep=True)
            if source.is_dir():
                kept = _count_files(source) - copied
                self.stdout.write(
                    f"shared {media}/: {copied} files to {target}, {kept} kept"
                    " as this server has them"
                )
        url, target = self.config_dir / "config-url", settings.CONFIG_DIR / "config-url"
        # No _found here: _show_shared's probe of this file has already stopped
        # the run if it cannot be read.
        if not url.is_file():
            return
        if target.exists():
            self.stdout.write(f"config-url: kept {target}, which this server has")
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(url.read_bytes())
        self.stdout.write(f"config-url: copied to {target}")


def _event_names(found):
    """Each event's folder name, or its path below the data dir when two
    folders share a name."""
    counts = {}
    for event in found:
        counts[event.relpath[-1]] = counts.get(event.relpath[-1], 0) + 1
    return {
        event: event.relpath[-1]
        if counts[event.relpath[-1]] == 1
        else "/".join(event.relpath)
        for event in found
    }


def _custom_scenes(tables, custom_pages):
    """A line for each scene kiosk that shows a page of `custom_pages`."""
    scenes = {row["sceneid"]: row["name"] for row in tables.get("scenes", [])}
    lines = []
    for row in tables.get("scenekiosk", []):
        # A built-in page leaves `unknown` empty, which names no file.
        page = from_legacy(row.get("page")).unknown
        if basename(page) in custom_pages:
            lines.append(
                f"scene {scenes.get(row['sceneid'])!r} kiosk {row['kiosk_name']!r}"
                f" names the custom page {page!r}, which is not imported (D10);"
                " the kiosk shows the identify page"
            )
    return lines


def _car_photo_folder_unset(rows):
    """Whether `car_photo_directory()` falls back to the photo directory
    (`website/inc/photo-config.inc:35-39`): when `read_raceinfo()` gives
    `false`, for no `car-photo-directory` row or a NULL one
    (`website/inc/data.inc:79-86`), but not for an empty one. Of repeated
    rows the highest `raceinfoid` counts, as `latest_values()` takes it."""
    found = [
        row for row in rows if values.text(row["itemkey"]) == "car-photo-directory"
    ]
    if not found:
        return True
    return (
        max(found, key=lambda row: values.id_order(row["raceinfoid"]))["itemvalue"]
        is None
    )


def _found(path: Path) -> os.stat_result | None:
    """`path.stat()`, or None for any other OSError, such as not found;
    raises CommandError on PermissionError, for which `Path.exists()`
    answers False (#796), naming `_unsearchable(path)` (#805)."""
    try:
        return path.stat()
    except PermissionError:
        raise _cannot_read(path, _unsearchable(path)) from None
    except OSError:
        return None


def _unsearchable(path: Path) -> Path:
    """The folder this server's user cannot search that keeps it from
    `path`, whose `stat()` raised PermissionError: `path`'s names taken in
    turn as `stat()` takes them, a link's target in place of the link and
    `..` looked up in the folder reached, up to the first name it cannot
    `lstat()`, which can be several folders up
    (`test_the_stop_names_the_folder_above_that_it_cannot_search`,
    `test_the_stop_names_the_folder_a_link_leads_into`,
    `test_the_stop_names_the_folder_whose_dot_dot_it_cannot_take`,
    `test_a_dot_dot_it_can_take_is_taken_where_stat_takes_it`). After 40
    links, as many as `stat()` follows, the folder reached
    (`test_unsearchable_follows_the_links_stat_follows_and_then_ends`)."""
    folder = Path("/")
    names = list(Path.cwd().joinpath(path).parts[1:])
    links = 0
    while names:
        name = names.pop(0)
        child = folder / name
        try:
            mode = child.lstat().st_mode
            target = os.readlink(child) if stat.S_ISLNK(mode) else None
        except OSError:
            return folder
        if target is None:
            folder = folder.parent if name == ".." else child
            continue
        links += 1
        if links > 40:
            return folder
        target = Path(target)
        if target.is_absolute():
            folder = Path("/")
        names[:0] = target.parts[1:] if target.is_absolute() else target.parts
    return folder


def _count_files(source: Path) -> int:
    """`tree_files(source)`'s count; CommandError for a folder under
    `source` that this server's user cannot open (#799), or a file there
    it cannot read (#802)."""
    try:
        return len(tree_files(source))
    except PermissionError as error:
        raise _cannot_open(error) from None


def _cannot_open(error: PermissionError) -> CommandError:
    """`_cannot_read` for the folder or file `error` names."""
    path = Path(error.filename)
    return _cannot_read(path, path)


def _cannot_read(path: Path, folder: Path) -> CommandError:
    return CommandError(
        f"this server's user cannot read {path}: check the owner and mode"
        f" of {folder} and of the folders above it"
    )


def _same_folder(a: Path, b: Path) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False
