// The remote camera caps each viewer's video at so many bits per pixel per
// frame, by the codec its link negotiated (D158, D160): VP9 at 0.06, 1.7
// Mbps at 1280x720 at 30 fps, which in a probe gave the picture VP8 gives
// at 0.1; any other codec at 0.1, 2.8 Mbps. camera-signaling.js caps its senders
// with it and the camera test (#664) compares it with the camera's own
// estimate of the link. The replay ring (#665) encodes at the 0.1 of a
// stream with no codec named.
'use strict';

var SEND_BITS_PER_PIXEL = {'video/vp9': 0.06};
var DEFAULT_BITS_PER_PIXEL = 0.1;

function send_bitrate(size, codec) {
  var bits = SEND_BITS_PER_PIXEL[(codec || '').toLowerCase()] || DEFAULT_BITS_PER_PIXEL;
  return Math.round(bits * size.width * size.height * size.frameRate);
}
