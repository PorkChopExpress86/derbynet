"""A camera's RTMP livestream through the server's media service (#736):
the media service's auth question, the replay page's WHEP offer and its
session's DELETE, forwarded to a stand-in media service, and what the
replay page is given."""

import base64
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from django.core import signing
from django.test import Client

from core.models import RaceSettings
from racing.services import livestream
from ui.tests.test_replay_pages import config

pytestmark = pytest.mark.django_db

KEY = "gate-cam-k3y-0001"
NEW_KEY = "gate-cam-k3y-0002"
SECRET = "media-s3cr3t"
SESSION = "0f8e5a52-6c1e-4f3a-9d0b-2b7f3c9a1e44"
OFFER = b"v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\ns=-\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n"
ANSWER = b"v=0\r\no=- 3 4 IN IP4 127.0.0.1\r\ns=-\r\n"


class Media:
    """A stand-in for the media service's WHEP endpoint: it records each
    request and answers `status`, with mediamtx's root-absolute Location."""

    def __init__(self):
        self.requests: list[tuple[str, str, bytes, str]] = []
        self.status = 201
        self.delete_status = 200
        media = self

        class Handler(BaseHTTPRequestHandler):
            def _record(self):
                length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(length)
                media.requests.append(
                    (self.command, self.path, body, self.headers["Content-Type"])
                )

            def do_POST(self):
                self._record()
                if media.status == 201:
                    self.send_response(201)
                    self.send_header("Content-Type", "application/sdp")
                    self.send_header("Location", f"{self.path}/{SESSION}")
                    self.send_header("Content-Length", str(len(ANSWER)))
                    self.end_headers()
                    self.wfile.write(ANSWER)
                    return
                body = b'{"status":"error","error":"no stream is available"}'
                self.send_response(media.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_DELETE(self):
                self._record()
                self.send_response(media.delete_status)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(autouse=True)
def secret(settings):
    settings.LIVESTREAM_MEDIA_SECRET = SECRET


@pytest.fixture
def media(settings):
    found = Media()
    settings.LIVESTREAM_MEDIA_URL = found.url
    yield found
    found.close()


@pytest.fixture
def keyed(event):
    RaceSettings.objects.filter(event=event).update(replay_livestream_key=KEY)
    return event


def basic(user, password):
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def ask(client, action, path, protocol=None, authorization=None):
    """The media service's question, as mediamtx asks it, with its secret:
    publish over RTMP, read over WebRTC, unless `protocol` says otherwise."""
    protocol = protocol or {"read": "webrtc"}.get(action, "rtmp")
    if authorization is None:
        authorization = basic("media", SECRET)
    return client.post(
        "/livestream/auth",
        json.dumps({"user": "", "action": action, "path": path, "protocol": protocol}),
        content_type="application/json",
        HTTP_AUTHORIZATION=authorization,
    )


def offer(client, body=OFFER):
    return client.post(
        "/livestream/whep", body, content_type="application/sdp", HTTP_X_CSRFTOKEN="x"
    )


@pytest.mark.parametrize(
    ("action", "path", "status"),
    [
        ("publish", f"live/{KEY}", 200),
        ("read", f"live/{KEY}", 200),
        ("publish", "live/wrong", 401),
        ("read", "live/wrong", 401),
        ("publish", f"live/{KEY}/x", 401),
        ("publish", KEY, 401),
        ("playback", f"live/{KEY}", 401),
        ("api", f"live/{KEY}", 401),
    ],
)
def test_the_media_service_may_publish_and_read_only_the_keys_path(
    keyed, action, path, status
):
    """Scope: only the path the stream key names takes a publish, and the
    replay page's read goes to that path too."""
    assert ask(Client(), action, path).status_code == status


def test_with_no_key_every_path_is_refused(event):
    """An empty key, the default, turns the livestream off: `live/` is no
    key's path."""
    assert RaceSettings.objects.get(event=event).replay_livestream_key == ""
    for path in ("live/", "live", ""):
        assert ask(Client(), "publish", path).status_code == 401


@pytest.mark.parametrize(
    ("action", "protocol"),
    [("read", "rtmp"), ("read", "rtsp"), ("read", "hls"), ("publish", "webrtc")],
)
def test_the_stream_is_read_only_over_webrtc_and_published_only_over_rtmp(
    keyed, action, protocol
):
    """Anyone who knows the key may not play the stream over RTMP, nor
    publish it over WebRTC: the replay page reads over WebRTC, and the
    camera's app publishes RTMP."""
    assert ask(Client(), action, f"live/{KEY}", protocol).status_code == 401


def test_a_new_key_takes_effect_at_the_next_publish(keyed):
    """Scope: no restart; the next question reads the setting."""
    assert ask(Client(), "publish", f"live/{KEY}").status_code == 200
    RaceSettings.objects.filter(event=keyed).update(replay_livestream_key=NEW_KEY)
    assert ask(Client(), "publish", f"live/{KEY}").status_code == 401
    assert ask(Client(), "publish", f"live/{NEW_KEY}").status_code == 200


@pytest.mark.parametrize(
    "authorization",
    [
        "",
        basic("media", "wrong"),
        basic("other", SECRET),
        basic("media", SECRET + "x"),
        basic("media", SECRET).replace("Basic", "Bearer"),
        "Basic not-base64!",
        "Basic " + base64.b64encode(b"\xff\xfe").decode(),
    ],
    ids=["none", "wrong", "user", "longer", "bearer", "garbled", "not-utf8"],
)
def test_a_caller_without_the_media_services_secret_gets_no_answer(
    keyed, authorization
):
    """Only the media service, which sends `DERBYNET_MEDIA_SECRET`, learns
    whether a key is right: any other caller, such as a browser on the
    race's network guessing keys, gets 403 for the right key too."""
    response = ask(Client(), "publish", f"live/{KEY}", authorization=authorization)
    assert response.status_code == 403


def test_with_no_secret_set_no_caller_gets_an_answer(keyed, settings):
    """An install whose .env sets no secret has no livestream: the media
    service's empty secret is refused too."""
    settings.LIVESTREAM_MEDIA_SECRET = ""
    assert ask(Client(), "publish", f"live/{KEY}").status_code == 403
    response = ask(Client(), "publish", f"live/{KEY}", authorization=basic("media", ""))
    assert response.status_code == 403


@pytest.mark.parametrize(
    "body",
    [
        b"",
        b"not json",
        b"[]",
        b'{"action": "publish", "protocol": "rtmp"}',
        b'{"path": "live/k3y", "protocol": "rtmp"}',
        b'{"action": "publish", "path": "live/k3y"}',
    ],
)
def test_a_question_that_is_not_the_media_services_is_refused(keyed, body):
    response = Client().post(
        "/livestream/auth",
        body,
        content_type="application/json",
        HTTP_AUTHORIZATION=basic("media", SECRET),
    )
    assert response.status_code == 400


def test_with_no_event_open_the_media_service_is_refused(keyed):
    """A new install with no event has no key."""
    from core.models import SiteState

    SiteState.objects.filter(pk=1).delete()
    assert ask(Client(), "publish", f"live/{KEY}").status_code == 401


def test_the_offer_goes_to_the_keys_path_and_the_answer_comes_back(
    login, keyed, media, caplog
):
    """Scope: Django forwards the page's SDP offer to the media service's
    WHEP endpoint for `live/<key>`, adding the key, and the page never holds
    it: the Location names a session on this server."""
    with caplog.at_level("WARNING", logger="racing.services.livestream"):
        response = offer(login("RaceCoordinator"))

    assert response.status_code == 201
    assert caplog.records == []
    assert response.content == ANSWER
    assert response["Content-Type"] == "application/sdp"
    [(method, path, body, content_type)] = media.requests
    assert method == "POST"
    assert path == f"/live/{KEY}/whep"
    assert body == OFFER
    assert content_type == "application/sdp"
    location = response["Location"]
    assert location.startswith("/livestream/whep/")
    assert signing.loads(
        location.removeprefix("/livestream/whep/"), salt="derbynet.livestream.session"
    ) == {"key": KEY, "id": SESSION}


def test_the_page_offers_with_the_csrf_token_it_was_given(keyed, media):
    """replay.js sends the config's token as X-CSRFToken (livestream.js);
    a POST with none is refused before anything is forwarded."""
    client = Client(enforce_csrf_checks=True)
    from ui.tests.conftest import PASSWORDS

    page = client.get("/login/")
    token = page.cookies["csrftoken"].value
    client.post(
        "/login/",
        {"name": "RaceCoordinator", "password": PASSWORDS["RaceCoordinator"]},
        HTTP_X_CSRFTOKEN=token,
    )
    given = config(client.get("/replay/"))["csrf_token"]

    unsigned = client.post("/livestream/whep", OFFER, content_type="application/sdp")
    assert unsigned.status_code == 403
    assert media.requests == []
    signed = client.post(
        "/livestream/whep",
        OFFER,
        content_type="application/sdp",
        HTTP_X_CSRFTOKEN=given,
    )
    assert signed.status_code == 201


def test_the_replay_page_never_holds_the_key(login, keyed, media):
    page = login("RaceCoordinator").get("/replay/")
    assert page.status_code == 200
    assert config(page)["livestream"] is True
    assert KEY not in page.content.decode()


def test_with_no_camera_publishing_the_offer_answers_204(login, keyed, media):
    """mediamtx answers 404 while no stream is on the path, as the poll test
    of test_replay_livestream.py meets it; the page gets 204, asks again,
    and its browser logs no failed load."""
    media.status = 404
    response = offer(login("RaceCoordinator"))
    assert response.status_code == 204
    assert response.content == b""
    assert response["Content-Type"] == "text/plain"
    assert "Location" not in response
    assert len(media.requests) == 1


def test_a_read_the_server_refused_answers_204_and_is_logged(
    login, keyed, media, caplog
):
    """mediamtx answers 401 when the server refused its read, as when the
    key changed while the offer was out (PR 737's CI, Postgres): the page
    gets 204 and asks again with the key of then, and the server logs the
    refusal, which a secret that differs between the two would also give."""
    media.status = 401
    with caplog.at_level("WARNING", logger="racing.services.livestream"):
        response = offer(login("RaceCoordinator"))
    assert response.status_code == 204
    assert "Location" not in response
    [record] = caplog.records
    assert f"live/{KEY}" in record.getMessage()
    assert "DERBYNET_MEDIA_SECRET" in record.getMessage()


@pytest.mark.parametrize("status", [400, 500])
def test_another_refusal_of_the_media_service_comes_back_as_it_is(
    login, keyed, media, status
):
    media.status = status
    response = offer(login("RaceCoordinator"))
    assert response.status_code == status
    assert response.json()["error"] == "no stream is available"
    assert "Location" not in response


@pytest.mark.parametrize("role", ["anonymous", "Photo", "RaceCrew"])
def test_the_offer_and_the_delete_need_the_replay_login(login, keyed, media, role):
    """The constraint: the Remote Camera's `message.send` needs
    CONTROL_RACE, and so do these; nothing reaches the media service."""
    client = login(role)
    assert offer(client).status_code == 403
    session = signing.dumps(
        {"key": KEY, "id": SESSION}, salt="derbynet.livestream.session"
    )
    assert client.delete(f"/livestream/whep/{session}").status_code == 403
    assert media.requests == []


@pytest.mark.parametrize("ended", [200, 404])
def test_the_delete_ends_the_session_the_offer_gave(login, keyed, media, ended):
    """A session the media service already ended, as when the camera
    stopped, answers 404 there and 204 here: it is gone, as asked."""
    media.delete_status = ended
    client = login("RaceCoordinator")
    location = offer(client)["Location"]

    assert client.delete(location).status_code == 204
    method, path, body, _ = media.requests[1]
    assert method == "DELETE"
    assert path == f"/live/{KEY}/whep/{SESSION}"
    assert body == b""


@pytest.mark.parametrize(
    "session",
    [
        SESSION,
        f"live/{KEY}/whep/{SESSION}",
        "..%2F..%2Fv3%2Fconfig",
        signing.dumps({"key": KEY, "id": SESSION}, salt="another salt"),
    ],
)
def test_a_session_this_server_did_not_give_is_not_forwarded(
    login, keyed, media, session
):
    """The constraint: no path from the page reaches the media service's
    URL; only a session the offer signed is forwarded."""
    response = login("RaceCoordinator").delete(f"/livestream/whep/{session}")
    assert response.status_code == 404
    assert media.requests == []


def test_a_signed_session_whose_text_changed_is_not_forwarded(login, keyed, media):
    client = login("RaceCoordinator")
    location = offer(client)["Location"]
    token = location.removeprefix("/livestream/whep/")
    changed = token[:-1] + ("A" if token[-1] != "A" else "B")

    assert client.delete(f"/livestream/whep/{changed}").status_code == 404
    assert len(media.requests) == 1


@pytest.mark.parametrize("key", ["", KEY])
@pytest.mark.parametrize("media_url", [False, True])
@pytest.mark.parametrize("media_secret", [False, True])
def test_with_no_key_or_no_media_service_there_is_no_livestream(
    login, event, settings, media, key, media_url, media_secret
):
    """Scope: an empty key turns the livestream off, and a server with no
    media service, or no secret to answer it with, offers none; nothing is
    forwarded then."""
    RaceSettings.objects.filter(event=event).update(replay_livestream_key=key)
    if not media_url:
        settings.LIVESTREAM_MEDIA_URL = ""
    if not media_secret:
        settings.LIVESTREAM_MEDIA_SECRET = ""
    client = login("RaceCoordinator")

    on = bool(key) and media_url and media_secret
    assert config(client.get("/replay/"))["livestream"] is on
    if not on:
        assert offer(client).status_code == 404
        assert media.requests == []


def test_a_media_service_that_does_not_answer_is_a_502(login, keyed, settings):
    media = Media()
    settings.LIVESTREAM_MEDIA_URL = media.url
    media.close()
    response = offer(login("RaceCoordinator"))
    assert response.status_code == 502
    assert response.json()["status"] == "error"


def test_an_offer_over_the_limit_is_refused_unsent(login, keyed, media):
    client = login("RaceCoordinator")
    at_limit = OFFER + b"a" * (livestream.MAX_OFFER_BYTES - len(OFFER))
    assert offer(client, at_limit).status_code == 201
    assert offer(client, at_limit + b"a").status_code == 413
    assert len(media.requests) == 1


def test_a_new_key_is_twenty_letters_an_operator_can_type():
    keys = {livestream.new_key() for _ in range(50)}
    assert len(keys) == 50
    for key in keys:
        assert re.fullmatch(r"[a-km-np-z2-9]{20}", key), key
        assert livestream.key_text(key) == key


def test_another_answer_to_the_delete_comes_back_as_it_is(login, keyed, media):
    """Only a session ended or gone answers 204 (the test above); a failure
    of the media service's DELETE reaches the page as it is."""
    media.delete_status = 500
    client = login("RaceCoordinator")
    location = offer(client)["Location"]
    assert client.delete(location).status_code == 500


def test_with_no_media_service_a_signed_session_is_not_forwarded(
    login, keyed, media, settings
):
    client = login("RaceCoordinator")
    location = offer(client)["Location"]
    settings.LIVESTREAM_MEDIA_URL = ""

    assert client.delete(location).status_code == 404
    assert len(media.requests) == 1
