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
// comes at the size asked, or this long after the first frame.
var CAMERA_SETTLE_MS = 15000;

// A quarter of the device's memory, at most 2 GB, and 1 GB when the
// browser does not say.
function camera_budget_bytes(device_memory_gb) {
  var gb = device_memory_gb ? Math.min(device_memory_gb / 4, 2) : 1;
  return gb * 1e9;
}

// The measurement of a stream that gave no frame.
function empty_measurement() {
  return {width: 0, height: 0, frame_rate: 0, frame_rate_measured: true, settle_ms: null,
          ring_rate: 0, ring_bytes: 0, clip_ms: 0, exposure_control: false, link: null};
}

// Whether a camera with these capabilities can give `setting`.
function setting_fits(capabilities, setting) {
  capabilities = capabilities || {};
  return _within(capabilities.width, setting.width) &&
    _within(capabilities.height, setting.height) &&
    _within(capabilities.frameRate, setting.frameRate);
}

// The checks a setting passes, in the order the panel lists failures.
// `context` is {setting, budget_bytes}.
var CAMERA_CHECKS = [
  {name: 'size',
   test: function (m, c) { return m.width == c.setting.width && m.height == c.setting.height; },
   failure: 'The camera sent a different size.'},
  {name: 'frame rate',
   test: function (m, c) { return m.frame_rate >= 0.9 * c.setting.frameRate; },
   failure: 'The camera sent under 90 percent of the frame rate.'},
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

function failure_text(name) {
  return CAMERA_CHECKS.filter(function (check) { return check.name == name; })[0].failure;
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
  {field: 'ring_rate', label: 'Recorded', text: function (m) { return Math.round(m.ring_rate) + ' fps'; }},
  {field: 'ring_bytes', label: 'Memory',
   text: function (m) {
     return (m.ring_bytes / 1e9).toFixed(2) + ' GB for a ' + m.clip_ms / 1000 + ' s clip';
   }},
  {field: 'settle_ms', label: 'Reached size', remote: true,
   text: function (m) {
     return m.settle_ms === null ? 'Not in ' + CAMERA_SETTLE_MS / 1000 + ' s'
       : 'After ' + (m.settle_ms / 1000).toFixed(1) + ' s';
   }},
  {field: 'bitrate', label: 'Bitrate', remote: true,
   text: function (m) { return dash(m.link.bitrate, function (v) { return (v / 1e6).toFixed(1) + ' Mbps'; }); }},
  {field: 'round_trip_ms', label: 'Round trip', remote: true,
   text: function (m) { return dash(m.link.round_trip_ms, function (v) { return Math.round(v) + ' ms'; }); }},
  {field: 'available_bitrate', label: 'Available', remote: true,
   text: function (m) {
     return dash(m.link.available_bitrate, function (v) { return (v / 1e6).toFixed(1) + ' Mbps'; });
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

// The link's figures between two getStats() reads, `seconds` apart.
function link_figures(start, end, seconds) {
  var a = inbound_video(start);
  var b = inbound_video(end);
  function diff(key) { return (b.rtp[key] || 0) - (a.rtp[key] || 0); }
  return {
    bitrate: diff('bytesReceived') * 8 / seconds,
    frame_rate: b.rtp.framesPerSecond,
    frames_dropped: diff('framesDropped'),
    frames_decoded: diff('framesDecoded'),
    packets_lost: diff('packetsLost'),
    packets_received: diff('packetsReceived'),
    round_trip_ms: b.pair.currentRoundTripTime === undefined ? null : b.pair.currentRoundTripTime * 1000,
    available_bitrate: b.pair.availableIncomingBitrate,
  };
}

// Measures `stream` for `ms` after its first frame: the size and rate it
// delivers, the rate `options.ring` (a CircularFrameBuffer) captured
// meanwhile and the ring's memory, which holds a clip of `options.clip_ms`.
// With `connection` (the Remote Camera's RTCPeerConnection) it adds the
// link's figures, and its window starts once a frame comes at
// `options.setting`'s size (CAMERA_SETTLE_MS), calling `options.on_settling`
// while it waits. Resolves to one measurement; a stream with no first
// frame resolves to an empty one.
function measure_camera(stream, connection, ms, options) {
  var ring = options.ring;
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

  function stats() { return connection ? connection.getStats() : Promise.resolve(null); }

  // Resolves to the frame the window starts at, its time, size and
  // presented-frame count, or null.
  var first = new Promise(function (resolve) {
    var timer = setTimeout(function () { resolve(null); }, CAMERA_FIRST_FRAME_MS);
    var first_time = null;
    function got(frame) {
      clearTimeout(timer);
      var size = options.setting;
      var waits = connection && counts_frames;
      if (first_time === null) first_time = frame.time;
      if (!waits || (frame.width == size.width && frame.height == size.height)) {
        frame.settle_ms = waits ? frame.time - first_time : null;
        resolve(frame);
        return;
      }
      if (frame.time == first_time && options.on_settling) options.on_settling();
      if (frame.time - first_time >= CAMERA_SETTLE_MS) {
        frame.settle_ms = null;
        resolve(frame);
      } else {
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
    var ring_start = ring.frames_captured();
    return stats().then(function (stats_start) {
      return new Promise(function (resolve) { setTimeout(resolve, ms); }).then(function () {
        counting = false;
        var ring_frames = ring.frames_captured() - ring_start;
        return stats().then(function (stats_end) {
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
            settle_ms: start.settle_ms,
            ring_rate: ring_frames / (ms / 1000),
            ring_bytes: ring.slot_count() * width * height * 4,
            clip_ms: options.clip_ms,
            exposure_control: 'exposureTime' in capabilities,
            link: stats_end ? link_figures(stats_start, stats_end, ms / 1000) : null,
          };
        });
      });
    });
  }).finally(function () {
    video.srcObject = null;
    video.remove();
  });
}
