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
// at 0.1 bits per pixel per frame of the stream sent (#664): 2.8 Mbps at
// 1280x720 at 30 fps. With the browser's defaults, Chrome may lower the
// frame rate under load, and a replay at half speed shows half as many.
var SEND_BITS_PER_PIXEL = 0.1;

function set_send_parameters(sender) {
  var settings = sender.track.getSettings();
  var params = sender.getParameters();
  // Safari gives a sender no encodings before negotiation; the answer
  // sets them again.
  if (!params.encodings || !params.encodings.length) return Promise.resolve();
  params.degradationPreference = 'maintain-framerate';
  params.encodings.forEach(function (encoding) {
    encoding.maxBitrate = Math.round(SEND_BITS_PER_PIXEL * settings.width * settings.height *
                                     settings.frameRate);
  });
  return sender.setParameters(params);
}

// A ViewClient is a remote viewer that wants the camera's stream. `on_gone`
// is called when its connection fails or closes.
function ViewClient(recipient, poller, on_gone) {
  var pc = new RTCPeerConnection(camera_rtc_configuration());

  pc.onconnectionstatechange = function () {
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
    set_video_parameters();
  };

  function set_video_parameters() {
    senders.forEach(function (sender) {
      if (sender.track && sender.track.kind == 'video') set_send_parameters(sender).catch(failed);
    });
  }

  function failed(e) { logstream('Signaling failed: ' + e); }

  this.on_message = function (msg) {
    if (msg.type == 'answer') {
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
// size. A viewer leaves with a `bye`, or when its connection fails or
// closes, and no longer counts toward that size (D157, #664); PHP keeps
// every viewer it has seen, so its camera never reopens smaller
// (website/js/camera-signaling.js:117-165).
function ViewClientManager(on_viewers_changed) {
  var dispatcher = {};  // viewer id => ViewClient
  var current_stream = null;
  var this_manager = this;

  // With no viewer left, the camera keeps its stream for the next one.
  function drop(viewer) {
    if (!Object.prototype.hasOwnProperty.call(dispatcher, viewer)) return;
    var before = this_manager.ideal();
    logrcvd(viewer + ' left');
    var client = dispatcher[viewer];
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
        drop(msg.from);
      } else if (Object.prototype.hasOwnProperty.call(dispatcher, msg.from)) {
        dispatcher[msg.from].on_message(msg);
      } else if (msg.type != 'solicitation') {
        console.log('Received non-solicitation message from unknown sender: ', msg);
      } else {
        logrcvd('Solicitation received from ' + msg.from);
        var viewer = msg.from;
        var client = new ViewClient(viewer, poller, function () { drop(viewer); });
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
