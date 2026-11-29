# Shared settings for the workhost setup scripts (sourced, not run). Every script is idempotent and prints what it changed.
# Run as root on Aurora, e.g. through the stdin sudo helper; never interactively with a password on the command line.
ACCOUNT=workrun
ROOT=/mnt/storage/semechka-work          # everything of the service lives here (the root disk is nearly full)
SPARK_IP=192.168.20.193                  # the only address ufw lets reach the API
PORT=8871
SANS="IP:192.168.20.98,IP:192.168.20.115,DNS:aurora,DNS:jazni"
NFT_TABLE="inet semechka_work"
ETC=/etc/semechka-work

require_root() {
  if [ "$(id -u)" -ne 0 ]; then echo "run as root" >&2; exit 1; fi
}

account_uid() { id -u "$ACCOUNT"; }

# Run a command as the service account with its own user manager (systemctl --user, podman) reachable.
as_account() {
  local uid; uid="$(account_uid)"
  ( cd / && sudo -u "$ACCOUNT" -H env XDG_RUNTIME_DIR="/run/user/$uid" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/$uid/bus" \
      TMPDIR="$ROOT/tmp" PATH=/usr/local/bin:/usr/bin:/bin "$@" )
}

say() { printf '== %s\n' "$*"; }
