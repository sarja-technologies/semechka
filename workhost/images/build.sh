#!/usr/bin/env bash
# Build the Semechka Work images as workrun (rootless podman, graphroot and build scratch on /mnt/storage).
# Started detached by workhost/setup/80-images.sh (transient user unit, low priority, log + exit file in $ROOT/logs).
# Base images are pinned by digest in LOCK.env; a reference without a digest is pulled and its digest printed so it can
# be pinned (see LOCK.md).
set -euo pipefail
ROOT=/mnt/storage/semechka-work
SRC="$(dirname "$(readlink -f "$0")")"
. "$SRC/LOCK.env"
export TMPDIR="$ROOT/tmp"
step() { echo "== $(date -Is) $*"; }

step "pulling base images"
for img in "$PY_IMAGE" "$NODE_IMAGE" "$SEARXNG_IMAGE"; do
  podman pull -q "$img" >/dev/null
  echo "$img -> $(podman image inspect --format '{{.Digest}}' "$img")"
done
step "semechka-work:1"
podman build --pull=never --layers -t localhost/semechka-work:1 --build-arg PY_IMAGE="$PY_IMAGE" \
  --build-arg NODE_IMAGE="$NODE_IMAGE" -f "$SRC/work/Containerfile" "$SRC/work"
step "semechka-browser:1"
podman build --pull=never --layers -t localhost/semechka-browser:1 -f "$SRC/browser/Containerfile" "$SRC/browser"
step "semechka-research:1"
podman build --pull=never --layers -t localhost/semechka-research:1 -f "$SRC/research/Containerfile" "$SRC/research"
step "semechka-searxng:1"
ctx=$(mktemp -d -p "$ROOT/tmp" searxng-ctx.XXXXXX)
trap 'rm -rf "$ctx"' EXIT
umask 077
secret=$(openssl rand -hex 32)                       # shell builtins only below: the value never appears in an argv
tpl=$(<"$SRC/searxng/settings.yml")
printf '%s\n' "${tpl//@SECRET@/$secret}" > "$ctx/settings.yml"
unset secret tpl
chmod 0644 "$ctx/settings.yml"   # read by the image's own searxng user
cp "$SRC/searxng/Containerfile" "$ctx/"
podman build --pull=never --layers -t localhost/semechka-searxng:1 --build-arg SEARXNG_IMAGE="$SEARXNG_IMAGE" "$ctx"
step "pruning dangling layers"
podman image prune -f >/dev/null
podman images --format '{{.Repository}}:{{.Tag}} {{.ID}} {{.Size}}'
for t in work browser research; do
  echo "localhost/semechka-$t:1 python packages: $(podman run --rm --network none --pull never localhost/semechka-$t:1 sh -c 'wc -l < /opt/semechka/pip-freeze.txt')"
done
step "done"
