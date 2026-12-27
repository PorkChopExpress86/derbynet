// The replay page (#53), ported from website/replay.php's script.
//
// The page records the camera into a ring of frames, shows a kiosk page in
// a full-window frame, and replays each heat when the server says it
// finished. It polls `replay.message` every 250 ms (replay.php:54-89) and
// handles the six commands of racing/services/replay.py:
//   HELLO; TEST, REPLAY and RACE_STARTS `<skipback> <showings> <rate>`;
//   START `<class>_Round<n>_Heat<NN>`, which names the next clip; CANCEL.
// RACE_STARTS replays LONGEST_HEAT_MS plus the post-roll, and from the
// livestream its delay (#744), after the gate opens unless a REPLAY comes
// first, where PHP waits `skipback` (D159), and
// a REPLAY after such a timeout replay is ignored until the next START
// (replay.php:125-162).
//
// The clip window (D159, amending D18): when the finish arrives, the page
// keeps recording for the post-roll, then plays from the pre-roll before
// RACE_STARTS arrived for the heat to the post-roll after the finish. With
// no RACE_STARTS for the heat, as with a timer that reports no start or a
// manual replay, it plays from `skipback` before the finish. Either way
// its start is cut so it never runs longer than the maximum. From the
// livestream (#736), whose frame of a moment arrives the stream's delay
// after it, the window and the end of recording each move that delay
// later (`replay-livestream-delay`, #744), so the clip keeps its length.
// PHP stopped recording at the finish and played `skipback` ms.
// Playback starts the operator's delay after recording stops, as
// replay.php:296-307 does; recording now stops at the end of the
// post-roll, or from the livestream its delay after that.
// A second finish while a clip plays starts another, as PHP's does.
//
// Playback posts `replay-started` and `replay-ended` to the kiosk frame.
// A now-racing page pauses its poll meanwhile (kiosk-now-racing.js, D137),
// and every other kiosk page runs on (D140). With
// `upload-videos` set and MediaRecorder present, the first showing is
// recorded and uploaded as `<START name>.mkv` through `video.upload`.
'use strict';

var g_replay_config = JSON.parse(document.getElementById('replay-config').textContent);
// Empty in v1, so the page polls; #56 decides the push channel.
var g_websocket_url = g_replay_config.websocket_url;
var g_upload_videos = g_replay_config.upload_videos;
var g_video_name_root = '';
// After a timeout replay that RACE_STARTS set, REPLAY is ignored until the
// next START.
var g_preempted = false;
// When RACE_STARTS arrived for the heat (performance.now()), or null. The
// next replay it sets or REPLAY takes it; START and CANCEL clear it (D159).
var g_race_started_at = null;
// The timer stops a heat at 9.999 s, so the replay RACE_STARTS sets waits
// this plus the post-roll for the finish (D159), and from the livestream
// its delay too (#744).
var LONGEST_HEAT_MS = 10000;
var g_remote_poller = null;
var g_recorder = null;
var g_replay_timeout = 0;
var g_replay_options = {
  count: g_replay_config.showings,
  rate: g_replay_config.rate,
  length: g_replay_config.skipback_ms,
};
// What the page did with the last clip, for its log and the browser tests.
var g_last_clip = null;

var CAMERA_CHOICE_KEY = 'derbynet.replay.camera';
var REMOTE = 'remote';
// A camera's RTMP livestream through the server's media service (#736),
// offered while the livestream key is set.
var LIVESTREAM = 'livestream';
var WAITING_TEXT = {};
WAITING_TEXT[REMOTE] = 'Waiting for remote camera to connect...';
WAITING_TEXT[LIVESTREAM] = 'Waiting for the livestream to start...';

function replay_el(id) { return document.getElementById(id); }

function set_replay_state(state) {
  replay_el('replay').dataset.replayState = state;
}

// ----- replay commands -----------------------------------------------------

var g_poll_in_flight = false;

function poll_once_for_replay() {
  if (g_poll_in_flight) return;
  g_poll_in_flight = true;
  post_action({action: 'replay.message', status: 0, 'finished-replay': 0})
    .then(function (data) {
      (data.replay || []).forEach(handle_replay_message);
    })
    .catch(function (e) { console.log('replay.message failed', e); })
    .finally(function () { g_poll_in_flight = false; });
}

function listen_for_replay_messages() {
  if (g_websocket_url) {
    new MessagePoller(make_id_string('replay-'),
                      function (msg) { handle_replay_message(msg.cmd); },
                      ['replay-commands']);
    // Poll every 5 s too, so the server still counts the page as connected.
    setInterval(poll_once_for_replay, 5000);
  } else {
    setInterval(poll_once_for_replay, 250);
  }
}

function parse_replay_options(cmdline) {
  var fields = cmdline.split(' ');
  g_replay_options.length = parseInt(fields[1]);
  g_replay_options.count = parseInt(fields[2]);
  g_replay_options.rate = parseInt(fields[3]);
}

// The heat's RACE_STARTS time, which the replay it sets takes (D159).
function take_race_start() {
  var at = g_race_started_at;
  g_race_started_at = null;
  return at;
}

function handle_replay_message(cmdline) {
  logrcvd(cmdline);
  // The clip's name as the command arrives (replay.php:127).
  var root = g_video_name_root;
  if (cmdline.startsWith('HELLO')) {
    // Nothing to do.
  } else if (cmdline.startsWith('TEST')) {
    parse_replay_options(cmdline);
    on_replay(root);
  } else if (cmdline.startsWith('START')) {
    g_video_name_root = cmdline.substr(6).trim();
    g_preempted = false;
    g_race_started_at = null;
  } else if (cmdline.startsWith('REPLAY')) {
    parse_replay_options(cmdline);
    if (!g_preempted) {
      clearTimeout(g_replay_timeout);
      on_replay(root, take_race_start());
    }
  } else if (cmdline.startsWith('CANCEL')) {
    clearTimeout(g_replay_timeout);
    g_race_started_at = null;
  } else if (cmdline.startsWith('RACE_STARTS')) {
    parse_replay_options(cmdline);
    g_race_started_at = performance.now();
    g_replay_timeout = setTimeout(function () {
      g_preempted = true;
      logstream('Replay after the RACE_STARTS timeout');
      on_replay(root, take_race_start());
    }, LONGEST_HEAT_MS + g_replay_config.post_roll_ms + stream_delay_ms());
  } else {
    console.log('Unrecognized replay message: ' + cmdline);
  }
}

// ----- the clip --------------------------------------------------------------

// How late the replayed camera's frames arrive: the livestream's delay
// when the livestream is the source, and 0 for any other camera (#744).
function stream_delay_ms() {
  return replay_el('device-picker').value == LIVESTREAM ? g_replay_config.livestream_delay_ms : 0;
}

// `root` names the clip. A right-click replay names it after the current
// START; PHP's passes no name and uploads `undefined.mkv` (#64 C53,
// replay.php:394). `race_start` is when RACE_STARTS arrived for the heat,
// or null for a replay with none (D159).
function on_replay(root, race_start) {
  clearTimeout(g_replay_timeout);
  g_replay_timeout = 0;
  if (!g_recorder || !replay_records()) {
    logstream(g_recorder ? 'This browser cannot record, so no replay' : 'No camera, so no replay');
    stop_camera_test(true);
    return;
  }
  if (root === undefined) root = g_video_name_root;
  var upload = g_upload_videos;
  var finish = performance.now();
  var post_roll = g_replay_config.post_roll_ms;
  var delay = Math.max(0, (replay_el('delay').valueAsNumber || 0) * 1000);
  var stream_delay = stream_delay_ms();
  var end = finish + post_roll + stream_delay;
  var start = (race_start == null ? finish - g_replay_options.length
    : race_start - g_replay_config.pre_roll_ms) + stream_delay;
  var clip = {
    root: root,
    race_start: race_start == null ? null : race_start,
    finish: finish,
    end: end,
    start: Math.max(start, end - g_replay_config.max_clip_ms),
    ring: g_recorder,
  };
  g_last_clip = clip;
  set_replay_state('post-roll');
  stop_camera_test(true);
  setTimeout(function () {
    clip.stopped_at = performance.now();
    clip.ring.stop_recording();
    set_replay_state('waiting');
    setTimeout(function () { start_playback(clip, upload); }, delay);
  }, post_roll + stream_delay);
}

function announce_to_interior(msg) {
  replay_el('interior').contentWindow.postMessage(msg, '*');
}

// The bitrate an upload records at: the ring's, lowered only as far as
// keeps a clip of `clip_ms`, shown at `rate` percent of real time, under the
// upload limit less a tenth for the container (D159).
function upload_bitrate(ring_bitrate, clip_ms, rate) {
  var shown_s = clip_ms / 1000 * 100 / (rate || 100);
  return Math.min(ring_bitrate,
                  Math.floor(g_replay_config.upload_max_bytes * 8 * 0.9 / shown_s));
}

function upload_video(root, blob) {
  if (!blob) return;
  logsent('Uploading video ' + root + '.mkv');
  var form = new FormData();
  form.append('video', blob, root + '.mkv');
  form.append('action', 'video.upload');
  post_action(form).then(function (data) {
    console.log('video upload', data.outcome);
  }, function (e) { console.log('video upload failed', e); });
}

function start_playback(clip, upload) {
  var playback = replay_el('playback');
  playback.width = window.innerWidth;
  playback.height = window.innerHeight;

  clip.played_at = performance.now();
  set_replay_state('playing');
  announce_to_interior('replay-started');
  replay_el('playback-background').hidden = false;

  var vc = null;
  var played = clip.ring.playback(playback, {
    start: clip.start,
    end: clip.end,
    repeat: g_replay_options.count,
    rate: g_replay_options.rate,
    on_precanvas: function (pre_canvas) {
      if (upload && clip.root != '') {
        vc = new VideoCapture(pre_canvas.captureStream(), upload_bitrate(
          clip.ring.bitrate(), clip.end - clip.start, g_replay_options.rate));
      } else if (!upload) {
        console.log('No video upload planned.');
      } else {
        console.log('No video root name specified; will not upload.');
      }
    },
    on_playback_finished: function () {
      // The first showing is the upload.
      if (vc) {
        vc.stop(function (blob) { upload_video(clip.root, blob); });
        vc = null;
      }
    },
    on_done: function () {
      replay_el('playback-background').hidden = true;
      announce_to_interior('replay-ended');
      if (g_recorder) g_recorder.start_recording();
      set_replay_state(replay_el('replay-setup').hidden ? 'watching' : 'setup');
      clip.ring = null;
      if (g_camera_test.restore_after_replay && g_last_clip === clip) restore_camera_choice();
    },
  });
  clip.first = played.first;
  clip.last = played.last;
  clip.frames = played.frames;
  logstream('Clip ' + played.frames + ' frames, ' +
            (played.frames ? Math.round(played.last - played.first) : 0) + ' ms');
}

// ----- the camera ------------------------------------------------------------

var g_choice = load_camera_choice(CAMERA_CHOICE_KEY);

// The clones of a Remote Camera's stream the preview holds (copy_of), or
// null: a renegotiation brings a new stream while the old one's track is
// live, and that track is the connection's, which the page does not stop
// (#723). A camera of this browser's own is the page's, so the preview
// holds its stream, which close_camera() stops first.
var g_preview_copy = null;

function on_stream_ready(stream, fps, remote) {
  replay_el('waiting-for-remote').hidden = true;
  if (g_recorder) g_recorder.release();
  // The ring holds the longest clip (D159).
  g_recorder = new CircularFrameBuffer(stream, g_replay_config.max_clip_ms, fps);
  g_recorder.on_error(camera_error);
  g_recorder.start_recording();
  g_stream = stream;
  var preview = replay_el('preview');
  if (g_preview_copy) stop_copy(preview, g_preview_copy);
  g_preview_copy = remote ? copy_of(stream) : null;
  preview.srcObject = g_preview_copy || stream;
  if (g_camera_test.on_stream) g_camera_test.on_stream(stream);
}

function show_stream_info(text) {
  var info = replay_el('recording-stream-info');
  info.hidden = !text;
  replay_el('recording-stream-size').textContent = text || '';
}

function camera_error(text) {
  var p = replay_el('camera-error');
  p.hidden = !text;
  p.textContent = text || '';
}

function chosen_size() {
  var parts = (replay_el('resolution-picker').value || '').split('x');
  return {width: parseInt(parts[0]) || 0, height: parseInt(parts[1]) || 0,
          frameRate: parseInt(replay_el('frame-rate-picker').value) || 0};
}

function fill_constraint_pickers(capabilities, settings, rate) {
  var size = [settings.width || 0, settings.height || 0];
  fill_select(replay_el('resolution-picker'),
              resolution_choices(capabilities, size).map(function (r) {
                return [r[0] + 'x' + r[1], r[0] + ' × ' + r[1]];
              }),
              size[0] + 'x' + size[1]);
  fill_select(replay_el('frame-rate-picker'),
              frame_rate_choices(capabilities, rate).map(function (f) { return [f, f + ' fps']; }),
              rate);
}

// Each camera opened counts up, so a camera that opens after the operator
// has already chosen another is closed again, not shown.
var g_open_count = 0;
var g_camera_request = Promise.resolve();
// The open camera's stream, which the close that ends it takes: a second
// close in the wait below found the stream still in the preview and
// stopped its tracks under the ring's read
// (test_replay_camera_test.py::test_a_slow_camera_changed_twice_in_one_task_stops_once_with_no_read_waiting).
var g_stream = null;

function close_camera(keep_ring) {
  ++g_open_count;
  show_stream_info('');
  var preview = replay_el('preview');
  var stream = g_stream;
  var copy = g_preview_copy;
  g_stream = null;
  // The tracks stop once the ring's reader has ended (CircularFrameBuffer),
  // and the next camera opens after that. The preview gives the stream,
  // or its clones of a Remote Camera's, up only once those tracks have
  // stopped, and the ring's video its own clones (release()): a video that
  // gave up a stream whose tracks were live hung Playwright's WebKit for
  // good, now and then under load (#702,
  // test_replay.py::test_a_camera_stops_while_its_videos_still_hold_it).
  // A preview that took another stream meanwhile keeps it.
  var ended = g_recorder ? g_recorder.end_stream() : Promise.resolve();
  var stopped = ended.then(function () {
    if (stream) stop_camera(stream);
    if (preview.srcObject === (copy || stream)) preview.srcObject = null;
  });
  g_camera_request = g_camera_request.then(function () { return stopped; });
  if (g_remote_poller) {
    g_remote_poller.close(stopped);
    g_remote_poller = null;
  }
  if (keep_ring) return;
  if (g_recorder) stopped.then(g_recorder.release);
  g_recorder = null;
}

function show_waiting(source) {
  var waiting = replay_el('waiting-for-remote');
  waiting.textContent = WAITING_TEXT[source];
  waiting.hidden = false;
}

// The Remote Camera, or with `source` LIVESTREAM the livestream (#736).
function open_remote_camera(remember, source) {
  source = source || REMOTE;
  show_waiting(source);
  show_stream_info('');
  // No capabilities to read from a camera not yet connected: offer every
  // size, which the camera page asks of its own camera as ideal values. A
  // livestream's size and frame rate are the camera app's: the operator
  // picks the frame rate the app sends, which the ring and the camera test
  // go by, and the Resolution picker, disabled (on_device_selection), shows
  // the size the stream delivers once its first frame comes (#742).
  fill_select(replay_el('resolution-picker'),
              REPLAY_RESOLUTIONS.map(function (r) { return [r[0] + 'x' + r[1], r[0] + ' × ' + r[1]]; }),
              (g_choice.width || 1280) + 'x' + (g_choice.height || 720));
  fill_select(replay_el('frame-rate-picker'),
              REPLAY_FRAME_RATES.map(function (f) { return [f, f + ' fps']; }),
              g_choice.frameRate || 30);
  var ideal = chosen_size();
  g_choice = {deviceId: source, width: ideal.width, height: ideal.height, frameRate: ideal.frameRate};
  if (remember) save_camera_choice(CAMERA_CHOICE_KEY, g_choice);
  // The camera connects while the camera before it closes, and its stream
  // waits for that close, so the preview gives up no stream whose tracks
  // are live (#702,
  // test_replay.py::test_a_remote_camera_chosen_while_the_local_one_closes_gives_up_no_live_track).
  // A stream that waited past another choice of camera is not shown
  // (test_replay.py::test_a_remote_stream_that_waited_for_a_camera_changed_since_is_not_shown).
  var opening = g_open_count;
  var closed_before = g_camera_request;
  function show_size(width, height) {
    show_stream_info(width + 'x' + height);
    if (source == LIVESTREAM) {
      fill_select(replay_el('resolution-picker'), [[width + 'x' + height, width + ' × ' + height]],
                  width + 'x' + height);
    }
  }
  function on_stream(stream) {
    closed_before.then(function () {
      if (opening != g_open_count) return;
      on_stream_ready(stream, ideal.frameRate, true);
      // -1x-1 says a stream came before its first frame (replay.php:181).
      var size = stream.getVideoTracks()[0].getSettings();
      show_stream_info(size.width ? size.width + 'x' + size.height : '-1x-1');
      g_recorder.on_resize(show_size);
    });
  }
  if (source == LIVESTREAM) {
    // A stream that stops shows the waiting text again until it is back.
    // A closed Livestream calls back no more (livestream.js), so its
    // waiting text needs no check of `opening`.
    g_remote_poller = new Livestream(g_replay_config.livestream_url, g_replay_config.csrf_token,
                                     on_stream, function () {
                                       show_waiting(LIVESTREAM);
                                       show_stream_info('');
                                     });
    return;
  }
  var id = make_id_string('viewer-');
  logstream('Viewer id is ' + id);
  g_remote_poller = new RemoteCamera(id, ideal, on_stream);
}

// Opens the chosen camera with exact constraints. A camera that cannot
// give the saved size or rate says so and opens at its own. With
// `remember`, the operator chose this camera or size, and the browser keeps
// what opened; otherwise the saved choice stays, so one failed or busy open
// loses nothing.
function open_local_camera(device_id, exact, remember) {
  var opening = g_open_count;
  var video = {deviceId: {exact: device_id}};
  if (exact && g_choice.width && g_choice.height) {
    video.width = {exact: g_choice.width};
    video.height = {exact: g_choice.height};
  }
  if (exact && g_choice.frameRate) {
    video.frameRate = {exact: g_choice.frameRate};
  }
  // One camera opens at a time: a camera still opening at its old size
  // makes a second request for a new size fail as overconstrained.
  var request = g_camera_request.then(function () {
    if (opening != g_open_count) return null;
    return navigator.mediaDevices.getUserMedia({video: video, audio: false});
  });
  var handled = request.then(function (stream) {
    if (!stream) return;
    if (opening != g_open_count) {
      stream.getTracks().forEach(function (track) { track.stop(); });
      return;
    }
    var track = stream.getVideoTracks()[0];
    var settings = track.getSettings();
    var capabilities = track.getCapabilities ? track.getCapabilities() : {};
    var rate = Math.round(track_frame_rate(settings)) || (exact && g_choice.frameRate) || 0;
    fill_constraint_pickers(capabilities, settings, rate);
    g_choice = {deviceId: device_id, label: track.label, width: settings.width, height: settings.height,
                frameRate: rate};
    if (remember) save_camera_choice(CAMERA_CHOICE_KEY, g_choice);
    on_stream_ready(stream, g_choice.frameRate);
    show_stream_info(settings.width + 'x' + settings.height + ', ' + g_choice.frameRate + ' fps');
    // Labels show once the browser has granted a camera.
    return refresh_device_picker();
  }, function (error) {
    if (opening != g_open_count) return;
    if (exact) {
      camera_error('This camera cannot record at ' + g_choice.width + ' × ' + g_choice.height +
                   ', ' + g_choice.frameRate + ' fps (' + error.name + '). Choose another size.');
      // Not returned: the fallback waits for this request to settle.
      open_local_camera(device_id, false, false);
      return;
    }
    camera_error('The camera did not start (' + error.name + ').');
  });
  // The stream of a stale request is stopped before the next one opens.
  g_camera_request = handled.catch(function () {});
  return handled;
}

// `remember` is true when the operator chose (D9).
function on_device_selection(remember, keep_ring) {
  if (remember) g_camera_test.restore_after_replay = false;
  close_camera(keep_ring);
  camera_error('');
  var device_id = replay_el('device-picker').value;
  replay_el('camera-test-ladder').disabled = device_id == LIVESTREAM;
  replay_el('resolution-picker').disabled = device_id == LIVESTREAM;
  if (device_id == REMOTE || device_id == LIVESTREAM) {
    open_remote_camera(remember, device_id);
  } else if (device_id) {
    if (device_id != g_choice.deviceId) g_choice = {deviceId: device_id};
    open_local_camera(device_id, true, remember);
  } else {
    // An operator's pick of a camera the browser has not named is the
    // choice the picker keeps, so a refused prompt leaves it picked (#743).
    if (remember) g_choice = {deviceId: device_id};
    name_cameras(remember);
  }
}

// The naming of the cameras under way: a devicechange waits for it.
var g_naming = Promise.resolve();

// A camera the browser has not named has no id to open it by, so the page
// asks for a camera, which shows the permission prompt, then opens the
// remembered camera, or else the first, once they are named. A choice the
// operator makes meanwhile stays, and a refused prompt asks no more (#743).
function name_cameras(remember) {
  var opening = g_open_count;
  replay_el('waiting-for-remote').hidden = true;
  g_naming = granted_video_devices().then(refresh_device_picker).then(function (devices) {
    if (opening != g_open_count || !devices.some(function (d) { return d.named; })) return;
    g_choice.deviceId = find_device(devices, g_choice);
    replay_el('device-picker').value = g_choice.deviceId || devices[0].deviceId;
    on_device_selection(remember);
  });
}

function on_constraint_selection() {
  var size = chosen_size();
  g_choice = {deviceId: replay_el('device-picker').value, width: size.width,
              height: size.height, frameRate: size.frameRate};
  on_device_selection(true);
}

function refresh_device_picker() {
  var picker = replay_el('device-picker');
  return video_devices().then(function (devices) {
    var choices = devices.map(function (d) { return [d.deviceId, d.label]; });
    choices.push([REMOTE, 'Remote Camera']);
    if (g_replay_config.livestream) choices.push([LIVESTREAM, 'Livestream']);
    var current = picker.value || g_choice.deviceId;
    fill_select(picker, choices, current);
    return devices;
  });
}

// The picker is filled before any camera is asked for, so it lists Remote
// Camera and Livestream while the permission prompt is open, and a
// remembered Remote Camera or Livestream opens with no prompt; a camera the
// browser has not named yet asks then (name_cameras, #743).
function build_device_picker() {
  return refresh_device_picker().then(function (devices) {
    var picker = replay_el('device-picker');
    var known = find_device(devices, g_choice);
    if (g_choice.deviceId == REMOTE || (g_choice.deviceId == LIVESTREAM && g_replay_config.livestream)) {
      picker.value = g_choice.deviceId;
    } else if (known) {
      g_choice.deviceId = picker.value = known;
    } else {
      picker.value = devices.length ? devices[0].deviceId : REMOTE;
    }
    // The first camera this browser opens becomes its choice.
    on_device_selection(!load_camera_choice(CAMERA_CHOICE_KEY).deviceId);
  });
}

// ----- the camera test (#664) --------------------------------------------------

var g_camera_test = {state: 'idle', run: 0, on_stream: null, reopens: false, previous: null,
                     restore_after_replay: false};
var CAMERA_TEST_BUTTONS = ['camera-test-one', 'camera-test-ladder'];

function camera_test_status(text) { replay_el('camera-test-status').textContent = text; }

function replay_busy() {
  return ['post-roll', 'waiting', 'playing'].indexOf(replay_el('replay').dataset.replayState) >= 0;
}

function show_test_buttons(running) {
  CAMERA_TEST_BUTTONS.forEach(function (id) {
    var button = replay_el(id);
    button.textContent = id == running ? 'Stop the test' : button.dataset.label;
  });
}

function restore_camera_choice() {
  if (replay_busy()) {
    g_camera_test.restore_after_replay = true;
    return;
  }
  g_camera_test.restore_after_replay = false;
  g_choice = g_camera_test.previous;
  on_device_selection(false);
}

function stop_camera_test(restore) {
  if (g_camera_test.state != 'testing') return;
  ++g_camera_test.run;
  g_camera_test.state = 'stopped';
  g_camera_test.on_stream = null;
  show_test_buttons(null);
  camera_test_status('The test stopped.');
  if (restore && g_camera_test.reopens) restore_camera_choice();
}

function draw_camera_results(rows, remote) {
  var table = replay_el('camera-test-results');
  var columns = CAMERA_COLUMNS.filter(function (c) { return remote || !c.remote; });
  replay_el('camera-test-region').hidden = !rows.length;
  var head = document.createElement('tr');
  ['Setting'].concat(columns.map(function (c) { return c.label; }), ['Result']).forEach(function (label) {
    var th = document.createElement('th');
    th.scope = 'col';
    th.textContent = label;
    head.appendChild(th);
  });
  table.tHead.replaceChildren(head);
  table.tBodies[0].replaceChildren.apply(table.tBodies[0], rows.map(function (row) {
    var m = row.measurement;
    var tr = document.createElement('tr');
    tr.dataset.setting = row.setting.width + 'x' + row.setting.height + '@' + row.setting.frameRate;
    tr.dataset.result = !m ? 'skipped' : (row.failures.length ? 'fail' : 'pass');
    function cell(field, text) {
      var td = document.createElement('td');
      td.dataset.field = field;
      td.textContent = text;
      tr.appendChild(td);
    }
    cell('setting', setting_text(row.setting));
    columns.forEach(function (c) { cell(c.field, m && (!c.remote || m.link) ? c.text(m) : '–'); });
    cell('result', result_text(row));
    return tr;
  }));
}

function test_setting(run, setting, reopen, own_size) {
  return new Promise(function (resolve) {
    var measuring = 0;
    function measure(stream) {
      var mine = ++measuring;
      var connection = g_remote_poller ? g_remote_poller.connection() : null;
      measure_camera(stream, connection, CAMERA_TEST_MS,
                     {ring: g_recorder, setting: setting, own_size: own_size,
                      camera_stats: g_remote_poller ? g_remote_poller.camera_stats : null,
                      on_settling: function () {
                        if (run != g_camera_test.run) return;
                        camera_test_status('Waiting for the camera to reach ' + setting.width + ' × ' +
                                           setting.height + '...');
                      }})
        .then(function (m) { if (mine == measuring) resolve(m); });
    }
    g_camera_test.on_stream = function (stream) { if (run == g_camera_test.run) measure(stream); };
    setTimeout(function () { if (!measuring) resolve(empty_measurement()); }, CAMERA_FIRST_FRAME_MS);
    if (reopen) {
      g_choice = {deviceId: replay_el('device-picker').value, label: g_choice.label,
                  width: setting.width, height: setting.height, frameRate: setting.frameRate};
      on_device_selection(false, true);
    } else if (g_stream) {
      measure(g_stream);
    }
  });
}

function start_camera_test(ladder) {
  if (g_camera_test.state == 'testing') {
    stop_camera_test(true);
    return;
  }
  if (replay_busy() || replay_el('replay-setup').hidden) return;
  var device_id = replay_el('device-picker').value;
  if (!device_id) return;
  // The camera's app sets a livestream's size and frame rate, so its
  // ladder button is disabled (on_device_selection, #736), and its setting
  // takes the size of the first frame the test measured (#742).
  var livestream = device_id == LIVESTREAM;
  var remote = device_id == REMOTE || livestream;
  var stream = g_stream;
  var track = stream && stream.getVideoTracks()[0];
  var capabilities = !remote && track && track.getCapabilities ? track.getCapabilities() : {};
  var run = ++g_camera_test.run;
  var settings = ladder ? CAMERA_LADDER : [chosen_size()];
  var results = [];
  g_camera_test.state = 'testing';
  g_camera_test.reopens = ladder;
  g_camera_test.previous = Object.assign({}, g_choice);
  replay_el('camera-test-remote-note').hidden = device_id != REMOTE;
  replay_el('camera-test-livestream-note').hidden = !livestream;
  replay_el('camera-test-exposure').hidden = true;
  draw_camera_results([], remote);
  show_test_buttons(ladder ? 'camera-test-ladder' : 'camera-test-one');

  function step(index) {
    if (run != g_camera_test.run) return;
    var found = recommend(results);
    draw_camera_results(found.rows, remote);
    if (index == settings.length || (ladder && found.chosen)) {
      finish(found);
      return;
    }
    var setting = settings[index];
    if (ladder && !remote && !setting_fits(capabilities, setting)) {
      results.push({setting: setting, measurement: null});
      step(index + 1);
      return;
    }
    camera_test_status('Testing ' + setting_text(setting) +
                       (ladder ? ' (' + (index + 1) + ' of ' + settings.length + ')' : '') + '...');
    test_setting(run, setting, ladder, livestream).then(function (m) {
      if (run != g_camera_test.run) return;
      if (m.exposure_control) replay_el('camera-test-exposure').hidden = false;
      // A livestream that sent no frame keeps the picker's size, which its
      // size check then fails.
      if (livestream && m.first) setting = {width: m.first.width, height: m.first.height, frameRate: setting.frameRate};
      results.push({setting: setting, measurement: m});
      step(index + 1);
    });
  }

  function finish(found) {
    g_camera_test.state = 'done';
    g_camera_test.on_stream = null;
    show_test_buttons(null);
    camera_error('');
    var tried = found.rows.filter(function (row) { return row.measurement; });
    if (!ladder) {
      camera_test_status(found.chosen ? 'This setting passed every check.'
                         : 'This setting failed a check; the table says which.');
    } else if (found.chosen) {
      save_camera_choice(CAMERA_CHOICE_KEY, g_choice);
      camera_test_status('Kept ' + setting_text(found.chosen) +
                         ' as the setting. This browser remembers it.');
    } else {
      camera_test_status((tried.length ? 'No setting passed every check' : 'The camera can give no setting tried') +
                         ', so your previous choice stays.');
      restore_camera_choice();
    }
  }

  step(0);
}

// ----- setup and running -----------------------------------------------------

function on_resize() { on_setup(); }

function on_proceed() {
  stop_camera_test(true);
  replay_el('interior').src = replay_el('inner_url').value;
  if (replay_el('go-fullscreen').checked && window.screenfull && screenfull.enabled) {
    // Going full screen resizes the window; that resize is not the
    // operator's, so it does not bring the setup back.
    window.removeEventListener('resize', on_resize);
    screenfull.request();
    setTimeout(function () { window.addEventListener('resize', on_resize); }, 2000);
  }
  replay_el('replay-setup').hidden = true;
  replay_el('interior').hidden = false;
  replay_el('click-shield').hidden = false;
  document.documentElement.classList.add('replay-running');
  if (replay_el('replay').dataset.replayState == 'setup') set_replay_state('watching');
}

function on_setup() {
  replay_el('click-shield').hidden = true;
  replay_el('interior').hidden = true;
  replay_el('replay-setup').hidden = false;
  document.documentElement.classList.remove('replay-running');
  if (replay_el('replay').dataset.replayState == 'watching') set_replay_state('setup');
}

document.addEventListener('DOMContentLoaded', function () {
  listen_for_replay_messages();
  window.addEventListener('resize', on_resize);

  if (typeof window.MediaRecorder == 'undefined') {
    g_upload_videos = false;
    replay_el('user_agent').textContent = navigator.userAgent;
    replay_el('recorder-warning').hidden = false;
  }
  if (!replay_records()) {
    replay_el('encoder-user-agent').textContent = navigator.userAgent;
    replay_el('encoder-warning').hidden = false;
  }

  replay_el('device-picker').addEventListener('change', function () {
    stop_camera_test(false);
    on_device_selection(true);
  });
  ['resolution-picker', 'frame-rate-picker'].forEach(function (id) {
    replay_el(id).addEventListener('change', function () {
      stop_camera_test(false);
      on_constraint_selection();
    });
  });
  CAMERA_TEST_BUTTONS.forEach(function (id) {
    var button = replay_el(id);
    button.dataset.label = button.textContent;
    button.addEventListener('click', function () { start_camera_test(id == 'camera-test-ladder'); });
  });
  replay_el('proceed').addEventListener('click', on_proceed);

  var shield = replay_el('click-shield');
  shield.addEventListener('click', function (e) { e.preventDefault(); on_setup(); });
  // A right-click replays the last few seconds now.
  shield.addEventListener('contextmenu', function (e) { e.preventDefault(); on_replay(); });

  if (!navigator.mediaDevices) {
    show_no_camera_warning(replay_el('no-camera-warning'));
    build_device_picker();
    return;
  }
  // A camera unplugged mid-race brings the setup back: replay.php:249-251
  // passes on_setup as build_device_picker's not-found callback. The
  // handler goes on once the picker is built, and a change waits for the
  // cameras' naming (g_naming): WebKit fires devicechange as the first
  // grant names the cameras, and a change handled then replaced the saved
  // choice before the picker could find it
  // (test_a_size_the_camera_cannot_give_says_so_and_opens_its_own, #553;
  // test_replay_picker.py::test_a_remembered_camera_asks_and_opens_once_the_prompt_is_answered,
  // #743; D9's remembered choice, registry, replay.php).
  build_device_picker().then(function () {
    navigator.mediaDevices.ondevicechange = function () {
      g_naming.then(function () {
        var before = replay_el('device-picker').value;
        refresh_device_picker().then(function () {
          if (replay_el('device-picker').value != before) {
            stop_camera_test(false);
            g_camera_test.restore_after_replay = false;
            on_setup();
            on_device_selection(false);
          }
        });
      });
    };
  });
});
