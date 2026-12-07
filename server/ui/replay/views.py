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
"""

from django.conf import settings as django_settings
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.http import require_safe

from core.models import RaceSettings
from racing.services import replay
from ui.responses import active_event


def _config(request) -> tuple[RaceSettings, dict]:
    settings = RaceSettings.objects.get(event=active_event(request))
    config = {
        **replay.page_settings(settings),
        "action": reverse("action-php"),
        "debug": "debug" in request.GET,
        # An upload records under this (replay.js `upload_bitrate()`, D159).
        "upload_max_bytes": django_settings.VIDEO_UPLOAD_MAX_BYTES,
    }
    return settings, config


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
    settings, config = _config(request)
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
    _, config = _config(request)
    return render(
        request,
        "ui/replay/camera.html",
        {"config": config, "page_title": "Replay Camera"},
    )
