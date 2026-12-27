"""Django settings for the DerbyNet server.

Every install-level choice comes from an environment variable, documented in
server/README.md.
"""

import os
import re
import tempfile
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from django.core.management.utils import get_random_secret_key

from derbynet.nginx_size import nginx_bytes

BASE_DIR = Path(__file__).resolve().parent.parent


def _env_dir(name, default):
    path = Path(os.environ.get(name) or default).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def _env_list(name, default=""):
    return [
        item.strip()
        for item in os.environ.get(name, default).split(",")
        if item.strip()
    ]


def _env_flag(name):
    value = os.environ.get(name, "0")
    if value not in ("0", "1"):
        raise ImproperlyConfigured(f"{name} must be 0 or 1, not {value!r}")
    return value == "1"


def _url_prefix(value):
    value = value.strip().strip("/")
    return f"/{value}" if value else None


def _is_time_zone(name):
    try:
        ZoneInfo(name)
    except ZoneInfoNotFoundError, ValueError, OSError:
        return False
    return True


def _time_zone():
    configured = os.environ.get("DERBYNET_TIME_ZONE")
    if configured:
        if not _is_time_zone(configured):
            raise ImproperlyConfigured(
                f"DERBYNET_TIME_ZONE must be an IANA time zone name, not {configured!r}"
            )
        return configured
    # Hosts often set TZ to something else, such as ":/etc/localtime".
    host = os.environ.get("TZ", "")
    return host if host and _is_time_zone(host) else "UTC"


def _stored_secret_key(config_dir):
    path = config_dir / "secret_key"
    # exists() is False for a key in a folder the server's user cannot
    # search, so the stop below says it found none it can read.
    if not path.exists():
        # Two processes can start at once, as runserver's reloader does. Each
        # writes a complete key to its own file, and only the first link wins.
        try:
            fd, temp = tempfile.mkstemp(dir=config_dir)
        except PermissionError:
            raise ImproperlyConfigured(
                "this server's user finds no secret_key it can read in"
                f" {config_dir} and cannot write one there: check the owner and"
                f" mode of {config_dir} and of the folders above it"
            ) from None
        try:
            with os.fdopen(fd, "w") as f:
                f.write(get_random_secret_key())
            os.link(temp, path)
        except FileExistsError:
            pass
        finally:
            os.unlink(temp)
    try:
        key = path.read_text().strip()
    except PermissionError:
        # #802: a key the user finds and cannot read.
        raise ImproperlyConfigured(
            f"this server's user cannot read {path}: check the owner and mode"
            f" of {path} and of the folders above it"
        ) from None
    if not key:
        raise ImproperlyConfigured(
            f"{path} is empty. Delete it to generate a new key, "
            "or set DJANGO_SECRET_KEY."
        )
    return key


DATA_DIR = _env_dir("DERBYNET_DATA_DIR", BASE_DIR / "var" / "data")
CONFIG_DIR = _env_dir("DERBYNET_CONFIG_DIR", BASE_DIR / "var" / "config")

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY") or _stored_secret_key(CONFIG_DIR)

DEBUG = _env_flag("DERBYNET_DEBUG")

# A legacy handler that writes a session it did not declare raises when this
# is on, and the write is dropped with a warning when it is off. Tests turn it
# on in conftest.py.
LEGACY_SESSION_WRITES_RAISE = DEBUG

# Locks the directory settings, as PHP's `settings.lock` file did for a hosted
# install (ADR index, question 7). `settings.write` then refuses them.
LOCK_SETTINGS = _env_flag("DERBYNET_LOCK_SETTINGS")

# The test-only endpoints of the shell suites (`test.setup`, and the anonymous
# `database.check`). A real race never sets it (#63, #15).
ENABLE_TEST_ENDPOINTS = _env_flag("DERBYNET_ENABLE_TEST_ENDPOINTS")

ALLOWED_HOSTS = _env_list("DERBYNET_ALLOWED_HOSTS", "*")
# A named list keeps the server itself: the image's HEALTHCHECK asks for
# http://127.0.0.1/ and a browser on the server machine for localhost, and
# without them a hosted install's container turned unhealthy (#61). A host
# name a client sends builds absolute links, and these name only the
# client's own machine.
if "*" not in ALLOWED_HOSTS:
    ALLOWED_HOSTS += [
        host
        for host in ("localhost", "127.0.0.1", "[::1]")
        if host not in ALLOWED_HOSTS
    ]
CSRF_TRUSTED_ORIGINS = _env_list("DERBYNET_CSRF_TRUSTED_ORIGINS")

FORCE_SCRIPT_NAME = _url_prefix(os.environ.get("DERBYNET_URL_PREFIX", ""))

# Plain HTTP on a LAN is the common install, so cookies and redirects stay
# HTTP-friendly. The bundled proxy says when the client used HTTPS.
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

# No django.contrib.auth or admin: roles live in the session (ADR-16).
INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.staticfiles",
    "core",
    "accounts",
    "roster",
    "racing",
    "awards",
    "kiosks",
    "media",
    "transfer",
    "legacy_api",
    "ui",
]

MIDDLEWARE = [
    # Outside SecurityMiddleware, so it sees the header that one adds.
    "core.middleware.PlainHttpCoop",
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "accounts.middleware.RoleSessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # A past event's refusal, as a toast (#212).
    "ui.middleware.EventReadOnlyToast",
]

ROOT_URLCONF = "derbynet.urls"

# A fixed 24-hour window covers a race day. Django slides the expiry only by
# saving the session on every request, and polls must never write it (#15).
SESSION_COOKIE_AGE = 86400
SESSION_SAVE_EVERY_REQUEST = False

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "ui.context_processors.shell",
            ],
        },
    },
]

WSGI_APPLICATION = "derbynet.wsgi.application"


def _compose_postgres_url(config_dir):
    """The compose `postgres` service's URL, when this volume runs on it.

    compose.yaml sets DERBYNET_POSTGRES_HOST with or without its `postgres`
    profile, so the host alone says nothing. The image's entrypoint decides at
    start, and writes the engine it chose to `database-engine` in the config
    folder before any manage.py runs. Reading that file here, rather than the
    entrypoint exporting a URL, gives gunicorn, migrate and a command started
    with `docker compose exec` the same database (#308). No name is looked
    up, so with Postgres down a command fails to connect instead of making a
    SQLite file, and manage.py says what to start. The password is
    percent-encoded, so any character works.
    """
    host = os.environ.get("DERBYNET_POSTGRES_HOST")
    if not host:
        return None
    path = config_dir / "database-engine"
    try:
        engine = path.read_text().strip()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as error:
        raise ImproperlyConfigured(f"{path} could not be read: {error}") from error
    if engine != "postgres":
        return None
    names = ("POSTGRES_USER", "POSTGRES_PASSWORD", "POSTGRES_DB")
    missing = [name for name in names if not os.environ.get(name)]
    if missing:
        raise ImproperlyConfigured(
            f"{', '.join(missing)} must be set: this volume runs on the "
            f"Postgres at DERBYNET_POSTGRES_HOST={host!r}"
        )
    user, password, database = (quote(os.environ[name], safe="") for name in names)
    return f"postgres://{user}:{password}@{host}:5432/{database}"


_compose_url = (
    None if os.environ.get("DATABASE_URL") else _compose_postgres_url(CONFIG_DIR)
)
# The compose postgres service's host when it is the database, so manage.py
# can say what to start when it does not answer (#308).
COMPOSE_POSTGRES_HOST = os.environ["DERBYNET_POSTGRES_HOST"] if _compose_url else None

DATABASES = {
    "default": dj_database_url.parse(
        os.environ.get("DATABASE_URL")
        or _compose_url
        or f"sqlite:///{DATA_DIR / 'derbynet.sqlite3'}"
    ),
}
if DATABASES["default"]["ENGINE"] == "django.db.backends.sqlite3":
    # WAL lets kiosk and timer reads run during a write. IMMEDIATE takes the
    # write lock at BEGIN, so concurrent writers wait instead of failing with
    # SQLITE_BUSY partway through a transaction.
    DATABASES["default"]["OPTIONS"] = {
        "init_command": "PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL;",
        "transaction_mode": "IMMEDIATE",
        "timeout": 20,
    }
    # An in-memory test database cannot use WAL, so tests use a file. The pid
    # keeps runs in parallel worktrees, and agents, off each other's file.
    DATABASES["default"]["TEST"] = {
        "NAME": str(DATA_DIR / f"test-derbynet-{os.getpid()}.sqlite3")
    }

LANGUAGE_CODE = "en-us"
TIME_ZONE = _time_zone()
USE_I18N = True
USE_TZ = True

# Relative, so Django puts FORCE_SCRIPT_NAME in front of it.
STATIC_URL = "static/"
# Where `collectstatic` writes. The Docker image (#58) collects into
# /opt/derbynet/static, and its nginx serves `/static/` from there, since
# Django serves static files only with DEBUG on. Unset, collectstatic refuses.
STATIC_ROOT = os.environ.get("DERBYNET_STATIC_ROOT") or None
if STATIC_ROOT:
    STORAGES = {
        "default": {
            "BACKEND": "django.core.files.storage.FileSystemStorage",
        },
        "staticfiles": {
            "BACKEND": "derbynet.staticfiles.VersionedStaticFilesStorage",
        },
    }

# The guides under /docs/, as `manage.py build_docs` renders them from docs/
# (#61). The Docker image renders them at build time into /opt/derbynet/docs.
DOCS_ROOT = Path(os.environ.get("DERBYNET_DOCS_ROOT") or BASE_DIR / "var" / "docs")

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


def _env_millions(name, default, unit="MB"):
    value = os.environ.get(name) or str(default)
    try:
        millions = int(value)
    except ValueError:
        millions = 0
    if millions <= 0:
        raise ImproperlyConfigured(
            f"{name} must be a whole number of {unit}, not {value!r}"
        )
    return millions * 1_000_000


# Uploads (#35). Django streams a file larger than FILE_UPLOAD_MAX_MEMORY_SIZE
# to a temporary file, so these caps bound an upload, not memory. nginx is the
# outer limit. The photo stand posts MAX_FILE_SIZE=30000000, and phone photos
# run 4 to 12 MB. A replay clip is at most 12 s by default (D159), and its
# upload records the first showing at up to the ring's bitrate, 12.4 Mbps at
# 1920x1080 and 60 fps (#665): 24 s at half speed is up to 37 MB. A slower
# showing records at a lower bitrate, to fit this limit (D159).
PHOTO_UPLOAD_MAX_BYTES = _env_millions("DERBYNET_PHOTO_UPLOAD_MAX_MB", 30)
VIDEO_UPLOAD_MAX_BYTES = _env_millions("DERBYNET_VIDEO_UPLOAD_MAX_MB", 100)
# The largest photo that is decoded, by its header, so a small file of huge
# dimensions can't take the server's memory. 50 MP holds the 48 and 50 MP
# phone cameras (8064x6048, 8160x6120).
PHOTO_MAX_PIXELS = _env_millions("DERBYNET_PHOTO_MAX_MEGAPIXELS", 50, "megapixels")


def _nginx_size(name, default):
    """An nginx size, as bytes, so the image's nginx and Django share one
    value."""
    value = os.environ.get(name, "").strip() or default
    size = nginx_bytes(value)
    if not size:
        raise ImproperlyConfigured(
            f"{name} must be a size such as 16M, 512k or 1G, not {value!r}"
        )
    return size


# MAX_UPLOAD_SIZE is the Docker image's nginx client_max_body_size (#58) and
# Django's cap on the form fields of one request. Its default, 100M, holds
# the largest upload, a replay clip (DERBYNET_VIDEO_UPLOAD_MAX_MB); the image's
# entrypoint passes the same value to nginx.
DATA_UPLOAD_MAX_MEMORY_SIZE = _nginx_size("MAX_UPLOAD_SIZE", "100M")

# In the image (its marker, manage.py's IMAGE_MARKER), the upload health
# check reads nginx's client_max_body_size from the nginx.conf the entrypoint
# renders at each start (#48).
DOCKER_IMAGE_MARKER = Path("/opt/derbynet/docker-image")
NGINX_CONF = Path("/etc/nginx/nginx.conf")

# PHP's DERBYNET_FACEDETECT autocrop hook: an executable that takes an image
# path and prints `x y width height`. Unset, OpenCV finds the face.
FACE_DETECT_COMMAND = os.environ.get("DERBYNET_FACEDETECT", "")

# The livestream (#736): the media service's WHEP address, which only this
# server reaches, such as http://media:8889 in the compose files; empty, the
# replay page offers no livestream. The host and the RTMP port make the
# address the settings page shows for the camera's app: DERBYNET_RTMP_HOST,
# a name that resolves to the server, or else the first DERBYNET_ADDRESS,
# the address the README's compose file gives Caddy.
LIVESTREAM_MEDIA_URL = os.environ.get("DERBYNET_MEDIA_URL", "").strip().rstrip("/")
# The secret the media service sends with its auth questions; with none,
# no question is answered, and the replay page offers no livestream.
LIVESTREAM_MEDIA_SECRET = os.environ.get("DERBYNET_MEDIA_SECRET", "").strip()
LIVESTREAM_ADDRESS = os.environ.get("DERBYNET_RTMP_HOST", "").strip() or next(
    iter(_env_list("DERBYNET_ADDRESS", "")), ""
)
LIVESTREAM_RTMP_PORT = os.environ.get("DERBYNET_RTMP_PORT", "").strip() or "1935"


def _published_port(value, default):
    """The one host port a compose file's `ports` value names: the last part
    of `8443`, `127.0.0.1:8443` or `[::1]:8443`. A value that names none is
    `default`: an empty one, 0, or a range, of which Docker binds another port
    at each start. A range from a port to itself, `8443-8443`, is that port
    (tests/compose_ports holds what Compose takes)."""
    last = value.rpartition(":")[2].strip()
    port = re.fullmatch(r"\+?0*([1-9][0-9]{0,4})(-\+?0*\1)?", last)
    return int(port[1]) if port and int(port[1]) <= 65535 else default


# The port Caddy publishes HTTPS on, which the compose file hands on, for the
# links to https of the timer, replay and Remote Camera pages (#873,
# `https_link()` in ui/static/ui/https-link.js).
HTTPS_PORT = _published_port(os.environ.get("DERBYNET_HTTPS_PORT", ""), 443)
