#!/usr/bin/env bash
# 20 - The locked service account `workrun` and its data root.
#   * no password (locked), shell nologin, no sudo, not in kvm/libvirt/docker/sudo/adm or any other extra group
#   * its own subordinate uid/gid range (rootless containers), linger (its user manager runs without a login)
#   * home and all data on /mnt/storage/semechka-work (owner workrun, 0750; service dirs 0700)
#   * a ceiling for everything the account runs: user-<uid>.slice MemoryMax=10G MemoryHigh=8G MemorySwapMax=0
#     CPUQuota=400% TasksMax=3000 (Aurora has no swap and runs two VMs: an unbounded container must not OOM them)
# Idempotent. Undo: 99-uninstall.sh.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
require_root

if [ ! -d /mnt/storage ] || ! mountpoint -q /mnt/storage; then echo "/mnt/storage is not mounted" >&2; exit 1; fi
install -d -m 0750 "$ROOT"

if ! id "$ACCOUNT" >/dev/null 2>&1; then
  say "creating account $ACCOUNT"
  useradd --home-dir "$ROOT/home" --no-create-home --shell /usr/sbin/nologin --user-group \
          --comment "Semechka Work containers (locked)" "$ACCOUNT"
fi
usermod --shell /usr/sbin/nologin "$ACCOUNT"
passwd --lock "$ACCOUNT" >/dev/null
# no supplementary groups at all (only its own primary group)
extra=$(id -nG "$ACCOUNT" | tr ' ' '\n' | grep -vx "$ACCOUNT" || true)
for g in $extra; do say "removing $ACCOUNT from group $g"; gpasswd -d "$ACCOUNT" "$g" >/dev/null; done
UID_W=$(account_uid)

# subordinate ids: useradd normally allocates them; make sure, without overlapping anyone else's range
if ! grep -q "^$ACCOUNT:" /etc/subuid || ! grep -q "^$ACCOUNT:" /etc/subgid; then
  max_end=$(cat /etc/subuid /etc/subgid | awk -F: '{e=$2+$3; if (e>m) m=e} END {print m+0}')
  start=$(( max_end > 300000 ? max_end : 300000 ))
  say "adding subordinate ids $start-$((start+65535))"
  usermod --add-subuids "$start-$((start+65535))" --add-subgids "$start-$((start+65535))" "$ACCOUNT"
fi

chown "$ACCOUNT:$ACCOUNT" "$ROOT"
chmod 0750 "$ROOT"
for d in home app state ws run tmp containers secrets logs; do
  install -d -o "$ACCOUNT" -g "$ACCOUNT" -m 0700 "$ROOT/$d"
done

# resource ceiling for the whole account (applies to the API, the supervisors and every container)
install -d /etc/systemd/system/user-"$UID_W".slice.d
cat > /etc/systemd/system/user-"$UID_W".slice.d/50-semechka-work.conf <<EOF
# Semechka Work: ceiling for everything account $ACCOUNT runs (workhost/setup/20-account.sh)
[Slice]
MemoryHigh=8G
MemoryMax=10G
MemorySwapMax=0
CPUQuota=400%
TasksMax=3000
EOF
systemctl daemon-reload
loginctl enable-linger "$ACCOUNT"
systemctl start "user@$UID_W.service"
for _ in $(seq 1 30); do [ -S "/run/user/$UID_W/bus" ] && break; sleep 1; done

say "account"
getent passwd "$ACCOUNT"
passwd -S "$ACCOUNT"
id "$ACCOUNT"
grep "^$ACCOUNT:" /etc/subuid /etc/subgid
say "slice"
systemctl show "user-$UID_W.slice" -p MemoryHigh -p MemoryMax -p MemorySwapMax -p CPUQuotaPerSecUSec -p TasksMax
cat "/sys/fs/cgroup/user.slice/user-$UID_W.slice/user@$UID_W.service/cgroup.controllers" 2>/dev/null || true
ls -ld "$ROOT" "$ROOT"/*
loginctl show-user "$ACCOUNT" -p Linger -p State
