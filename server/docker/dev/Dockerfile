# The dev image (#549, D146): every local check runs in it through
# server/tools/dev.sh, so the host needs only docker, bash, git and gh.  It
# holds Python 3.14, uv, Playwright's Chromium and WebKit with their system
# libraries (WebKit for `pytest --browser webkit`, #553),
# xmllint, ImageMagick, a JDK (build_timer and the timer jar), jq, curl,
# git and gh, and Xvfb and openbox for the verify driver's headed kiosk
# run (bin/drive --kiosk, #554).  The project's packages live on the
# wrapper's venv volume, not in the image.
#
# dev.sh builds it with PLAYWRIGHT_VERSION read from server/uv.lock, so the
# browsers installed here are the ones the locked playwright package drives.
FROM python:3.14-slim-trixie
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /uvx /usr/local/bin/
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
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
 && mkdir -p /venv /home/dev/.cache
# After the packages, so a new playwright version reuses their layer.
ARG PLAYWRIGHT_VERSION
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
RUN test -n "$PLAYWRIGHT_VERSION" \
 && uvx --python /usr/local/bin/python3.14 --from "playwright==$PLAYWRIGHT_VERSION" \
      playwright install --with-deps chromium webkit \
 && rm -rf /var/lib/apt/lists/* /root/.cache
# HOME and the volumes' mount points belong to the runtime user, whom the
# entrypoint makes owner of them; the rest of the image stays root's.
# DERBYNET_DEV_TOOLS says python3 is 3.14 and uv is here, so plan/bin's
# Python tools and tools/pytest-postgres.sh run here, not through dev.sh.
ENV DERBYNET_DEV_TOOLS=1 HOME=/home/dev XDG_CACHE_HOME=/home/dev/.cache \
    UV_PROJECT_ENVIRONMENT=/venv UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3.14 UV_LINK_MODE=copy \
    GH_NO_UPDATE_NOTIFIER=1 \
    PATH=/venv/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
COPY entrypoint.sh /usr/local/bin/dev-entrypoint
ENTRYPOINT ["/usr/local/bin/dev-entrypoint"]
