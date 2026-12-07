// The remote camera sends each viewer's video at 0.1 bits per pixel per
// frame (D158): 2.8 Mbps at 1280x720 at 30 fps. camera-signaling.js caps
// its senders with it, the camera test (#664) compares it with the
// camera's own estimate of the link, and the replay ring encodes at it
// (#665).
'use strict';

var SEND_BITS_PER_PIXEL = 0.1;

function send_bitrate(size) {
  return Math.round(SEND_BITS_PER_PIXEL * size.width * size.height * size.frameRate);
}
