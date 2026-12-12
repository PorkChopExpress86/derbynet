"""The settings page's livestream key (#736): the stream key a camera's
RTMP livestream publishes under, the address to type into the camera's
app, and the button that makes a new key."""

import re
import runpy

import pytest

import derbynet.settings
from core.models import RaceSettings
from ui.tests.test_settings_page import html, save

pytestmark = pytest.mark.django_db


@pytest.fixture
def coordinator(login):
    return login("RaceCoordinator")


LIVESTREAM = "replay-livestream-key"
KEY = "gate-cam-k3y-0001"


def test_a_livestream_key_saves_and_the_page_shows_the_cameras_address(
    coordinator, event, settings
):
    """#736: the settings page shows the address to type into the camera's
    app, `rtmp://<DERBYNET_ADDRESS>:1935/live/<key>`."""
    settings.LIVESTREAM_ADDRESS = "192.0.2.10"
    response = save(coordinator, LIVESTREAM, "  Gate_cam-1_finish ")

    assert "data-saved" in html(response), html(response)
    assert RaceSettings.for_event(event).replay_livestream_key == "Gate_cam-1_finish"
    shown = re.search(r"data-publish-url>([^<]*)<", html(response))[1]
    assert shown == "rtmp://192.0.2.10:1935/live/Gate_cam-1_finish"
    page = coordinator.get("/settings/")
    assert re.search(r"data-publish-url>([^<]*)<", html(page))[1] == shown


@pytest.mark.parametrize(
    "typed",
    ["gate cam k3y 0001", "live/cam-k3y-0001", "cam?x=1;k3y=0001", "é" * 16, "a" * 65]
    + ["a" * 15, "k3y"],
)
def test_a_key_that_is_no_path_segment_is_refused_and_stays_to_be_corrected(
    coordinator, event, typed
):
    RaceSettings.objects.filter(event=event).update(replay_livestream_key=KEY)
    response = save(coordinator, LIVESTREAM, typed)

    assert "data-saved" not in html(response)
    assert "16 to 64 letters, digits, - and _" in html(response)
    assert RaceSettings.for_event(event).replay_livestream_key == KEY
    assert f'value="{typed}"' in html(response).replace("&#x27;", "'")


@pytest.mark.parametrize("length", [16, 64])
def test_a_key_of_16_to_64_characters_is_taken(coordinator, event, length):
    """A typed key is at least 16 characters, since anyone who knows it may
    publish in the camera's place."""
    save(coordinator, LIVESTREAM, "a" * length)
    assert RaceSettings.for_event(event).replay_livestream_key == "a" * length


def test_an_empty_key_turns_the_livestream_off(coordinator, event):
    """Scope: empty, the default, turns the livestream off."""
    RaceSettings.objects.filter(event=event).update(replay_livestream_key=KEY)
    response = save(coordinator, LIVESTREAM, "  ")

    assert RaceSettings.for_event(event).replay_livestream_key == ""
    assert "data-publish-url" not in html(response)
    assert "The livestream is off." in html(response)


def test_the_new_key_button_makes_a_random_key(coordinator, event, settings):
    """Scope: a button that makes a new random key, whatever the box holds."""
    settings.LIVESTREAM_ADDRESS = "192.0.2.10"
    RaceSettings.objects.filter(event=event).update(replay_livestream_key=KEY)
    first = coordinator.post(
        "/settings/save/",
        {"key": LIVESTREAM, "new-key": "1", "value": "typed"},
        HTTP_HX_REQUEST="true",
    )
    key = RaceSettings.for_event(event).replay_livestream_key
    assert re.fullmatch(r"[a-km-np-z2-9]{20}", key), key
    assert f"rtmp://192.0.2.10:1935/live/{key}" in html(first)

    coordinator.post(
        "/settings/save/", {"key": LIVESTREAM, "new-key": "1"}, HTTP_HX_REQUEST="true"
    )
    assert RaceSettings.for_event(event).replay_livestream_key not in (KEY, key)


def test_the_new_key_button_posts_new_key_and_enter_saves_the_typed_one(coordinator):
    """The button is no submit button, so Enter in the box submits the
    typed key, not a new one; its own post names the field and new-key."""
    body = html(coordinator.get("/settings/"))
    start = body.index('id="field-replay-livestream-key"')
    field = body[start : body.index("</form>", start)]
    button = re.search(r'<button[^>]*data-action="new-livestream-key"[^>]*>', field)[0]
    assert 'type="button"' in button
    assert 'hx-vals=\'{"key": "replay-livestream-key", "new-key": "1"}\'' in button
    assert 'type="submit"' not in field


@pytest.mark.parametrize("media_url", ["", "http://media:8889"])
@pytest.mark.parametrize("media_secret", ["", "s3cr3t"])
def test_with_no_media_service_the_page_says_the_livestream_needs_one(
    coordinator, settings, media_url, media_secret
):
    """With no media service, or no secret to answer it with, the page
    says the livestream needs one."""
    settings.LIVESTREAM_MEDIA_URL = media_url
    settings.LIVESTREAM_MEDIA_SECRET = media_secret
    body = html(coordinator.get("/settings/"))
    assert ("data-no-media-service" in body) is not (media_url and media_secret)


def test_with_no_address_the_page_says_where_it_goes(coordinator, event, settings):
    settings.LIVESTREAM_ADDRESS = ""
    response = save(coordinator, LIVESTREAM, KEY)
    assert f"rtmp://&lt;this computer&#x27;s address&gt;:1935/live/{KEY}" in html(
        response
    )


def test_the_rtmp_port_is_the_published_one(coordinator, event, settings):
    settings.LIVESTREAM_ADDRESS = "192.0.2.10"
    settings.LIVESTREAM_RTMP_PORT = "1936"
    response = save(coordinator, LIVESTREAM, KEY)
    assert f"rtmp://192.0.2.10:1936/live/{KEY}" in html(response)


@pytest.mark.parametrize(
    ("env", "shown"),
    [
        (
            {
                "DERBYNET_RTMP_HOST": " rtmp.example.com ",
                "DERBYNET_ADDRESS": "192.0.2.10",
            },
            f"rtmp://rtmp.example.com:1935/live/{KEY}",
        ),
        (
            {"DERBYNET_RTMP_HOST": "", "DERBYNET_ADDRESS": "192.0.2.10,192.0.2.11"},
            f"rtmp://192.0.2.10:1935/live/{KEY}",
        ),
    ],
    ids=["rtmp-host", "address"],
)
def test_the_address_names_the_rtmp_host_when_set_and_else_the_first_address(
    coordinator, settings, monkeypatch, tmp_path, env, shown
):
    """#736, the owner's request: the camera's app streams to
    `DERBYNET_RTMP_HOST`, a name that resolves to the server, when the
    compose file's .env sets it, and to the first `DERBYNET_ADDRESS`
    otherwise; the port stays 1935. settings.py reads the environment."""
    monkeypatch.delenv("DERBYNET_RTMP_PORT", raising=False)
    monkeypatch.setenv("DERBYNET_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DERBYNET_CONFIG_DIR", str(tmp_path / "config"))
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    loaded = runpy.run_path(derbynet.settings.__file__)
    settings.LIVESTREAM_ADDRESS = loaded["LIVESTREAM_ADDRESS"]
    settings.LIVESTREAM_RTMP_PORT = loaded["LIVESTREAM_RTMP_PORT"]

    response = save(coordinator, LIVESTREAM, KEY)

    assert re.search(r"data-publish-url>([^<]*)<", html(response))[1] == shown


def test_new_key_posted_with_another_field_saves_that_field_alone(coordinator, event):
    """Only the livestream key's field makes a new key; another field's post
    that carries `new-key` saves its own value."""
    RaceSettings.objects.filter(event=event).update(replay_livestream_key=KEY)
    response = coordinator.post(
        "/settings/save/",
        {"key": "replay-rate", "value": "25", "new-key": "1"},
        HTTP_HX_REQUEST="true",
    )
    assert "data-saved" in html(response)
    row = RaceSettings.for_event(event)
    assert row.replay_rate == 25
    assert row.replay_livestream_key == KEY


def test_a_refused_number_comes_back_with_its_stored_value(coordinator, event):
    """Where a refused key comes back as typed, to be corrected
    (test_a_key_that_is_no_path_segment_is_refused_and_stays_to_be_corrected),
    a refused number comes back with the value stored."""
    RaceSettings.objects.filter(event=event).update(replay_num_showings=2)
    response = save(coordinator, "replay-num-showings", "9")

    assert "data-saved" not in html(response)
    assert 'value="2"' in html(response)
    assert 'value="9"' not in html(response)


@pytest.mark.parametrize("new_key", [{}, {"new-key": "1"}], ids=["save", "new-key"])
def test_a_post_naming_no_field_is_refused(coordinator, new_key):
    """The save view looks the field up before it reads `new-key`; a key
    that names no field is a 400 either way."""
    response = coordinator.post(
        "/settings/save/",
        {"key": "no-such-field", "value": "x", **new_key},
        HTTP_HX_REQUEST="true",
    )
    assert response.status_code == 400
