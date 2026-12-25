// The replay page's ring of recent camera frames (#53), ported from
// website/js/circular-frame-buffer.js and kept compressed (#665).
//
// The ring encodes the stream with WebCodecs, at most `fps` frames a
// second, a keyframe each REPLAY_KEYFRAME_MS, and keeps the encoded chunks
// in groups that each start at a keyframe. It drops a whole group once the
// next one starts `length_ms` before its newest chunk, so it holds the
// last `length_ms` and at most one group more. PHP's ring keeps each frame
// uncompressed, an ImageData of width x height x 4 bytes
// (website/js/circular-frame-buffer.js:123, :154).
// A browser with no VideoEncoder records nothing; the replay page says so
// (replay_records()).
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
// a time window (D18, D159): playback(canvas, {start, end, ...}) decodes
// from the keyframe at or before `start` and shows the frames recorded
// from `start` to `end`, so the page can keep recording for the post-roll
// after the finish and cut the clip's start to the maximum length. It
// returns what it plays: the first and last frame times and the frame
// count, which the page shows in its log and tests read.
'use strict';

// The highest capture rate, as PHP expected of a 60 Hz display.
var REPLAY_MAX_FPS = 60;
// A keyframe this often starts a group: a clip decodes at most this much
// before its start, and the ring holds at most this much past its length.
var REPLAY_KEYFRAME_MS = 1000;
// The ring encodes at D158's 0.1 bits per pixel per frame, whatever codec
// the camera's link uses (D160).
var REPLAY_BITS_PER_PIXEL = 0.1;
// The codecs the ring tries, H.264 first, then VP8 (#665). avc1.640033 is
// H.264 High profile at level 5.1, which takes 1920x1080 at 60 fps.
var REPLAY_CODECS = ['avc1.640033', 'vp8'];
// A frame that finds this many frames waiting in the encoder is dropped,
// so a slow encoder lowers the rate the ring records, which the camera
// test measures, rather than holding frames without end.
var ENCODE_QUEUE_MAX = 4;
// Playback decodes at most this many frames ahead of the one it shows.
var DECODE_AHEAD = 4;

// Whether this browser can record a replay.
function replay_records() {
  return typeof VideoEncoder == 'function' && typeof VideoDecoder == 'function' &&
    typeof VideoFrame == 'function';
}

// A video given a camera's stream holds clones of its tracks, which the
// page stops before the video gives them up (stop_copy): Playwright's
// WebKit hung for good, now and then under load, when a video gave up a
// stream whose tracks were live (#702), and the ring's video, the camera
// test's and a Remote Camera's preview each give up a stream whose camera
// stays open (#723; probe_webkit_hang.py's own-clone arm).
function copy_of(stream) {
  var copy = new MediaStream(stream.getTracks().map(function (track) { return track.clone(); }));
  if (!copies_made.has(stream)) copies_made.set(stream, []);
  copies_made.get(stream).push(copy);
  return copy;
}

// The copies copy_of() made of each stream.
var copies_made = new WeakMap();

// Stops a camera's tracks and every copy of them, since a live clone keeps
// the camera open: a camera opened next at another size opened at the old
// one (test_replay_camera_test.py::
// test_a_camera_chosen_during_the_replay_that_stopped_a_test_stands).
function stop_camera(stream) {
  (copies_made.get(stream) || []).concat([stream]).forEach(function (each) {
    each.getTracks().forEach(function (track) { track.stop(); });
  });
}

// Stops the clones `copy_of()` made and takes them out of `video`.
function stop_copy(video, copy) {
  copy.getTracks().forEach(function (track) { track.stop(); });
  video.srcObject = null;
}

// The first encoder config of REPLAY_CODECS this browser says it takes for
// `config`, or null.
function choose_replay_config(config) {
  return REPLAY_CODECS.reduce(function (found, codec) {
    return found.then(function (chosen) {
      if (chosen) return chosen;
      return VideoEncoder.isConfigSupported(Object.assign({}, config, {codec: codec})).then(
        function (support) { return support.supported ? support.config : null; },
        function () { return null; });
    });
  }, Promise.resolve(null));
}

function CircularFrameBuffer(stream, length_ms, fps) {
  var frame_rate = Math.min(fps || 30, REPLAY_MAX_FPS);
  // A frame comes at most this often. Animation frames land on the
  // display's 16.7 ms ticks, so a little slack keeps 30 fps from dropping
  // to 20.
  var interval_ms = 1000 / frame_rate * 0.9;
  var this_cfb = this;
  var now_msg = (new Date()).toTimeString().split(' ', 1)[0];

  var resizing_callback = false;
  this.on_resize = function (cb) { resizing_callback = cb; };
  // Called with a sentence when the ring cannot encode, for the camera
  // error line.
  var error_callback = function () {};
  this.on_error = function (cb) { error_callback = cb; };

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

  // Groups of encoded chunks, oldest first, each {config, chunks, bytes}:
  // the decoder config of its keyframe, its chunks as {chunk, time}, and
  // their bytes.
  var groups = [];
  var bytes_held = 0;
  // When the last frame was captured.
  var captured_at = -Infinity;
  var recording = false;
  // Every chunk kept since the ring was made, for the camera test (#664).
  var captured = 0;
  var records = replay_records();
  // The encoder, the frame size it is being set up for, the frame size it
  // encodes, its bitrate, the decoder config of its latest keyframe, and
  // when it was last asked for a keyframe.
  var encoder = null;
  var size_asked = null;
  var size_encoded = null;
  var bitrate = 0;
  var decoder_config = null;
  var key_at = -Infinity;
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
  // need not keep step with this one. The rate limit goes by that
  // timestamp all the same, since it needs only the gaps between frames
  // (allowed()). Each frame is closed as soon as it is drawn or skipped,
  // since an open one holds its camera buffer.
  //
  // Chromium drops a frame unclosed when a track stops while a read waits
  // and that read's frame is on its way, and warns when it collects one. So
  // a ring ends its reader with no read waiting: `reads` goes false, the
  // read that waits takes its frame, and no other follows. `read_ended`
  // settles then, or when the track ends.
  //
  // While the page stalls no read runs, and the track's processor holds
  // the frames that come meanwhile, up to its buffer, dropping the oldest.
  // With a buffer of 2 frames, #756's probe saw the ring miss frames the
  // track delivered, most of them in gaps of 150 ms or more between its
  // reads, older than the frames it read after the gap
  // (plan/notes/livestream-ring-probe.patch, its run with
  // PROBE_LOG=var/probe-756/probe1.jsonl, read with --delivered). It holds
  // TRACK_BUFFER_MS of the frames that come, the owner's choice
  // (https://github.com/PorkChopExpress86/derbynet/issues/756#issuecomment-7666004537):
  // at the ring's rate or the track's, whichever is faster, where the
  // track gives its rate when the ring is made, as a camera of this
  // browser's own does; and at REPLAY_MAX_FPS, the Frame rate picker's
  // highest (REPLAY_FRAME_RATES), where it gives none, as a
  // MediaStreamTrackGenerator's does not, nor a livestream's before its
  // first frame (probe_756_settings.py in the same patch); a rate no
  // camera has counts as none (track_frame_rate(), #853). The longest gap
  // between the ring's reads that run saw, 988 ms, at 60 fps is
  // 988 * 60 / 1000 = 59.3 frames, under the 60 one second holds. A frame
  // it holds keeps its camera buffer open until it is read.
  var TRACK_BUFFER_MS = 1000;
  var reads = false;
  var read_ended = Promise.resolve();
  function read_track_frames() {
    var track = stream.getVideoTracks()[0];
    var track_rate = track_frame_rate(track.getSettings());
    var buffer_fps = track_rate ? Math.max(frame_rate, track_rate) : REPLAY_MAX_FPS;
    var reader = new MediaStreamTrackProcessor(
      {track: track, maxBufferSize: Math.ceil(buffer_fps * TRACK_BUFFER_MS / 1000)}).readable.getReader();
    reads = true;
    read_ended = new Promise(function (ended) {
      (function read_next() {
        reader.read().then(function (result) {
          if (result.done) return ended();
          try {
            var now = performance.now();
            if (read_at) gaps = [gaps[1], now - read_at];
            read_at = now;
            if (recording && allowed(result.value.timestamp / 1000)) capture(now, result.value);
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
  // Lets a frame at `ts` ms through at most once each interval_ms, and
  // BURST at once. A frame of the track goes by its capture timestamp
  // (#753): the frames a camera delivers while the page stalls are read one
  // after another once it runs, and by read time the ring refused all but
  // BURST of them, though they were captured a frame apart (#750's probe,
  // plan/notes/livestream-ring-probe.patch). A timestamp that goes back,
  // as a sender's restart can, gives back the whole allowance
  // (test_replay_ring_rate.py). A frame the video presents
  // (watch_camera_frames) goes by when the page sees it, as before: a video
  // presents one of a pair of frames that come within a rendering step
  // (#664, the comment at the top of this file), so frames that come
  // bunched do not all reach that path.
  var BURST = 2;
  var allowance = BURST;
  var allowed_at = 0;
  function allowed(ts) {
    allowance = ts < allowed_at ? BURST : Math.min(BURST, allowance + (ts - allowed_at) / interval_ms);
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

  // The video's own clones of the stream's tracks (copy_of).
  var copy = copy_of(stream);
  offscreen_video.srcObject = copy;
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
    if (settings.width && offscreen_video.width != settings.width) {
      offscreen_video.width = settings.width;
      did_resize = true;
    }
    if (settings.height && offscreen_video.height != settings.height) {
      offscreen_video.height = settings.height;
      did_resize = true;
    }
    if (did_resize) {
      logstream('Stream resized to ' + settings.width + 'x' + settings.height);
      if (resizing_callback) resizing_callback(offscreen_video.width, offscreen_video.height);
    }
  }

  function fail(text) {
    console.log('CFB ' + now_msg + ': ' + text);
    error_callback(text);
  }

  // Sets the encoder up for frames of `width` by `height`, at
  // REPLAY_BITS_PER_PIXEL. Frames that come while the codec is chosen are
  // dropped.
  function configure_encoder(width, height) {
    var size = {width: width, height: height};
    var rate = Math.round(REPLAY_BITS_PER_PIXEL * width * height * frame_rate);
    size_asked = size;
    choose_replay_config(Object.assign({bitrate: rate, framerate: frame_rate, latencyMode: 'realtime'},
                                       size)).then(function (config) {
      if (size_asked !== size) return;
      if (!config) {
        fail('This browser cannot encode ' + width + ' × ' + height + ' for replay.');
        return;
      }
      try {
        if (!encoder) encoder = new VideoEncoder({output: keep_chunk, error: encoder_failed});
        encoder.configure(config);
        size_encoded = size;
        bitrate = rate;
        key_at = -Infinity;
      } catch (error) {
        encoder_failed(error);
      }
    });
  }

  // A hardware encoder may refuse a size or rate that isConfigSupported
  // took (#665). The encoder is closed then, and the ring keeps nothing
  // until the stream's size changes, so the camera test's ring rate fails.
  function encoder_failed(error) {
    encoder = null;
    fail('The replay encoder stopped at ' + size_asked.width + ' × ' + size_asked.height +
         ' (' + error.message + ').');
  }

  function keep_chunk(chunk, metadata) {
    if (metadata.decoderConfig) decoder_config = metadata.decoderConfig;
    if (chunk.type == 'key') groups.push({config: decoder_config, chunks: [], bytes: 0});
    var group = groups[groups.length - 1];
    if (!group) return;
    var time = chunk.timestamp / 1000;
    group.chunks.push({chunk: chunk, time: time});
    group.bytes += chunk.byteLength;
    bytes_held += chunk.byteLength;
    ++captured;
    while (groups.length > 1 && groups[1].chunks[0].time <= time - length_ms) {
      bytes_held -= groups.shift().bytes;
    }
  }

  function encode(frame, ts) {
    if (!size_asked || size_asked.width != frame.displayWidth ||
        size_asked.height != frame.displayHeight) {
      configure_encoder(frame.displayWidth, frame.displayHeight);
      return;
    }
    if (!encoder || size_encoded !== size_asked || encoder.encodeQueueSize >= ENCODE_QUEUE_MAX) return;
    var key = ts - key_at >= REPLAY_KEYFRAME_MS;
    if (key) key_at = ts;
    encoder.encode(frame, {keyFrame: key});
  }

  // Encodes a frame of `source`, a VideoFrame or the ring's video, stamped
  // with `ts`.
  function capture(ts, source) {
    if (!records) return;
    try {
      fit_to_stream();
      if (source === offscreen_video &&
          offscreen_video.readyState < offscreen_video.HAVE_CURRENT_DATA) return;
      var frame = new VideoFrame(source, {timestamp: Math.round(ts * 1000)});
      try {
        captured_at = ts;
        encode(frame, ts);
      } finally {
        frame.close();
      }
    } catch (error) {
      console.log('CFB ' + now_msg + ' caught error ' + error.message);
    }
  }

  function recording_callback(ts) {
    report_fps(ts, 'rec ');
    if (!recording) return;

    if (ts - captured_at >= interval_ms) {
      if (offscreen_video.readyState >= offscreen_video.HAVE_CURRENT_DATA) {
        framed_at = ts;
      } else if (!reads_track && ts - framed_at >= STALL_MS) {
        logstream('No camera frame for ' + STALL_MS + ' ms, so the ring starts its video again');
        framed_at = ts;
        stop_copy(offscreen_video, copy);
        copy = copy_of(stream);
        offscreen_video.srcObject = copy;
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

  // For the camera test (#664): the encoded bytes the ring holds; the
  // chunks it has kept since it was made; and whether those count camera
  // frames, not animation frames. And the time of its oldest chunk, or
  // null, and the encoder's bitrate, which the upload records at.
  this.bytes_held = function () { return bytes_held; };
  this.frames_captured = function () { return captured; };
  this.counts_camera_frames = function () { return counts_camera_frames; };
  this.oldest = function () { return groups.length ? groups[0].chunks[0].time : null; };
  this.bitrate = function () { return bitrate; };

  // Starts a recording with an empty ring, its first frame a keyframe.
  this.start_recording = function () {
    groups = [];
    bytes_held = 0;
    key_at = -Infinity;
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
    stop_copy(offscreen_video, copy);
    offscreen_video.remove();
    if (encoder) encoder.close();
    encoder = null;
  };

  this.width = function () { return offscreen_video.width; };
  this.height = function () { return offscreen_video.height; };

  // The chunks a clip from `start` to `end` decodes, oldest first, each
  // with its group's decoder config: from the keyframe at or before
  // `start`, or the oldest kept, to the last chunk at or before `end`.
  function clip_chunks(start, end) {
    var from = 0;
    groups.forEach(function (group, i) { if (group.chunks[0].time <= start) from = i; });
    var found = [];
    groups.slice(from).forEach(function (group) {
      group.chunks.forEach(function (c) {
        if (c.time <= end) found.push({chunk: c.chunk, time: c.time, config: group.config});
      });
    });
    return found;
  }

  // Plays the frames recorded from options.start to options.end on
  // `canvas`, options.repeat times at options.rate percent of real time.
  // Each showing decodes the clip again, at most DECODE_AHEAD frames ahead
  // of the one shown, and closes each frame once drawn or passed, so the
  // page never holds the clip decoded. on_precanvas(canvas) is called once
  // with the offscreen canvas each frame is drawn on first, at the clip's
  // size, on_playback_finished after each showing, and on_done at the end.
  this.playback = function (canvas, options) {
    var clip = clip_chunks(options.start, options.end);
    var shown = clip.filter(function (c) { return c.time >= options.start; });
    var played = {
      frames: shown.length,
      first: shown.length ? shown[0].time : null,
      last: shown.length ? shown[shown.length - 1].time : null,
    };
    if (shown.length == 0) {
      console.log('No captured frames! (' + now_msg + ')');
      if (options.on_done) options.on_done();
      return played;
    }

    var context = canvas.getContext('2d');
    var pre_canvas = document.createElement('canvas');
    var pre_context = pre_canvas.getContext('2d');
    var draw = null;

    var rate = options.rate || 100;
    var repeat = options.repeat || 1;
    var rpt = 0;
    var decoder;
    var config;
    var next;
    // Frames sent to the decoder and not yet out of it.
    var decoding;
    var ready;
    var flushed;
    var failed;
    var playback_start_time;

    function decoded(frame) {
      --decoding;
      if (frame.timestamp / 1000 < played.first) frame.close(); else ready.push(frame);
      feed();
    }

    function feed() {
      while (next < clip.length && ready.length + decoding < DECODE_AHEAD) {
        var c = clip[next++];
        if (c.config !== config) {
          config = c.config;
          decoder.configure(config);
        }
        decoder.decode(c.chunk);
        ++decoding;
      }
      if (next == clip.length && flushed === null) {
        flushed = false;
        decoder.flush().then(function () { flushed = true; }, function () {});
      }
    }

    function show(frame) {
      if (!draw) {
        pre_canvas.width = frame.displayWidth;
        pre_canvas.height = frame.displayHeight;
        var scale = Math.min(canvas.width / pre_canvas.width, canvas.height / pre_canvas.height);
        draw = {width: pre_canvas.width * scale, height: pre_canvas.height * scale};
        draw.x = (canvas.width - draw.width) / 2;
        draw.y = (canvas.height - draw.height) / 2;
        if (options.on_precanvas) options.on_precanvas(pre_canvas);
      }
      try {
        pre_context.drawImage(frame, 0, 0, pre_canvas.width, pre_canvas.height);
        context.drawImage(pre_canvas, draw.x, draw.y, draw.width, draw.height);
      } catch (e) {
        console.log('Playback draw failed', e);
      }
    }

    function start_showing() {
      next = 0;
      decoding = 0;
      ready = [];
      config = null;
      flushed = null;
      failed = false;
      playback_start_time = null;
      decoder = new VideoDecoder({
        output: decoded,
        error: function (e) {
          console.log('Playback decode failed', e);
          failed = true;
        },
      });
      feed();
      requestAnimationFrame(playback_callback);
    }

    // The clock starts at the first frame decoded, so a clip that starts
    // late in its group still shows its first frame.
    function playback_callback(ts) {
      report_fps(ts, 'play ');
      if (!failed) feed();
      if (playback_start_time === null && ready.length) playback_start_time = ts;
      var goal = playback_start_time === null ? -Infinity
        : played.first + (ts - playback_start_time) * rate / 100;
      var frame = null;
      while (ready.length && ready[0].timestamp / 1000 <= goal) {
        if (frame) frame.close();
        frame = ready.shift();
      }
      if (frame) {
        show(frame);
        frame.close();
      }
      if (!failed && (goal <= played.last || !flushed || ready.length)) {
        requestAnimationFrame(playback_callback);
        return;
      }
      ready.forEach(function (f) { f.close(); });
      ready = [];
      if (decoder.state != 'closed') decoder.close();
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
