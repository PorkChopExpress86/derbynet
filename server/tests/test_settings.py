import os
import re
import runpy
import stat
from pathlib import Path

import dj_database_url
import pytest
from django.core.exceptions import ImproperlyConfigured

import derbynet.settings
from tests.file_modes import locked, manage_py, not_as_root


def test_secret_key_is_generated_once_with_mode_0600(load_settings, tmp_path):
    config_dir = tmp_path / "empty-config"
    config_dir.mkdir()

    first = load_settings(DERBYNET_CONFIG_DIR=str(config_dir))

    key_file = config_dir / "secret_key"
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600
    assert key_file.read_text() == first["SECRET_KEY"]
    assert len(first["SECRET_KEY"]) >= 50

    second = load_settings(DERBYNET_CONFIG_DIR=str(config_dir))
    assert second["SECRET_KEY"] == first["SECRET_KEY"]
    assert [p.name for p in config_dir.iterdir()] == ["secret_key"]


def test_django_secret_key_overrides_the_file(load_settings, tmp_path):
    loaded = load_settings(DJANGO_SECRET_KEY="from-the-environment")

    assert loaded["SECRET_KEY"] == "from-the-environment"
    assert not (tmp_path / "config" / "secret_key").exists()


def test_sqlite_is_the_default_in_wal_mode(load_settings, tmp_path):
    db = load_settings()["DATABASES"]["default"]

    assert db["ENGINE"] == "django.db.backends.sqlite3"
    assert db["NAME"] == str(tmp_path / "data" / "derbynet.sqlite3")
    assert db["OPTIONS"] == {
        "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
        "transaction_mode": "IMMEDIATE",
        "timeout": 20,
    }


def test_postgres_url_passes_through_unchanged(load_settings):
    url = "postgres://derby:secret@db.example:5432/derbynet"

    db = load_settings(DATABASE_URL=url)["DATABASES"]["default"]

    assert db == dj_database_url.parse(url)
    assert db["ENGINE"] == "django.db.backends.postgresql"


# ----- the compose postgres service (#308) -----------------------------------
# compose.yaml's server environment, with a password holding every character
# a URL reserves that checks.sh postgres-password tries.
COMPOSE = {
    "DERBYNET_POSTGRES_HOST": "postgres",
    "POSTGRES_USER": "derbynet",
    "POSTGRES_PASSWORD": "p@ss:w/rd#%",
    "POSTGRES_DB": "derbynet",
}


def engine_file(tmp_path, engine):
    """database-engine as the entrypoint writes it: `echo "$engine" > ...`."""
    config = tmp_path / "config"
    config.mkdir(exist_ok=True)
    (config / "database-engine").write_text(f"{engine}\n")


def test_a_postgres_volume_under_compose_uses_the_postgres_service(
    load_settings, tmp_path, monkeypatch
):
    """What gunicorn, migrate and an exec'd manage.py get on a volume the
    entrypoint marked Postgres: no name is looked up, so with Postgres down a
    command fails to connect rather than falling back to SQLite."""
    engine_file(tmp_path, "postgres")

    def no_lookup(*args, **kwargs):
        raise AssertionError("settings looked a name up")

    monkeypatch.setattr("socket.getaddrinfo", no_lookup)
    monkeypatch.setattr("socket.gethostbyname", no_lookup)
    db = load_settings(**COMPOSE)["DATABASES"]["default"]

    assert db["ENGINE"] == "django.db.backends.postgresql"
    assert (db["HOST"], db["PORT"]) == ("postgres", 5432)
    assert (db["USER"], db["PASSWORD"], db["NAME"]) == (
        "derbynet",
        "p@ss:w/rd#%",
        "derbynet",
    )
    assert "OPTIONS" not in db or db["OPTIONS"] == {}


@pytest.mark.parametrize("engine", ["sqlite", "other", None])
def test_compose_without_a_postgres_volume_keeps_sqlite(
    load_settings, tmp_path, engine
):
    """compose.yaml sets DERBYNET_POSTGRES_HOST with or without its profile,
    so the host alone picks nothing. None is a volume with no database-engine
    yet: a fresh one before its first start."""
    if engine:
        engine_file(tmp_path, engine)

    db = load_settings(**COMPOSE)["DATABASES"]["default"]

    assert db["ENGINE"] == "django.db.backends.sqlite3"
    assert db["NAME"] == str(tmp_path / "data" / "derbynet.sqlite3")


def test_a_postgres_volume_without_the_compose_host_keeps_sqlite(
    load_settings, tmp_path
):
    engine_file(tmp_path, "postgres")
    env = {k: v for k, v in COMPOSE.items() if k != "DERBYNET_POSTGRES_HOST"}

    db = load_settings(**env)["DATABASES"]["default"]

    assert db["ENGINE"] == "django.db.backends.sqlite3"
    assert db["NAME"] == str(tmp_path / "data" / "derbynet.sqlite3")


def test_an_explicit_database_url_wins_over_the_postgres_service(
    load_settings, tmp_path
):
    engine_file(tmp_path, "postgres")
    url = "postgres://other:secret@db.example:5433/elsewhere"

    db = load_settings(DATABASE_URL=url, **COMPOSE)["DATABASES"]["default"]

    assert db == dj_database_url.parse(url)


def test_compose_postgres_host_names_the_service_only_when_it_is_the_database(
    load_settings, tmp_path
):
    """manage.py's message when Postgres does not answer reads it."""
    assert load_settings(**COMPOSE)["COMPOSE_POSTGRES_HOST"] is None
    engine_file(tmp_path, "postgres")
    assert load_settings(**COMPOSE)["COMPOSE_POSTGRES_HOST"] == "postgres"
    url = "postgres://other:secret@db.example:5433/elsewhere"
    assert load_settings(DATABASE_URL=url, **COMPOSE)["COMPOSE_POSTGRES_HOST"] is None


@pytest.mark.parametrize("kind", ["directory", "not utf-8", "unreadable"])
def test_an_unreadable_database_engine_is_named(load_settings, tmp_path, kind):
    path = tmp_path / "config" / "database-engine"
    path.parent.mkdir()
    if kind == "directory":
        path.mkdir()
    elif kind == "not utf-8":
        path.write_bytes(b"\xffpostgres\n")
    else:
        if os.geteuid() == 0:
            pytest.skip("root reads a file of mode 000")
        path.write_text("postgres\n")
        path.chmod(0)

    with pytest.raises(ImproperlyConfigured) as raised:
        load_settings(**COMPOSE)

    assert str(raised.value).startswith(f"{path} could not be read: ")


@pytest.mark.parametrize("name", ["POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB"])
def test_a_missing_postgres_variable_is_named_without_the_password(
    load_settings, tmp_path, name
):
    engine_file(tmp_path, "postgres")
    env = {k: v for k, v in COMPOSE.items() if k != name}

    with pytest.raises(ImproperlyConfigured) as raised:
        load_settings(**env)

    assert str(raised.value).startswith(f"{name} must be set")
    assert COMPOSE["POSTGRES_PASSWORD"] not in str(raised.value)


@pytest.mark.parametrize(
    ("prefix", "script_name"),
    [("", None), ("/derbynet", "/derbynet"), ("derbynet/", "/derbynet")],
)
def test_url_prefix_sets_force_script_name(load_settings, prefix, script_name):
    loaded = load_settings(DERBYNET_URL_PREFIX=prefix)

    assert loaded["FORCE_SCRIPT_NAME"] == script_name


def test_allowed_hosts_default_to_any_lan_address(load_settings):
    assert load_settings()["ALLOWED_HOSTS"] == ["*"]
    assert load_settings(DERBYNET_ALLOWED_HOSTS="race.local, 10.0.0.5")[
        "ALLOWED_HOSTS"
    ] == ["race.local", "10.0.0.5", "localhost", "127.0.0.1", "[::1]"]


def test_named_hosts_keep_the_server_itself(load_settings):
    """The image's HEALTHCHECK asks for http://127.0.0.1/, and a browser on
    the server machine for localhost, so naming a host keeps them (#61: a
    named host turned the container unhealthy). Each is listed once."""
    hosts = load_settings(DERBYNET_ALLOWED_HOSTS="derby.example.org,localhost")[
        "ALLOWED_HOSTS"
    ]
    assert hosts == ["derby.example.org", "localhost", "127.0.0.1", "[::1]"]


def test_debug_rejects_values_other_than_0_or_1(load_settings):
    assert load_settings(DERBYNET_DEBUG="1")["DEBUG"] is True
    with pytest.raises(ImproperlyConfigured, match="DERBYNET_DEBUG"):
        load_settings(DERBYNET_DEBUG="yes")


def test_time_zone_falls_back_to_tz_then_utc(load_settings, monkeypatch):
    monkeypatch.delenv("DERBYNET_TIME_ZONE", raising=False)
    monkeypatch.delenv("TZ", raising=False)
    assert load_settings()["TIME_ZONE"] == "UTC"
    assert load_settings(TZ="America/Chicago")["TIME_ZONE"] == "America/Chicago"
    assert (
        load_settings(TZ="America/Chicago", DERBYNET_TIME_ZONE="Europe/London")[
            "TIME_ZONE"
        ]
        == "Europe/London"
    )


@pytest.mark.parametrize("tz", [":/etc/localtime", "Bogus/Zone"])
def test_host_tz_that_is_not_an_iana_name_falls_back_to_utc(
    load_settings, monkeypatch, tz
):
    monkeypatch.delenv("DERBYNET_TIME_ZONE", raising=False)

    assert load_settings(TZ=tz)["TIME_ZONE"] == "UTC"


def test_invalid_derbynet_time_zone_names_the_variable_and_value(load_settings):
    with pytest.raises(ImproperlyConfigured, match="DERBYNET_TIME_ZONE.*'Mars/Base'"):
        load_settings(DERBYNET_TIME_ZONE="Mars/Base")


def test_use_tz_is_on(load_settings):
    assert load_settings()["USE_TZ"] is True


def test_csrf_trusted_origins_come_from_the_environment(load_settings):
    assert load_settings()["CSRF_TRUSTED_ORIGINS"] == []
    loaded = load_settings(
        DERBYNET_CSRF_TRUSTED_ORIGINS="https://a.example, https://b.example"
    )
    assert loaded["CSRF_TRUSTED_ORIGINS"] == ["https://a.example", "https://b.example"]


def test_default_data_and_config_dirs_live_under_server_var(monkeypatch):
    monkeypatch.delenv("DERBYNET_DATA_DIR", raising=False)
    monkeypatch.delenv("DERBYNET_CONFIG_DIR", raising=False)
    monkeypatch.delenv("DJANGO_SECRET_KEY", raising=False)
    server_dir = Path(derbynet.settings.__file__).resolve().parent.parent

    loaded = runpy.run_path(derbynet.settings.__file__)

    assert loaded["DATA_DIR"] == server_dir / "var" / "data"
    assert loaded["CONFIG_DIR"] == server_dir / "var" / "config"


def test_empty_stored_secret_key_is_rejected(load_settings, tmp_path):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "secret_key").write_text("")

    with pytest.raises(ImproperlyConfigured, match="secret_key.*empty"):
        load_settings()


@not_as_root
@pytest.mark.parametrize(
    "mode, key",
    [(0o500, False), (0, True)],
    ids=["unwritable-without-a-key", "unsearchable-with-a-key"],
)
def test_a_config_dir_it_cannot_write_a_key_to_is_named(tmp_path, mode, key):
    """`manage.py check`, with no `DJANGO_SECRET_KEY`, in a subprocess, where
    settings.py is read afresh: the traceback's last line, an
    `ImproperlyConfigured`, names the folder, in place of the
    `PermissionError` from `tempfile.mkstemp` (#799), and nothing is
    written. A folder it can read but not write holds no key yet; one it
    cannot search holds a key it cannot reach."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    if key:
        (config_dir / "secret_key").write_text("an earlier key")

    with locked(config_dir, mode):
        done = manage_py(tmp_path / "data", config_dir, "check", secret_key=False)

    assert done.stderr.splitlines()[-1:] == [
        "django.core.exceptions.ImproperlyConfigured: this server's user finds"
        f" no secret_key it can read in {config_dir} and cannot write one"
        f" there: check the owner and mode of {config_dir} and of the folders"
        " above it"
    ], done.stderr
    assert done.returncode == 1
    assert "PermissionError" not in done.stderr
    assert [p.name for p in config_dir.iterdir()] == (["secret_key"] if key else [])


@not_as_root
def test_a_secret_key_it_cannot_read_is_named(tmp_path):
    """`manage.py check`, with no `DJANGO_SECRET_KEY`, in a subprocess, on a
    key file with no mode bits in a config folder the server's user reads:
    the traceback's last line, an `ImproperlyConfigured`, names the file, in
    place of the `PermissionError` from `read_text`, and the key stays as it
    was (#802)."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    key = config_dir / "secret_key"
    key.write_text("an earlier key")

    with locked(key):
        done = manage_py(tmp_path / "data", config_dir, "check", secret_key=False)

    assert done.stderr.splitlines()[-1:] == [
        "django.core.exceptions.ImproperlyConfigured: this server's user cannot"
        f" read {key}: check the owner and mode of {key} and of the folders"
        " above it"
    ], done.stderr
    assert done.returncode == 1
    assert "PermissionError" not in done.stderr
    assert [p.name for p in config_dir.iterdir()] == ["secret_key"]
    assert key.read_text() == "an earlier key"


@not_as_root
def test_a_config_dir_it_cannot_write_keeps_the_key_it_holds(tmp_path):
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "secret_key").write_text("an earlier key")

    with locked(config_dir, 0o500):
        done = manage_py(tmp_path / "data", config_dir, "check", secret_key=False)

    assert done.returncode == 0, done.stderr
    assert [p.name for p in config_dir.iterdir()] == ["secret_key"]


def test_static_root_comes_from_the_environment(load_settings, tmp_path):
    assert load_settings()["STATIC_ROOT"] is None
    assert "STORAGES" not in load_settings()
    root = str(tmp_path / "static")
    loaded = load_settings(DERBYNET_STATIC_ROOT=root)
    assert loaded["STATIC_ROOT"] == root
    assert (
        loaded["STORAGES"]["staticfiles"]["BACKEND"]
        == "derbynet.staticfiles.VersionedStaticFilesStorage"
    )


@pytest.mark.parametrize(
    ("value", "size"),
    [("16M", 16 * 1024**2), ("512k", 512 * 1024), ("1G", 1024**3), ("2000", 2000)],
)
def test_max_upload_size_reads_nginx_sizes(load_settings, value, size):
    loaded = load_settings(MAX_UPLOAD_SIZE=value)
    assert loaded["DATA_UPLOAD_MAX_MEMORY_SIZE"] == size


def test_max_upload_size_defaults_to_100m(load_settings):
    assert load_settings()["DATA_UPLOAD_MAX_MEMORY_SIZE"] == 100 * 1024**2


@pytest.mark.parametrize(
    "value",
    [
        "16MB",
        "16T",
        "\u00b2M",
        "16\u00b2",
        "\u0661\u0666M",
        "M",
        "-1M",
        "0",
        "1.5M",
        "sixteen",
    ],
)
def test_max_upload_size_refuses_what_nginx_would_not_read(load_settings, value):
    with pytest.raises(ImproperlyConfigured, match="MAX_UPLOAD_SIZE"):
        load_settings(MAX_UPLOAD_SIZE=value)


@pytest.mark.parametrize(
    ("env", "media_url", "address", "port"),
    [
        ({}, "", "", "1935"),
        (
            {
                "DERBYNET_MEDIA_URL": " http://media:8889/ ",
                "DERBYNET_ADDRESS": "192.0.2.10, 192.0.2.11",
                "DERBYNET_RTMP_PORT": " 1936 ",
            },
            "http://media:8889",
            "192.0.2.10",
            "1936",
        ),
        (
            {"DERBYNET_ADDRESS": " , 192.0.2.11", "DERBYNET_RTMP_PORT": " "},
            "",
            "192.0.2.11",
            "1935",
        ),
    ],
)
def test_the_livestream_takes_the_media_service_address_and_port_from_the_environment(
    load_settings, monkeypatch, env, media_url, address, port
):
    """#736: the media service's WHEP address, the first of the compose
    file's DERBYNET_ADDRESS, and the published RTMP port, 1935 unless set."""
    for name in (
        "DERBYNET_MEDIA_URL",
        "DERBYNET_ADDRESS",
        "DERBYNET_RTMP_HOST",
        "DERBYNET_RTMP_PORT",
    ):
        monkeypatch.delenv(name, raising=False)
    loaded = load_settings(**env)

    assert loaded["LIVESTREAM_MEDIA_URL"] == media_url
    assert loaded["LIVESTREAM_ADDRESS"] == address
    assert loaded["LIVESTREAM_RTMP_PORT"] == port


@pytest.mark.parametrize(
    ("value", "port"),
    [
        (None, 443),
        ("", 443),
        (" ", 443),
        ("443", 443),
        ("8443", 8443),
        (" 8443 ", 8443),
        ("08443", 8443),
        ("+8443", 8443),
        ("127.0.0.1:8443", 8443),
        ("[::1]:8443", 8443),
        ("::1:8443", 8443),
        ("1", 1),
        ("65535", 65535),
        # No port, or none that stays the same: Docker picks one.
        ("0", 443),
        ("00", 443),
        ("127.0.0.1:0", 443),
        ("127.0.0.1:", 443),
        ("[::1]", 443),
        ("8443-8450", 443),
        ("8443-8443", 8443),
        ("127.0.0.1:8443-08443", 8443),
        ("8443-84430", 443),
        ("8443-", 443),
        ("[::1]:8443-8450", 443),
        # What Compose refuses, for a server started another way.
        ("65536", 443),
        ("100000", 443),
        ("9" * 5000, 443),
        ("-8443", 443),
        ("8443.5", 443),
        ("8443/tcp", 443),
        ("8 443", 443),
        ("8_443", 443),
        ("https", 443),
        ("8\u0664\u0664\u0663", 443),
        ("8443'><script>", 443),
    ],
)
def test_the_https_port_of_the_pages_links(load_settings, monkeypatch, value, port):
    """#873: the port of the compose file's DERBYNET_HTTPS_PORT, which may
    hold an address before it, and 443 for a value that names no fixed port."""
    monkeypatch.delenv("DERBYNET_HTTPS_PORT", raising=False)
    loaded = load_settings(**({} if value is None else {"DERBYNET_HTTPS_PORT": value}))

    assert loaded["HTTPS_PORT"] == port


def test_every_derbynet_variable_settings_reads_has_a_row_in_the_readme():
    """server/README.md's Settings table says it lists every install-level
    setting; #736 added DERBYNET_* reads without rows, which review found
    (#736 retro)."""
    source = Path(derbynet.settings.__file__).read_text()
    read = set(re.findall(r"""["'](DERBYNET_[A-Z0-9_]+)["']""", source))
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text()
    table = readme.split("\n## Settings\n", 1)[1].split("\n## ", 1)[0]
    rows = {
        name
        for line in table.splitlines()
        if line.startswith("| `")
        for name in re.findall(r"`([A-Z][A-Z0-9_]*)`", line.split(" | ", 1)[0])
    }
    assert read
    assert sorted(read - rows) == []
