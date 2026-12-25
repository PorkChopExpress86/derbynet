"""A PHP database that is a symbolic link, with rows only in its -wal file or
an unfinished write in its -journal (#872)."""

import io
import shutil
import sqlite3
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command

from core.models import Event
from roster.models import Racer
from tests.file_modes import locked, not_as_root
from transfer.tests.legacy import (
    crashed_source,
    legacy_folder,
    source_rows,
    wal_source,
)
from transfer.tests.php_layouts import php_install

pytestmark = pytest.mark.django_db


def folder_states(root):
    """Each file in each folder of `root`, with its bytes."""
    return {str(p.relative_to(root)): p.read_bytes() for p in root.glob("*/*")}


def run(source):
    call_command(
        "import_derbynet", str(source), "--event", "Pack", stdout=io.StringIO()
    )


def car_name(event_name):
    return Racer.objects.get(event__name=event_name, car_number=101).car_name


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

    run(link)

    assert car_name("Pack") == "From WAL"
    assert folder_states(php) == before


@not_as_root
@pytest.mark.parametrize("mode", [0o100, 0o300])
def test_a_link_into_a_folder_it_can_search_but_not_list_imports_its_wal(
    tmp_path, mode
):
    real = wal_source(tmp_path)
    link = _link(tmp_path, real)

    with locked(real.parent, mode):
        run(link)

    assert car_name("Pack") == "From WAL"


@pytest.mark.parametrize("make_link", LINKS)
def test_a_linked_hot_journal_is_refused_by_its_real_path(tmp_path, make_link):
    """The step the message gives, taken on the folder it names, imports the
    rows from before the write (#872)."""
    php = tmp_path / "php"
    real = crashed_source(php, "other.sqlite3")
    link = make_link(php, real)
    before = folder_states(php)

    with pytest.raises(CommandError) as raised:
        run(link)

    assert str(raised.value) == (
        f"{link} has an unfinished write in {real}-journal: the PHP server crashed"
        f" or is still running. Stop it, copy the folder {real.parent}, open the"
        " other.sqlite3 in the copy once with sqlite3 to roll the write back, and"
        " import that file."
    )
    assert folder_states(php) == before
    assert not Event.objects.exists()

    copy = shutil.copytree(real.parent, tmp_path / "copy") / "other.sqlite3"
    car = "SELECT carname FROM RegistrationInfo WHERE carnumber = 101"
    [rolled_back] = source_rows(copy, car)
    [never_written] = source_rows(legacy_folder(tmp_path, "v10"), car)
    assert rolled_back == never_written
    run(copy)
    assert car_name("Pack") == never_written["carname"]


def test_migrate_from_php_imports_the_wal_of_a_linked_database(tmp_path, settings):
    settings.CONFIG_DIR = tmp_path / "django-config"
    install = php_install(tmp_path, "debian")
    link = install.data_dir / "2023" / "Pack 1" / "derbynet.sqlite3"
    link.unlink()
    link.symlink_to(wal_source(tmp_path))

    call_command(
        "migrate_from_php",
        str(install.config_dir),
        "--data-dir",
        str(install.data_dir),
        stdout=io.StringIO(),
    )

    assert car_name("Pack 1") == "From WAL"
