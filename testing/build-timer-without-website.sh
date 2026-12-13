#! /bin/bash
#
# Builds derby-timer.jar and the Electron timer app in TREE, a tree with no
# website/ folder, and fails unless each holds the files the timer loads
# (#765).
#
# Usage: build-timer-without-website.sh <tree>
#
# TREE holds timer/, lib/, templates/ and server/ui/static/timer/, as
# server.yml extracts them:
#   git archive HEAD timer lib templates server/ui/static/timer | tar -x -C TREE
# Needs ant and a JDK (java, jar) on the path.  The jar is then
# TREE/timer/dist/lib/derby-timer.jar, and the app's files are under
# TREE/timer/electron/src/.
#
# `ls` names each file that is missing, and set -e ends the run there.

set -e -E -o pipefail
TREE=$(cd "$1" && pwd)

test ! -e "$TREE/website"
ant -noinput -buildfile "$TREE/timer/build.xml" timer-jar prepare-electron

# The jar's status icons: TimerGui.java loads ok, trouble and unknown.
mkdir -p "$TREE/jar-icons"
cd "$TREE/jar-icons"
jar xf "$TREE/timer/dist/lib/derby-timer.jar" status
ls -l status/ok.png status/trouble.png status/unknown.png status/not_connected.png

# Each CSS file, script and image that templates/timer.html and
# timer/derbynet-timer/src/js/ load and that prepare-electron copies.
cd "$TREE/timer/electron/src"
ls -l \
  css/global.css css/mobile.css css/timer.css \
  js/jquery.js js/jquery-ui.min.js js/mobile.js js/ajax-setup.js js/modal.js \
  js/timer/port_wrapper.js js/timer/ports.js js/timer/profiles.js \
  js/timer/detector.js js/timer/events.js js/timer/result.js \
  js/timer/state_machine.js js/timer/timer_proxy.js js/timer/flags.js \
  js/timer/role_finder.js js/timer/host_poller.js js/timer/logger.js \
  js/timer/prober.js js/timer/remote_start.js js/timer/runtime_conditions.js \
  js/timer/gui.js js/timer/main.js js/timer/serial_port_event_listener.js \
  js/timer/clock-worker.js \
  img/derbynet.png img/status/ok.png img/status/trouble.png \
  img/status/unknown.png img/status/not_connected.png \
  img/timer/trouble-tiny.png
