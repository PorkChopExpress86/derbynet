#! /bin/bash
#
# Records which values of DERBYNET_HTTPS_PORT Docker Compose takes in the
# compose file's "${DERBYNET_HTTPS_PORT:-443}:443", and the host port it
# publishes for each, for tests/test_compose_ports.py (#873).  published.tsv
# gets the version of Compose, then a line for each value Compose takes: the
# value, a tab, and the port, a range, or nothing where Docker picks one.  A
# value it leaves out, Compose refuses.  It starts no container.
#
# Usage: server/tests/compose_ports/record.sh

set -e -E -o pipefail

cd "$(dirname "$0")/../.."
FOLDER="$(mktemp -d)"
trap 'rm -rf "$FOLDER"' EXIT
trap 'exit 143' TERM INT
cat > "$FOLDER/compose.yaml" <<'END'
services:
  caddy:
    image: caddy
    ports:
      - "${DERBYNET_HTTPS_PORT:-443}:443"
END

# A value that Compose refuses as invalid prints nothing.  Any other fault
# stops the run, and the table stays as it was.
ask() {
  local out
  if out="$(DERBYNET_HTTPS_PORT="$1" docker compose --project-directory "$FOLDER" config 2>&1)"; then
    printf '%s\t%s\n' "$1" "$(sed -n 's/^ *published: //p' <<<"$out" | tr -d '"')"
  elif ! grep -q invalid <<<"$out"; then
    printf 'record.sh: %q: %s\n' "$1" "$out" >&2
    return 255
  fi
}
export -f ask
export FOLDER

{
  echo "# Docker Compose $(docker compose version --short)"
  tools/dev.sh python3 -c 'from tests.compose_ports.values import values; print(*values(), sep="\n")' |
    tr '\n' '\0' |
    xargs -0 -n 1 -P 12 bash -c 'ask "$1"' ask | LC_ALL=C sort
} > "$FOLDER/published.tsv"
cp "$FOLDER/published.tsv" tests/compose_ports/published.tsv
wc -l tests/compose_ports/published.tsv
