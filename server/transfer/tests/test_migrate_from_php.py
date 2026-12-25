"""`manage.py migrate_from_php` (#763): a PHP install's events, roles and
files, from each installer's layout (`php_layouts`)."""

import io
import json
import os
import re
import shutil
import sqlite3
from pathlib import Path

import pytest
from django.core.management import CommandError, call_command

from accounts.models import Role
from accounts.permissions import Perm
from accounts.services import change_password
from core.models import Event, RaceSettings, RaceState, SiteState
from core.services import event_dir, new_event
from roster.models import Racer
from tests.file_modes import locked, manage_py, not_as_root
from transfer.importer import copy_tree, tree_files
from transfer.management.commands.migrate_from_php import _unsearchable

from .php_layouts import LAYOUTS, Layout, config_database, php_install

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def django_config_dir(settings, tmp_path):
    """This server's config dir, where the shared images, slides and
    config-url go."""
    settings.CONFIG_DIR = tmp_path / "django-config"
    settings.CONFIG_DIR.mkdir()
    return settings.CONFIG_DIR


def migrate(install, *args, data_dir=True):
    out = io.StringIO()
    extra = ["--data-dir", str(install.data_dir)] if data_dir else []
    call_command("migrate_from_php", str(install.config_dir), *extra, *args, stdout=out)
    return out.getvalue()


def refused(install, *args, data_dir=True):
    with pytest.raises(CommandError) as raised:
        migrate(install, *args, data_dir=data_dir)
    message = str(raised.value)
    assert "\n" not in message
    return message


def files(root):
    """Every file under `root`, with its bytes."""
    root = Path(root)
    return {
        str(path.relative_to(root)): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def written_state(settings):
    """What a run could write: the events, the roles, and the files."""
    return (
        list(Event.objects.values_list("name", "read_only")),
        SiteState.objects.filter(pk=1).values_list("active_event", flat=True).first(),
        list(Role.objects.values_list("name", "password_hash", "permissions")),
        files(settings.DATA_DIR),
        files(settings.CONFIG_DIR),
    )


def cannot_read(path, folder):
    return (
        f"this server's user cannot read {path}: check the owner and mode of"
        f" {folder} and of the folders above it"
    )


@pytest.fixture(scope="module")
def migrated(tmp_path_factory):
    """A migrated SQLite file, made once, for the `manage.py` runs."""
    folder = tmp_path_factory.mktemp("migrated")
    done = manage_py(folder, folder, "migrate", "-v", "0")
    assert done.returncode == 0, done.stderr
    return folder / "derbynet.sqlite3"


def stops_and_writes_nothing(tmp_path, migrated, install, args, message, cwd=None):
    """`manage.py migrate_from_php` on `install` exits 1, its stderr
    `CommandError: ` and `message` in one line after the warnings for v10's
    custom kiosk page, and its server's files, the database's among them,
    stay as they were. With `cwd`, it runs there, given `install`'s folders
    relative to it."""

    def given(folder):
        return folder if cwd is None else folder.relative_to(cwd)

    data_dir = tmp_path / "django-data"
    data_dir.mkdir()
    shutil.copyfile(migrated, data_dir / "derbynet.sqlite3")
    config_dir = tmp_path / "django-config"
    before_data, before_config = files(data_dir), files(config_dir)

    done = manage_py(
        data_dir,
        config_dir,
        "migrate_from_php",
        str(given(install.config_dir)),
        "--data-dir",
        str(given(install.data_dir)),
        *args,
        cwd=cwd,
    )

    warning = "Kiosk page 'local/kiosks/feedback.kiosk' is not a built-in page;"
    lines = [line for line in done.stderr.splitlines() if not line.startswith(warning)]
    assert lines == [f"CommandError: {message}"], done.stdout + done.stderr
    assert done.returncode == 1
    assert files(data_dir) == before_data
    assert files(config_dir) == before_config


def logs_in(client, name, password):
    reply = client.post(
        "/action.php", {"action": "role.login", "name": name, "password": password}
    )
    return json.loads(reply.content)["outcome"]["code"] == "success"


def event_files(event, folder):
    return files(Path(RaceSettings.for_event(event).photo_directory).parent / folder)


def assert_event_imported(event, name):
    """The event's photos, video, log, images and slides, from the v10
    fixture's photos and the files `php_layouts` writes."""
    assert set(event_files(event, "racers")) == {
        "head-101.jpg",
        "head-111.jpg",
        "0-cropped/head-101.jpg",
    }
    assert set(event_files(event, "cars")) == {"car-101.jpg"}
    headshots = Racer.objects.filter(event=event).exclude(headshot="")
    assert set(headshots.values_list("headshot", flat=True)) == {
        "0-cropped/head-101.jpg",
        "head-111.jpg",
    }
    race_settings = RaceSettings.for_event(event)
    assert files(race_settings.video_directory) == {
        f"{name} heat 1.mkv": f"video of {name}".encode()
    }
    assert files(race_settings.logs_directory) == {
        "timer.log": f"timer log of {name}".encode()
    }
    folder = event_dir(event.slug)
    assert files(folder / "imagery") == {"emblem.png": f"emblem of {name}".encode()}
    assert files(folder / "slides") == {"01-welcome.jpg": f"slide of {name}".encode()}


@pytest.mark.parametrize("layout", sorted(LAYOUTS))
def test_each_layout_imports_its_events_roles_and_files(
    tmp_path, client, django_config_dir, layout
):
    install = php_install(tmp_path, layout)

    assert (install.config_dir == install.data_dir) == (layout == "docker")

    out = migrate(install)

    lines = out.splitlines()
    roles = install.config_dir / "config-roles.inc"
    assert f"Imported 5 roles from {roles}." in lines
    assert lines.count(f"roles from {roles}:") == 1
    assert "Dry run: no role was written." not in lines
    assert not [line for line in lines if "this server's config dir" in line]
    assert not [line for line in lines if line.startswith("settings.lock")]
    assert not [line for line in lines if "/Racers" in line or "/Cars" in line]
    events = {event.name: event for event in Event.objects.all()}
    assert set(events) == {"Pack 1", "Webelos"}
    assert SiteState.objects.get().active_event == events["Pack 1"]
    # The masks of accounts/tests/data/config-roles-default.inc, in its order.
    roles = Role.objects.all()
    assert [role.name for role in roles] == [
        "",
        "Timer",
        "Photo",
        "RaceCrew",
        "RaceCoordinator",
    ]
    assert {role.name: role.permissions for role in roles} == {
        "": Perm.VIEW_RACE_RESULTS,
        "Timer": Perm.TIMER_MESSAGE,
        "Photo": Perm.PHOTO_UPLOAD,
        "RaceCrew": Perm.VIEW_RACE_RESULTS
        | Perm.VIEW_AWARDS
        | Perm.CHECK_IN_RACERS
        | Perm.REVERT_CHECK_IN
        | Perm.ASSIGN_RACER_IMAGE
        | Perm.JUDGING
        | Perm.PHOTO_UPLOAD
        | Perm.EDIT_RACER
        | Perm.REGISTER_NEW_RACER,
        "RaceCoordinator": -1,
    }
    for name, password in [
        ("Photo", "flashbulb"),
        ("RaceCrew", "murphy"),
        ("RaceCoordinator", "doyourbest"),
    ]:
        assert Role.objects.named(name).check_password(password)
    for name, event in events.items():
        assert_event_imported(event, name)
        for media in ("imagery", "slides"):
            assert f"{name!r}: 1 files to {event_dir(event.slug) / media}" in lines
    assert files(django_config_dir) == {
        "imagery/shared.png": b"shared image",
        "slides/shared-01.jpg": b"shared slide",
    }


@pytest.mark.parametrize("layout", sorted(LAYOUTS))
def test_a_dry_run_names_what_it_found_and_writes_nothing(tmp_path, settings, layout):
    install = php_install(tmp_path, layout)
    (install.config_dir / "config-url").write_text("https://derby.example.org/\n")
    (install.config_dir / "settings.lock").write_text("")
    (install.config_dir / "kiosks").mkdir()
    (install.config_dir / "kiosks" / "fireworks.kiosk").write_text("")
    (install.config_dir / "kiosks" / "README.txt").write_text("")
    # No regular file: neither counted nor copied.
    os.mkfifo(install.config_dir / "imagery" / "pipe")
    before = written_state(settings)

    out = migrate(install, "--dry-run")

    assert written_state(settings) == before
    lines = out.splitlines()
    sqlite = install.written("2023", "Pack 1", "derbynet.sqlite3")
    how = (
        "the path exists as written"
        if layout == "docker"
        else "by the tail 2023/Pack 1/derbynet.sqlite3"
    )
    pack = install.data_dir / "2023" / "Pack 1"
    webelos = install.data_dir / "2022" / "Webelos"
    expected = [
        f"active event: 2023/Pack 1, the SQLite file {sqlite!r} that"
        f" config-database.inc names, matched {how}",
        f"event 'Pack 1', active: {pack / 'derbynet.sqlite3'}: import",
        f"  photo-directory {install.written('2023', 'Pack 1', 'racers')!r}:"
        f" {'as written' if layout == 'docker' else 'under the data dir'}:"
        f" {pack / 'racers'}, 3 files",
        f"  video-directory {install.written('videos', '2023', 'Pack 1')!r}:"
        f" {'as written' if layout == 'docker' else 'under the data dir'}:"
        f" {install.data_dir / 'videos' / '2023' / 'Pack 1'}, 1 files",
        f"  racers/: {pack / 'racers'}, 3 files",
        f"  cars/: {pack / 'cars'}, 1 files",
        f"  imagery/: {pack / 'imagery'}, 1 files",
        f"  slides/: {pack / 'slides'}, 1 files",
        f"event 'Webelos': {webelos / 'derbynet.sqlite3'}: import",
        f"roles from {install.config_dir / 'config-roles.inc'}:",
        f"shared imagery/: {install.config_dir / 'imagery'}, 1 files",
        f"shared slides/: {install.config_dir / 'slides'}, 1 files",
        "config-url: 'https://derby.example.org/'",
        "settings.lock: found. Set DERBYNET_LOCK_SETTINGS=1 in this server's"
        " environment to lock the settings, as it did.",
        f"custom kiosk page {install.config_dir / 'kiosks' / 'fireworks.kiosk'}:"
        " not imported, since kiosk pages are built in only (D10)",
        "Dry run: nothing was written.",
    ]
    for line in expected:
        assert line in lines, f"{line!r} not in\n{out}"
    assert not [line for line in lines if "README.txt" in line]
    assert not [line for line in lines if line.startswith(("  Racers/", "  Cars/"))]
    # `import_roles --dry-run`'s line for each role.
    assert any(
        line.startswith("'RaceCoordinator' ")
        and line.endswith(" -1  password, interactive, post-setup")
        for line in lines
    )
    gone = "E:\\logs" if layout == "windows" else "/mnt/old-usb/logs"
    assert (
        f"  logs-directory {gone!r}: not found; the event folder's own:"
        f" {pack / 'logs'}, 1 files"
    ) in lines
    assert (
        f"  car-photo-directory {install.written('2023', 'Pack 1', 'cars')!r}:"
        f" {'as written' if layout == 'docker' else 'under the data dir'}:"
        f" {pack / 'cars'}, 1 files"
    ) in lines


def test_without_config_database_every_event_imports_and_none_is_marked(
    tmp_path, settings
):
    install = php_install(tmp_path, "debian")
    (install.config_dir / "config-database.inc").unlink()
    racing_here = new_event("Already here")

    out = migrate(install)

    assert (
        f"no {install.config_dir / 'config-database.inc'}: importing every event"
        " folder, and marking none active beyond the first event on an empty server"
    ) in out.splitlines()
    assert sorted(Event.objects.values_list("name", flat=True)) == [
        "Already here",
        "Pack 1",
        "Webelos",
    ]
    assert SiteState.objects.get().active_event == racing_here
    assert not Event.objects.filter(read_only=True).exists()


def test_without_config_database_on_an_empty_server_the_first_import_is_active(
    tmp_path,
):
    install = php_install(tmp_path, "debian")
    (install.config_dir / "config-database.inc").unlink()
    migrate(install)
    # `list_standard_configs()` order: the latest year first.
    assert SiteState.objects.get().active_event.name == "Pack 1"


def test_a_config_database_it_cannot_read_stops_and_writes_nothing(tmp_path, settings):
    install = php_install(tmp_path, "debian")
    config = install.config_dir / "config-database.inc"
    config.write_text("<?php $db = new PDO($dsn, '', ''); ?>")
    before = written_state(settings)

    assert refused(install) == (
        f"cannot read {config}: it gives the database no connection string"
    )
    assert written_state(settings) == before


def test_a_database_that_is_not_sqlite_stops_and_writes_nothing(tmp_path, settings):
    install = php_install(tmp_path, "windows")
    config = install.config_dir / "config-database.inc"
    config.write_text(
        config_database("", False).replace(
            "'sqlite:'", "'odbc:DSN=GrandPrix;Exclusive=NO'"
        )
    )
    before = written_state(settings)

    assert refused(install) == (
        f"{config} names the database 'odbc:DSN=GrandPrix;Exclusive=NO', which"
        " is not sqlite:. MS Access and ODBC databases are not imported (D4)."
    )
    assert written_state(settings) == before


def test_a_second_run_skips_the_events_and_leaves_the_roles(tmp_path, client):
    install = php_install(tmp_path, "debian")
    migrate(install)
    change_password("RaceCoordinator", "changed-in-django")
    ids = sorted(Event.objects.values_list("pk", flat=True))

    out = migrate(install)

    lines = out.splitlines()
    pack = install.data_dir / "2023" / "Pack 1"
    webelos = install.data_dir / "2022" / "Webelos" / "derbynet.sqlite3"
    assert (
        f"event 'Pack 1', active: {pack / 'derbynet.sqlite3'}: an event named"
        " 'Pack 1' already exists; skipped"
    ) in lines
    assert (
        f"event 'Webelos': {webelos}: an event named 'Webelos' already exists; skipped"
    ) in lines
    assert (
        f"{install.config_dir / 'config-roles.inc'}: roles left as they are, since"
        " an event named 'Pack 1' already exists"
    ) in lines
    assert sorted(Event.objects.values_list("pk", flat=True)) == ids
    assert logs_in(client, "RaceCoordinator", "changed-in-django")
    assert not logs_in(client, "RaceCoordinator", "doyourbest")


def test_a_photo_folder_outside_the_event_folder_is_read_where_it_is(tmp_path):
    install = php_install(tmp_path, "docker")
    usb = tmp_path / "usb" / "photos"
    install.add_event("2024", "Bears", photos_outside=usb)
    assert not any((install.data_dir / "2024" / "Bears" / "racers").iterdir())

    out = migrate(install)

    event = Event.objects.get(name="Bears")
    assert f"  photo-directory {str(usb)!r}: as written: {usb}, 3 files" in out
    assert set(event_files(event, "racers")) == {
        "head-101.jpg",
        "head-111.jpg",
        "0-cropped/head-101.jpg",
    }
    assert files(usb) == files(Path(RaceSettings.for_event(event).photo_directory))


def test_a_missing_photo_and_a_missing_folder_are_reported_and_the_run_goes_on(
    tmp_path,
):
    install = php_install(tmp_path, "mac")
    pack = install.data_dir / "2023" / "Pack 1"
    (pack / "racers" / "head-111.jpg").unlink()
    (install.data_dir / "videos" / "2023" / "Pack 1" / "Pack 1 heat 1.mkv").unlink()
    (install.data_dir / "videos" / "2023" / "Pack 1").rmdir()
    shutil.rmtree(pack / "videos")
    os.rename(pack / "logs", pack / "old-logs")

    out = migrate(install)

    lines = out.splitlines()
    missing = [line for line in lines if line.startswith("missing photo: ")]
    photo = install.written("2023", "Pack 1", "racers", "head-111.jpg")
    assert len(missing) == 1
    assert repr(photo) in missing[0]
    videos = install.written("videos", "2023", "Pack 1")
    assert f"'Pack 1': no video-directory folder found for {videos!r}" in lines
    assert "'Pack 1': no logs-directory folder found for '/mnt/old-usb/logs'" in lines
    assert set(Event.objects.values_list("name", flat=True)) == {"Pack 1", "Webelos"}


def test_a_scene_naming_a_custom_kiosk_page_is_listed(tmp_path):
    """A built-in page whose name a custom page shares is not listed, nor is
    a scene kiosk with no page."""
    install = php_install(tmp_path, "debian")
    (install.config_dir / "kiosks").mkdir()
    (install.config_dir / "kiosks" / "fireworks.kiosk").write_text("")
    # v10's scene 1 shows the built-in `kiosks/welcome.kiosk`.
    (install.config_dir / "kiosks" / "welcome.kiosk").write_text("")
    install.add_event(
        "2024",
        "Bears",
        extra_sql=[
            "INSERT INTO SceneKiosk VALUES(99, 1, 'Main',"
            " 'local/kiosks/fireworks.kiosk')",
            "INSERT INTO SceneKiosk VALUES(98, 2, 'Aux',"
            " '!local/kiosks/fireworks.kiosk#{}')",
            "INSERT INTO SceneKiosk VALUES(97, 2, 'Side', 'local/kiosks/other.kiosk')",
            "INSERT INTO SceneKiosk VALUES(96, 2, 'Blank', NULL)",
        ],
    )

    out = migrate(install, "--dry-run")

    lines = out.splitlines()
    named = [line for line in lines if "names the custom page" in line]
    assert named == [
        "  scene 'Opening' kiosk 'Aux' names the custom page"
        " 'local/kiosks/fireworks.kiosk', which is not imported (D10); the kiosk"
        " shows the identify page",
        "  scene 'Welcome' kiosk 'Main' names the custom page"
        " 'local/kiosks/fireworks.kiosk', which is not imported (D10); the kiosk"
        " shows the identify page",
    ]


def test_two_years_share_the_active_folder_name_and_the_sqlite_path_picks_one(
    tmp_path,
):
    """Debian before 2022: no `$homedir`, and the path PHP wrote,
    `/var/lib/derbynet/2023/Pack 1/derbynet.sqlite3`, does not exist here."""
    install = php_install(tmp_path, "debian", homedir=False)
    assert "$homedir" not in (install.config_dir / "config-database.inc").read_text()
    assert not Path("/var/lib/derbynet/2023/Pack 1/derbynet.sqlite3").exists()
    install.add_event("2022", "Pack 1")
    install.add_event("Pack 1")

    out = migrate(install)

    assert sorted(Event.objects.values_list("name", flat=True)) == [
        "2022/Pack 1",
        "2023/Pack 1",
        "Pack 1",
        "Webelos",
    ]
    assert SiteState.objects.get().active_event.name == "2023/Pack 1"
    assert (
        "active event: 2023/Pack 1, the SQLite file"
        " '/var/lib/derbynet/2023/Pack 1/derbynet.sqlite3' that config-database.inc"
        " names, matched by the tail 2023/Pack 1/derbynet.sqlite3"
    ) in out.splitlines()


def test_on_a_server_with_an_active_event_the_php_event_is_made_active(tmp_path):
    install = php_install(tmp_path, "debian")
    here = new_event("Already here")

    out = migrate(install)

    pack = Event.objects.get(name="Pack 1")
    assert SiteState.objects.get().active_event == pack
    here.refresh_from_db()
    assert here.read_only
    assert "'Pack 1' is the active event; 'Already here' is now read-only" in out


def test_the_settings_lock_stops_before_writing(tmp_path, settings):
    install = php_install(tmp_path, "debian")
    settings.LOCK_SETTINGS = True
    before = written_state(settings)
    for args in [(), ("--dry-run",)]:
        assert refused(install, *args) == (
            "DERBYNET_LOCK_SETTINGS is set, and the settings lock refuses"
            " importing events (D163)."
        )
    assert written_state(settings) == before


def test_racing_on_this_server_stops_before_writing(tmp_path, settings):
    install = php_install(tmp_path, "debian")
    here = new_event("Racing here")
    RaceState.objects.filter(event=here).update(racing=True)
    before = written_state(settings)

    assert refused(install) == (
        "Racing here is racing. Stop racing before importing, since the PHP"
        " install's open event is made the active one."
    )
    assert written_state(settings) == before


def test_without_config_roles_the_roles_stay(tmp_path):
    install = php_install(tmp_path, "debian", roles=False)
    before = list(Role.objects.values_list("name", "password_hash"))

    out = migrate(install)

    assert (
        f"no {install.config_dir / 'config-roles.inc'}: keeping the roles this"
        " server has"
    ) in out.splitlines()
    assert list(Role.objects.values_list("name", "password_hash")) == before


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
@pytest.mark.parametrize("layout", sorted(LAYOUTS))
def test_a_config_folder_it_cannot_read_stops_and_writes_nothing(
    tmp_path, settings, layout, args
):
    """`Path.exists()` answers False in a folder the server's user cannot
    open (#796). The first file looked for there is `config-database.inc`."""
    install = php_install(tmp_path, layout)
    before = written_state(settings)

    with locked(install.config_dir):
        message = refused(install, *args)

    assert message == cannot_read(
        install.config_dir / "config-database.inc", install.config_dir
    )
    assert written_state(settings) == before


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
def test_a_config_folder_under_one_it_cannot_search_names_that_one(
    tmp_path, settings, args
):
    """`_found` names the folder that cannot be searched, here the config
    folder's parent, where it named the config folder (#805)."""
    install = php_install(tmp_path, "debian")
    before = written_state(settings)
    top = install.config_dir.parent

    with locked(top, 0o644):
        message = refused(install, *args)

    assert message == cannot_read(install.config_dir / "config-database.inc", top)
    assert written_state(settings) == before


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
@pytest.mark.parametrize("name", ["config-roles.inc", "config-url", "settings.lock"])
def test_each_config_file_it_cannot_read_stops_and_writes_nothing(
    tmp_path, settings, name, args
):
    """Each other file of the config folder the run looks for, as a link
    into a folder the server's user cannot open, which `Path.exists()` and
    `Path.is_file()` answer as no file (#796)."""
    install = php_install(tmp_path, "debian")
    folder = tmp_path / "locked"
    folder.mkdir()
    link = install.config_dir / name
    if link.exists():
        link.rename(folder / name)
    else:
        (folder / name).write_text("")
    link.symlink_to(folder / name)
    before = written_state(settings)

    with locked(folder):
        message = refused(install, *args)

    assert message == cannot_read(link, folder)
    assert written_state(settings) == before


def test_a_config_url_folder_is_not_read(tmp_path, django_config_dir):
    install = php_install(tmp_path, "debian")
    (install.config_dir / "config-url").mkdir()

    out = migrate(install)

    assert not [line for line in out.splitlines() if line.startswith("config-url")]
    assert not (django_config_dir / "config-url").exists()


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
def test_a_config_url_it_cannot_read_stops_and_writes_nothing(tmp_path, migrated, args):
    """The file, with no mode bits, in a config folder the server's user
    reads, so that `stat` finds it and only its read fails (#799)."""
    install = php_install(tmp_path, "debian")
    url = install.config_dir / "config-url"
    url.write_text("https://derby.example.org/\n")

    with locked(url):
        stops_and_writes_nothing(
            tmp_path, migrated, install, args, cannot_read(url, url)
        )


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
def test_a_kiosks_folder_it_cannot_read_stops_and_writes_nothing(
    tmp_path, migrated, args
):
    """`kiosks/`, with no mode bits, in a config folder the server's user
    reads (#799)."""
    install = php_install(tmp_path, "debian")
    kiosks = install.config_dir / "kiosks"
    kiosks.mkdir()
    (kiosks / "fireworks.kiosk").write_text("")

    with locked(kiosks):
        stops_and_writes_nothing(
            tmp_path, migrated, install, args, cannot_read(kiosks, kiosks)
        )


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
def test_a_shared_imagery_folder_it_cannot_read_stops_and_writes_nothing(
    tmp_path, migrated, args
):
    """The config folder's `imagery/`, with no mode bits, which `os.walk`
    skips unless told to raise (#799)."""
    install = php_install(tmp_path, "debian")
    imagery = install.config_dir / "imagery"

    with locked(imagery):
        stops_and_writes_nothing(
            tmp_path, migrated, install, args, cannot_read(imagery, imagery)
        )


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
@pytest.mark.parametrize(
    "folder",
    [
        # `_show_event`'s count of a `RaceInfo` folder.
        ("data", "videos", "2023", "Pack 1"),
        # `_show_event`'s counts of the event folder's own.
        ("data", "2023", "Pack 1", "imagery"),
        ("data", "2023", "Pack 1", "slides"),
        # A folder `os.walk` reaches below the shared `imagery/`.
        ("local", "imagery", "old"),
    ],
)
def test_each_folder_of_files_it_cannot_read_stops_and_writes_nothing(
    tmp_path, migrated, folder, args
):
    """A folder with no mode bits that `_show_event` or `_show_shared`
    counts through `tree_files`, other than the shared `imagery/` (#799)."""
    install = php_install(tmp_path, "debian")
    path = install.config_dir.parent.joinpath(*folder)
    path.mkdir(exist_ok=True)

    with locked(path):
        stops_and_writes_nothing(
            tmp_path, migrated, install, args, cannot_read(path, path)
        )


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
@pytest.mark.parametrize("media", ["racers", "cars"])
def test_the_event_folders_own_photo_folder_it_cannot_read_stops_and_writes_nothing(
    tmp_path, migrated, media, args
):
    """`_show_event`'s count of the event folder's own `racers/` or `cars/`,
    which it reaches when `RaceInfo` names no photo folder (#799). The
    server's user can list the folder, as `find_events` asks of an event
    folder's photo folders, but not search it."""
    install = php_install(tmp_path, "debian")
    pack = install.data_dir / "2023" / "Pack 1"
    with sqlite3.connect(pack / "derbynet.sqlite3") as connection:
        connection.execute(
            "UPDATE RaceInfo SET itemvalue = ''"
            " WHERE itemkey IN ('photo-directory', 'car-photo-directory')"
        )

    with locked(pack / media, 0o444):
        stops_and_writes_nothing(
            tmp_path, migrated, install, args, cannot_read(pack / media, pack / media)
        )


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
@pytest.mark.parametrize("mode", [0o444, 0o644], ids=oct)
def test_a_shared_imagery_subfolder_it_cannot_search_stops_and_writes_nothing(
    tmp_path, migrated, mode, args
):
    """A folder below the shared `imagery/` that the server's user can list
    but not search: `os.walk` lists the names of its files, and the `lstat`
    of each is refused (#799)."""
    install = php_install(tmp_path, "debian")
    old = install.config_dir / "imagery" / "old"
    old.mkdir()
    (old / "older.png").write_bytes(b"older image")

    with locked(old, mode):
        stops_and_writes_nothing(
            tmp_path, migrated, install, args, cannot_read(old, old)
        )


def install_for(tmp_path, config_database, layout="debian"):
    """`php_install`'s `layout`, without its `config-database.inc` when
    `config_database` is false."""
    install = php_install(tmp_path, layout)
    if not config_database:
        (install.config_dir / "config-database.inc").unlink()
    return install


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
@pytest.mark.parametrize(
    "config_database", [True, False], ids=["config-database", "no-config-database"]
)
@pytest.mark.parametrize(
    "folder, mode",
    [
        # The data dir and a year folder: not listed at 0o000 or 0o300,
        # listed and not searched at 0o444 or 0o644; the past event's year
        # and the active one's.
        *(
            pytest.param(folder, mode, id=f"{name}-{mode:#o}")
            for folder, name in [("", "data dir"), ("2022", "2022"), ("2023", "2023")]
            for mode in [0, 0o300, 0o444, 0o644]
        ),
        # The event folder itself, where `_database_file` reads no name; at
        # 0o300 it does, and the run imports as at 0o700 (the test below).
        *(
            pytest.param(event, mode, id=f"{event}-{mode:#o}")
            for event in ["2022/Webelos", "2023/Pack 1"]
            for mode in [0, 0o444, 0o644]
        ),
    ],
)
def test_an_event_folder_or_one_above_it_it_cannot_read_stops_and_writes_nothing(
    tmp_path, migrated, folder, mode, config_database, args
):
    """`find_events` stops on the folder, where it left it out and the run
    went on without the events below it, or stopped, when they held the
    active event, on a line that did not name the folder (D168)."""
    install = install_for(tmp_path, config_database)
    path = install.data_dir / folder

    with locked(path, mode):
        stops_and_writes_nothing(
            tmp_path, migrated, install, args, cannot_read(path, path)
        )


def run_on_a_server(tmp_path, migrated, install, args, server):
    """`manage.py migrate_from_php` on `install`, for a server of its own in
    `tmp_path / server`: its exit code, its stdout with that folder named
    SERVER, and the files the run wrote there, the SQLite database's left
    out; the token of each import folder's name is TOKEN in both."""
    data_dir, config_dir = tmp_path / server / "data", tmp_path / server / "config"
    data_dir.mkdir(parents=True)
    config_dir.mkdir()
    shutil.copyfile(migrated, data_dir / "derbynet.sqlite3")
    done = manage_py(
        data_dir,
        config_dir,
        "migrate_from_php",
        str(install.config_dir),
        "--data-dir",
        str(install.data_dir),
        *args,
    )

    def tokens_out(text):
        return re.sub(r"\.import-\w+", ".import-TOKEN", text)

    written = {
        tokens_out(name): content
        for name, content in files(data_dir).items()
        if not name.startswith("derbynet.sqlite3")
    }
    stdout = tokens_out(done.stdout.replace(str(tmp_path / server), "SERVER"))
    return done.returncode, stdout, written, files(config_dir)


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
@pytest.mark.parametrize(
    "config_database", [True, False], ids=["config-database", "no-config-database"]
)
@pytest.mark.parametrize(
    "path, mode",
    [
        # An event folder it can search but not list: `_database_file` and
        # `_has_subdirectory` reach each name they test by its path, and
        # nothing lists an event folder.
        *(
            pytest.param(("data", *event), 0o300, id=f"{'/'.join(event)}-0o300")
            for event in [("2022", "Webelos"), ("2023", "Pack 1")]
        ),
        # Folders and files it can read and not write.
        *(
            pytest.param(("data", *folder), 0o555, id=f"{'/'.join(folder)}-0o555")
            for folder in [("2022",), ("2023", "Pack 1"), ("2023", "Pack 1", "racers")]
        ),
        *(
            pytest.param(("data", *file), 0o444, id=f"{'/'.join(file)}-0o444")
            for file in [
                ("2023", "Pack 1", "racers", "head-101.jpg"),
                ("2023", "Pack 1", "imagery", "emblem.png"),
            ]
        ),
        # A `kiosks/` it can list but not search, in a config folder that is
        # not the data folder: `_custom_pages` reads only its names.
        *(
            pytest.param(("local", "kiosks"), mode, id=f"local/kiosks-{mode:#o}")
            for mode in [0o444, 0o644]
        ),
    ],
)
def test_each_path_it_can_read_imports_as_it_does_unlocked(
    tmp_path, migrated, path, mode, config_database, args
):
    """The run prints and writes what it does with the path at its own mode
    (#802)."""
    install = install_for(tmp_path, config_database)
    (install.config_dir / "kiosks").mkdir()
    (install.config_dir / "kiosks" / "fireworks.kiosk").write_text("")
    readable = run_on_a_server(tmp_path, migrated, install, args, "readable")

    with locked(install.config_dir.parent.joinpath(*path), mode):
        unlisted = run_on_a_server(tmp_path, migrated, install, args, "locked")

    assert unlisted[1].splitlines() == readable[1].splitlines()
    assert unlisted == readable
    assert readable[0] == 0
    assert ": 2 event folders" in readable[1]
    assert ("\nactive event: " in readable[1]) == config_database
    assert bool(readable[2]) == (args == ())


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
@pytest.mark.parametrize(
    "config_database", [True, False], ids=["config-database", "no-config-database"]
)
@pytest.mark.parametrize("mode", [0o444, 0o644], ids=oct)
def test_a_kiosks_folder_it_cannot_search_in_the_data_folder_stops_and_writes_nothing(
    tmp_path, migrated, mode, config_database, args
):
    """In the Docker layout the config folder is the data folder, so
    `find_events` walks its `kiosks/` too, which stops it where
    `_custom_pages` alone would read the names
    (`test_each_path_it_can_read_imports_as_it_does_unlocked`, D168)."""
    install = install_for(tmp_path, config_database, "docker")
    kiosks = install.config_dir / "kiosks"
    kiosks.mkdir()
    (kiosks / "fireworks.kiosk").write_text("")

    with locked(kiosks, mode):
        stops_and_writes_nothing(
            tmp_path, migrated, install, args, cannot_read(kiosks, kiosks)
        )


RACEINFO_KEYS = [
    "photo-directory",
    "car-photo-directory",
    "video-directory",
    "logs-directory",
]


def raceinfo_folder(install, key, place, *below):
    """Pack 1's `key` folder, holding a file no other folder has: an
    absolute path `outside` the data dir, or a path `under` it as the Debian
    PHP wrote it, in `old/` of the event folder, which `find_events` does
    not walk; `below` puts folders between `usb/` or `old/` and the
    folder."""
    pack = install.data_dir / "2023" / "Pack 1"
    if place == "outside":
        folder = install.tmp_path.joinpath("usb", *below, key)
        written = str(folder)
    else:
        folder = pack.joinpath("old", *below, key)
        written = install.written("2023", "Pack 1", "old", *below, key)
    folder.mkdir(parents=True)
    (folder / "only-here.jpg").write_bytes(b"only here")
    write_raceinfo(install, key, written)
    return folder


def write_raceinfo(install, key, written):
    """Pack 1's `RaceInfo` value of `key`."""
    database = install.data_dir / "2023" / "Pack 1" / "derbynet.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE RaceInfo SET itemvalue = ? WHERE itemkey = ?", (written, key)
        )


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
@pytest.mark.parametrize("mode", [0, 0o444, 0o644], ids=oct)
@pytest.mark.parametrize("place", ["outside", "under"])
@pytest.mark.parametrize("key", RACEINFO_KEYS)
def test_a_raceinfo_folder_under_one_it_cannot_search_stops_and_writes_nothing(
    tmp_path, migrated, key, place, mode, args
):
    """`_locate` stops on a `RaceInfo` folder whose parent this server's
    user cannot search, found as written or under the data dir, where it
    read as not found and the run went on without the folder's files
    (#805, D168)."""
    install = php_install(tmp_path, "debian")
    folder = raceinfo_folder(install, key, place)

    with locked(folder.parent, mode):
        stops_and_writes_nothing(
            tmp_path, migrated, install, args, cannot_read(folder, folder.parent)
        )


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
@pytest.mark.parametrize("parent", [0o755, 0o644], ids=oct)
@pytest.mark.parametrize("place", ["outside", "under"])
def test_the_stop_names_the_folder_above_that_it_cannot_search(
    tmp_path, migrated, place, parent, args
):
    """Where the folder above the parent cannot be searched, the line
    names that folder, the first on the way that cannot be searched, with
    the parent at 0o755 or at 0o644 too (#805)."""
    install = php_install(tmp_path, "debian")
    folder = raceinfo_folder(install, "logs-directory", place, "deep")
    top = folder.parent.parent

    with locked(folder.parent, parent), locked(top, 0o644):
        stops_and_writes_nothing(
            tmp_path, migrated, install, args, cannot_read(folder, top)
        )


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
@pytest.mark.parametrize("place", ["outside", "under"])
@pytest.mark.parametrize("key", RACEINFO_KEYS)
def test_a_raceinfo_folder_under_one_it_can_search_imports_as_it_does_unlocked(
    tmp_path, migrated, key, place, args
):
    """A parent at 0o300 can be searched and not listed: the folder is found
    and its file imported, as at the parent's own mode (#805)."""
    install = php_install(tmp_path, "debian")
    folder = raceinfo_folder(install, key, place)
    readable = run_on_a_server(tmp_path, migrated, install, args, "readable")

    with locked(folder.parent, 0o300):
        unlisted = run_on_a_server(tmp_path, migrated, install, args, "locked")

    assert unlisted == readable
    assert readable[0] == 0
    how = "as written" if place == "outside" else "under the data dir"
    assert f"': {how}: {folder}, 1 files\n" in readable[1]
    copied = [name for name in readable[2] if name.endswith("/only-here.jpg")]
    assert len(copied) == (args == ())


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
def test_a_path_as_written_it_cannot_reach_stops_though_the_data_dir_has_it(
    tmp_path, migrated, monkeypatch, args
):
    """PHP's old data dir is on this machine under a folder this server's
    user cannot search, and the data dir holds the folder too: the run
    stops on the path as written, and does not read the data dir's (#805)."""
    old = tmp_path / "old-server"
    monkeypatch.setitem(LAYOUTS, "elsewhere", Layout(str(old / "derbynet"), "/", False))
    install = php_install(tmp_path, "elsewhere")
    assert (install.data_dir / "2023" / "Pack 1" / "racers").is_dir()
    old.mkdir()
    written = Path(install.written("2023", "Pack 1", "racers"))

    with locked(old):
        stops_and_writes_nothing(
            tmp_path, migrated, install, args, cannot_read(written, old)
        )


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
@pytest.mark.parametrize("link", ["above", "relative", "folder", "dangling", "file"])
def test_the_stop_names_the_folder_a_link_leads_into(tmp_path, migrated, link, args):
    """A link in the path leads into a folder this server's user cannot
    search: the line names that folder, not a folder above the link
    (#805). `above`: a link stands for a folder above the `RaceInfo`
    folder; `relative`: the same link, written relative to its folder;
    `folder`: the `RaceInfo` folder is the link; `dangling`: it is a link
    to nothing there; `file`: it is a link to a file there."""
    install = php_install(tmp_path, "debian")
    unsearchable = tmp_path / "locked"
    (unsearchable / "inner" / "photo-directory").mkdir(parents=True)
    (unsearchable / "a-file").write_text("")
    if link in ("above", "relative"):
        target = unsearchable / "inner"
        (tmp_path / "link").symlink_to(
            target if link == "above" else target.relative_to(tmp_path)
        )
        written = tmp_path / "link" / "photo-directory"
    else:
        (tmp_path / "usb").mkdir()
        written = tmp_path / "usb" / "photo-directory"
        target = {"folder": "inner/photo-directory", "dangling": "gone"}
        written.symlink_to(unsearchable / target.get(link, "a-file"))
    write_raceinfo(install, "photo-directory", str(written))

    with locked(unsearchable):
        stops_and_writes_nothing(
            tmp_path, migrated, install, args, cannot_read(written, unsearchable)
        )


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
@pytest.mark.parametrize("beyond", ["gone", "loop", "usb"])
def test_the_stop_names_the_folder_whose_dot_dot_it_cannot_take(
    tmp_path, migrated, beyond, args
):
    """A `..` after a folder this server's user cannot search is refused in
    that folder, as `stat()` refuses it: the line names that folder,
    whether what lies past the `..` is gone, a link to itself, or a folder
    it can search (#805)."""
    install = php_install(tmp_path, "debian")
    unsearchable = tmp_path / "locked"
    unsearchable.mkdir()
    if beyond == "loop":
        (tmp_path / "loop").symlink_to(tmp_path / "loop")
    if beyond == "usb":
        (tmp_path / "usb" / "photos").mkdir(parents=True)
    written = unsearchable / ".." / beyond / "photos"
    write_raceinfo(install, "photo-directory", str(written))

    with locked(unsearchable, 0o644):
        stops_and_writes_nothing(
            tmp_path, migrated, install, args, cannot_read(written, unsearchable)
        )


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
def test_a_dot_dot_it_can_take_is_taken_where_stat_takes_it(tmp_path, migrated, args):
    """A `..` in a folder this server's user can search leads to the folder
    above it, as `stat()` takes it: the line names the folder it cannot
    search past the `..` (#805)."""
    install = php_install(tmp_path, "debian")
    unsearchable = tmp_path / "locked"
    (unsearchable / "photos").mkdir(parents=True)
    (tmp_path / "usb").mkdir()
    written = tmp_path / "usb" / ".." / "locked" / "photos"
    write_raceinfo(install, "photo-directory", str(written))

    with locked(unsearchable):
        stops_and_writes_nothing(
            tmp_path, migrated, install, args, cannot_read(written, unsearchable)
        )


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
def test_a_relative_path_is_taken_from_the_working_folder(tmp_path, migrated, args):
    """A config folder and data folder given relative to the working folder,
    under a folder this server's user cannot search: the line names that
    folder from the working folder, as an absolute path (#805)."""
    install = php_install(tmp_path, "debian")
    top = install.config_dir.parent
    relative = install.config_dir.relative_to(tmp_path)

    with locked(top, 0o644):
        stops_and_writes_nothing(
            tmp_path,
            migrated,
            install,
            args,
            cannot_read(relative / "config-database.inc", top),
            cwd=tmp_path,
        )


@not_as_root
@pytest.mark.timeout(10)
def test_unsearchable_follows_the_links_stat_follows_and_then_ends(tmp_path):
    """`stat()` follows a chain of 40 links into a folder it cannot search,
    and `_unsearchable` names that folder. A chain of 41, which `stat()`
    refuses as a loop, ends at the folder that holds the 41st link. On
    links that lead on forever, which `stat()` refuses as a loop, so the
    command never asks, it still ends, naming the folder that holds the
    link; on a path that is not there, at the folder above the first name
    not there; on a path it can reach, at the path (#805)."""
    unsearchable = tmp_path / "locked"
    (unsearchable / "inner").mkdir(parents=True)
    chain = [tmp_path / f"link-{n}" for n in range(40)]
    for link, target in zip(chain, [*chain[1:], unsearchable / "inner"], strict=True):
        link.symlink_to(target)
    (tmp_path / "loop").symlink_to(tmp_path / "loop")

    longer = [unsearchable / f"link-{n}" for n in range(41)]
    for link, target in zip(longer, [*longer[1:], unsearchable / "inner"], strict=True):
        link.symlink_to(target)

    with locked(unsearchable):
        with pytest.raises(PermissionError):
            (chain[0] / "photos").stat()
        assert _unsearchable(chain[0] / "photos") == unsearchable
    with pytest.raises(OSError, match="Too many levels of symbolic links"):
        (longer[0] / "photos").stat()
    assert _unsearchable(longer[0] / "photos") == unsearchable

    assert _unsearchable(tmp_path / "loop" / "photos") == tmp_path
    assert _unsearchable(tmp_path / "gone" / "photos") == tmp_path
    assert _unsearchable(unsearchable / "inner") == unsearchable / "inner"


@not_as_root
@pytest.mark.timeout(120)
def test_unsearchable_names_the_folder_stat_stops_at_on_every_path_of_the_sweep(
    tmp_path, monkeypatch
):
    """`_unsearchable` mirrors how `stat()` takes a path's names, so a sweep
    checks it against `stat()` itself (#805 retro). Each short path made of
    folders, a file, `.`, `..` and links (absolute, relative, dangling, a
    loop, to a file, to `..`, into a folder it cannot search and back out of
    it), from `tmp_path` and from the working folder, is taken while each
    folder under `tmp_path` in turn can be listed and not searched, and then
    neither; where `stat()` refuses the path, `_unsearchable` names that
    folder. A working folder under the folder it cannot search is left
    out."""
    import itertools

    for folder in ("open/inner", "shut/inner"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "open" / "file").write_text("")
    links = {
        "open/up": "..",
        "open/to-shut": "../shut/inner",
        "shut/back": "../open",
        "abs-shut": str(tmp_path / "shut" / "inner"),
        "rel-shut": "shut/inner",
        "abs-open": str(tmp_path / "open"),
        "dangling": "gone",
        "loop": "loop",
        "to-file": "open/file",
    }
    for link, target in links.items():
        (tmp_path / link).symlink_to(target)
    names = [
        "open", "shut", "inner", "file", "up", "to-shut", "back", "abs-shut",
        "rel-shut", "abs-open", "dangling", "loop", "to-file", "..", ".",
    ]  # fmt: skip
    monkeypatch.chdir(tmp_path)
    paths = [
        start.joinpath(*parts)
        for size in (1, 2, 3)
        for parts in itertools.product(names, repeat=size)
        for start in (tmp_path, Path())
    ]
    for closed, mode in itertools.product(
        ("open", "shut", "open/inner", "shut/inner"), (0o644, 0)
    ):
        refused = []
        with locked(tmp_path / closed, mode):
            for path in paths:
                try:
                    path.stat()
                except PermissionError:
                    refused.append((path, _unsearchable(path)))
                except OSError:
                    pass
        assert refused, (closed, mode)
        wrong = [
            (str(path), str(named))
            for path, named in refused
            if named != tmp_path / closed
        ]
        assert wrong == [], (closed, oct(mode), wrong[:5])


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
@pytest.mark.parametrize(
    "config_database", [True, False], ids=["config-database", "no-config-database"]
)
@pytest.mark.parametrize(
    "file",
    [
        # `_show_shared`'s counts of the shared folders.
        ("local", "imagery", "shared.png"),
        ("local", "slides", "shared-01.jpg"),
        # `_show_event`'s count of a `RaceInfo` folder: the logs one, found
        # nowhere, falls back to the event folder's own with or without
        # config-database.inc.
        ("data", "2023", "Pack 1", "logs", "timer.log"),
        # A photo the import's photo step reads, and one only
        # `_copy_photo_folders` copies, which the test makes.
        ("data", "2023", "Pack 1", "racers", "head-101.jpg"),
        ("data", "2023", "Pack 1", "racers", "unnamed.jpg"),
        # `_show_event`'s counts of the event folder's own.
        ("data", "2023", "Pack 1", "imagery", "emblem.png"),
        ("data", "2023", "Pack 1", "slides", "01-welcome.jpg"),
        # `find_events`' read of an event's only database, the past event's
        # and the active one's (#802).
        ("data", "2022", "Webelos", "derbynet.sqlite3"),
        ("data", "2023", "Pack 1", "derbynet.sqlite3"),
    ],
    ids=lambda parts: "/".join(parts),
)
def test_each_file_it_cannot_read_stops_and_writes_nothing(
    tmp_path, migrated, file, config_database, args
):
    """A file with no mode bits in a folder the server's user reads: one
    `tree_files` counted, and `copy_tree` then failed to copy in a
    traceback after the events were written, or an event's only database,
    which `find_events` left out (#802)."""
    install = install_for(tmp_path, config_database)
    path = install.config_dir.parent.joinpath(*file)
    path.touch()

    with locked(path):
        stops_and_writes_nothing(
            tmp_path, migrated, install, args, cannot_read(path, path)
        )


@not_as_root
@pytest.mark.parametrize("args", [(), ("--dry-run",)])
@pytest.mark.parametrize(
    "config_database", [True, False], ids=["config-database", "no-config-database"]
)
def test_an_event_s_own_name_database_it_cannot_read_stops_and_writes_nothing(
    tmp_path, migrated, config_database, args
):
    """`<folder name>.sqlite3`, the name `has_database_file()` tries second
    (`website/inc/standard-configs.inc:6-19`), in the past event's folder
    with no `derbynet.sqlite3`, which `find_events` left out (#802)."""
    install = install_for(tmp_path, config_database)
    webelos = install.data_dir / "2022" / "Webelos"
    (webelos / "derbynet.sqlite3").rename(webelos / "Webelos.sqlite3")

    with locked(webelos / "Webelos.sqlite3"):
        stops_and_writes_nothing(
            tmp_path,
            migrated,
            install,
            args,
            cannot_read(webelos / "Webelos.sqlite3", webelos / "Webelos.sqlite3"),
        )


@not_as_root
def test_tree_files_and_copy_tree_stop_at_a_file_they_cannot_read(tmp_path):
    """A `PermissionError` that names the file, before `copy_tree` copies
    a file (#802)."""
    source = tmp_path / "source"
    (source / "old").mkdir(parents=True)
    (source / "a.png").write_bytes(b"a")
    (source / "old" / "b.png").write_bytes(b"b")
    target = tmp_path / "target"

    with locked(source / "old" / "b.png"):
        with pytest.raises(PermissionError) as raised:
            tree_files(source)
        assert raised.value.filename == str(source / "old" / "b.png")
        with pytest.raises(PermissionError):
            copy_tree(source, target)
    assert not target.exists()


def test_tree_files_and_copy_tree_find_no_files_in_a_missing_folder(tmp_path):
    """As `os.walk` gives none for it (#799)."""
    target = tmp_path / "target"

    assert tree_files(tmp_path / "missing") == []
    assert copy_tree(tmp_path / "missing", target) == 0
    assert not target.exists()


@not_as_root
@pytest.mark.parametrize("mode", [0, 0o444, 0o644], ids=oct)
def test_tree_files_and_copy_tree_stop_at_a_folder_they_cannot_open(tmp_path, mode):
    """A folder below that the server's user cannot list, or can list but
    not search, raises a `PermissionError` that names it, before
    `copy_tree` copies a file (#799)."""
    source = tmp_path / "source"
    (source / "locked").mkdir(parents=True)
    (source / "locked" / "b.png").write_bytes(b"b")
    (source / "a.png").write_bytes(b"a")
    target = tmp_path / "target"

    with locked(source / "locked", mode):
        with pytest.raises(PermissionError) as raised:
            tree_files(source)
        assert raised.value.filename == str(source / "locked")
        with pytest.raises(PermissionError):
            copy_tree(source, target)
    assert not target.exists()


def test_config_url_is_copied_and_a_settings_lock_is_named(tmp_path, django_config_dir):
    install = php_install(tmp_path, "debian")
    (install.config_dir / "config-url").write_text("https://derby.example.org/\n")
    (install.config_dir / "settings.lock").write_text("")

    out = migrate(install)

    assert (django_config_dir / "config-url").read_text() == (
        "https://derby.example.org/\n"
    )
    lines = out.splitlines()
    assert f"config-url: copied to {django_config_dir / 'config-url'}" in lines
    assert (
        "settings.lock: found. Set DERBYNET_LOCK_SETTINGS=1 in this server's"
        " environment to lock the settings, as it did."
    ) in lines
    assert not (django_config_dir / "settings.lock").exists()


def test_a_second_run_keeps_the_shared_files_this_server_has(
    tmp_path, django_config_dir
):
    install = php_install(tmp_path, "debian")
    (install.config_dir / "config-url").write_text("https://derby.example.org/\n")
    migrate(install)
    (django_config_dir / "config-url").write_text("https://new.example.org/\n")
    (django_config_dir / "slides" / "shared-01.jpg").write_bytes(b"edited")

    out = migrate(install)

    assert (
        django_config_dir / "config-url"
    ).read_text() == "https://new.example.org/\n"
    assert (django_config_dir / "slides" / "shared-01.jpg").read_bytes() == b"edited"
    lines = out.splitlines()
    assert (
        f"config-url: kept {django_config_dir / 'config-url'}, which this server has"
        in lines
    )
    assert (
        f"shared slides/: 0 files to {django_config_dir / 'slides'}, 1 kept as this"
        " server has them"
    ) in lines


def test_the_docker_image_s_own_config_dir_is_not_copied_onto_itself(
    tmp_path, settings
):
    """The Docker image sets both dirs to `/var/lib/derbynet`
    (`server/docker/Dockerfile`), so the old config dir is this server's."""
    install = php_install(tmp_path, "docker")
    (install.config_dir / "config-url").write_text("https://derby.example.org/\n")
    settings.CONFIG_DIR = install.config_dir
    settings.DATA_DIR = install.data_dir

    out = migrate(install, data_dir=False)

    lines = out.splitlines()
    assert (
        f"{install.config_dir} is this server's config dir: its config-url,"
        " imagery/ and slides/ stay where they are"
    ) in lines
    copies = [
        line
        for line in lines
        if line.startswith(("config-url: copied", "config-url: kept"))
        or line.startswith(("shared imagery/: ", "shared slides/: "))
        and " kept as this server has them" in line
    ]
    assert copies == []
    assert set(Event.objects.values_list("name", flat=True)) == {"Pack 1", "Webelos"}
    assert (
        install.config_dir / "config-url"
    ).read_text() == "https://derby.example.org/\n"


def test_without_data_dir_the_config_dir_is_searched(tmp_path):
    install = php_install(tmp_path, "docker")
    migrate(install, data_dir=False)
    assert set(Event.objects.values_list("name", flat=True)) == {"Pack 1", "Webelos"}


def test_the_windows_config_database_escapes_its_backslashes(tmp_path):
    install = php_install(tmp_path, "windows")
    text = (install.config_dir / "config-database.inc").read_text()
    assert "$homedir = 'C:\\\\DerbyNet\\\\Data\\\\2023\\\\Pack 1';" in text
    database = install.data_dir / "2023" / "Pack 1" / "derbynet.sqlite3"
    with sqlite3.connect(database) as connection:
        [(path,)] = connection.execute(
            "SELECT imagefile FROM RegistrationInfo WHERE racerid = 1"
        ).fetchall()
    assert path == "C:\\DerbyNet\\Data\\2023\\Pack 1\\racers\\0-cropped\\head-101.jpg"


def test_the_photos_no_racer_shows_come_too(tmp_path):
    """The import copies the photos racers point at; the rest of each
    `RaceInfo` photo folder and of the event folder's `racers/` and `cars/`
    comes after it, as PHP lists them all for assignment."""
    install = php_install(tmp_path, "docker")
    usb = tmp_path / "usb" / "photos"
    folder = install.add_event("2024", "Bears", photos_outside=usb)
    (usb / "unassigned.jpg").write_bytes(b"on the usb drive")
    # A link could point anywhere on this machine (D5): never copied.
    (tmp_path / "secret.txt").write_bytes(b"not a photo")
    (usb / "linked.jpg").symlink_to(tmp_path / "secret.txt")
    (folder / "racers" / "left-behind.jpg").write_bytes(b"in the event folder")
    # A stale copy in the event folder leaves the photo the racer shows.
    (folder / "racers" / "head-111.jpg").write_bytes(b"stale copy")
    pack = install.data_dir / "2023" / "Pack 1"
    (pack / "racers" / "unassigned.jpg").write_bytes(b"pack headshot")
    (pack / "cars" / "unassigned-car.jpg").write_bytes(b"pack car")

    migrate(install)

    bears = event_files(Event.objects.get(name="Bears"), "racers")
    assert bears["unassigned.jpg"] == b"on the usb drive"
    assert bears["left-behind.jpg"] == b"in the event folder"
    assert bears["head-111.jpg"] == (usb / "head-111.jpg").read_bytes()
    assert "linked.jpg" not in bears
    assert set(bears) == {
        "head-101.jpg",
        "head-111.jpg",
        "0-cropped/head-101.jpg",
        "unassigned.jpg",
        "left-behind.jpg",
    }
    event = Event.objects.get(name="Pack 1")
    assert event_files(event, "racers")["unassigned.jpg"] == b"pack headshot"
    assert event_files(event, "cars") == {
        "car-101.jpg": (pack / "cars" / "car-101.jpg").read_bytes(),
        "unassigned-car.jpg": b"pack car",
    }


def test_the_open_event_imports_first_when_it_is_not_the_latest(tmp_path):
    """PHP had 2022/Webelos open, which `compare_by_relpath()` sorts after
    2023/Pack 1. Imported first, it is the active event on an empty server,
    and no imported event is made read-only."""
    install = php_install(tmp_path, "debian")
    install.write_config_database("2022", "Webelos")

    out = migrate(install)

    assert SiteState.objects.get().active_event.name == "Webelos"
    assert not Event.objects.filter(read_only=True).exists()
    first = next(line for line in out.splitlines() if line.startswith("event "))
    assert first.startswith("event 'Webelos', active: ")


@pytest.mark.parametrize(
    ("sql", "falls_back"),
    [
        (["DELETE FROM RaceInfo WHERE itemkey = 'car-photo-directory'"], True),
        (
            [
                "UPDATE RaceInfo SET itemvalue = NULL"
                " WHERE itemkey = 'car-photo-directory'"
            ],
            True,
        ),
        (
            [
                "UPDATE RaceInfo SET itemvalue = ''"
                " WHERE itemkey = 'car-photo-directory'"
            ],
            False,
        ),
        # A key written twice: the row with the highest raceinfoid counts.
        (
            [
                "UPDATE RaceInfo SET itemvalue = NULL"
                " WHERE itemkey = 'car-photo-directory'",
                "INSERT INTO RaceInfo VALUES(900, 'car-photo-directory', '')",
            ],
            False,
        ),
        (
            [
                "UPDATE RaceInfo SET itemvalue = ''"
                " WHERE itemkey = 'car-photo-directory'",
                "INSERT INTO RaceInfo VALUES(900, 'car-photo-directory', NULL)",
            ],
            True,
        ),
    ],
)
def test_a_car_photo_folder_falls_back_only_when_php_s_does(tmp_path, sql, falls_back):
    """`car_photo_directory()` (`website/inc/photo-config.inc:35-39`) takes
    the photo directory when `read_raceinfo()` gives `false`: no row, or a
    NULL one (`website/inc/data.inc:79-86`). An empty value stays empty."""
    install = php_install(tmp_path, "debian")
    database = install.data_dir / "2023" / "Pack 1" / "derbynet.sqlite3"
    connection = sqlite3.connect(database)
    for statement in sql:
        connection.execute(statement)
    connection.commit()
    connection.close()

    out = migrate(install, "--dry-run")

    racers = install.data_dir / "2023" / "Pack 1" / "racers"
    written = install.written("2023", "Pack 1", "racers")
    expected = (
        f"  car-photo-directory {written!r}: under the data dir: {racers}, 3 files"
        if falls_back
        else "  car-photo-directory '': not set: nothing to copy"
    )
    assert expected in out.splitlines()


def test_racing_here_stops_nothing_when_no_php_event_is_made_active(tmp_path):
    """The racing stop is `make_active()`'s: with no `config-database.inc`,
    or with PHP's open event imported by an earlier run, nothing is made
    active, so a race here goes on."""
    install = php_install(tmp_path, "debian")
    config = install.config_dir / "config-database.inc"
    kept = config.read_text()
    config.unlink()
    here = new_event("Racing here")
    RaceState.objects.filter(event=here).update(racing=True)

    migrate(install)

    assert set(Event.objects.values_list("name", flat=True)) == {
        "Racing here",
        "Pack 1",
        "Webelos",
    }
    config.write_text(kept)
    out = migrate(install)
    assert "an event named 'Pack 1' already exists; skipped" in out
    assert SiteState.objects.get().active_event == here


def test_an_unset_or_relative_folder_is_not_read(tmp_path, monkeypatch):
    """An unset `RaceInfo` folder is not set, and a relative one is not read
    from this command's working folder."""
    install = php_install(tmp_path, "debian")
    database = install.data_dir / "2023" / "Pack 1" / "derbynet.sqlite3"
    connection = sqlite3.connect(database)
    connection.execute(
        "UPDATE RaceInfo SET itemvalue = '' WHERE itemkey = 'video-directory'"
    )
    connection.execute(
        "UPDATE RaceInfo SET itemvalue = 'logs' WHERE itemkey = 'logs-directory'"
    )
    connection.commit()
    connection.close()
    elsewhere = tmp_path / "cwd"
    (elsewhere / "logs").mkdir(parents=True)
    monkeypatch.chdir(elsewhere)

    out = migrate(install, "--dry-run")

    pack = install.data_dir / "2023" / "Pack 1"
    lines = out.splitlines()
    assert (
        f"  video-directory '': not set; the event folder's own: {pack / 'videos'},"
        " 1 files"
    ) in lines
    assert (
        f"  logs-directory 'logs': not found; the event folder's own: {pack / 'logs'},"
        " 1 files"
    ) in lines


def test_a_raceinfo_path_that_is_a_file_or_below_one_is_not_found(tmp_path):
    """A `RaceInfo` path that names a file, or a path below a file, is no
    folder: not found, and the run goes on (#805)."""
    install = php_install(tmp_path, "debian")
    pack = install.data_dir / "2023" / "Pack 1"
    a_file = tmp_path / "a-file"
    a_file.write_text("")
    with sqlite3.connect(pack / "derbynet.sqlite3") as connection:
        for key, written in [
            ("video-directory", str(a_file)),
            ("logs-directory", str(a_file / "logs")),
        ]:
            connection.execute(
                "UPDATE RaceInfo SET itemvalue = ? WHERE itemkey = ?", (written, key)
            )

    out = migrate(install, "--dry-run")

    lines = out.splitlines()
    assert (
        f"  video-directory {str(a_file)!r}: not found; the event folder's own:"
        f" {pack / 'videos'}, 1 files"
    ) in lines
    assert (
        f"  logs-directory {str(a_file / 'logs')!r}: not found; the event folder's"
        f" own: {pack / 'logs'}, 1 files"
    ) in lines


def test_without_shared_folders_no_shared_line_is_printed(tmp_path):
    install = php_install(tmp_path, "debian")
    shutil.rmtree(install.config_dir / "imagery")
    shutil.rmtree(install.config_dir / "slides")

    out = migrate(install, "--dry-run") + migrate(install)

    assert not [line for line in out.splitlines() if line.startswith("shared ")]


def test_without_data_dir_a_debian_config_dir_holds_no_event(tmp_path, settings):
    """The config dir is searched, and Debian keeps no event there."""
    install = php_install(tmp_path, "debian")
    before = written_state(settings)

    assert refused(install, data_dir=False) == (
        "the SQLite file '/var/lib/derbynet/2023/Pack 1/derbynet.sqlite3' that"
        " config-database.inc names is none of the event folders found"
    )
    assert written_state(settings) == before
