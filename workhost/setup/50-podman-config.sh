#!/usr/bin/env bash
# 50 - Rootless podman configuration of the account workrun. All container storage, image layers, build scratch and
# logs go to /mnt/storage/semechka-work (the root disk is ~98% full: nothing may land on /).
#   storage.conf     graphroot on the data disk, native rootless overlay, runroot on the runtime tmpfs. Containers use
#                    the account's default id mapping (no --userns keep-id), so starting one never copies/chowns the
#                    image (keep-id did: measured > 5 minutes per session for the 1 GB work image).
# Changing the overlay setup of a store that has content needs --reset-storage (wipes images and containers; rebuild
# them with 80-images.sh). Without it the script refuses.
#   containers.conf  crun, systemd cgroup manager (limits through the delegated user slice), pasta for egress,
#                    catatonit as --init, no host proxy variables passed into containers, file events log
# Idempotent. Undo: 99-uninstall.sh.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
require_root
UID_W=$(account_uid)
INIT=$(command -v catatonit || echo /usr/libexec/podman/catatonit)
CONF="$ROOT/home/.config/containers"
reset=0; [ "${1:-}" = "--reset-storage" ] && reset=1
if [ -f "$CONF/storage.conf" ] && grep -q "^mount_program" "$CONF/storage.conf" \
   && [ -n "$(ls -A "$ROOT/containers/storage" 2>/dev/null)" ]; then
  if [ "$reset" != 1 ]; then echo "the store has content and a different overlay setup: rerun with --reset-storage" >&2; exit 1; fi
  say "stopping the API and wiping the container store (images are rebuilt by 80-images.sh)"
  as_account systemctl --user stop semechka-workhost.service 2>/dev/null || true
  as_account podman system reset -f >/dev/null 2>&1 || true
  rm -rf --one-file-system "$ROOT/containers/storage"
fi
install -d -o "$ACCOUNT" -g "$ACCOUNT" -m 0700 "$ROOT/home/.config" "$CONF" "$ROOT/containers/storage"
cat > "$CONF/storage.conf" <<EOF
# Semechka Work (workhost/setup/50-podman-config.sh): container storage on the data disk only.
[storage]
driver = "overlay"
runroot = "/run/user/$UID_W/containers"
graphroot = "$ROOT/containers/storage"
EOF
cat > "$CONF/containers.conf" <<EOF
# Semechka Work (workhost/setup/50-podman-config.sh).
[containers]
log_driver = "k8s-file"
log_size_max = 1048576
http_proxy = false
init_path = "$INIT"
pids_limit = 512

[engine]
cgroup_manager = "systemd"
events_logger = "file"
runtime = "crun"
image_copy_tmp_dir = "$ROOT/tmp"

[network]
default_rootless_network_cmd = "pasta"
EOF
chown "$ACCOUNT:$ACCOUNT" "$CONF/storage.conf" "$CONF/containers.conf"
chmod 0600 "$CONF/storage.conf" "$CONF/containers.conf"
say "podman info (as $ACCOUNT)"
as_account podman info --format 'graphroot={{.Store.GraphRoot}} driver={{.Store.GraphDriverName}} {{range $k, $v := .Store.GraphOptions}}{{$k}}={{$v}} {{end}}runroot={{.Store.RunRoot}} cgroups={{.Host.CgroupManager}} runtime={{.Host.OCIRuntime.Name}} rootless={{.Host.Security.Rootless}} pasta={{.Host.Pasta.Executable}}'
