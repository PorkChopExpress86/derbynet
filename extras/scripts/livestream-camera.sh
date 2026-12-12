#!/usr/bin/env bash
# Turns an RTMP livestream (a DJI action camera streaming through DJI Mimo,
# or any camera or app that can stream RTMP) into a camera that Chrome, and so
# DerbyNet's replay page, can open like a USB webcam. Run it on the machine
# that shows the replay page. Ubuntu or Debian with systemd.
#
# A server run from the README's compose file needs none of this: its media
# service takes the camera's stream, and the replay page offers it as
# Livestream once the settings page's Replay section has a livestream key
# (the replay-livestream-key setting, #736; docs/install-docker.md, "Stream
# from an action camera"). This script is for a replay machine whose server
# runs no media service.
#
#   livestream-camera.sh install    one-time setup; asks for sudo
#   livestream-camera.sh status     is it running, is a stream connected
#   livestream-camera.sh restart    drop the stream and listen again
#   livestream-camera.sh uninstall  remove everything install added
#
# After install, point the camera's livestream at the RTMP address `status`
# prints, start the stream, then open the replay page and choose the camera
# named "DerbyNet livestream". Chrome lists that camera only while a stream
# is arriving.
#
# How it works: the v4l2loopback kernel module provides a virtual camera at
# /dev/video$VIDEO_NR. A systemd user service runs ffmpeg, which listens for
# the stream, decodes it (on the GPU through VA-API when there is one) and
# writes it into the virtual camera at a steady 1920x1080 and 30 fps. The
# service starts when you log in and listens again after each stream ends.
#
# The stream reaches the replay page about 0.8 s late (measured with a DJI
# Osmo Action 5 Pro). Raise the replay post-roll on DerbyNet's settings page
# to about 2 s so each replay still shows the finish.
#
# Settings (environment variables, read by install):
#   RTMP_PORT   port to listen on           (default 1935)
#   RTMP_PATH   app/stream-key part of URL  (default live/dji)
#   VIDEO_NR    /dev/videoN for the camera  (default 10)
#   SIZE        frame size given to Chrome  (default 1920x1080)
#   FPS         frame rate given to Chrome  (default 30)
set -euo pipefail

RTMP_PORT=${RTMP_PORT:-1935}
RTMP_PATH=${RTMP_PATH:-live/dji}
VIDEO_NR=${VIDEO_NR:-10}
SIZE=${SIZE:-1920x1080}
FPS=${FPS:-30}
LABEL="DerbyNet livestream"
UNIT=derbynet-livestream.service
UNIT_FILE="$HOME/.config/systemd/user/$UNIT"
MODULES_LOAD=/etc/modules-load.d/derbynet-livestream.conf
MODPROBE_OPTS=/etc/modprobe.d/derbynet-livestream.conf
RENDER=/dev/dri/renderD128

die() { echo "livestream-camera: $*" >&2; exit 1; }

lan_addresses() {
  ip -4 -o addr show scope global | awk '$2 !~ /^(docker|br-|virbr|veth|tailscale)/ {sub(/\/.*/, "", $4); print $4}'
}

ffmpeg_command() {
  local hw=()
  if [ -e "$RENDER" ]; then
    # Falls back to software decoding when the GPU cannot decode the stream.
    hw=(-hwaccel vaapi -hwaccel_device "$RENDER")
  fi
  echo /usr/bin/ffmpeg -hide_banner -nostdin -loglevel warning \
    -fflags nobuffer -flags low_delay "${hw[@]}" \
    -listen 1 -i "rtmp://0.0.0.0:$RTMP_PORT/$RTMP_PATH" \
    -an -vf "scale=${SIZE/x/:},fps=$FPS,format=yuv420p" \
    -f v4l2 "/dev/video$VIDEO_NR"
}

install() {
  command -v ffmpeg >/dev/null || die "ffmpeg is missing: sudo apt install ffmpeg"
  case "$SIZE" in [0-9]*x[0-9]*) ;; *) die "SIZE must look like 1920x1080" ;; esac

  if ! modinfo v4l2loopback >/dev/null 2>&1; then
    echo "Installing v4l2loopback..."
    sudo apt-get install -y v4l2loopback-dkms
  fi

  echo "Loading the virtual camera at boot (/dev/video$VIDEO_NR)..."
  echo v4l2loopback | sudo tee "$MODULES_LOAD" >/dev/null
  echo "options v4l2loopback video_nr=$VIDEO_NR card_label=\"$LABEL\" exclusive_caps=1" \
    | sudo tee "$MODPROBE_OPTS" >/dev/null
  if lsmod | grep '^v4l2loopback ' >/dev/null; then
    if [ "$(cat "/sys/class/video4linux/video$VIDEO_NR/name" 2>/dev/null)" != "$LABEL" ]; then
      echo "v4l2loopback is already loaded with other options; reboot, then run install again."
      exit 1
    fi
  else
    sudo modprobe v4l2loopback
  fi
  [ -e "/dev/video$VIDEO_NR" ] || die "/dev/video$VIDEO_NR did not appear"

  if command -v ufw >/dev/null && sudo ufw status | grep '^Status: active' >/dev/null; then
    echo "Opening port $RTMP_PORT/tcp in ufw..."
    sudo ufw allow "$RTMP_PORT/tcp" comment 'DerbyNet livestream'
  fi

  echo "Installing the $UNIT user service..."
  mkdir -p "$(dirname "$UNIT_FILE")"
  cat > "$UNIT_FILE" <<EOF
[Unit]
Description=DerbyNet livestream camera (RTMP to /dev/video$VIDEO_NR)

[Service]
ExecStart=$(ffmpeg_command)
Restart=always
RestartSec=1

[Install]
WantedBy=default.target
EOF
  systemctl --user daemon-reload
  systemctl --user enable --now "$UNIT"
  status
}

status() {
  echo "Virtual camera: $(cat "/sys/class/video4linux/video$VIDEO_NR/name" 2>/dev/null || echo 'not loaded') (/dev/video$VIDEO_NR)"
  echo "Service:        $(systemctl --user is-active "$UNIT" 2>/dev/null || true)"
  if ss -Htn state established "( sport = :$RTMP_PORT )" | grep . >/dev/null; then
    echo "Stream:         connected from $(ss -Htn state established "( sport = :$RTMP_PORT )" | awk 'NR==1 {print $4}')"
  else
    echo "Stream:         none connected"
  fi
  echo "Stream to:"
  for a in $(lan_addresses); do echo "  rtmp://$a:$RTMP_PORT/$RTMP_PATH"; done
}

uninstall() {
  systemctl --user disable --now "$UNIT" 2>/dev/null || true
  rm -f "$UNIT_FILE"
  systemctl --user daemon-reload
  sudo rm -f "$MODULES_LOAD" "$MODPROBE_OPTS"
  if command -v ufw >/dev/null && sudo ufw status | grep "^$RTMP_PORT/tcp" >/dev/null; then
    sudo ufw delete allow "$RTMP_PORT/tcp"
  fi
  sudo modprobe -r v4l2loopback 2>/dev/null || echo "v4l2loopback stays loaded until reboot (a program still uses it)."
  echo "Removed."
}

case "${1:-}" in
  install) install ;;
  status) status ;;
  restart) systemctl --user restart "$UNIT"; status ;;
  uninstall) uninstall ;;
  *) sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 2 ;;
esac
