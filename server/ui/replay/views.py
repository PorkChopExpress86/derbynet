"""The replay page and the remote replay camera (#53).

- `/replay/` is `replay.php`: the camera setup, then a kiosk page in a
  full-window frame that the page replays each heat over. Its script,
  `ui/replay.js`, polls `replay.message` and plays the clips; the clip
  window is D159's (`replay.js` `on_replay()`).
- `/replay/camera/` is `camera.php`: a phone's camera as the remote camera
  the replay page can choose.

Both need CONTROL_RACE, the replay login (D5, D9, D16), as their registry
entries say; PHP's pages are anonymous. `replay.php` and `camera.php` answer
with a 301 to them, query string kept (D20, `ui.redirects`).

- `/livestream/whep` and its sessions are a camera's RTMP livestream for
  the replay page (#736): each forwards to the media service through
  `racing.services.livestream`, under the replay login too, as the Remote
  Camera's `message.send` is.
- `/livestream/auth` answers the media service's question about a publish
  or a read; no login, since the media service has none, and it says only
  whether the path is the key's.
"""

import json

from django.http import HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import (
    require_http_methods,
    require_POST,
    require_safe,
)

from accounts.permissions import Perm, allows
from core.models import RaceSettings
from racing.services import livestream, replay
from ui.responses import active_event


def _config(request, page_settings) -> tuple[RaceSettings, dict]:
    settings = RaceSettings.objects.get(event=active_event(request))
    config = {
        **page_settings(settings),
        "action": reverse("action-php"),
        "debug": "debug" in request.GET,
    }
    return settings, config


def _livestream_config(request, settings: RaceSettings) -> dict:
    """What the replay page needs for the livestream, which is never the
    key (#736), and how late its frames arrive (#744)."""
    return {
        "livestream": livestream.available(settings),
        "livestream_delay_ms": settings.replay_livestream_delay_ms,
        "livestream_url": reverse("livestream-whep"),
        "csrf_token": get_token(request),
    }


def kiosk_url(request) -> str:
    """The frame's default URL: the kiosk page on this server, with no
    scheme, so an https page frames an https kiosk (replay.php:14-28). An
    `address` query value is appended as given, as replay.php:24-26 does;
    the template escapes it for the attribute, as PHP's htmlspecialchars()
    does."""
    url = f"//{request.get_host()}{reverse('kiosk-php')}"
    if "address" in request.GET:
        url += "?address=" + request.GET["address"]
    return url


def _seconds(ms: int) -> str:
    return f"{ms / 1000:g} s"


def _settings_rows(settings: RaceSettings) -> list[tuple[str, str, str]]:
    """The replay settings the setup screen shows, by their settings key."""
    return [
        ("replay-rate", "Playback speed", f"{settings.replay_rate}%"),
        ("replay-num-showings", "Showings", str(settings.replay_num_showings)),
        (
            "replay-pre-roll",
            "Before the gate opens",
            _seconds(settings.replay_pre_roll_ms),
        ),
        (
            "replay-skipback",
            "Before the finish, with no start",
            _seconds(settings.replay_skipback_ms),
        ),
        (
            "replay-post-roll",
            "After the last finisher",
            _seconds(settings.replay_post_roll_ms),
        ),
        ("replay-max-clip", "Longest clip", _seconds(settings.replay_max_clip_ms)),
    ]


@require_safe
def page(request):
    settings, config = _config(request, replay.replay_page_settings)
    config.update(_livestream_config(request, settings))
    return render(
        request,
        "ui/replay/page.html",
        {
            "config": config,
            "kiosk_url": kiosk_url(request),
            "settings_rows": _settings_rows(settings),
            "settings_url": reverse("settings") + "#replay",
            "page_title": "Replay",
        },
    )


@require_safe
def camera(request):
    _, config = _config(request, replay.page_settings)
    return render(
        request,
        "ui/replay/camera.html",
        {"config": config, "page_title": "Replay Camera"},
    )


def _refused(error: str, status: int) -> JsonResponse:
    return JsonResponse({"status": "error", "error": error}, status=status)


@require_POST
def whep(request):
    """The replay page's WHEP offer for the livestream: the media service's
    answer, with the session's Location on this server."""
    if not allows(request, Perm.CONTROL_RACE):
        return _refused("The replay login is needed.", 403)
    settings = RaceSettings.objects.get(event=active_event(request))
    try:
        answer = livestream.offer(settings, request.body)
    except livestream.Unavailable as refused:
        return _refused(refused.error, refused.status)
    response = HttpResponse(
        answer.body, status=answer.status, content_type=answer.content_type
    )
    if answer.session:
        response["Location"] = reverse("livestream-session", args=[answer.session])
    return response


@require_http_methods(["DELETE"])
def whep_session(request, session: str):
    """Ends a session `whep()` gave the page."""
    if not allows(request, Perm.CONTROL_RACE):
        return _refused("The replay login is needed.", 403)
    try:
        status = livestream.close(session)
    except livestream.Unavailable as refused:
        return _refused(refused.error, refused.status)
    return HttpResponse(status=status)


@csrf_exempt
@require_POST
def livestream_auth(request):
    """The media service's `authMethod: http` question (#736): 200 allows
    the publish or read, 401 refuses it. Only the media service, which
    sends the secret, gets an answer; any other caller gets 403."""
    if not livestream.from_media(request.headers.get("Authorization", "")):
        return HttpResponse(status=403)
    try:
        asked = json.loads(request.body)
        action, protocol = str(asked["action"]), str(asked["protocol"])
        path = str(asked["path"])
    except ValueError, KeyError, TypeError:
        return HttpResponse(status=400)
    allowed = livestream.allows(livestream.active_key(), action, protocol, path)
    return HttpResponse(status=200 if allowed else 401)
