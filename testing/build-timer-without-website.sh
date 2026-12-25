#! /bin/bash
#
# Clones this checkout's last commit into TREE, deletes website/ and docs/
# there, and builds derby-timer.jar and the Electron timer app's files with the
# clone's root build.xml.  Fails unless each holds the files the timer loads
# (#765) and the revision and series it was built from (#822).
#
# Usage: build-timer-without-website.sh <tree>
#
# TREE is an empty folder, or a path with nothing there yet.  git refuses any
# other and leaves it as it is, so the checks never read an earlier run's files.
# The deletion is committed, because a folder deleted from the disk alone makes
# the revision end in "-modified".
# The app is not packaged: "true" stands in for yarn, which timer-electron runs
# after prepare-electron to download Electron and build the AppImage and snap.
# Needs git, ant and a JDK (java, jar) on the path.  The jar is then
# TREE/timer/dist/lib/derby-timer.jar, and the app's files are under
# TREE/timer/electron/src/.
#
# `ls` names each file that is missing, and set -e ends the run there.

set -e -E -o pipefail
# In a linked worktree, git sets GIT_DIR for a hook, an alias or a rebase --exec.
# Under it, the rm and the commit below would act on the caller's repository.
unset $(git rev-parse --local-env-vars)
git clone -q "$(dirname "$0")/.." "$1"
TREE=$(cd "$1" && pwd)
# --ignore-unmatch and --allow-empty let a checkout with neither folder build:
# #62 deletes website/.
git -C "$TREE" rm -rq --ignore-unmatch website docs
git -C "$TREE" -c user.name=ci -c user.email=ci@example.invalid \
  commit -qm "Delete website/ and docs/" --allow-empty

# Prints the line of FILE that matches REGEX whole, or says that none does.
line_like() {
  tr -d '\r' < "$1" | grep -xP -e "$2" || {
    echo "$1 has no line like: $2" >&2
    exit 1
  }
}

cd "$TREE"
ant -noinput timer-jar

# These checks come before timer-electron, which may build the jar again.
# The jar's status icons: TimerGui.java loads ok, trouble and unknown.
# timer/dist/ is in .gitignore, so timer-electron finds TREE unmodified.
mkdir -p "$TREE/timer/dist/jar-files"
cd "$TREE/timer/dist/jar-files"
jar xf "$TREE/timer/dist/lib/derby-timer.jar" status META-INF/MANIFEST.MF
ls -l status/ok.png status/trouble.png status/unknown.png status/not_connected.png

# A clean commit's revision is its commit count alone.  timer/build.xml falls
# back to the series "development-build" when the root build.xml gives it none.
line_like META-INF/MANIFEST.MF 'revision: [0-9]+'
line_like META-INF/MANIFEST.MF 'series: (?!development-build$).+'

cd "$TREE"
ant -noinput -Dyarn.cmd=true timer-electron

# Neither target makes one of the deleted folders again.
for folder in website docs; do
  [ ! -e "$folder" ] || { echo "$TREE has a $folder/ folder" >&2; exit 1; }
done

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

# The version the app shows, which prepare-electron fills in.
line_like timer.html 'var g_version = \{branch: "(?!development-build")[^"]+",'
line_like timer.html ' *revision: [0-9]+,'
line_like timer.html ' *date: "[A-Z][a-z]+ [0-9]+ [0-9]+"\};'
