"""The probe for the Remote Camera's bitrate, which no suite collects:
pytest takes this file only when it is named. Each arm streams the moving
source of probe_stream_source.py from Chromium's fake camera to the replay
page for WARM_S, measures the replay page's inbound video for MEASURE_S,
and scores CAPTURES decoded frames by luma PSNR against the source. One
JSON line an arm goes to PROBE_LOG.

PROBE_ARMS lists the arms, each `codec:scale`: the camera ranks `codec`
first (empty for the page's own ranking) and scales the page's maxBitrate
by `scale`. PROBE_LINK labels the rows with the link the run's loopback
has. To shape it, run the probe in a container of a known name and shape
its loopback from a sidecar that shares its network namespace:

    docker network create sbw
    tools/dev.sh --network sbw --detach sbw-probe -e PROBE_LINK=2500 \
        -e PROBE_ARMS=:1,:1,:1,:1,:1 uv run pytest -m browser \
        --browser chromium -p no:randomly ui/tests/browser/probe_stream_bitrate.py
    docker run --rm --network container:sbw-probe --cap-add NET_ADMIN -u root \
        --entrypoint sh IMAGE -c 'ip link set lo mtu 1500 &&
        tc qdisc add dev lo root tbf rate 2500kbit burst 16kb latency 100ms'
    docker wait sbw-probe; docker rm sbw-probe; docker network rm sbw

IMAGE is the dev image dev.sh built. The MTU keeps the loopback's 64 KiB
packets from exceeding the bucket."""

import base64
import io
import json
import os
import time
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from core.models import RaceSettings
from ui.tests.browser import probe_stream_source as make_source
from ui.tests.browser.conftest import close_tab
from ui.tests.browser.test_replay import open_replay

SOURCE = Path("var/probe-stream/source.y4m").resolve()
ARMS = os.environ.get("PROBE_ARMS", ":1").split(",")
LINK = os.environ.get("PROBE_LINK", "none")
LOG = Path(os.environ.get("PROBE_LOG", "var/probe-stream/results.jsonl"))
WARM_S, MEASURE_S, CAPTURES = 20, 15, 16


@pytest.fixture(scope="module")
def browser(browser_type, browser_type_launch_args):
    if not SOURCE.exists():
        SOURCE.parent.mkdir(parents=True, exist_ok=True)
        make_source.write(SOURCE)
    args = [
        *browser_type_launch_args.get("args", []),
        f"--use-file-for-fake-video-capture={SOURCE}",
    ]
    browser = browser_type.launch(**{**browser_type_launch_args, "args": args})
    yield browser
    browser.close()


KEEP = """(() => {
  const Original = window.RTCPeerConnection;
  window.__connections = [];
  window.RTCPeerConnection = class extends Original {
    constructor(c) { super(c); window.__connections.push(this); }
  };
})();"""

ARM_SCRIPT = """(() => {
  const CODEC = %s, SCALE = %s;
  const add = RTCPeerConnection.prototype.addTrack;
  RTCPeerConnection.prototype.addTrack = function (track, ...streams) {
    const sender = add.call(this, track, ...streams);
    if (CODEC && track.kind == 'video') {
      const t = this.getTransceivers().find(t => t.sender === sender);
      const caps = RTCRtpSender.getCapabilities('video').codecs;
      const want = caps.filter(c => c.mimeType.toLowerCase() == CODEC);
      if (!want.length) throw new Error('no ' + CODEC);
      const rest = caps.filter(c => c.mimeType.toLowerCase() != CODEC);
      t.setCodecPreferences(want.concat(rest));
    }
    return sender;
  };
  const set = RTCRtpSender.prototype.setParameters;
  RTCRtpSender.prototype.setParameters = function (p, ...rest) {
    (p.encodings || []).forEach(e => {
      if (e.maxBitrate) e.maxBitrate = Math.round(e.maxBitrate * SCALE);
    });
    window.__max_bitrate = (p.encodings || [{}])[0].maxBitrate;
    return set.call(this, p, ...rest);
  };
})();"""

STATS = """async () => {
  const pc = window.__connections[window.__connections.length - 1];
  const out = {};
  (await pc.getStats()).forEach(s => {
    const rtp = s.type == 'inbound-rtp' || s.type == 'outbound-rtp';
    if (rtp && s.kind == 'video') out[s.type] = s;
    if (s.type == 'codec') out['codec:' + s.id] = s.mimeType;
  });
  const rtp = out['inbound-rtp'] || out['outbound-rtp'];
  out.codec = rtp && out['codec:' + rtp.codecId];
  out.max_bitrate = window.__max_bitrate;
  return out;
}"""

CAPTURE = """async () => {
  const v = document.getElementById('preview');
  await new Promise(r => v.requestVideoFrameCallback(r));
  const c = document.createElement('canvas');
  c.width = 1280; c.height = 720;
  c.getContext('2d').drawImage(v, 0, 0, 1280, 720);
  return {w: v.videoWidth, h: v.videoHeight, png: c.toDataURL('image/png')};
}"""


def score(png):
    rgb = np.asarray(
        Image.open(io.BytesIO(base64.b64decode(png.split(",")[1]))).convert("RGB"),
        float,
    )
    y = 16 + (65.481 * rgb[..., 0] + 128.553 * rgb[..., 1] + 24.966 * rgb[..., 2]) / 255
    B = make_source.BLOCK
    bits = [
        y[8 : B - 8, b * B + 8 : (b + 1) * B - 8].mean() > 125
        for b in range(make_source.BITS)
    ]
    k = sum(1 << b for b, on in enumerate(bits) if on)
    if k >= make_source.N:
        return None
    src = make_source.luma(k).astype(float)
    # A range mismatch (full vs limited) between the y4m and the browser's
    # RGB is a gain and offset; fit it out so only the coding loss counts.
    a, b = np.polyfit(src[B:].ravel(), y[B:].ravel(), 1)
    mse = (((y[B:] - b) / a - src[B:]) ** 2).mean()
    return 10 * np.log10(235**2 / mse)


@pytest.mark.sizes("desktop", reason="the replay station is a laptop")
@pytest.mark.parametrize("arm", ARMS)
def test_arm(login, event, arm):
    codec, scale = arm.split(":")
    RaceSettings.objects.filter(event=event).update(replay_ice_servers="")
    page = login("RaceCoordinator")
    page.add_init_script(KEEP)
    camera = page.context.new_page()
    camera.add_init_script(KEEP)
    camera.add_init_script(
        ARM_SCRIPT % (json.dumps(codec and f"video/{codec}"), float(scale))
    )
    camera.goto("/replay/camera/?debug")
    open_replay(page, "/replay/?debug")
    page.get_by_label("Resolution").select_option("1280x720")
    page.get_by_label("Camera", exact=True).select_option("remote")
    page.locator("#waiting-for-remote").wait_for(state="hidden", timeout=60000)
    time.sleep(WARM_S)
    a_in, a_out = page.evaluate(STATS), camera.evaluate(STATS)
    t0 = time.monotonic()
    psnr, sizes = [], []
    for _ in range(CAPTURES):
        shot = page.evaluate(CAPTURE)
        sizes.append(f"{shot['w']}x{shot['h']}")
        psnr.append(score(shot["png"]))
        time.sleep(max(0, MEASURE_S / CAPTURES - 0.3))
    time.sleep(max(0, MEASURE_S - (time.monotonic() - t0)))
    b_in, b_out = page.evaluate(STATS), camera.evaluate(STATS)
    secs = (b_in["inbound-rtp"]["timestamp"] - a_in["inbound-rtp"]["timestamp"]) / 1000
    i0, i1 = a_in["inbound-rtp"], b_in["inbound-rtp"]
    o0, o1 = a_out["outbound-rtp"], b_out["outbound-rtp"]

    def d(s0, s1, key):
        return (s1.get(key) or 0) - (s0.get(key) or 0)

    good = [p for p in psnr if p is not None]
    row = {
        "link": LINK,
        "codec": b_in["codec"],
        "scale": float(scale),
        "max_bitrate": b_out["max_bitrate"],
        "kbps": round(d(i0, i1, "bytesReceived") * 8 / secs / 1000),
        "fps": round(d(i0, i1, "framesDecoded") / secs, 1),
        "size": f"{i1.get('frameWidth')}x{i1.get('frameHeight')}",
        "sizes_seen": sorted(set(sizes)),
        "freezes": d(i0, i1, "freezeCount"),
        "freeze_s": round(d(i0, i1, "totalFreezesDuration"), 2),
        "lost": d(i0, i1, "packetsLost"),
        "dropped": d(i0, i1, "framesDropped"),
        "psnr": round(float(np.mean(good)), 2) if good else None,
        "psnr_min": round(float(np.min(good)), 2) if good else None,
        "unscored": len(psnr) - len(good),
        "encoder": o1.get("encoderImplementation"),
        "limit": o1.get("qualityLimitationReason"),
        "encode_ms_per_frame": round(
            1000 * d(o0, o1, "totalEncodeTime") / max(1, d(o0, o1, "framesEncoded")), 2
        ),
    }
    LOG.parent.mkdir(parents=True, exist_ok=True)
    with LOG.open("a") as f:
        f.write(json.dumps(row) + "\n")
    close_tab(page, camera)
