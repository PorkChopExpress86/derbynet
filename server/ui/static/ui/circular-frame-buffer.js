// The replay page's ring of recent camera frames (#53), ported from
// website/js/circular-frame-buffer.js.
//
// The ring draws the stream into an offscreen canvas and keeps its pixels,
// at most `fps` frames a second, in a ring that holds `length_ms` of video.
// Frame times are on the clock of performance.now(). Where the browser has
// MediaStreamTrackProcessor, the ring reads each frame of the stream's
// track, so a 30 fps camera in a 60 fps ring fills it at 30, with no
// copies, and a remote camera's frames, which come in pairs that a video
// presents in one rendering step, are all kept (#664). Without it the ring
// keeps each frame its video presents (requestVideoFrameCallback), which
// is one of such a pair; without that too it keeps one each animation
// frame, as PHP's does (website/js/circular-frame-buffer.js:63-85).
//
// PHP played the last `length_ms` before recording stopped. A clip is now
// a time window (D18): playback(canvas, {start, end, ...}) shows the frames
// recorded from `start` to `end`, so the page can keep recording for the
// post-roll after the finish and cut the clip's start to the maximum
// length. It returns what it plays: the first and last frame times and the
// frame count, which the page shows in its log and tests read.
'use strict';

// The highest capture rate, as PHP expected of a 60 Hz display.
var REPLAY_MAX_FPS = 60;

// A frame comes at most this often. Animation frames land on the
// display's 16.7 ms ticks, so a little slack keeps 30 fps from dropping to
// 20.
function replay_interval_ms(fps) {
  return 1000 / Math.min(fps || 30, REPLAY_MAX_FPS) * 0.9;
}

function replay_slots(length_ms, fps) {
  return Math.ceil(length_ms / replay_interval_ms(fps)) + 2;
}

function CircularFrameBuffer(stream, length_ms, fps) {
  var interval_ms = replay_interval_ms(fps);
  var this_cfb = this;
  var now_msg = (new Date()).toTimeString().split(' ', 1)[0];

  var resizing_callback = false;
  this.on_resize = function (cb) { resizing_callback = cb; };

  // Takes effect for the next recording, not the current one.
  this.set_recording_length = function (ms) { length_ms = ms; };

  var offscreen_video = document.createElement('video');
  // A remote stream may have no size yet; the recording loop fixes it up.
  var stream_settings = stream.getVideoTracks()[0].getSettings();
  offscreen_video.width = stream_settings.width || 0;
  offscreen_video.height = stream_settings.height || 0;
  // Without this, iOS produces NotAllowedError at play().
  offscreen_video.playsInline = true;
  offscreen_video.muted = true;
  // In the page, 1 px and unseen, before play(): WebKit gave a video off
  // the page no frames (readyState 0, play() never settled), so the ring
  // stayed empty and no replay played (#553,
  // test_now_racing_lingers_through_a_replay_and_lands_again_after_it). PHP's ring
  // keeps it off the page (website/js/circular-frame-buffer.js:19); D12
  // and #64 put such a fix in the port only (registry, replay.php).
  offscreen_video.setAttribute('aria-hidden', 'true');
  offscreen_video.style.cssText =
    'position:fixed;left:0;top:0;width:1px;height:1px;opacity:0;pointer-events:none';
  document.body.appendChild(offscreen_video);

  var offscreen_canvas = document.createElement('canvas');
  offscreen_canvas.width = offscreen_video.width;
  offscreen_canvas.height = offscreen_video.height;
  var offscreen_context = offscreen_canvas.getContext('2d', {willReadFrequently: true});

  var frames;
  var frame_times;
  // The index in frames[] of the NEXT frame to capture.
  var frame_index = 0;
  // The index of the most recent frame, or -1.
  var last_recorded_frame_index = -1;
  var recording = false;
  // Every frame captured since the ring was made, for the camera test (#664).
  var captured = 0;
  var reads_track = typeof MediaStreamTrackProcessor == 'function';
  var watches_video = !reads_track &&
      typeof offscreen_video.requestVideoFrameCallback == 'function';
  var counts_camera_frames = reads_track || watches_video;
  var frame_loop = 0;
  function watch_camera_frames() {
    if (!watches_video) return;
    var loop = ++frame_loop;
    offscreen_video.requestVideoFrameCallback(function on_frame(now) {
      if (loop != frame_loop) return;
      if (recording && allowed(now)) capture(now, offscreen_video);
      offscreen_video.requestVideoFrameCallback(on_frame);
    });
  }
  // Keeps each frame of the track. A frame's time is performance.now() when
  // it is read, the clock a clip's start and end are on: a VideoFrame's own
  // timestamp is on another clock, for a remote camera the sender's, which
  // need not keep step with this one. Each frame is closed as soon as it is
  // drawn or skipped, since an open one holds its camera buffer.
  //
  // Chromium drops a frame unclosed when a track stops while a read waits
  // and that read's frame is on its way, and warns when it collects one. So
  // a ring ends its reader with no read waiting: `reads` goes false, the
  // read that waits takes its frame, and no other follows. `read_ended`
  // settles then, or when the track ends.
  var reads = false;
  var read_ended = Promise.resolve();
  function read_track_frames() {
    var reader = new MediaStreamTrackProcessor(
      {track: stream.getVideoTracks()[0], maxBufferSize: BURST}).readable.getReader();
    reads = true;
    read_ended = new Promise(function (ended) {
      (function read_next() {
        reader.read().then(function (result) {
          if (result.done) return ended();
          try {
            var now = performance.now();
            if (read_at) gaps = [gaps[1], now - read_at];
            read_at = now;
            if (recording && allowed(now)) capture(now, result.value);
          } finally {
            result.value.close();
          }
          if (reads) return read_next();
          reader.cancel().then(ended, ended);
        }, function (error) {
          console.log('CFB ' + now_msg + ' stopped reading its track:', error);
          ended();
        });
      })();
    });
  }
  // A stream that gives no frame leaves its read waiting, with no frame on
  // its way, so the wait for the reader ends once the page has run with
  // none for END_READING_MS, or for END_READING_GAPS times the longer of
  // the last two gaps between frames if that is longer, END_READING_MAX_MS
  // at most: a Remote Camera on a loaded machine sends a frame or two a
  // second, in pairs. A page that was held up has not run: the frame waits
  // behind what held it, and a timer that came due meanwhile runs first.
  // So the time counts in steps, and a step that comes late counts none.
  var END_READING_MS = 250;
  var END_READING_GAPS = 3;
  var END_READING_MAX_MS = 5000;
  var END_STEP_MS = 50;
  var read_at = 0;
  var gaps = [0, 0];
  function runs_with_no_frame() {
    return new Promise(function (ran) {
      var left = Math.min(END_READING_MAX_MS,
                          Math.max(END_READING_MS, END_READING_GAPS * Math.max(gaps[0], gaps[1])));
      var stepped_at = performance.now();
      (function step() {
        setTimeout(function () {
          var now = performance.now();
          if (now - stepped_at < 2 * END_STEP_MS) left -= END_STEP_MS;
          stepped_at = now;
          if (left > 0) step(); else ran();
        }, END_STEP_MS);
      })();
    });
  }
  var BURST = 2;
  var allowance = BURST;
  var allowed_at = 0;
  function allowed(ts) {
    allowance = Math.min(BURST, allowance + (ts - allowed_at) / interval_ms);
    allowed_at = ts;
    if (allowance < 1) return false;
    allowance -= 1;
    return true;
  }
  // WebKit now and then leaves this video with no frame for good, its
  // readyState 0 while the preview plays the same stream, so the ring
  // records nothing and every replay is empty (#653). A video with no frame
  // for STALL_MS gets its stream again
  // (test_replay.py::test_a_ring_video_with_no_frames_gets_its_stream_again).
  // PHP's ring never does; D12 and #64 put such a fix in the port only.
  var STALL_MS = 2000;
  // When the video last had a frame, or got its stream.
  var framed_at = performance.now();

  offscreen_video.srcObject = stream;
  watch_camera_frames();
  if (reads_track) read_track_frames();
  offscreen_video.play().then(
    function () { console.log('Video play() started'); },
    function (reason) { console.log('Video element play() rejected:', reason); });

  var fps_div = document.getElementById('fps');
  var last_ts = 0;
  function report_fps(ts, play_or_rec) {
    var delta = ts - last_ts;
    last_ts = ts;
    if (delta != 0 && fps_div) {
      var shown = Math.round(1000 / delta);
      fps_div.style.backgroundColor = shown < 30 ? 'red' : (shown < REPLAY_MAX_FPS ? 'yellow' : 'white');
      fps_div.hidden = shown >= REPLAY_MAX_FPS;
      fps_div.textContent = play_or_rec + shown + ' fps';
    }
  }

  function fit_to_stream() {
    var tr = stream.getVideoTracks()[0];
    if (!tr) return;
    var settings = tr.getSettings();
    var did_resize = false;
    if (settings.width && offscreen_canvas.width != settings.width) {
      offscreen_video.width = offscreen_canvas.width = settings.width;
      did_resize = true;
    }
    if (settings.height && offscreen_canvas.height != settings.height) {
      offscreen_video.height = offscreen_canvas.height = settings.height;
      did_resize = true;
    }
    if (did_resize) {
      logstream('Stream resized to ' + settings.width + 'x' + settings.height);
      if (resizing_callback) resizing_callback(offscreen_video.width, offscreen_video.height);
    }
  }

  function capture(ts, source) {
    try {
      fit_to_stream();
      if (offscreen_canvas.width > 0 && offscreen_canvas.height > 0 &&
          (source !== offscreen_video ||
           offscreen_video.readyState >= offscreen_video.HAVE_CURRENT_DATA)) {
        offscreen_context.drawImage(source, 0, 0);
        frames[frame_index] = offscreen_context.getImageData(
          0, 0, offscreen_canvas.width, offscreen_canvas.height);
        frame_times[frame_index] = ts;
        last_recorded_frame_index = frame_index;
        ++captured;
        frame_index = (frame_index + 1) % frames.length;
      }
    } catch (error) {
      console.log('CFB ' + now_msg + ' caught error ' + error.message +
                  ' at frame_index ' + frame_index);
    }
  }

  function recording_callback(ts) {
    report_fps(ts, 'rec ');
    if (!recording) return;

    if (last_recorded_frame_index < 0 || ts - frame_times[last_recorded_frame_index] >= interval_ms) {
      if (offscreen_video.readyState >= offscreen_video.HAVE_CURRENT_DATA) {
        framed_at = ts;
      } else if (!reads_track && ts - framed_at >= STALL_MS) {
        logstream('No camera frame for ' + STALL_MS + ' ms, so the ring starts its video again');
        framed_at = ts;
        offscreen_video.srcObject = null;
        offscreen_video.srcObject = stream;
        watch_camera_frames();
        offscreen_video.play().catch(function () {});
      }
      if (!counts_camera_frames) capture(ts, offscreen_video);
    }

    if (this_cfb === window.g_recorder) {
      requestAnimationFrame(recording_callback);
    } else {
      console.log('g_recorder has changed, so stopping the ' + now_msg + ' recorder.');
      this_cfb.release();
    }
  }

  // For the camera test (#664): the bytes the ring holds once full at its
  // length, for frames of `width` by `height` kept at `fps`; the frames it
  // has captured since it was made; and whether those count camera frames,
  // not animation frames.
  this.bytes_for = function (width, height, fps) {
    return replay_slots(length_ms, fps) * width * height * 4;
  };
  this.frames_captured = function () { return captured; };
  this.counts_camera_frames = function () { return counts_camera_frames; };

  this.start_recording = function () {
    var slots = replay_slots(length_ms, fps);
    frames = new Array(slots);
    frame_times = new Array(slots);
    frame_index = 0;
    last_recorded_frame_index = -1;
    if (!recording) {
      recording = true;
      requestAnimationFrame(recording_callback);
    }
  };

  this.stop_recording = function () {
    recording = false;
  };

  this.end_stream = function () {
    recording = false;
    reads = false;
    return Promise.race([read_ended, runs_with_no_frame()]);
  };

  // Stops the ring for good and takes its video out of the page, which a
  // stopped ring's loop no longer does when the page replaces it
  // (test_replay.py::test_a_stopped_ring_replaced_leaves_one_video, #553).
  this.release = function () {
    this_cfb.end_stream();
    offscreen_video.srcObject = null;
    offscreen_video.remove();
  };

  this.width = function () { return offscreen_video.width; };
  this.height = function () { return offscreen_video.height; };

  // The recorded frames from `start` to `end`, oldest first.
  function clip_frames(start, end) {
    var found = [];
    if (!frames || last_recorded_frame_index < 0) return found;
    for (var step = frames.length - 1; step >= 0; --step) {
      var i = (last_recorded_frame_index + frames.length - step) % frames.length;
      var t = frame_times[i];
      if (frames[i] && t >= start && t <= end) found.push({image: frames[i], time: t});
    }
    return found;
  }

  // Plays the frames recorded from options.start to options.end on
  // `canvas`, options.repeat times at options.rate percent of real time.
  // on_precanvas(canvas) is called once with the offscreen canvas each frame
  // is drawn on first, on_playback_finished after each showing, and on_done
  // at the end.
  this.playback = function (canvas, options) {
    var clip = clip_frames(options.start, options.end);
    var played = {
      frames: clip.length,
      first: clip.length ? clip[0].time : null,
      last: clip.length ? clip[clip.length - 1].time : null,
    };
    if (clip.length == 0) {
      console.log('No captured frames! (' + now_msg + ')');
      if (options.on_done) options.on_done();
      return played;
    }

    var context = canvas.getContext('2d');
    var pre_canvas = document.createElement('canvas');
    pre_canvas.width = clip[0].image.width;
    pre_canvas.height = clip[0].image.height;
    var pre_context = pre_canvas.getContext('2d');
    if (options.on_precanvas) options.on_precanvas(pre_canvas);

    var scale = Math.min(canvas.width / pre_canvas.width, canvas.height / pre_canvas.height);
    var draw_width = pre_canvas.width * scale;
    var draw_height = pre_canvas.height * scale;
    var draw_x = (canvas.width - draw_width) / 2;
    var draw_y = (canvas.height - draw_height) / 2;

    var rate = options.rate || 100;
    var repeat = options.repeat || 1;
    var rpt = 0;
    var index;
    var shown;
    var playback_start_time;

    function start_showing() {
      index = 0;
      shown = -1;
      playback_start_time = performance.now();
      requestAnimationFrame(playback_callback);
    }

    function playback_callback(ts) {
      report_fps(ts, 'play ');
      var goal = played.first + (ts - playback_start_time) * rate / 100;
      while (index < clip.length - 1 && clip[index + 1].time <= goal) ++index;
      if (goal <= played.last) {
        if (index != shown) {
          try {
            pre_context.putImageData(clip[index].image, 0, 0);
            context.drawImage(pre_canvas, draw_x, draw_y, draw_width, draw_height);
          } catch (e) {
            console.log('Playback draw failed', e);
          }
          shown = index;
        }
        requestAnimationFrame(playback_callback);
        return;
      }
      if (options.on_playback_finished) {
        try {
          options.on_playback_finished(rpt);
        } catch (e) {
          console.log('on_playback_finished failed', e);
        }
      }
      ++rpt;
      if (rpt < repeat) {
        start_showing();
      } else if (options.on_done) {
        options.on_done();
      }
    }

    start_showing();
    return played;
  };
}
