// The remote camera's side of the WebRTC signaling (#53), ported from
// website/js/camera-signaling.js. The camera is the recipient
// `camera-replay`; each viewer that solicits it gets a ViewClient, which
// offers the camera's stream to that viewer.
//
// Create one ViewClientManager and call its setstream() with the stream to
// send. The ICE servers come from the `replay_ice_servers` setting
// (`replay_rtc_configuration()` in viewer-signaling.js's place, defined here
// too since the camera page loads only this file).
'use strict';

function camera_rtc_configuration() {
  var config = window.g_replay_config || {};
  return {iceServers: config.ice_servers || []};
}

function camera_sent(viewer, key) {
  logsent(viewer + ': ' + key);
}
function camera_received(viewer, key) {
  logrcvd(viewer + ': ' + key);
}

function ice_candidate_key(candidate) {
  return 'ice ' + candidate.protocol + ' ' + candidate.address + ':' + candidate.port +
    ' (' + candidate.type + ')';
}

// Each viewer's video keeps its frame rate and gives up size under load,
// capped by the codec negotiated (D158, D160). With the browser's
// defaults, Chrome may lower the frame rate under load, and a replay at
// half speed shows half as many. A track with no frame rate a camera has
// (track_frame_rate()) is capped as for the Frame rate picker's highest: a
// cap of 0, which none, 0 or an infinite one gave, sent no video (#853,
// test_replay_odd_rates.py::
// test_the_camera_sends_video_when_its_track_gives_no_rate_a_camera_has).
function set_send_parameters(sender) {
  var settings = sender.track.getSettings();
  var size = {width: settings.width, height: settings.height,
              frameRate: track_frame_rate(settings) || REPLAY_FRAME_RATES[REPLAY_FRAME_RATES.length - 1]};
  var params = sender.getParameters();
  // Safari gives a sender no encodings before negotiation; the answer
  // sets them again. libwebrtc sends the first of params.codecs, which the
  // answer fills.
  if (!params.encodings || !params.encodings.length) return Promise.resolve();
  var codec = params.codecs && params.codecs.length ? params.codecs[0].mimeType : '';
  params.degradationPreference = 'maintain-framerate';
  var bitrate = send_bitrate(size, codec);
  params.encodings.forEach(function (encoding) {
    if (Number.isFinite(bitrate) && bitrate > 0) encoding.maxBitrate = bitrate;
  });
  return sender.setParameters(params);
}

// VP9 gives the better picture at one bitrate (D160). A viewer with no VP9
// gets the codec the browser ranks first.
function rank_vp9_before_vp8(transceiver) {
  if (!transceiver.setCodecPreferences || !RTCRtpSender.getCapabilities) return;
  var codecs = RTCRtpSender.getCapabilities('video').codecs;
  function is(name) {
    return function (codec) { return codec.mimeType.toLowerCase() == 'video/' + name; };
  }
  var vp8 = codecs.findIndex(is('vp8'));
  if (vp8 < 0) return;
  var late_vp9 = codecs.filter(function (codec, i) { return i > vp8 && is('vp9')(codec); });
  var rest = codecs.filter(function (codec) { return late_vp9.indexOf(codec) < 0; });
  transceiver.setCodecPreferences(rest.slice(0, vp8).concat(late_vp9, rest.slice(vp8)));
}

// A viewer that has not connected this long after it solicited is gone
// (#664): a replay page closed with its solicitation still unread leaves
// an offer nobody answers, and its connection stays `new`, never `failed`.
// A live viewer still connecting nags again within 5 s, and comes back.
var VIEWER_CONNECT_MS = 20000;

// A ViewClient is a remote viewer that wants the camera's stream.
function ViewClient(recipient, poller, on_gone) {
  var pc = new RTCPeerConnection(camera_rtc_configuration());
  var connect_timer = setTimeout(on_gone, VIEWER_CONNECT_MS);

  pc.onconnectionstatechange = function () {
    if (pc.connectionState == 'connected') clearTimeout(connect_timer);
    if (pc.connectionState == 'failed' || pc.connectionState == 'closed') on_gone();
  };

  pc.onicecandidate = function (event) {
    if (event.candidate) {
      camera_sent(recipient, ice_candidate_key(event.candidate));
      poller.send_message({recipient: recipient,
                           type: 'ice-candidate',
                           from: 'camera-replay',
                           candidate: event.candidate.toJSON()});
    }
  };

  function send_offer() {
    camera_sent(recipient, 'offer');
    poller.send_message({recipient: recipient,
                         type: 'offer',
                         from: 'camera-replay',
                         sdp: pc.localDescription.toJSON()});
  }

  pc.onnegotiationneeded = function () {
    logstream('onnegotiation');
    pc.setLocalDescription().then(send_offer).catch(failed);
  };

  this.connection = pc;

  var senders = [];
  this.setstream = function (stream) {
    // A new stream replaces the tracks of the one before, so a viewer keeps
    // one video track when the camera reopens at a new size.
    senders.forEach(function (sender) { pc.removeTrack(sender); });
    senders = stream.getTracks().map(function (track) {
      return pc.addTrack(track, stream);
    });
    pc.getTransceivers().forEach(function (transceiver) {
      if (transceiver.sender.track && transceiver.sender.track.kind == 'video') rank_vp9_before_vp8(transceiver);
    });
    set_video_parameters();
  };

  function set_video_parameters() {
    senders.forEach(function (sender) {
      if (sender.track && sender.track.kind == 'video') set_send_parameters(sender).catch(failed);
    });
  }

  function failed(e) { logstream('Signaling failed: ' + e); }

  // The video sender's figures, which only the camera knows, for the camera
  // test (#664): what limits its encoder and the bitrate it estimates the
  // link can carry. Names are WebRTC's.
  function send_stats() {
    var sender = senders.filter(function (s) { return s.track && s.track.kind == 'video'; })[0];
    (sender ? sender.getStats() : Promise.resolve(new Map())).then(function (report) {
      var stats = {};
      var pairs = {};
      var pair_id = null;
      report.forEach(function (stat) {
        if (stat.type == 'outbound-rtp' && stat.kind == 'video') {
          stats.qualityLimitationReason = stat.qualityLimitationReason;
        }
        if (stat.type == 'candidate-pair') pairs[stat.id] = stat;
        if (stat.type == 'transport' && stat.selectedCandidatePairId) pair_id = stat.selectedCandidatePairId;
      });
      var pair = pairs[pair_id] || {};
      stats.availableOutgoingBitrate = pair.availableOutgoingBitrate;
      camera_sent(recipient, 'stats');
      poller.send_message({recipient: recipient, type: 'stats', from: 'camera-replay', stats: stats});
    }).catch(failed);
  }

  this.on_message = function (msg) {
    if (msg.type == 'stats') {
      camera_received(recipient, 'stats');
      send_stats();
    } else if (msg.type == 'answer') {
      camera_received(recipient, 'answer');
      // An answer to an offer a newer one replaced is refused, and the
      // viewer answers the newer one.
      pc.setRemoteDescription(new RTCSessionDescription(msg.sdp)).then(set_video_parameters, failed);
    } else if (msg.type == 'ice-candidate') {
      var candidate = new RTCIceCandidate(msg.candidate);
      camera_received(recipient, ice_candidate_key(candidate));
      pc.addIceCandidate(candidate).catch(failed);
    } else if (msg.type == 'solicitation') {
      // The viewer nags every 5 s until it connects. PHP's camera logged
      // the nag as unrecognized (camera-signaling.js:66-77), so a viewer
      // that lost its connection never got a new offer; this one offers
      // again once the last offer is settled (#64 C54).
      if (pc.connectionState != 'connected' && pc.signalingState == 'stable') {
        this.read_ideal(msg);
        this.convey_offer();
      }
    } else {
      logrcvd('UNRECOGNIZED ' + JSON.stringify(msg));
      console.error('Unrecognized message for camera:', msg);
    }
  };

  var ideal = {width: 0, height: 0, frameRate: 0};
  this.on_solicitation = function (msg) {
    logrcvd('solicitation');
    this.read_ideal(msg);
    // With a stream, adding its tracks already asked for an offer
    // (onnegotiationneeded). PHP offered twice (camera-signaling.js:45-55
    // and :94), and the two offers raced at the viewer (#64 C54).
    if (senders.length == 0) this.convey_offer();
  };
  this.read_ideal = function (msg) {
    if (msg.ideal) {
      // Sent as form fields, so each number arrives as text.
      ideal = {width: Number(msg.ideal.width) || 0,
               height: Number(msg.ideal.height) || 0,
               frameRate: Number(msg.ideal.frameRate) || 0};
    }
  };
  this.ideal = function () { return ideal; };

  this.convey_offer = function () {
    pc.createOffer()
      .then(function (offer) { return pc.setLocalDescription(offer); })
      .then(send_offer)
      .catch(failed);
  };
}

// Owns the ViewClients and hands each message to its viewer's client.
// `on_viewers_changed` reopens the camera at the viewers' largest ideal
// size. A viewer leaves with a `bye`, when its connection fails or
// closes, or when it never connects (VIEWER_CONNECT_MS), and no longer
// counts toward that size (D157, #664); PHP keeps every viewer it has
// seen, so its camera never reopens smaller
// (website/js/camera-signaling.js:117-165).
function ViewClientManager(on_viewers_changed) {
  var dispatcher = {};  // viewer id => ViewClient
  var gone = {};
  var current_stream = null;
  var this_manager = this;

  function known(viewer) { return Object.prototype.hasOwnProperty.call(dispatcher, viewer); }

  function drop(viewer, client) {
    if (!known(viewer) || dispatcher[viewer] !== client) return;
    var before = this_manager.ideal();
    logrcvd(viewer + ' left');
    delete dispatcher[viewer];
    client.connection.close();
    var after = this_manager.ideal();
    if (Object.keys(dispatcher).length &&
        (after.width != before.width || after.height != before.height ||
         after.frameRate != before.frameRate)) {
      on_viewers_changed();
    }
  }

  var poller = new MessagePoller(
    'camera-replay',
    function (msg) {
      if (msg.type == 'bye') {
        logrcvd('bye from ' + msg.from);
        gone[msg.from] = true;
        if (known(msg.from)) drop(msg.from, dispatcher[msg.from]);
      } else if (known(msg.from)) {
        dispatcher[msg.from].on_message(msg);
      } else if (msg.type != 'solicitation') {
        console.log('Received non-solicitation message from unknown sender: ', msg);
      } else if (Object.prototype.hasOwnProperty.call(gone, msg.from)) {
        logrcvd('Solicitation from ' + msg.from + ', which said bye, ignored');
      } else {
        logrcvd('Solicitation received from ' + msg.from);
        var viewer = msg.from;
        var client = new ViewClient(viewer, poller, function () { drop(viewer, client); });
        if (current_stream) client.setstream(current_stream);
        dispatcher[viewer] = client;
        client.on_solicitation(msg);
        on_viewers_changed();
      }
    });

  this.each_client = function (cb) {
    Object.keys(dispatcher).forEach(function (k) { cb(dispatcher[k]); });
  };

  this.setstream = function (stream) {
    current_stream = stream;
    this.each_client(function (vc) { vc.setstream(stream); });
  };

  // The largest size any viewer solicited.
  this.ideal = function () {
    var ideal = {width: 0, height: 0, frameRate: 0};
    this.each_client(function (vc) {
      var i = vc.ideal();
      ideal.width = Math.max(ideal.width, i.width);
      ideal.height = Math.max(ideal.height, i.height);
      ideal.frameRate = Math.max(ideal.frameRate, i.frameRate);
    });
    return ideal;
  };
}
