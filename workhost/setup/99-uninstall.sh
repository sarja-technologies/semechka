#!/usr/bin/env bash
# 99 - Remove the workhost from Aurora. Needs --yes. Order: API unit and exec units, containers/pods, egress table and its
# unit, ufw rule, slice drop-in, linger, account.
#   --purge-data       also delete /mnt/storage/semechka-work (ALL workspaces, images, logs, keys). Without it the data
#                      directory is kept (owner becomes an unused uid; delete it later by hand).
#   --remove-packages  also apt-remove podman crun uidmap passt slirp4netns catatonit (dbus-user-session is kept: the
#                      desktop session uses it)
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
require_root
yes=0; purge=0; pkgs=0
for a in "$@"; do
  case "$a" in --yes) yes=1 ;; --purge-data) purge=1 ;; --remove-packages) pkgs=1 ;; *) echo "unknown option $a" >&2; exit 2 ;; esac
done
[ "$yes" = 1 ] || { echo "this removes the Semechka workhost; run again with --yes" >&2; exit 2; }

if id "$ACCOUNT" >/dev/null 2>&1; then
  UID_W=$(account_uid)
  if [ -S "/run/user/$UID_W/bus" ]; then
    say "stopping the API and exec units"
    as_account systemctl --user disable --now semechka-workhost.service 2>/dev/null || true
    as_account systemctl --user stop 'swx-*' 'swk-build-*' 2>/dev/null || true
    say "removing containers and pods"
    as_account podman pod rm -f -a -t 5 2>/dev/null || true
    as_account podman rm -f -a -t 5 2>/dev/null || true
    if [ "$purge" = 1 ]; then as_account podman system reset -f 2>/dev/null || true; fi
  fi
  loginctl disable-linger "$ACCOUNT" || true
  systemctl stop "user@$UID_W.service" 2>/dev/null || true
  rm -rf "/etc/systemd/system/user-$UID_W.slice.d/50-semechka-work.conf"
  rmdir "/etc/systemd/system/user-$UID_W.slice.d" 2>/dev/null || true
fi

say "egress table"
systemctl disable --now semechka-work-egress.service 2>/dev/null || true
nft delete table inet semechka_work 2>/dev/null || true
rm -f /etc/systemd/system/semechka-work-egress.service
rm -rf "$ETC"
systemctl daemon-reload

say "ufw rule"
ufw delete allow proto tcp from "$SPARK_IP" to any port "$PORT" 2>/dev/null || true

if id "$ACCOUNT" >/dev/null 2>&1; then
  say "account"
  userdel "$ACCOUNT"
fi
if [ "$purge" = 1 ]; then
  say "deleting $ROOT"
  rm -rf --one-file-system "$ROOT"
fi
if [ "$pkgs" = 1 ]; then
  DEBIAN_FRONTEND=noninteractive apt-get remove -y podman crun uidmap passt slirp4netns catatonit
fi
say "done"
