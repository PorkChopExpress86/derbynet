"""A camera's RTMP livestream through the server's media service (#736).

The camera's app publishes RTMP to the media service (mediamtx, in the
compose files) on `live/<key>`, the path the `replay_livestream_key`
setting names. The media service asks `allows()`, through the
`/livestream/auth` view, about each publish and each read, so a new key
takes effect at the next publish. The view answers only a caller that
sends `DERBYNET_MEDIA_SECRET`, as the media service does (`from_media()`).
The replay page plays the stream over WebRTC: its WHEP offer goes to
`/livestream/whep`, which `offer()` forwards to the media service for
`live/<key>`, adding the key, so the page never holds it. The answer's
session comes back signed, and `close()` forwards a DELETE only for a
session this server signed.
"""

import base64
import binascii
import hmac
import logging
import re
import secrets
import urllib.error
import urllib.request
from dataclasses import dataclass

from django.conf import settings as django_settings
from django.core import signing

from core.models import RaceSettings, SiteState

logger = logging.getLogger(__name__)

# What a typed key may hold: it is a path segment of the RTMP URL, and
# anyone who knows it may publish in the camera's place.
KEY_MIN = 16
KEY_MAX = 64
KEY_PATTERN = re.compile(rf"[A-Za-z0-9_-]{{{KEY_MIN},{KEY_MAX}}}")
# A new key's letters: lowercase and digits with no 0, 1, l or o, since an
# operator may type it into a phone's app; 20 of them are 100 bits.
KEY_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"
KEY_LENGTH = 20
# The action the livestream allows each protocol: the camera's app
# publishes RTMP, and the replay page reads over WebRTC, so no one plays
# the stream over RTMP.
ALLOWED = {("publish", "rtmp"), ("read", "webrtc")}
# The user name the media service sends its secret under, with HTTP Basic
# authentication in its auth address.
MEDIA_USER = "media"
# The largest SDP offer forwarded. Chromium's recvonly offer is about 5 KB.
MAX_OFFER_BYTES = 64 * 1024
# How long a forward waits for the media service.
MEDIA_TIMEOUT_S = 10
# How long a signed session stays good for its DELETE.
SESSION_MAX_AGE_S = 24 * 3600
_SESSION_SALT = "derbynet.livestream.session"
# mediamtx names a WHEP session by a UUID at the end of its Location.
_SESSION_ID = re.compile(
    r"/whep/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$"
)


class KeyRefused(ValueError):
    """A typed key the setting does not take."""


class Unavailable(Exception):
    """No livestream: no key, no media service, or none answering."""

    def __init__(self, status: int, error: str):
        super().__init__(error)
        self.status = status
        self.error = error


@dataclass(frozen=True)
class Answer:
    """The media service's answer to an offer, as the page gets it."""

    status: int
    content_type: str
    body: bytes
    # The signed session for the page's DELETE, or "" with no session.
    session: str = ""


def new_key() -> str:
    return "".join(secrets.choice(KEY_ALPHABET) for _ in range(KEY_LENGTH))


def key_text(raw: str) -> str:
    """The stored key of the settings page's field: the text without its
    spaces, or "" to turn the livestream off."""
    key = raw.strip()
    if key and not KEY_PATTERN.fullmatch(key):
        raise KeyRefused(
            f"{KEY_MIN} to {KEY_MAX} letters, digits, - and _, or empty to"
            " turn the livestream off."
        )
    return key


def stream_path(key: str) -> str:
    return f"live/{key}"


def allows(key: str, action: str, protocol: str, path: str) -> bool:
    """The media service's question: may a client `action` the path over
    `protocol`?"""
    return bool(key) and (action, protocol) in ALLOWED and path == stream_path(key)


def from_media(authorization: str) -> bool:
    """Whether a request's Authorization header carries the media
    service's secret; with no secret set, no request does."""
    secret = django_settings.LIVESTREAM_MEDIA_SECRET
    scheme, _, encoded = authorization.partition(" ")
    if not secret or scheme.lower() != "basic":
        return False
    try:
        user, _, password = (
            base64.b64decode(encoded, validate=True).decode().partition(":")
        )
    except binascii.Error, UnicodeDecodeError:
        return False
    return user == MEDIA_USER and hmac.compare_digest(password, secret)


def active_key() -> str:
    """The key of the open event, or "" with none open."""
    state = SiteState.objects.select_related("active_event").filter(pk=1).first()
    if state is None:
        return ""
    return RaceSettings.objects.get(event=state.active_event).replay_livestream_key


def address() -> str:
    """The server's name or address as the camera's app reaches it:
    `DERBYNET_RTMP_HOST`, else the first of `DERBYNET_ADDRESS`, or "" with
    neither."""
    return django_settings.LIVESTREAM_ADDRESS


def rtmp_url(host: str, key: str) -> str:
    """The address to type into the camera's app."""
    port = django_settings.LIVESTREAM_RTMP_PORT
    return f"rtmp://{host}:{port}/{stream_path(key)}"


def media_service() -> bool:
    """Whether this server has a media service it can answer: its address
    and the secret it sends."""
    return bool(
        django_settings.LIVESTREAM_MEDIA_URL and django_settings.LIVESTREAM_MEDIA_SECRET
    )


def available(settings: RaceSettings) -> bool:
    """Whether the replay page offers the livestream."""
    return bool(settings.replay_livestream_key) and media_service()


def _media(path: str) -> str:
    return f"{django_settings.LIVESTREAM_MEDIA_URL}/{path}"


def _send(request: urllib.request.Request) -> tuple[int, str, bytes, str]:
    """(status, content type, body, Location) of the media service's reply."""
    try:
        with urllib.request.urlopen(request, timeout=MEDIA_TIMEOUT_S) as reply:
            return (
                reply.status,
                reply.headers.get("Content-Type", "application/octet-stream"),
                reply.read(),
                reply.headers.get("Location", ""),
            )
    except urllib.error.HTTPError as error:
        with error:
            content_type = error.headers.get("Content-Type", "application/octet-stream")
            return error.code, content_type, error.read(), ""
    except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
        raise Unavailable(502, f"The media service did not answer: {error}") from None


def offer(settings: RaceSettings, sdp: bytes) -> Answer:
    """Forwards the page's WHEP offer for the key's stream. With no camera
    publishing now the media service answers 404, and with the read refused
    401, as when the key changed while the offer was out; each comes back
    as 204, and the page asks again with the key of then."""
    key = settings.replay_livestream_key
    if not available(settings):
        raise Unavailable(404, "The livestream is off.")
    if len(sdp) > MAX_OFFER_BYTES:
        raise Unavailable(413, "The offer is too large.")
    request = urllib.request.Request(
        _media(f"{stream_path(key)}/whep"),
        data=sdp,
        method="POST",
        headers={"Content-Type": "application/sdp"},
    )
    status, content_type, body, location = _send(request)
    if status == 401:
        # The server refused the media service's read: the key changed
        # since this offer read it, or the two hold different secrets.
        logger.warning(
            "The media service refused the replay page's read of %s; a key"
            " changed since, or DERBYNET_MEDIA_SECRET differs between the"
            " server and the media service.",
            stream_path(key),
        )
    if status in (401, 404):
        # No stream the page may read now, which is no error for the page:
        # it asks again, and its browser logs no failed load each time.
        return Answer(204, "text/plain", b"")
    found = _SESSION_ID.search(location)
    session = (
        signing.dumps({"key": key, "id": found.group(1)}, salt=_SESSION_SALT)
        if found
        else ""
    )
    return Answer(status, content_type, body, session)


def close(session: str) -> int:
    """Forwards the page's DELETE of a session this server signed; the
    media service's status, 204 for a session it ended or had already
    ended, or 404 for any other session."""
    try:
        signed = signing.loads(session, salt=_SESSION_SALT, max_age=SESSION_MAX_AGE_S)
    except signing.BadSignature:
        return 404
    if not django_settings.LIVESTREAM_MEDIA_URL:
        return 404
    request = urllib.request.Request(
        _media(f"{stream_path(signed['key'])}/whep/{signed['id']}"), method="DELETE"
    )
    status = _send(request)[0]
    # A session the media service already ended, as it does when the
    # camera stops, is gone, as the DELETE asks. Chromium failed the page's
    # DELETE answered 200 with no body as net::ERR_ABORTED, where 204 ends
    # it (test_replay_livestream.py's first test).
    return 204 if status in (200, 404) else status
