"""A PHP database that is a symbolic link, with rows only in its -wal file or
an unfinished write in its -journal (#872)."""

import io
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command

from core.models import Event
from roster.models import Racer
from tests.file_modes import locked, not_as_root
from transfer.tests.legacy import (
    FIXTURES,
    crashed_source,
    event_folder,
    legacy_folder,
    source_rows,
    wal_source,
)
from transfer.tests.php_layouts import php_install

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def config_dir(settings, tmp_path):
    settings.CONFIG_DIR = tmp_path / "django-config"


def folder_states(root):
    """Each file in each folder of `root`, with its bytes."""
    return {str(p.relative_to(root)): p.read_bytes() for p in root.glob("*/*")}


def import_derbynet(database):
    call_command(
        "import_derbynet", str(database), "--event", "Pack 1", stdout=io.StringIO()
    )


def migrate_from_php(database):
    """On the install that holds `database`, its open event's."""
    root = database.parents[3]
    call_command(
        "migrate_from_php",
        str(root / "local"),
        "--data-dir",
        str(root / "data"),
        stdout=io.StringIO(),
    )


COMMANDS = [import_derbynet, migrate_from_php]


def install_database(tmp_path):
    """The path of the open event's database in a PHP install, now free."""
    install = php_install(tmp_path, "debian")
    database = install.data_dir / "2023" / "Pack 1" / "derbynet.sqlite3"
    database.unlink()
    return database


def car_name():
    return Racer.objects.get(event__name="Pack 1", car_number=101).car_name


def _link(tmp_path, target):
    """An event folder's database that is a link to `target`."""
    link = tmp_path / "event" / "derbynet.sqlite3"
    link.parent.mkdir()
    link.symlink_to(target)
    return link


def _relative_link(tmp_path, real):
    return _link(tmp_path, Path("..") / real.relative_to(tmp_path))


def _chain(tmp_path, real):
    """A link to a relative link, in a folder of its own, to `real`."""
    middle = tmp_path / "middle" / "between.sqlite3"
    middle.parent.mkdir()
    middle.symlink_to(Path("..") / real.relative_to(tmp_path))
    return _link(tmp_path, middle)


LINKS = [_link, _relative_link, _chain]


@pytest.mark.parametrize("make_link", LINKS)
@pytest.mark.parametrize("mode, suffix", [("WAL", "-wal"), ("DELETE", "-journal")])
def test_sqlite_keeps_a_side_file_beside_the_file_a_link_leads_to(
    tmp_path, make_link, mode, suffix
):
    """SQLite's own rule, on which the importer's reading of a link rests
    (#872)."""
    real = legacy_folder(tmp_path, "v10", photos=False)
    link = make_link(tmp_path, real)
    writer = sqlite3.connect(link, isolation_level=None)
    writer.execute(f"PRAGMA journal_mode={mode}")
    writer.execute("BEGIN")
    writer.execute("DELETE FROM RaceInfo")

    found = list(tmp_path.glob(f"*/*{suffix}"))

    writer.close()
    assert found == [Path(f"{real}{suffix}")]


@pytest.mark.parametrize("make_link", LINKS)
def test_a_linked_wal_source_imports_its_wal_and_adds_no_side_files(
    tmp_path, make_link
):
    """The -wal is beside the file the link leads to and under that file's
    name, where SQLite keeps it. A -wal and a -journal beside the link are
    not of this database, for SQLite and so here (#872)."""
    php = tmp_path / "php"
    real = wal_source(php, "other.sqlite3")
    link = make_link(php, real)
    for suffix in ("-wal", "-journal"):
        shutil.copyfile(real, f"{link}{suffix}")
    before = folder_states(php)

    import_derbynet(link)

    assert car_name() == "From WAL"
    assert folder_states(php) == before


def linked_install(tmp_path):
    """The linked database of a PHP install, and the folder, the database and
    the -wal it leads to."""
    link = install_database(tmp_path)
    real = wal_source(tmp_path)
    link.symlink_to(real)
    return link, {"folder": real.parent, "database": real, "-wal": Path(f"{real}-wal")}


@not_as_root
@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize(
    "where, mode",
    [
        *[("folder", mode) for mode in (0o100, 0o300, 0o555)],
        ("database", 0o444),
        ("-wal", 0o444),
    ],
)
def test_a_linked_database_it_can_reach_imports_its_wal(tmp_path, command, where, mode):
    """In a folder it can search and not list, and in one, or as a file, it
    cannot write (#872)."""
    link, paths = linked_install(tmp_path)

    with locked(paths[where], mode):
        command(link)

    assert car_name() == "From WAL"


@not_as_root
@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize(
    "where, mode, said",
    [
        *[("folder", mode, "cannot read {link}") for mode in (0, 0o444, 0o644)],
        ("database", 0, "cannot read {link}"),
        ("-wal", 0, "cannot copy {link}: .*'{wal}'"),
    ],
)
def test_a_linked_database_or_wal_it_cannot_read_is_refused(
    tmp_path, command, where, mode, said
):
    link, paths = linked_install(tmp_path)

    with locked(paths[where], mode):
        with pytest.raises(
            CommandError, match=said.format(link=link, wal=paths["-wal"])
        ):
            command(link)

    assert not Event.objects.exists()


@pytest.mark.parametrize("make_link", LINKS)
def test_a_linked_hot_journal_is_refused_by_its_real_path(tmp_path, make_link):
    php = tmp_path / "php"
    real = crashed_source(php, "other.sqlite3")
    link = make_link(php, real)
    before = folder_states(php)

    with pytest.raises(CommandError) as raised:
        import_derbynet(link)

    assert str(raised.value) == (
        f"{link} has an unfinished write in {real}-journal: the PHP server crashed"
        f" or is still running. Stop it, back up the folder {real.parent}, roll the"
        " write back, as root or as the folder's owner, with: python -m sqlite3"
        f" {real} 'SELECT count(*) FROM sqlite_master' and import again."
    )
    assert folder_states(php) == before
    assert not Event.objects.exists()


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("linked", [False, True])
def test_the_command_the_refusal_gives_lets_the_import_go_on(tmp_path, command, linked):
    """Run by a shell as the message has it, on a path with a space. The import
    then has the name from before the write, and the photos (#872)."""
    database = install_database(tmp_path)
    folder = tmp_path / "old events" if linked else database.parent
    crashed = crashed_source(tmp_path / "live")
    shutil.copytree(crashed.parent, folder, dirs_exist_ok=True)
    shutil.copytree(FIXTURES / "v10-photos", folder, dirs_exist_ok=True)
    if linked:
        database.symlink_to(folder / "derbynet.sqlite3")
    with pytest.raises(CommandError) as raised:
        command(database)
    assert not Event.objects.exists()
    [step] = re.findall("owner, with: (.*) and import again", str(raised.value))

    subprocess.run(step, shell=True, check=True, timeout=60)
    command(database)

    [never_written] = source_rows(
        legacy_folder(tmp_path, "v10"),
        "SELECT carname FROM RegistrationInfo WHERE carnumber = 101",
    )
    assert car_name() == never_written["carname"]
    photos = event_folder(Event.objects.get(name="Pack 1"))
    assert (photos / "racers" / "head-111.jpg").is_file()
