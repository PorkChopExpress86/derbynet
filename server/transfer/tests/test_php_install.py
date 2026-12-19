"""Reading a PHP install without running PHP (#763): its config-database.inc,
its event folders, the event it had open, and where its folders went."""

import json
import os
from pathlib import Path

import pytest

from tests.file_modes import locked, not_as_root
from transfer.legacy.install import (
    InstallError,
    OldRoot,
    find_events,
    match_active,
    php_string,
    read_sqlite_path,
)

STRINGS = Path(__file__).parent / "fixtures" / "php-strings" / "strings.json"


@pytest.mark.parametrize(
    "entry", json.loads(STRINGS.read_text()), ids=lambda entry: entry["source"]
)
def test_a_literal_reads_as_php_reads_it(entry):
    """Each literal of PHP's sweep (fixtures/php-strings/sweep.php): every
    printable character after a backslash, a `$` and a `{`, in both quotes,
    and the escapes that read several characters. One PHP reads as a constant
    string gives PHP's bytes; any other is refused."""
    if entry["constant"]:
        assert os.fsencode(php_string(entry["source"])).hex() == entry["value"]
    else:
        with pytest.raises(InstallError):
            php_string(entry["source"])


def _config(tmp_path, text):
    path = tmp_path / "config-database.inc"
    path.write_text(text)
    return path


# The forms `config-database.inc` took (#763, Current PHP behavior).
TODAY = """<?php
$homedir = {homedir};
$db_connection_string = {connection};
$db = new PDO($db_connection_string, '', '',
               array (
));

$db->setAttribute(PDO::ATTR_CASE, PDO::CASE_LOWER);
?>"""
BEFORE_HOMEDIR = """<?php
$db_connection_string = {connection};
$db = new PDO($db_connection_string, '', '',
               array (
));
?>"""
INLINE_EXPORTED = """<?php
$db = new PDO({connection}, '', '',
               array (
  1002 => 'SET NAMES utf8',
));
?>
"""
INLINE_DOUBLE = """<?php
$db = new PDO({connection}, "", "",
               array());
?>
"""


@pytest.mark.parametrize(
    ("form", "homedir", "connection", "expected"),
    [
        (
            TODAY,
            "'/var/lib/derbynet/2023/Pack 1'",
            "'sqlite:/var/lib/derbynet/2023/Pack 1/derbynet.sqlite3'",
            "/var/lib/derbynet/2023/Pack 1/derbynet.sqlite3",
        ),
        (
            TODAY,
            "false",
            "'sqlite:/home/den/race.sqlite3'",
            "/home/den/race.sqlite3",
        ),
        (
            TODAY,
            "'C:\\\\DerbyNet\\\\Data\\\\2023\\\\Pack 1'",
            "'sqlite:C:\\\\DerbyNet\\\\Data\\\\2023\\\\Pack 1\\\\derbynet.sqlite3'",
            "C:\\DerbyNet\\Data\\2023\\Pack 1\\derbynet.sqlite3",
        ),
        (
            TODAY,
            "'/x'",
            "'sqlite:/Users/den/Public/Den\\'s Pack/derbynet.sqlite3'",
            "/Users/den/Public/Den's Pack/derbynet.sqlite3",
        ),
        (
            BEFORE_HOMEDIR,
            None,
            "'sqlite:/var/lib/derbynet/2019/Pack 1/derbynet.sqlite3'",
            "/var/lib/derbynet/2019/Pack 1/derbynet.sqlite3",
        ),
        (
            INLINE_EXPORTED,
            None,
            "'sqlite:/var/lib/derbynet/2016/Pack 1/derbynet.sqlite3'",
            "/var/lib/derbynet/2016/Pack 1/derbynet.sqlite3",
        ),
        (
            INLINE_DOUBLE,
            None,
            '"sqlite:/var/lib/derbynet/2015/Pack 1/derbynet.sqlite3"',
            "/var/lib/derbynet/2015/Pack 1/derbynet.sqlite3",
        ),
    ],
)
def test_each_form_php_wrote_gives_its_sqlite_path(
    tmp_path, form, homedir, connection, expected
):
    path = _config(tmp_path, form.format(homedir=homedir, connection=connection))
    assert read_sqlite_path(path) == expected


NO_STRING = "it gives the database no connection string"


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("", NO_STRING),
        ("<?php $db = new PDO($dsn, '', ''); ?>", NO_STRING),
        ("<?php $db = new PDO('sqlite:' . $dir, '', ''); ?>", NO_STRING),
        ("<?php $db_connection_string = 'sqlite:' . $dir; ?>", NO_STRING),
        ("<?php $db_connection_string = $dsn; ?>", NO_STRING),
        ("<?php $homedir = '/var/lib/derbynet/2023/Pack 1'; ?>", NO_STRING),
        (
            '<?php $db = new PDO("sqlite:$dir/derbynet.sqlite3", "", ""); ?>',
            "'\"sqlite:$dir/derbynet.sqlite3\"' is not a constant string",
        ),
        ("<?php $homedir = <<<END\nx\nEND;\n?>", "unexpected '<<<END\\nx\\nEND;\\n?>'"),
        (
            "<?php $db_connection_string = 'sqlite:/x.sqlite3",
            'unexpected "\'sqlite:/x.sqlite3"',
        ),
    ],
)
def test_a_file_it_cannot_read_names_the_path(tmp_path, text, why):
    path = _config(tmp_path, text)
    with pytest.raises(InstallError) as raised:
        read_sqlite_path(path)
    assert str(raised.value) == f"cannot read {path}: {why}"


def test_a_config_database_that_cannot_be_opened_names_why(tmp_path):
    path = tmp_path / "config-database.inc"
    path.mkdir()
    with pytest.raises(InstallError) as raised:
        read_sqlite_path(path)
    assert str(raised.value) == f"cannot read {path}: Is a directory"


@pytest.mark.parametrize(
    "connection",
    [
        "odbc:DSN=GrandPrix;Exclusive=NO",
        "mysql:host=localhost;dbname=derbynet",
        "SQLITE:/x.sqlite3",
    ],
)
def test_a_connection_string_that_is_not_sqlite_names_it(tmp_path, connection):
    path = _config(tmp_path, TODAY.format(homedir="false", connection=repr(connection)))
    with pytest.raises(InstallError) as raised:
        read_sqlite_path(path)
    assert str(raised.value) == (
        f"{path} names the database {connection!r}, which is not sqlite:."
        " MS Access and ODBC databases are not imported (D4)."
    )


def _event(root, *parts, database="derbynet.sqlite3", racers="racers", cars="cars"):
    folder = root.joinpath(*parts)
    folder.mkdir(parents=True)
    if database:
        (folder / database).write_bytes(b"")
    if racers:
        (folder / racers).mkdir()
    if cars:
        (folder / cars).mkdir()
    return folder


def _relpaths(found):
    return [event.relpath for event in found]


def test_find_events_takes_each_folder_is_standard_config_counts(tmp_path):
    """`is_standard_config()` (`website/inc/standard-configs.inc:56-74`):
    `derbynet.sqlite3` or `<folder>.sqlite3`, and a `racers` or `Racers` and
    a `cars` or `Cars` folder."""
    _event(tmp_path, "2023", "Pack 1")
    _event(tmp_path, "2023", "Pack 2", database="Pack 2.sqlite3")
    _event(tmp_path, "2023", "Pack 3", racers="Racers", cars="Cars")
    _event(tmp_path, "2023", "no-db", database=None)
    _event(tmp_path, "2023", "other-db", database="other.sqlite3")
    _event(tmp_path, "2023", "no-racers", racers=None)
    _event(tmp_path, "2023", "no-cars", cars=None)
    _event(tmp_path, "deep", "er", "still", "Pack 4")

    found = find_events(tmp_path)

    assert sorted(_relpaths(found)) == [
        ("2023", "Pack 1"),
        ("2023", "Pack 2"),
        ("2023", "Pack 3"),
        ("deep", "er", "still", "Pack 4"),
    ]
    by_relpath = {event.relpath: event for event in found}
    assert by_relpath[("2023", "Pack 2")].database == (
        tmp_path / "2023" / "Pack 2" / "Pack 2.sqlite3"
    )


def test_find_events_prefers_derbynet_sqlite3(tmp_path):
    """`has_database_file()` tries `derbynet.sqlite3` first
    (`website/inc/standard-configs.inc:6-19`)."""
    folder = _event(tmp_path, "Pack 1", database="Pack 1.sqlite3")
    (folder / "derbynet.sqlite3").write_bytes(b"")
    [event] = find_events(tmp_path)
    assert event.database == folder / "derbynet.sqlite3"


def test_find_events_never_looks_inside_an_event_or_at_the_data_dir_itself(tmp_path):
    """`recur_for_standard_configs()` stops at a standard config
    (`website/inc/standard-configs.inc:77-93`), and `list_standard_configs()`
    starts at the data dir's entries (`website/inc/standard-configs.inc:95-110`)."""
    (tmp_path / "derbynet.sqlite3").write_bytes(b"")
    (tmp_path / "racers").mkdir()
    (tmp_path / "cars").mkdir()
    outer = _event(tmp_path, "2023", "Pack 1")
    _event(outer, "copy")
    assert _relpaths(find_events(tmp_path)) == [("2023", "Pack 1")]


def test_find_events_sorts_as_compare_by_relpath(tmp_path):
    """Decreasing year, then increasing group; other depths by text. The
    order is what PHP's `usort($configs, 'compare_by_relpath')` gave for
    these relpaths in PHP 8.4.27's CLI."""
    for parts in [
        ("2022", "Pack 9"),
        ("2023", "Pack 2"),
        ("2023", "Pack 1"),
        ("Alone",),
        ("Beta",),
        ("x", "2024", "Alpha"),
        ("2024", "Pack 5"),
        ("deep", "er", "still", "Pack 4"),
        ("2023", "Zeta"),
    ]:
        _event(tmp_path, *parts)
    assert _relpaths(find_events(tmp_path)) == [
        ("2024", "Pack 5"),
        ("2023", "Pack 1"),
        ("2023", "Pack 2"),
        ("2023", "Zeta"),
        ("2022", "Pack 9"),
        ("Alone",),
        ("Beta",),
        ("deep", "er", "still", "Pack 4"),
        ("x", "2024", "Alpha"),
    ]


def test_a_racers_or_cars_that_is_a_file_is_no_event(tmp_path):
    """`has_subdirectory()` takes only a folder
    (`website/inc/standard-configs.inc:23-31`)."""
    racers_file = _event(tmp_path, "2023", "Pack 3", racers=None)
    (racers_file / "racers").write_bytes(b"")
    cars_file = _event(tmp_path, "2023", "Pack 4", cars=None)
    (cars_file / "cars").write_bytes(b"")
    _event(tmp_path, "2023", "Pack 5")
    assert _relpaths(find_events(tmp_path)) == [("2023", "Pack 5")]


def test_find_events_follows_a_link_once(tmp_path):
    """PHP's `is_dir()` follows a link (`website/inc/standard-configs.inc:82`).
    A folder two links reach is walked once, and so is a loop, where PHP
    walks each again (D166)."""
    elsewhere = tmp_path / "usb"
    _event(elsewhere, "Pack 1")
    data = tmp_path / "php-data"
    data.mkdir()
    (data / "2023").symlink_to(elsewhere)
    (data / "2024").symlink_to(elsewhere)
    (elsewhere / "loop").symlink_to(elsewhere)
    assert _relpaths(find_events(data)) == [("2023", "Pack 1")]


@not_as_root
@pytest.mark.parametrize(
    "folder, mode",
    [
        *(
            pytest.param((), mode, id=f"data dir-{mode:#o}")
            for mode in [0, 0o300, 0o444, 0o644]
        ),
        *(
            pytest.param(("2023",), mode, id=f"2023-{mode:#o}")
            for mode in [0, 0o300, 0o444, 0o644]
        ),
        *(
            pytest.param(("2023", "Pack 2"), mode, id=f"2023/Pack 2-{mode:#o}")
            for mode in [0, 0o444, 0o644]
        ),
        # No event, as `has_subdirectory()` reads it
        # (`website/inc/standard-configs.inc:23-31`), so it is walked.
        pytest.param(("2023", "Pack 2", "racers"), 0, id="2023/Pack 2/racers-0o0"),
        # The database of a folder with `racers` and `cars`.
        pytest.param(
            ("2023", "Pack 2", "derbynet.sqlite3"),
            0,
            id="2023/Pack 2/derbynet.sqlite3-0o0",
        ),
    ],
)
def test_find_events_raises_for_a_folder_or_database_it_cannot_read(
    tmp_path, folder, mode
):
    """Where `list_standard_configs()` leaves it out
    (`website/inc/standard-configs.inc:77-109`): D168 for a folder, #802 for
    a database."""
    _event(tmp_path, "2022", "Pack 1")
    _event(tmp_path, "2023", "Pack 2")
    path = tmp_path.joinpath(*folder)

    with locked(path, mode):
        with pytest.raises(PermissionError) as raised:
            find_events(tmp_path)

    assert raised.value.filename == str(path)


@not_as_root
def test_find_events_reads_an_event_folder_it_can_search_but_not_list(tmp_path):
    """`has_database_file()` and `has_subdirectory()` read names in it, and
    nothing below an event is listed (`website/inc/standard-configs.inc:6-31`
    and `website/inc/standard-configs.inc:77-80`, #802)."""
    _event(tmp_path, "2022", "Pack 1")
    folder = _event(tmp_path, "2023", "Pack 2")

    with locked(folder, 0o300):
        found = find_events(tmp_path)

    assert _relpaths(found) == [("2023", "Pack 2"), ("2022", "Pack 1")]


@not_as_root
def test_find_events_raises_for_a_folder_s_own_name_database_it_cannot_read(tmp_path):
    """`<folder name>.sqlite3`, the name `has_database_file()` tries second
    (`website/inc/standard-configs.inc:6-19`), with no `derbynet.sqlite3`
    beside it (#802)."""
    folder = _event(tmp_path, "2023", "Pack 2", database="Pack 2.sqlite3")

    with locked(folder / "Pack 2.sqlite3"):
        with pytest.raises(PermissionError) as raised:
            find_events(tmp_path)

    assert raised.value.filename == str(folder / "Pack 2.sqlite3")


@not_as_root
def test_find_events_takes_the_database_it_can_read_of_the_two(tmp_path):
    """`has_database_file()` passes over a `derbynet.sqlite3` it cannot read
    to `<folder name>.sqlite3` (`website/inc/standard-configs.inc:6-19`), so
    nothing stops (#802)."""
    folder = _event(tmp_path, "2023", "Pack 2")
    (folder / "Pack 2.sqlite3").write_bytes(b"")

    with locked(folder / "derbynet.sqlite3"):
        [event] = find_events(tmp_path)

    assert event.database == folder / "Pack 2.sqlite3"


def test_find_events_reads_a_database_link_to_nothing_as_no_event(tmp_path):
    """`has_database_file()`'s `file_exists()` is false for a link to
    nothing (`website/inc/standard-configs.inc:6-19`), so the folder is no
    event and nothing stops (#802 leaves it out)."""
    folder = _event(tmp_path, "2023", "Pack 2", database=None)
    (folder / "derbynet.sqlite3").symlink_to(tmp_path / "gone.sqlite3")

    assert find_events(tmp_path) == []


def test_the_path_as_written_names_its_event(tmp_path):
    folder = _event(tmp_path, "2023", "Pack 1")
    _event(tmp_path, "Pack 1")
    match = match_active(str(folder / "derbynet.sqlite3"), find_events(tmp_path))
    assert match.event.relpath == ("2023", "Pack 1")
    assert match.how == "the path exists as written"
    assert match.old_root == OldRoot(tmp_path.parts[1:], windows=False)


def test_a_path_as_written_outside_the_found_folders_falls_to_the_tail(tmp_path):
    """A file that exists but is no found folder's is matched by its tail."""
    data = tmp_path / "php-data"
    _event(data, "2023", "Pack 1")
    stray = _event(tmp_path, "old", "2023", "Pack 1")
    match = match_active(str(stray / "derbynet.sqlite3"), find_events(data))
    assert match.event.relpath == ("2023", "Pack 1")
    assert match.how == "by the tail 2023/Pack 1/derbynet.sqlite3"
    assert match.old_root == OldRoot((*tmp_path.parts[1:], "old"), windows=False)


def test_the_longest_tail_wins(tmp_path):
    _event(tmp_path, "2023", "Pack 1")
    _event(tmp_path, "Pack 1")
    found = find_events(tmp_path)
    match = match_active("/var/lib/derbynet/2023/Pack 1/derbynet.sqlite3", found)
    assert match.event.relpath == ("2023", "Pack 1")
    assert match.old_root == OldRoot(("var", "lib", "derbynet"), windows=False)
    match = match_active("/old/2024/Pack 1/derbynet.sqlite3", found)
    assert match.event.relpath == ("Pack 1",)
    assert match.old_root == OldRoot(("old", "2024"), windows=False)


def test_a_windows_path_matches_its_tail_in_any_case(tmp_path):
    _event(tmp_path, "2023", "Pack 1")
    found = find_events(tmp_path)
    match = match_active("C:\\DerbyNet\\Data\\2023\\PACK 1\\DerbyNet.sqlite3", found)
    assert match.event.relpath == ("2023", "Pack 1")
    assert match.old_root == OldRoot(("C:", "DerbyNet", "Data"), windows=True)


def test_a_posix_path_matches_its_tail_in_its_own_case_only(tmp_path):
    _event(tmp_path, "2023", "Pack 1")
    with pytest.raises(InstallError) as raised:
        match_active(
            "/var/lib/derbynet/2023/PACK 1/derbynet.sqlite3", find_events(tmp_path)
        )
    assert str(raised.value) == (
        "the SQLite file '/var/lib/derbynet/2023/PACK 1/derbynet.sqlite3' that"
        " config-database.inc names is none of the event folders found"
    )


def test_a_path_no_event_matches_stops(tmp_path):
    _event(tmp_path, "2023", "Pack 1")
    for path in ["/var/lib/derbynet/2023/Pack 2/derbynet.sqlite3", "/derbynet.sqlite3"]:
        with pytest.raises(InstallError):
            match_active(path, find_events(tmp_path))


def test_a_case_blind_tie_stops(tmp_path):
    _event(tmp_path, "2023", "Pack 1")
    _event(tmp_path, "2023", "pack 1")
    with pytest.raises(InstallError) as raised:
        match_active("C:\\Data\\2023\\Pack 1\\derbynet.sqlite3", find_events(tmp_path))
    assert "matches several event folders" in str(raised.value)


@pytest.mark.parametrize(
    ("root", "written", "expected"),
    [
        (
            OldRoot(("var", "lib", "derbynet"), False),
            "/var/lib/derbynet/2023/P/videos",
            "2023/P/videos",
        ),
        (OldRoot(("var", "lib", "derbynet"), False), "/var/lib/derbynet", ""),
        (OldRoot(("var", "lib", "derbynet"), False), "/var/lib/Derbynet/2023/P", None),
        (OldRoot(("var", "lib", "derbynet"), False), "/var/lib/derbynet2/2023", None),
        (OldRoot(("var", "lib", "derbynet"), False), "/media/usb/photos", None),
        (OldRoot(("C:", "Data"), True), "c:\\DATA\\2023\\P\\Videos", "2023/P/Videos"),
        (OldRoot(("C:", "Data"), True), "C:/Data/2023/P/logs", "2023/P/logs"),
        (OldRoot(("C:", "Data"), True), "D:\\Data\\2023", None),
    ],
)
def test_a_folder_under_the_old_data_dir_moves_under_the_data_dir(
    tmp_path, root, written, expected
):
    moved = root.relocate(written, tmp_path)
    assert moved == (None if expected is None else tmp_path / expected)
