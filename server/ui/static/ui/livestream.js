// A camera's RTMP livestream for the replay page (#736), over WebRTC with
// WHEP. The offer goes to this server's `/livestream/whep`, which forwards
// it to the media service for the stream key's path, so the page never
// holds the key (racing/services/livestream.py).
//
// The page asks again every LIVESTREAM_RETRY_MS while no camera publishes
// (the server answers 204), and once a stream it played stops: the
// media service then ends the session, and the connection goes
// `disconnected` about 5.6 s after the last frame in Chromium (#736's probe).
// One offer is out at a time. `waiting_cb` runs at each loss, so the page
// shows its waiting text again; `stream_cb` gets the stream at its first
// packet, so a stream the media service will not send over WebRTC, such as
// H.264 with B-frames, leaves the waiting text up.
'use strict';

var LIVESTREAM_RETRY_MS = 2000;
// The media service is on the LAN, so host candidates are all it needs,
// and they gather at once; this bounds a slow gathering.
var LIVESTREAM_GATHER_MS = 2000;

function Livestream(url, csrf_token, stream_cb, waiting_cb) {
  var pc = null;
  // The Location of the WHEP session of `pc`, for its DELETE.
  var session = null;
  var closed = false;
  var retry = 0;

  function end_session() {
    if (!session) return;
    fetch(session, {method: 'DELETE', headers: {'X-CSRFToken': csrf_token}})
      .catch(function () {});
    session = null;
  }

  // Only again() drops, for the connection of now, so `pc` is one.
  function drop() {
    var old = pc;
    pc = null;
    end_session();
    old.close();
  }

  function again() {
    if (closed) return;
    drop();
    waiting_cb();
    clearTimeout(retry);
    retry = setTimeout(connect, LIVESTREAM_RETRY_MS);
  }

  function gathered(connection) {
    return new Promise(function (resolve) {
      if (connection.iceGatheringState == 'complete') return resolve();
      connection.addEventListener('icegatheringstatechange', function () {
        if (connection.iceGatheringState == 'complete') resolve();
      });
      setTimeout(resolve, LIVESTREAM_GATHER_MS);
    });
  }

  function connect() {
    if (closed) return;
    var mine = new RTCPeerConnection({iceServers: []});
    pc = mine;
    mine.addTransceiver('video', {direction: 'recvonly'});
    mine.ontrack = function (event) {
      var track = event.track;
      function ready() {
        if (pc !== mine || closed) return;
        logstream('Livestream track ' + track.id);
        stream_cb(new MediaStream([track]));
      }
      if (track.muted) track.addEventListener('unmute', ready, {once: true});
      else ready();
    };
    mine.onconnectionstatechange = function () {
      if (pc !== mine) return;
      logstream('Livestream ' + mine.connectionState);
      if (mine.connectionState == 'disconnected' || mine.connectionState == 'failed') again();
    };
    mine.createOffer()
      .then(function (offer) { return mine.setLocalDescription(offer); })
      .then(function () { return gathered(mine); })
      .then(function () {
        if (pc !== mine) return null;
        return fetch(url, {method: 'POST', body: mine.localDescription.sdp,
                           headers: {'Content-Type': 'application/sdp', 'X-CSRFToken': csrf_token}});
      })
      .then(function (reply) {
        if (!reply) return null;
        if (reply.status != 201) throw new Error('the server answered ' + reply.status);
        var location = reply.headers.get('Location');
        if (pc !== mine) {
          // Closed or replaced while the offer was out: its session goes too.
          if (location) fetch(location, {method: 'DELETE', headers: {'X-CSRFToken': csrf_token}})
            .catch(function () {});
          return null;
        }
        session = location;
        return reply.text().then(function (sdp) {
          if (pc === mine) return mine.setRemoteDescription({type: 'answer', sdp: sdp});
        });
      })
      .catch(function (e) {
        if (pc !== mine) return;
        logstream('Livestream: ' + e);
        again();
      });
  }

  // The connection now, or null between connections, for the camera test's
  // link figures, as RemoteCamera's.
  this.connection = function () { return pc; };

  // The camera's own figures, which a livestream does not send.
  this.camera_stats = null;

  // The connection closes, and its track ends, once `before_closing`
  // settles, if one is given, as RemoteCamera's close() does.
  this.close = function (before_closing) {
    closed = true;
    clearTimeout(retry);
    end_session();
    var connection = pc;
    pc = null;
    if (connection) {
      Promise.resolve(before_closing).then(function () { connection.close(); });
    }
  };

  connect();
}
