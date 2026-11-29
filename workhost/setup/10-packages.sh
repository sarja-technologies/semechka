#!/usr/bin/env bash
# 10 - Install the rootless container runtime from the Ubuntu archive (no third-party repositories).
#   podman (daemonless: there is no root daemon and no docker.sock to expose), crun (OCI runtime), uidmap (newuidmap/newgidmap
#   for the account's subordinate ids), passt (pasta: the isolated user-mode network for egress containers), slirp4netns
#   (fallback user-mode network), catatonit (the --init process), dbus-user-session (podman's systemd cgroup manager).
# Packages land in /usr (a few tens of MB on the root disk); container data never does (see 50-podman-config.sh).
# Idempotent: installs only what is missing. Undo: 99-uninstall.sh --remove-packages.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
require_root

PKGS=(podman crun uidmap passt slirp4netns catatonit dbus-user-session)
missing=()
for p in "${PKGS[@]}"; do
  if ! dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q "install ok installed"; then missing+=("$p"); fi
done
if ((${#missing[@]})); then
  say "installing: ${missing[*]}"
  avail_kb=$(df --output=avail -k / | tail -1)
  if [ "$avail_kb" -lt 1048576 ]; then echo "refusing: less than 1 GB free on /" >&2; exit 1; fi
  DEBIAN_FRONTEND=noninteractive apt-get update -o Acquire::Retries=2 -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -q --no-install-recommends "${missing[@]}"
else
  say "all packages already installed"
fi
podman --version
crun --version | head -1
pasta --version 2>/dev/null | head -1 || true
ls -l "$(command -v catatonit)" 2>/dev/null || ls -l /usr/libexec/podman/catatonit
df -h / | tail -1
