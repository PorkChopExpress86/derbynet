// The link to this server over https, for a page that plain HTTP leaves with
// no camera or serial port (#873): the timer's no-serial page, the replay
// page and the Remote Camera page.
//
// The code is in a file of its own, and the replay pages load it after
// video-device-picker.js, for the browser that still holds the scripts of an
// older server: static files carry no version, so it can go on using those,
// and an old picker brings a show_no_camera_warning() of its own, which this
// one replaces
// (test_https_links.py::test_the_link_is_right_beside_a_picker_from_before).
'use strict';

// The port DERBYNET_HTTPS_PORT publishes, from this script's own tag.
var HTTPS_PORT = document.currentScript.dataset.httpsPort;

// `path` over https on the host name this page was opened by, with no port
// when it is 443.
function https_link(path) {
  return 'https://' + window.location.hostname + (HTTPS_PORT == '443' ? '' : ':' + HTTPS_PORT) + path;
}

// The no-camera warning: the browser gives no camera to a page that is not
// a secure context, so plain http:// links to the https:// address, as
// replay.php:244-247 and camera.php:65-68 do, but on the port .env names.
function show_no_camera_warning(warning) {
  warning.hidden = false;
  if (window.location.protocol == 'http:') {
    var https_url = https_link(window.location.pathname);
    var p = document.createElement('p');
    p.append('You may need to switch to ');
    var a = document.createElement('a');
    a.href = https_url;
    a.textContent = https_url;
    a.className = 'break-words font-medium text-accent underline underline-offset-2';
    p.appendChild(a);
    warning.appendChild(p);
  }
}
