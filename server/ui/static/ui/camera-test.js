// The replay camera test (#664): measures what a camera setting delivers
// and recommends the best setting for moving cars. replay.js wires the
// buttons, opens each setting and draws the results; this file holds the
// ladder, the measurement, the checks and the recommendation.
'use strict';

// The settings to try, best first for motion. A frame rate beats a size: a
// replay plays at `replay-rate` (50 percent by default), so a 30 fps clip
// shows 15 frames a second and a 60 fps clip shows 30.
var CAMERA_LADDER = [
  {width: 1920, height: 1080, frameRate: 60},
  {width: 1280, height: 720, frameRate: 60},
  {width: 1920, height: 1080, frameRate: 30},
  {width: 1280, height: 720, frameRate: 30},
  {width: 640, height: 480, frameRate: 30},
];

// A test measures this long after the stream's first frame.
var CAMERA_TEST_MS = 4000;
// A stream with no frame in this long is measured as empty.
var CAMERA_FIRST_FRAME_MS = 20000;
// A WebRTC stream starts small and grows as the sender's estimate of the
// link's bitrate climbs, so a Remote Camera's window starts once a frame
// comes at the size asked, or this long after the first frame, and then
// the setting fails its size check.
var CAMERA_SETTLE_MS = 15000;
// How long the window's end waits for the Remote Camera's own figures.
var CAMERA_STATS_MS = 3000;

// A quarter of the device's memory, at most 2 GB, and 1 GB when the
// browser does not say.
function camera_budget_bytes(device_memory_gb) {
  var gb = device_memory_gb ? Math.min(device_memory_gb / 4, 2) : 1;
  return gb * 1e9;
}

// The measurement of a stream that gave no frame.
function empty_measurement() {
  return {width: 0, height: 0, frame_rate: 0, frame_rate_measured: true, settle_waited: false,
          settle_ms: null, ring_rate: 0, ring_rate_measured: true, ring_bytes: 0, clip_ms: 0,
          exposure_control: false, link: null, camera: null};
}

// A Remote Camera that waited CAMERA_SETTLE_MS and never reached the size.
function missed_size(m) { return m.settle_waited && m.settle_ms === null; }

// What held back the Remote Camera's encoder, as its sender's
// qualityLimitationReason names it, and what a failing setting's result
// adds for it.
var CAMERA_LIMITS = {
  none: {label: 'none', failure: ''},
  bandwidth: {label: 'bandwidth', failure: bandwidth_failure},
  cpu: {label: 'CPU', failure: "The camera's encoder was short of CPU."},
  other: {label: 'other', failure: "Something other than CPU or bandwidth held back the camera's encoder."},
};

function mbps(bits) { return (bits / 1e6).toFixed(1) + ' Mbps'; }

// A camera held back by bandwidth whose own estimate of the link covers
// `setting`'s bitrate was still raising its bitrate when the wait ended;
// the link was not short.
function bandwidth_failure(m, setting) {
  var available = m.camera.available_bitrate;
  if (available === null || available === undefined) return 'The link was short of bandwidth.';
  var cap = send_bitrate(setting);
  var figures = 'the camera estimated the link could carry ' + mbps(available) +
    ', and this setting sends up to ' + mbps(cap) + '.';
  return (available >= cap ? 'The camera was still raising its bitrate when the wait ended: '
    : 'The link was short of bandwidth: ') + figures;
}

// Whether a camera with these capabilities can give `setting`.
function setting_fits(capabilities, setting) {
  capabilities = capabilities || {};
  return _within(capabilities.width, setting.width) &&
    _within(capabilities.height, setting.height) &&
    _within(capabilities.frameRate, setting.frameRate);
}

// The checks a setting passes, in the order the panel lists failures.
// `context` is {setting, budget_bytes}. A failure is its text, or a
// function of the measurement giving it. Without requestVideoFrameCallback
// a frame rate is the one the camera reports, which is the one asked, so
// it passes at 30 fps at most.
var CAMERA_CHECKS = [
  {name: 'size',
   test: function (m, c) {
     return m.width == c.setting.width && m.height == c.setting.height && !missed_size(m);
   },
   failure: function (m) {
     return missed_size(m) ? 'The camera did not reach this size within ' + CAMERA_SETTLE_MS / 1000 + ' s.'
       : 'The camera sent a different size.';
   }},
  {name: 'frame rate',
   test: function (m, c) {
     return m.frame_rate_measured ? m.frame_rate >= 0.9 * c.setting.frameRate : c.setting.frameRate <= 30;
   },
   failure: function (m) {
     return m.frame_rate_measured ? 'The camera sent under 90 percent of the frame rate.'
       : 'This browser cannot measure the frame rate, so it vouches for 30 fps at most.';
   }},
  {name: 'ring rate',
   test: function (m, c) { return m.ring_rate >= 0.9 * c.setting.frameRate; },
   failure: 'This station recorded under 90 percent of the frame rate.'},
  {name: 'memory',
   test: function (m, c) { return m.ring_bytes <= c.budget_bytes; },
   failure: 'The replay clip needs more memory than this station can spare.'},
  {name: 'loss',
   test: function (m) { return !m.link || m.link.packets_lost < 0.01 * m.link.packets_received; },
   failure: 'The link lost 1 percent of its packets or more.'},
  {name: 'dropped frames',
   test: function (m) { return !m.link || m.link.frames_dropped < 0.02 * m.link.frames_decoded; },
   failure: 'This station dropped 2 percent of the frames or more.'},
];

// `results` are {setting, measurement} in the order tried, a skipped
// setting with no measurement. Returns {chosen, rows}: the first setting
// that passes every check, or null, and each result with the names of the
// checks it failed.
function recommend(results, budget_bytes) {
  var chosen = null;
  var rows = results.map(function (result) {
    if (!result.measurement) return {setting: result.setting, measurement: null, failures: []};
    var context = {setting: result.setting, budget_bytes: budget_bytes};
    var failures = CAMERA_CHECKS
      .filter(function (check) { return !check.test(result.measurement, context); })
      .map(function (check) { return check.name; });
    if (!failures.length && !chosen) chosen = result.setting;
    return {setting: result.setting, measurement: result.measurement, failures: failures};
  });
  return {chosen: chosen, rows: rows};
}

function failure_text(name, m) {
  var failure = CAMERA_CHECKS.filter(function (check) { return check.name == name; })[0].failure;
  return typeof failure == 'function' ? failure(m) : failure;
}

// A row's Result: skipped, passed, or each check it failed and what held
// back the Remote Camera's encoder.
function result_text(row) {
  var m = row.measurement;
  if (!m) return 'Skipped: the camera cannot give this setting.';
  if (!row.failures.length) return 'Passed every check.';
  var texts = row.failures.map(function (name) { return failure_text(name, m); });
  var limit = m.camera && m.camera.limit && CAMERA_LIMITS[m.camera.limit].failure;
  if (typeof limit == 'function') limit = limit(m, row.setting);
  if (limit) texts.push(limit);
  return texts.join(' ');
}

function setting_text(s) {
  return s.width + ' × ' + s.height + ', ' + s.frameRate + ' fps';
}

function dash(value, text) {
  return value === undefined || value === null ? '–' : text(value);
}

// The results table's columns. `remote` columns show for the Remote Camera
// only.
var CAMERA_COLUMNS = [
  {field: 'delivered', label: 'Delivered',
   text: function (m) {
     return m.width + ' × ' + m.height + ', ' + Math.round(m.frame_rate) + ' fps' +
       (m.frame_rate_measured ? '' : ' (rate not measured)');
   }},
  {field: 'ring_rate', label: 'Recorded',
   text: function (m) { return Math.round(m.ring_rate) + ' fps' + (m.ring_rate_measured ? '' : ' (not measured)'); }},
  {field: 'ring_bytes', label: 'Memory',
   text: function (m) {
     return (m.ring_bytes / 1e9).toFixed(2) + ' GB for a ' + m.clip_ms / 1000 + ' s clip';
   }},
  {field: 'settle_ms', label: 'Reached size', remote: true,
   text: function (m) {
     if (!m.settle_waited) return '–';
     return m.settle_ms === null ? 'Not in ' + CAMERA_SETTLE_MS / 1000 + ' s'
       : 'After ' + (m.settle_ms / 1000).toFixed(1) + ' s';
   }},
  {field: 'bitrate', label: 'Bitrate', remote: true,
   text: function (m) { return dash(m.link.bitrate, mbps); }},
  {field: 'round_trip_ms', label: 'Round trip', remote: true,
   text: function (m) { return dash(m.link.round_trip_ms, function (v) { return Math.round(v) + ' ms'; }); }},
  {field: 'limited_by', label: 'Camera limited by', remote: true,
   text: function (m) { return dash(m.camera && m.camera.limit, function (v) { return CAMERA_LIMITS[v].label; }); }},
  {field: 'camera_available', label: 'Camera can send', remote: true,
   text: function (m) {
     return dash(m.camera && m.camera.available_bitrate, mbps);
   }},
  {field: 'loss', label: 'Lost', remote: true,
   text: function (m) { return m.link.packets_lost + ' of ' + m.link.packets_received + ' packets'; }},
  {field: 'dropped', label: 'Dropped', remote: true,
   text: function (m) { return m.link.frames_dropped + ' of ' + m.link.frames_decoded + ' frames'; }},
];

function inbound_video(report) {
  var found = null;
  var pair = null;
  var pairs = {};
  report.forEach(function (stat) {
    if (stat.type == 'inbound-rtp' && stat.kind == 'video' &&
        (!found || stat.bytesReceived > found.bytesReceived)) found = stat;
    if (stat.type == 'candidate-pair') pairs[stat.id] = stat;
    if (stat.type == 'transport' && stat.selectedCandidatePairId) pair = stat.selectedCandidatePairId;
  });
  var selected = pairs[pair] || Object.keys(pairs).map(function (k) { return pairs[k]; })
    .filter(function (p) { return p.nominated && p.state == 'succeeded'; })[0] || {};
  return {rtp: found || {}, pair: selected};
}

// The link's figures between two getStats() reads, over the time between
// their stats, or `seconds` when the first has no video yet.
function link_figures(start, end, seconds) {
  var a = inbound_video(start);
  var b = inbound_video(end);
  function diff(key) { return (b.rtp[key] || 0) - (a.rtp[key] || 0); }
  if (a.rtp.timestamp && b.rtp.timestamp) seconds = (b.rtp.timestamp - a.rtp.timestamp) / 1000;
  return {
    bitrate: diff('bytesReceived') * 8 / seconds,
    frames_dropped: diff('framesDropped'),
    frames_decoded: diff('framesDecoded'),
    packets_lost: diff('packetsLost'),
    packets_received: diff('packetsReceived'),
    round_trip_ms: b.pair.currentRoundTripTime === undefined ? null : b.pair.currentRoundTripTime * 1000,
  };
}

// The Remote Camera's answer to `stats` (camera-signaling.js), its
// numbers sent as text, or null for no answer.
function camera_figures(answer) {
  if (!answer) return null;
  function number(v) { return v === undefined || v === null || v === '' ? null : Number(v); }
  var reason = answer.qualityLimitationReason;
  return {
    limit: reason ? (CAMERA_LIMITS[reason] ? reason : 'other') : null,
    available_bitrate: number(answer.availableOutgoingBitrate),
  };
}

// Measures `stream` for `ms` after its first frame: the size and rate it
// delivers, the rate `options.ring` (a CircularFrameBuffer) captured
// meanwhile, and the bytes the ring holds once full at `options.setting`,
// for a clip of `options.clip_ms`. With `connection` (the Remote Camera's
// RTCPeerConnection) it adds the link's figures, and `options.camera_stats`
// the camera's own, and its window starts once a frame comes at
// `options.setting`'s size, or CAMERA_SETTLE_MS after the first frame
// whether frames still come or not, calling `options.on_settling` while it
// waits. Resolves to one measurement; a stream with no first frame
// resolves to an empty one.
function measure_camera(stream, connection, ms, options) {
  var ring = options.ring;
  var setting = options.setting;
  var track = stream.getVideoTracks()[0];
  var capabilities = track && track.getCapabilities ? track.getCapabilities() : {};
  var video = document.createElement('video');
  video.muted = true;
  video.playsInline = true;
  // In the page, 1 px and unseen, as the ring's video is: WebKit gives a
  // video off the page no frames (circular-frame-buffer.js).
  video.setAttribute('aria-hidden', 'true');
  video.style.cssText = 'position:fixed;left:0;top:0;width:1px;height:1px;opacity:0;pointer-events:none';
  document.body.appendChild(video);
  video.srcObject = stream;
  video.play().catch(function () {});
  var counts_frames = typeof video.requestVideoFrameCallback == 'function';
  var waits = !!connection && counts_frames;

  function stats() { return connection ? connection.getStats() : Promise.resolve(null); }
  function camera_stats() {
    return options.camera_stats ? options.camera_stats(CAMERA_STATS_MS) : Promise.resolve(null);
  }

  // Resolves to the frame the window starts at, its time, size and
  // presented-frame count, with whether it waited for the size and how
  // long; or null.
  var first = new Promise(function (resolve) {
    var done = false;
    var first_time = null;
    var latest = null;
    var timer = setTimeout(function () { done = true; resolve(null); }, CAMERA_FIRST_FRAME_MS);
    function start(frame, settle_ms) {
      done = true;
      clearTimeout(timer);
      frame.settle_waited = waits;
      frame.settle_ms = settle_ms;
      resolve(frame);
    }
    function got(frame) {
      if (done) return;
      latest = frame;
      if (first_time === null) {
        first_time = frame.time;
        clearTimeout(timer);
        if (waits) timer = setTimeout(function () { start(latest, null); }, CAMERA_SETTLE_MS);
      }
      if (!waits) {
        start(frame, null);
      } else if (frame.width == setting.width && frame.height == setting.height) {
        start(frame, frame.time - first_time);
      } else {
        if (frame.time == first_time && options.on_settling) options.on_settling();
        video.requestVideoFrameCallback(on_frame);
      }
    }
    function on_frame(now, meta) {
      got({time: now, presented: meta.presentedFrames, width: meta.width, height: meta.height});
    }
    if (counts_frames) {
      video.requestVideoFrameCallback(on_frame);
    } else {
      video.addEventListener('loadeddata', function () {
        got({time: performance.now(), presented: 0, width: video.videoWidth, height: video.videoHeight});
      }, {once: true});
    }
  });

  return first.then(function (start) {
    if (!start) return empty_measurement();
    var last = start;
    var counting = counts_frames;
    if (counting) {
      video.requestVideoFrameCallback(function on_frame(now, meta) {
        last = {time: now, presented: meta.presentedFrames, width: meta.width, height: meta.height};
        if (counting) video.requestVideoFrameCallback(on_frame);
      });
    }
    return stats().then(function (stats_start) {
      // The ring's window is the timer's, after the first getStats().
      var ring_start = ring.frames_captured();
      var ring_t0 = performance.now();
      return new Promise(function (resolve) { setTimeout(resolve, ms); }).then(function () {
        counting = false;
        var ring_frames = ring.frames_captured() - ring_start;
        var ring_seconds = (performance.now() - ring_t0) / 1000;
        return Promise.all([stats(), camera_stats()]).then(function (ends) {
          var stats_end = ends[0];
          var settings = track.getSettings();
          var seconds = (last.time - start.time) / 1000;
          var width = counts_frames ? last.width : video.videoWidth;
          var height = counts_frames ? last.height : video.videoHeight;
          return {
            width: width,
            height: height,
            frame_rate: counts_frames ? (seconds > 0 ? (last.presented - start.presented) / seconds : 0)
              : (settings.frameRate || 0),
            frame_rate_measured: counts_frames,
            settle_waited: start.settle_waited,
            settle_ms: start.settle_ms,
            ring_rate: ring_frames / ring_seconds,
            ring_rate_measured: ring.counts_camera_frames(),
            ring_bytes: ring.bytes_for(setting.width, setting.height, setting.frameRate),
            clip_ms: options.clip_ms,
            exposure_control: 'exposureTime' in capabilities,
            link: stats_end ? link_figures(stats_start, stats_end, ring_seconds) : null,
            camera: connection ? camera_figures(ends[1]) : null,
          };
        });
      });
    });
  }).finally(function () {
    video.srcObject = null;
    video.remove();
  });
}
