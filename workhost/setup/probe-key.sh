#!/usr/bin/env bash
# A separate signing key for live probes run on Aurora by the admin account (jazni), so the production key (shared with
# the Spark) never has to be copied anywhere else. The service accepts every key file in its config that exists.
#   probe-key.sh add <user>      create /home/<user>/.config/swk-probe/{probe.key,ca.pem} (0600, that user) and install
#                                the same key as $ROOT/secrets/probe.key; restarts the API
#   probe-key.sh remove <user>   delete both copies; restarts the API (the key stops working)
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
require_root
action="${1:-}"; user="${2:-}"
[[ "$user" =~ ^[a-z_][a-z0-9_-]*$ ]] && id "$user" >/dev/null 2>&1 || { echo "usage: probe-key.sh add|remove <user>" >&2; exit 2; }
home=$(getent passwd "$user" | cut -d: -f6)
dir="$home/.config/swk-probe"
case "$action" in
  add)
    install -d -o "$user" -g "$user" -m 0700 "$home/.config" "$dir"
    if [ ! -f "$dir/probe.key" ]; then
      ( umask 077; openssl rand -hex 32 > "$dir/probe.key" )
    fi
    chown "$user:$user" "$dir/probe.key"; chmod 0600 "$dir/probe.key"
    install -o "$user" -g "$user" -m 0600 "$ROOT/secrets/ca.pem" "$dir/ca.pem"
    install -o "$ACCOUNT" -g "$ACCOUNT" -m 0600 "$dir/probe.key" "$ROOT/secrets/probe.key"
    ;;
  remove)
    rm -f "$dir/probe.key" "$dir/ca.pem" "$ROOT/secrets/probe.key"
    ;;
  *) echo "usage: probe-key.sh add|remove <user>" >&2; exit 2 ;;
esac
as_account systemctl --user restart semechka-workhost.service
stat -c '%a %U %s %n' "$dir"/* "$ROOT/secrets/probe.key" 2>/dev/null || true
