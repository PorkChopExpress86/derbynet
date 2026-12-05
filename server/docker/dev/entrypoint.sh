#!/bin/sh
#
# The dev image's entrypoint (#549), run by docker's init as root.  It gives
# the host's uid and gid (DEV_UID, DEV_GID, which server/tools/dev.sh sets)
# a passwd and group entry, since git, ssh and getpwuid need one, makes
# HOME, the cache volume that holds the venv, and the venv volume of the
# images before #627 theirs, and runs the command as that uid and gid
# with no supplementary groups.  /etc/passwd and /etc/group stay root's and
# 644, so the command cannot write them.

set -eu

uid="${DEV_UID:?dev-entrypoint: set DEV_UID to the host uid}"
gid="${DEV_GID:?dev-entrypoint: set DEV_GID to the host gid}"
getent group "$gid" >/dev/null || echo "dev:x:$gid:" >>/etc/group
getent passwd "$uid" >/dev/null ||
  echo "dev:x:$uid:$gid::/home/dev:/bin/bash" >>/etc/passwd
chown "$uid:$gid" /home/dev /home/dev/.cache /venv
exec setpriv --reuid="$uid" --regid="$gid" --clear-groups -- "$@"
