// The cap on each viewer's video, in bits per pixel per frame, by the codec
// its link negotiated (D158, D160).
'use strict';

var SEND_BITS_PER_PIXEL = {'video/vp9': 0.06};
var DEFAULT_BITS_PER_PIXEL = 0.1;

function send_bitrate(size, codec) {
  var bits = SEND_BITS_PER_PIXEL[(codec || '').toLowerCase()] || DEFAULT_BITS_PER_PIXEL;
  return Math.round(bits * size.width * size.height * size.frameRate);
}
