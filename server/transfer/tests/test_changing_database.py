"""Refusing a PHP database that changes during its copy, or whose -wal or
-journal side file cannot be followed (#894)."""

import io
import os
import re
import shlex
import shutil
import sqlite3
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command

from core.models import Event
from roster.models import Racer
from tests.file_modes import locked, not_as_root
from transfer.legacy import source as legacy_source
from transfer.tests.legacy import (
    FIXTURES,
    crashed_source,
    legacy_folder,
    source_rows,
    wal_source,
)
from transfer.tests.php_layouts import php_install

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def config_dir(settings, tmp_path):
    settings.CONFIG_DIR = tmp_path / "django-config"


def _folder_states(folder: Path) -> dict[str, bytes]:
    states = {p.name: p.read_bytes() for p in folder.iterdir() if p.is_file()}
    assert "derbynet.sqlite3" in states
    return states


def _import_derbynet(database: Path):
    call_command(
        "import_derbynet", str(database), "--event", "Pack 1", stdout=io.StringIO()
    )


def _migrate_from_php(database: Path):
    """Run `migrate_from_php` on the PHP install holding `database`."""
    root = database.parents[3]
    call_command(
        "migrate_from_php",
        str(root / "local"),
        "--data-dir",
        str(root / "data"),
        stdout=io.StringIO(),
    )


COMMANDS = [_import_derbynet, _migrate_from_php]


def _installed_database(tmp_path: Path) -> Path:
    install = php_install(tmp_path, "debian")
    return install.data_dir / "2023" / "Pack 1" / "derbynet.sqlite3"


def _car_name(car_number: int) -> str:
    return Racer.objects.get(event__name="Pack 1", car_number=car_number).car_name


def _changing_match(database: Path) -> str:
    return (
        rf"{re.escape(str(database))} changed while it was being copied:"
        r" stop the PHP server and import again\."
    )


def _intercept_next_copy(monkeypatch, on_copy):
    """Run `on_copy(real_copyfile, src, dst, follow_symlinks)` on the next copy."""
    real_copyfile = shutil.copyfile

    def wrapped(src, dst, *, follow_symlinks=True):
        monkeypatch.setattr(legacy_source.shutil, "copyfile", real_copyfile)
        return on_copy(real_copyfile, src, dst, follow_symlinks)

    monkeypatch.setattr(legacy_source.shutil, "copyfile", wrapped)


def _intercept_copy_of(monkeypatch, target: Path, on_copy):
    """Run `on_copy(real_copyfile, src, dst, follow_symlinks)` when `target` copies."""
    real_copyfile = shutil.copyfile

    def wrapped(src, dst, *, follow_symlinks=True):
        if Path(src) == target:
            monkeypatch.setattr(legacy_source.shutil, "copyfile", real_copyfile)
            return on_copy(real_copyfile, src, dst, follow_symlinks)
        return real_copyfile(src, dst, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(legacy_source.shutil, "copyfile", wrapped)


@pytest.mark.parametrize("command", COMMANDS)
def test_untouched_delete_database_imports_cleanly(tmp_path, command):
    database = _installed_database(tmp_path)
    [row] = source_rows(
        database,
        "SELECT carname FROM RegistrationInfo WHERE carnumber = 101",
    )
    before = _folder_states(database.parent)
    assert f"{database.name}-wal" not in before

    command(database)

    assert _car_name(101) == row["carname"]
    assert _folder_states(database.parent) == before


@pytest.mark.parametrize("command", COMMANDS)
def test_untouched_wal_database_imports_cleanly(tmp_path, command):
    database = _installed_database(tmp_path)
    wal = wal_source(tmp_path / "wal")
    shutil.copyfile(wal, database)
    shutil.copyfile(f"{wal}-wal", f"{database}-wal")

    before = _folder_states(database.parent)
    assert f"{database.name}-wal" in before

    command(database)

    assert _car_name(101) == "From WAL"
    assert _folder_states(database.parent) == before


@pytest.mark.parametrize("command", COMMANDS)
def test_side_file_symlink_to_real_file_still_imports(tmp_path, command):
    database = _installed_database(tmp_path)
    wal = wal_source(tmp_path / "wal")
    shutil.copyfile(wal, database)
    Path(f"{database}-wal").symlink_to(f"{wal}-wal")
    before_names = {p.name for p in database.parent.iterdir()}

    command(database)

    assert _car_name(101) == "From WAL"
    assert {p.name for p in database.parent.iterdir()} == before_names


@pytest.mark.parametrize("command", COMMANDS)
def test_journal_symlink_to_real_hot_journal_keeps_rollback_message(tmp_path, command):
    database = _installed_database(tmp_path)
    crashed = crashed_source(tmp_path / "live")
    shutil.copyfile(crashed, database)
    Path(f"{database}-journal").symlink_to(f"{crashed}-journal")
    before_names = {p.name for p in database.parent.iterdir()}

    with pytest.raises(CommandError, match=r"unfinished write.*-journal"):
        command(database)

    assert not Event.objects.exists()
    assert {p.name for p in database.parent.iterdir()} == before_names


@pytest.mark.parametrize("command", COMMANDS)
def test_unchanged_hot_journal_keeps_rollback_message(tmp_path, command):
    database = _installed_database(tmp_path)
    crashed = crashed_source(tmp_path / "live")
    shutil.copytree(crashed.parent, database.parent, dirs_exist_ok=True)
    shutil.copytree(FIXTURES / "v10-photos", database.parent, dirs_exist_ok=True)
    before = _folder_states(database.parent)

    with pytest.raises(CommandError) as raised:
        command(database)

    assert str(raised.value) == (
        f"{database} has an unfinished write in {database}-journal: the PHP server"
        f" crashed or is still running. Stop it, back up the folder"
        f" {database.parent}, roll the write back, as root or as the folder's"
        f" owner, with: python -m sqlite3 {shlex.quote(str(database))}"
        " 'SELECT count(*) FROM sqlite_master' and import again."
    )
    assert _folder_states(database.parent) == before
    assert not Event.objects.exists()


@pytest.mark.parametrize("command", COMMANDS)
def test_whole_write_during_database_copy_is_refused(tmp_path, monkeypatch, command):
    database = _installed_database(tmp_path)
    setup = sqlite3.connect(database)
    setup.execute(
        "UPDATE RegistrationInfo SET carname ="
        " printf('Old-%03d-%s', carnumber, hex(zeroblob(240)))"
    )
    setup.commit()
    setup.close()
    before_names = {p.name for p in database.parent.iterdir()}

    def write_mid_copy(_copyfile, src, dst, _follow_symlinks):
        before_bytes = Path(src).read_bytes()
        first = before_bytes.index(b"Old-")
        last = before_bytes.rindex(b"Old-")
        mid = ((first + last) // 2) & ~4095
        assert first < mid < last
        writer = sqlite3.connect(database)
        writer.execute(
            "UPDATE RegistrationInfo SET carname ="
            " printf('New-%03d-%s', carnumber, hex(zeroblob(240)))"
        )
        writer.commit()
        writer.close()
        after_bytes = Path(src).read_bytes()
        Path(dst).write_bytes(before_bytes[:mid] + after_bytes[mid:])
        return dst

    _intercept_next_copy(monkeypatch, write_mid_copy)

    with pytest.raises(CommandError, match=_changing_match(database)):
        command(database)

    assert not Event.objects.exists()
    assert {p.name for p in database.parent.iterdir()} == before_names


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("action", ["COMMIT", "ROLLBACK"])
def test_open_delete_write_finishing_before_journal_copy_is_refused(
    tmp_path, monkeypatch, command, action
):
    database = _installed_database(tmp_path)
    writer = sqlite3.connect(database, isolation_level=None)
    writer.execute("PRAGMA cache_size=1")
    writer.execute("BEGIN")
    writer.execute("UPDATE RegistrationInfo SET carname = hex(randomblob(500))")
    journal = Path(f"{database}-journal")
    assert journal.exists()
    before_names = {p.name for p in database.parent.iterdir()}

    def finish_after_real_copy(real_copyfile, src, dst, follow_symlinks):
        result = real_copyfile(src, dst, follow_symlinks=follow_symlinks)
        writer.execute(action)
        writer.close()
        return result

    _intercept_next_copy(monkeypatch, finish_after_real_copy)

    try:
        with pytest.raises(CommandError, match=_changing_match(database)):
            command(database)
    finally:
        writer.close()

    assert not Event.objects.exists()
    assert {p.name for p in database.parent.iterdir()} == before_names - {journal.name}


@pytest.mark.parametrize("command", COMMANDS)
def test_wal_last_connection_closing_after_database_copy_is_refused(
    tmp_path, monkeypatch, command
):
    database = _installed_database(tmp_path)
    writer = sqlite3.connect(database)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute(
        "UPDATE RegistrationInfo SET carname = 'From WAL' WHERE carnumber = 101"
    )
    writer.commit()
    assert Path(f"{database}-wal").exists()
    before_names = {p.name for p in database.parent.iterdir()}

    def close_after_real_copy(real_copyfile, src, dst, follow_symlinks):
        result = real_copyfile(src, dst, follow_symlinks=follow_symlinks)
        writer.close()
        return result

    _intercept_next_copy(monkeypatch, close_after_real_copy)

    try:
        with pytest.raises(CommandError, match=_changing_match(database)):
            command(database)
    finally:
        writer.close()

    assert not Event.objects.exists()
    assert {p.name for p in database.parent.iterdir()} <= before_names


@pytest.mark.parametrize("command", COMMANDS)
def test_wal_checkpoint_and_write_during_copy_is_refused(
    tmp_path, monkeypatch, command
):
    database = _installed_database(tmp_path)
    writer = sqlite3.connect(database)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute(
        "UPDATE RegistrationInfo SET carname = 'From WAL' WHERE carnumber = 101"
    )
    writer.commit()

    def checkpoint_and_write(real_copyfile, src, dst, follow_symlinks):
        result = real_copyfile(src, dst, follow_symlinks=follow_symlinks)
        writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        cur = writer.execute(
            "UPDATE RegistrationInfo SET carname = 'After Checkpoint'"
            " WHERE carnumber = 202"
        )
        assert cur.rowcount == 1
        writer.commit()
        return result

    _intercept_next_copy(monkeypatch, checkpoint_and_write)

    try:
        with pytest.raises(CommandError, match=_changing_match(database)):
            command(database)
    finally:
        writer.close()

    assert not Event.objects.exists()


@pytest.mark.parametrize("command", COMMANDS)
def test_wal_write_after_database_copy_is_refused(tmp_path, monkeypatch, command):
    database = _installed_database(tmp_path)
    writer = sqlite3.connect(database)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute(
        "UPDATE RegistrationInfo SET carname = 'From WAL' WHERE carnumber = 101"
    )
    writer.commit()

    def write_to_wal_only(real_copyfile, src, dst, follow_symlinks):
        result = real_copyfile(src, dst, follow_symlinks=follow_symlinks)
        cur = writer.execute(
            "UPDATE RegistrationInfo SET carname = 'Second WAL' WHERE carnumber = 202"
        )
        assert cur.rowcount == 1
        writer.commit()
        return result

    _intercept_next_copy(monkeypatch, write_to_wal_only)

    try:
        with pytest.raises(CommandError, match=_changing_match(database)):
            command(database)
    finally:
        writer.close()

    assert not Event.objects.exists()


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("suffix", ["-wal", "-journal"])
def test_side_file_appearing_during_copy_is_refused(
    tmp_path, monkeypatch, command, suffix
):
    database = _installed_database(tmp_path)
    side = database.with_name(database.name + suffix)
    assert not side.exists()

    def create_side(real_copyfile, src, dst, follow_symlinks):
        result = real_copyfile(src, dst, follow_symlinks=follow_symlinks)
        side.write_bytes(b"late side file")
        return result

    _intercept_next_copy(monkeypatch, create_side)

    with pytest.raises(CommandError, match=_changing_match(database)):
        command(database)

    assert not Event.objects.exists()


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("suffix", ["-wal", "-journal"])
def test_side_file_changing_during_its_copy_is_refused(
    tmp_path, monkeypatch, command, suffix
):
    database = _installed_database(tmp_path)
    if suffix == "-wal":
        wal = wal_source(tmp_path / "wal")
        shutil.copyfile(wal, database)
        shutil.copyfile(f"{wal}-wal", f"{database}-wal")
    else:
        crashed = crashed_source(tmp_path / "live")
        shutil.copytree(crashed.parent, database.parent, dirs_exist_ok=True)
        shutil.copytree(FIXTURES / "v10-photos", database.parent, dirs_exist_ok=True)
    side = database.with_name(database.name + suffix)

    def mutate_side(real_copyfile, src, dst, follow_symlinks):
        assert Path(src) == side
        result = real_copyfile(src, dst, follow_symlinks=follow_symlinks)
        with side.open("ab") as f:
            f.write(b"\x00")
        return result

    _intercept_copy_of(monkeypatch, side, mutate_side)

    with pytest.raises(CommandError, match=_changing_match(database)):
        command(database)

    assert not Event.objects.exists()


@pytest.mark.parametrize("command", COMMANDS)
def test_size_change_with_preserved_mtime_and_inode_is_refused(
    tmp_path, monkeypatch, command
):
    database = _installed_database(tmp_path)
    before_names = {p.name for p in database.parent.iterdir()}

    def grow_with_same_mtime(real_copyfile, src, dst, follow_symlinks):
        result = real_copyfile(src, dst, follow_symlinks=follow_symlinks)
        st = database.stat()
        with database.open("ab") as f:
            f.write(b"\x00" * 4096)
        os.utime(database, ns=(st.st_atime_ns, st.st_mtime_ns))
        assert database.stat().st_ino == st.st_ino
        assert database.stat().st_mtime_ns == st.st_mtime_ns
        assert database.stat().st_size != st.st_size
        return result

    _intercept_next_copy(monkeypatch, grow_with_same_mtime)

    with pytest.raises(CommandError, match=_changing_match(database)):
        command(database)

    assert not Event.objects.exists()
    assert {p.name for p in database.parent.iterdir()} == before_names


@pytest.mark.parametrize("command", COMMANDS)
def test_inode_change_with_preserved_size_and_mtime_is_refused(
    tmp_path, monkeypatch, command
):
    database = _installed_database(tmp_path)
    before_names = {p.name for p in database.parent.iterdir()}

    def replace_inode(real_copyfile, src, dst, follow_symlinks):
        result = real_copyfile(src, dst, follow_symlinks=follow_symlinks)
        st = database.stat()
        replacement = database.with_name(database.name + ".replacement")
        replacement.write_bytes(database.read_bytes())
        os.utime(replacement, ns=(st.st_atime_ns, st.st_mtime_ns))
        replacement.replace(database)
        assert database.stat().st_size == st.st_size
        assert database.stat().st_mtime_ns == st.st_mtime_ns
        assert database.stat().st_ino != st.st_ino
        return result

    _intercept_next_copy(monkeypatch, replace_inode)

    with pytest.raises(CommandError, match=_changing_match(database)):
        command(database)

    assert not Event.objects.exists()
    assert {p.name for p in database.parent.iterdir()} == before_names


def test_linked_database_refusal_names_the_link(tmp_path, monkeypatch):
    real = legacy_folder(tmp_path, "v10", photos=False)
    link = tmp_path / "event" / "derbynet.sqlite3"
    link.parent.mkdir()
    link.symlink_to(real)

    def touch_real(real_copyfile, src, dst, follow_symlinks):
        result = real_copyfile(src, dst, follow_symlinks=follow_symlinks)
        writer = sqlite3.connect(real)
        writer.execute(
            "UPDATE RegistrationInfo SET carname = 'Changed' WHERE carnumber = 101"
        )
        writer.commit()
        writer.close()
        return result

    _intercept_next_copy(monkeypatch, touch_real)

    with pytest.raises(CommandError, match=_changing_match(link)):
        _import_derbynet(link)

    assert not Event.objects.exists()


@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("suffix", ["-wal", "-journal"])
@pytest.mark.parametrize(
    "target_for, reason",
    [
        (lambda tmp, _side: tmp / "missing", "No such file or directory"),
        (lambda _tmp, side: side.name, "Too many levels of symbolic links"),
    ],
)
def test_dangling_or_looping_side_symlink_is_refused(
    tmp_path, command, suffix, target_for, reason
):
    database = _installed_database(tmp_path)
    side = database.with_name(database.name + suffix)
    side.symlink_to(target_for(tmp_path, side))
    before_names = {p.name for p in database.parent.iterdir()}

    with pytest.raises(
        CommandError,
        match=(
            rf"cannot copy {re.escape(str(database))}: .*{reason}.*"
            rf"{re.escape(str(side))}"
        ),
    ):
        command(database)

    assert not Event.objects.exists()
    assert {p.name for p in database.parent.iterdir()} == before_names


@not_as_root
@pytest.mark.parametrize("command", COMMANDS)
@pytest.mark.parametrize("suffix", ["-wal", "-journal"])
@pytest.mark.parametrize("mode", [0o000, 0o444, 0o644])
def test_side_symlink_into_unsearchable_folder_is_refused(
    tmp_path, command, suffix, mode
):
    database = _installed_database(tmp_path)
    secret = tmp_path / "secret"
    secret.mkdir()
    target = secret / f"target{suffix}"
    target.write_bytes(b"data")
    side = database.with_name(database.name + suffix)
    side.symlink_to(target)

    with locked(secret, mode):
        with pytest.raises(
            CommandError,
            match=rf"cannot copy {re.escape(str(database))}: .*{re.escape(str(side))}",
        ):
            command(database)

    assert not Event.objects.exists()


def _linked_db(tmp_path: Path) -> tuple[Path, Path]:
    real = legacy_folder(tmp_path, "v10", photos=False)
    link = tmp_path / "event" / "derbynet.sqlite3"
    link.parent.mkdir()
    link.symlink_to(real)
    return link, real


@pytest.mark.parametrize("suffix", ["-wal", "-journal"])
@pytest.mark.parametrize(
    "target_for, reason",
    [
        (lambda tmp, _side: tmp / "missing", "No such file or directory"),
        (lambda _tmp, side: side.name, "Too many levels of symbolic links"),
    ],
)
def test_linked_database_dangling_or_looping_side_symlink_is_refused(
    tmp_path, suffix, target_for, reason
):
    link, real = _linked_db(tmp_path)
    side = real.with_name(real.name + suffix)
    side.symlink_to(target_for(tmp_path, side))

    with pytest.raises(
        CommandError,
        match=(
            rf"cannot copy {re.escape(str(link))}: .*{reason}.*"
            rf"{re.escape(str(side))}"
        ),
    ):
        _import_derbynet(link)

    assert not Event.objects.exists()


@not_as_root
@pytest.mark.parametrize("suffix", ["-wal", "-journal"])
@pytest.mark.parametrize("mode", [0o000, 0o444, 0o644])
def test_linked_database_unsearchable_side_symlink_is_refused(tmp_path, suffix, mode):
    link, real = _linked_db(tmp_path)
    secret = tmp_path / "secret"
    secret.mkdir()
    target = secret / f"target{suffix}"
    target.write_bytes(b"data")
    side = real.with_name(real.name + suffix)
    side.symlink_to(target)

    with locked(secret, mode):
        with pytest.raises(
            CommandError,
            match=(
                rf"cannot copy {re.escape(str(link))}: .*Permission denied.*"
                rf"{re.escape(str(side))}"
            ),
        ):
            _import_derbynet(link)

    assert not Event.objects.exists()
