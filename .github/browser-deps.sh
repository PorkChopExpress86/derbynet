#!/bin/bash
# Installs what the browser tests need on a GitHub runner, as the dev image
# has it: Playwright's Chromium; Xvfb and openbox for the verify driver's
# headed --kiosk run in test_verify_driver.py (#554); and mediamtx and
# ffmpeg, which the livestream's tests run and publish with (#736), copied
# from the images server/docker/dev/Dockerfile pins by digest.
#
# server.yml's ui job and ci-load.yml's shards both run it, so a load run
# has what CI's browser job has: ci-load's shards had installed Chromium
# alone, and every test of #750's flake-ticket load run (run 49049904897)
# errored on "mediamtx is not on PATH" (#750 retro).
# plan/tests/test_ci_load.py fails a job of either that installs a browser
# dependency outside it.
#
# Run it from server/, the uv project, whose docker/dev/Dockerfile names
# the pins: ci-load's head/server reads the head's. A head from before the
# pins (#737) or the Dockerfile has none, and ci-load.yml still runs it
# (its header): the script skips each binary it finds no pin for, with a
# notice. `--require`, which server.yml passes, fails instead. Each other
# argument is one more apt package to install, such as ci-load's
# fonts-noto-core. server/tests/test_browser_deps.py runs it with stand-ins.
set -euo pipefail
require=false
if [ "${1:-}" = --require ]; then
  require=true
  shift
fi
sudo sh "$(dirname "$0")/ubuntu-mirror.sh"
uv run playwright install --with-deps chromium
sudo apt-get install -y --no-install-recommends xvfb openbox "$@"
for binary in mediamtx ffmpeg; do
  image=
  if [ -f docker/dev/Dockerfile ]; then
    image=$(grep -A1 "^COPY --from=" docker/dev/Dockerfile |
      grep -B1 " /$binary /usr/local/bin/$binary" |
      sed -n 's|^COPY --from=\([^ ]*\).*|\1|p' || true)
  fi
  if [ -z "$image" ]; then
    echo "browser-deps.sh: docker/dev/Dockerfile pins no $binary" >&2
    if $require; then exit 1; fi
    echo "browser-deps.sh: $binary is left out at this head" >&2
    continue
  fi
  id=$(docker create "$image")
  sudo docker cp "$id:/$binary" "/usr/local/bin/$binary"
  docker rm "$id"
  case $binary in
    mediamtx) mediamtx --help | sed -n 3p ;;
    ffmpeg) ffmpeg -hide_banner -version | sed -n 1p ;;
  esac
done
