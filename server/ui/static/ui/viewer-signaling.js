// The replay page's side of the remote camera (#53), ported from
// website/js/viewer-signaling.js. The viewer solicits the camera
// `camera-replay` with the size it wants, answers the camera's offer, and
// hands the received track to `stream_cb`.
//
// The ICE servers come from the `replay_ice_servers` setting
// (`g_replay_config.ice_servers`); PHP hardcodes Google's STUN server, and
// an empty setting means host candidates only, for a LAN with no internet.
'use strict';

function replay_rtc_configuration() {
  var config = window.g_replay_config || {};
  return {iceServers: config.ice_servers || []};
}

// viewer_id identifies this viewer. ideal is the size the viewer wants:
// width, height and, from the setup screen, frameRate.
function RemoteCamera(viewer_id, ideal, stream_cb) {
  var pc = new RTCPeerConnection(replay_rtc_configuration());
  // Once closed, a message that comes late builds no connection and hands
  // over no stream.
  var closed = false;
  // The camera test's request for the camera's figures still waiting for
  // its answer (#664), and what resolves it.
  var pending_stats = null;
  var on_stats = null;

  // Messages are handled one at a time: an offer's answer is set before the
  // next offer is read. PHP handled them at once (viewer-signaling.js:17-55),
  // and two offers in one poll's reply failed to set the second answer
  // (#64 C54).
  var handled = Promise.resolve();
  var poller = new MessagePoller(viewer_id, function (msg) {
    if (closed) return;
    handled = handled.then(function () { return closed ? null : on_message(msg); })
      .catch(function (e) { logstream('Signaling failed: ' + e); });
  });

  function on_message(msg) {
      if (msg.type == 'offer') {
        logrcvd('offer');
        if (!pc) {
          pc = new RTCPeerConnection(replay_rtc_configuration());
        }
        pc.onnegotiationneeded = function () {
          logstream('NEGOTIATION NEEDED');
        };
        pc.onicecandidate = function (event) {
          if (event.candidate && !closed) {
            logsent('ice-candidate');
            poller.send_message({recipient: 'camera-replay',
                                 type: 'ice-candidate',
                                 from: viewer_id,
                                 candidate: event.candidate.toJSON()});
          }
        };
        pc.ontrack = function (event) {
          if (closed) return;
          var wh = event.track.getSettings();
          logstream('ontrack with ' + wh.width + 'x' + wh.height +
                    ' (' + event.streams.length + ' streams)');
          var s = new MediaStream();
          s.addTrack(event.track);
          stream_cb(s);
        };

        return pc.setRemoteDescription(new RTCSessionDescription(msg.sdp))
          .then(function () { return pc.createAnswer(); })
          .then(function (answer) { return pc.setLocalDescription(answer); })
          .then(function () {
            logsent('answer');
            poller.send_message({recipient: 'camera-replay',
                                 type: 'answer',
                                 from: viewer_id,
                                 sdp: pc.localDescription.toJSON()});
          });
      } else if (msg.type == 'ice-candidate') {
        if (!pc) {
          pc = new RTCPeerConnection(replay_rtc_configuration());
          logstream('UNEXPECTED ICE CANDIDATE');
        }
        if (msg.from != 'camera-replay') {
          console.log('ICE candidate from unknown sender ' + msg.from);
          return;
        }
        logrcvd('ice-candidate');
        return pc.addIceCandidate(new RTCIceCandidate(msg.candidate));
      } else if (msg.type == 'stats') {
        logrcvd('stats');
        if (on_stats) on_stats(msg.stats || {});
      } else if (msg.type == 'solicitation') {
        // A broadcast solicitation, meant for the camera.
      } else {
        console.error('Unrecognized message ', msg);
      }
  }

  var pcstate = '';
  var nag = setInterval(function () {
    if (pc) {
      if (pc.connectionState != pcstate) {
        logstream('State ' + pc.connectionState);
        pcstate = pc.connectionState;
      }
      if (pc.connectionState == 'disconnected') {
        pc.close();
        pc = null;
      }
    }

    if (pc == null || pc.connectionState != 'connected') {
      logsent('solicitation (nag) ' + (pc == null ? 'disconnected' : pc.connectionState) +
              ' ' + ideal.width + 'x' + ideal.height);
      poller.send_message({recipient: 'camera-replay', type: 'solicitation',
                           from: viewer_id, ideal: ideal});
    }
  }, 5000);

  logsent('solicitation ' + ideal.width + 'x' + ideal.height);
  poller.send_message({recipient: 'camera-replay', type: 'solicitation',
                       from: viewer_id, ideal: ideal});

  // The connection now, or null between connections, for the camera test's
  // link figures (#664).
  this.connection = function () { return pc; };

  // Asks the camera for its sender's figures, which only it knows: what
  // limits its encoder and the bitrate it estimates it can send (#664).
  // Resolves to its answer, or null after `ms`. A request made while one
  // waits shares its answer, which says how the camera sends now, whoever
  // asked.
  this.camera_stats = function (ms) {
    if (!poller) return Promise.resolve(null);
    if (pending_stats) return pending_stats;
    pending_stats = new Promise(function (resolve) {
      var timer = setTimeout(function () { on_stats(null); }, ms);
      on_stats = function (stats) {
        clearTimeout(timer);
        on_stats = null;
        pending_stats = null;
        resolve(stats);
      };
      logsent('stats');
      poller.send_message({recipient: 'camera-replay', type: 'stats', from: viewer_id});
    });
    return pending_stats;
  };

  // Says bye first, so the camera no longer counts this viewer's size
  // (D157). The connection closes, and its track ends, once
  // `before_closing` settles, if one is given.
  this.close = function (before_closing) {
    closed = true;
    logstream('------------ closed -----------------');
    if (poller) {
      logsent('bye');
      poller.send_message({recipient: 'camera-replay', type: 'bye', from: viewer_id});
      poller.close();
    }
    poller = null;
    clearInterval(nag);
    var connection = pc;
    pc = null;
    if (connection) {
      Promise.resolve(before_closing).then(function () { connection.close(); });
    }
  };
}
