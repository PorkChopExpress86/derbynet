# The dev image (#549, D146): every local check runs in it through
# server/tools/dev.sh, so the host needs only docker, bash, git and gh.  It
# is built on the Ubuntu release and its python3.14 that CI's server.yml
# jobs and the shipped image (server/docker/Dockerfile) run, so a local
# check meets their interpreter, SQLite and OpenSSL (#627).  It holds uv,
# Playwright's Chromium and WebKit with their system libraries (WebKit for
# `pytest --browser webkit`, #553), xmllint, ImageMagick, a JDK (build_timer
# and the timer jar), jq, curl, git and gh, Xvfb and openbox for the verify
# driver's headed kiosk run (bin/drive --kiosk, #554), the pinned
# Tailwind CLI (D149, #572), and mediamtx and ffmpeg for the livestream's
# browser tests (#736).  The project's packages live in a venv on the
# wrapper's cache volume, not in the image.
#
# dev.sh builds it with PLAYWRIGHT_VERSION read from server/uv.lock, so the
# browsers installed here are the ones the locked playwright package drives,
# and with server/ui as the `ui` build context, for css_build.py.
FROM ubuntu:26.04@sha256:065aa8626841f16057b78b027b464cd59c4fac36c204c72dcbf48d66f5fa8a96
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /uvx /usr/local/bin/
# The base's `ubuntu` user holds uid 1000, the host uid the entrypoint would
# otherwise give a passwd entry whose home is not HOME.  The DejaVu fonts,
# which the old base brought, are what DERBYNET_BROWSER_FONT="DejaVu Sans"
# forces (ui/tests/browser/conftest.py) and fontconfig's default sans-serif.
ARG DEBIAN_FRONTEND=noninteractive
RUN userdel --remove ubuntu \
 && apt-get update \
 && apt-get install -y --no-install-recommends \
      python3.14 python3 fonts-dejavu-core fonts-dejavu-mono \
      libxml2-utils imagemagick openjdk-21-jdk-headless jq curl git ca-certificates \
      iproute2 procps util-linux bsdextrautils xvfb openbox \
 && install -d -m 755 /etc/apt/keyrings \
 && curl -fsSL -o /etc/apt/keyrings/githubcli-archive-keyring.gpg \
      https://cli.github.com/packages/githubcli-archive-keyring.gpg \
 && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
      > /etc/apt/sources.list.d/github-cli.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends gh \
 && rm -rf /var/lib/apt/lists/* \
 && mkdir -p /home/dev/.cache
# After the packages, so a new playwright version reuses their layer.
ARG PLAYWRIGHT_VERSION
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN test -n "$PLAYWRIGHT_VERSION" \
 && uvx --python /usr/bin/python3.14 --from "playwright==$PLAYWRIGHT_VERSION" \
      playwright install --with-deps chromium webkit \
 && rm -rf /var/lib/apt/lists/* /root/.cache
# css_build.py's fetch downloads the CLI for the image's architecture and
# checks the sha256 it pins; the binary then moves to css_build.SHIPPED,
# outside the cache volume dev.sh mounts, where css_build.py looks first.
COPY --from=ui css_build.py /tmp/css_build.py
RUN XDG_CACHE_HOME=/tmp/tailwind python3 -I /tmp/css_build.py fetch \
 && install -d -m 755 /opt/tailwind \
 && mv /tmp/tailwind/derbynet/tailwindcss-* /opt/tailwind/ \
 && rm -rf /tmp/tailwind /tmp/css_build.py
# The livestream's browser tests (#736) run its media service and publish
# to it: mediamtx at the digest the compose files pin, and a static ffmpeg
# 9.1, one 147 MB binary, where Ubuntu's ffmpeg package is 486 MB.
COPY --from=bluenviron/mediamtx:1.22.1@sha256:6f34ff2cb70de9822abf090b51e9a99cebf90f763b764e2364931df9cc27219a \
     /mediamtx /usr/local/bin/mediamtx
COPY --from=mwader/static-ffmpeg:9.1@sha256:dd09509d8c2152bfa601c8c20e3dd166bde906d37951b9f7e8bbd922267f5ac9 \
     /ffmpeg /usr/local/bin/ffmpeg
# The runtime user cannot write the standard library's folder, so each
# process would compile what it imported again if a module lacked its
# bytecode (#607).  After every step that downloads, so their layers are
# reused.
RUN python3.14 -m compileall -q /usr/lib/python3.14
# HOME and the volumes' mount points belong to the runtime user, whom the
# entrypoint makes owner of them; the rest of the image stays root's.
# The venv is a folder in the cache volume (#627).  uv makes a venv again
# when its interpreter is gone, as one an image on another base made, by
# removing its folder, and a volume's root is a mount point it cannot
# remove.
# DERBYNET_DEV_TOOLS says python3 is 3.14 and uv is here, so plan/bin's
# Python tools and tools/pytest-postgres.sh run here, not through dev.sh.
ENV DERBYNET_DEV_TOOLS=1 HOME=/home/dev XDG_CACHE_HOME=/home/dev/.cache \
    UV_PROJECT_ENVIRONMENT=/home/dev/.cache/venv UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/bin/python3.14 UV_LINK_MODE=copy \
    GH_NO_UPDATE_NOTIFIER=1 \
    PATH=/home/dev/.cache/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
COPY entrypoint.sh /usr/local/bin/dev-entrypoint
ENTRYPOINT ["/usr/local/bin/dev-entrypoint"]
