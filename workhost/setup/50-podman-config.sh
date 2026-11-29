#!/usr/bin/env bash
# 50 - Rootless podman configuration of the account workrun. All container storage, image layers, build scratch and
# logs go to /mnt/storage/semechka-work (the root disk is ~98% full: nothing may land on /).
#   storage.conf     graphroot on the data disk, native rootless overlay, runroot on the runtime tmpfs
#   containers.conf  crun, systemd cgroup manager (limits through the delegated user slice), pasta for egress,
#                    catatonit as --init, no host proxy variables passed into containers, file events log
# Idempotent. Undo: 99-uninstall.sh.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
require_root
UID_W=$(account_uid)
INIT=$(command -v catatonit || echo /usr/libexec/podman/catatonit)
CONF="$ROOT/home/.config/containers"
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
as_account podman info --format 'graphroot={{.Store.GraphRoot}} driver={{.Store.GraphDriverName}} runroot={{.Store.RunRoot}} cgroups={{.Host.CgroupManager}} runtime={{.Host.OCIRuntime.Name}} rootless={{.Host.Security.Rootless}} pasta={{.Host.Pasta.Executable}}'
