#!/usr/bin/env bash
# 70 - Install or update the workhost API for workrun and (re)start its user unit.
#   code     -> /mnt/storage/semechka-work/app/src (copied from this checkout), venv -> app/venv (pinned requirements)
#   config   -> app/config.json (paths only; no secret values)
#   unit     -> ~workrun/.config/systemd/user/semechka-workhost.service: Restart=on-failure with a start limit (never
#               Restart=always), TimeoutStopSec=15 (the API exits on SIGTERM within seconds), MemoryMax=512M for the API
# Exec supervisors run in their own transient units (swx-<exec id>) so a restart of the API does not stop running execs.
# Idempotent. Undo: 99-uninstall.sh.
set -euo pipefail
. "$(dirname "$(readlink -f "$0")")/common.sh"
require_root
SRC="$(dirname "$(dirname "$(readlink -f "$0")")")"     # the workhost/ directory of this checkout
APP="$ROOT/app"
UNIT_DIR="$ROOT/home/.config/systemd/user"
for f in "$ROOT/secrets/server.pem" "$ROOT/secrets/server.key" "$ROOT/secrets/hmac.key"; do
  [ -f "$f" ] || { echo "missing $f: run 60-secrets.sh first" >&2; exit 1; }
done

say "copying code"
install -d -o "$ACCOUNT" -g "$ACCOUNT" -m 0700 "$APP" "$APP/src" "$UNIT_DIR"
rm -rf "$APP/src.new"
install -d -o "$ACCOUNT" -g "$ACCOUNT" -m 0700 "$APP/src.new"
cp -r "$SRC/semechka_workhost" "$SRC/images" "$SRC/requirements.txt" "$SRC/API.md" "$APP/src.new/"
find "$APP/src.new" -name __pycache__ -prune -exec rm -rf {} +
chown -R "$ACCOUNT:$ACCOUNT" "$APP/src.new"
rm -rf "$APP/src.old"; mv "$APP/src" "$APP/src.old"; mv "$APP/src.new" "$APP/src"; rm -rf "$APP/src.old"

if [ ! -x "$APP/venv/bin/python" ]; then
  say "creating venv"
  as_account python3 -m venv "$APP/venv"
fi
say "installing requirements"
as_account "$APP/venv/bin/pip" install -q --disable-pip-version-check -r "$APP/src/requirements.txt"
as_account "$APP/venv/bin/python" -c 'import fastapi, uvicorn, httpx; print("fastapi", fastapi.__version__, "uvicorn", uvicorn.__version__, "httpx", httpx.__version__)'

cat > "$APP/config.json" <<EOF
{
  "root": "$ROOT",
  "port": $PORT,
  "tls_cert": "$ROOT/secrets/server.pem",
  "tls_key": "$ROOT/secrets/server.key",
  "key_files": ["$ROOT/secrets/hmac.key", "$ROOT/secrets/probe.key"],
  "python": "$APP/venv/bin/python",
  "launcher": "systemd-run"
}
EOF
chown "$ACCOUNT:$ACCOUNT" "$APP/config.json"; chmod 0600 "$APP/config.json"

cat > "$UNIT_DIR/semechka-workhost.service" <<EOF
[Unit]
Description=Semechka Work execution host (workhost/API.md)
StartLimitIntervalSec=300
StartLimitBurst=5

[Service]
Type=simple
WorkingDirectory=$ROOT
Environment=PYTHONUNBUFFERED=1 PYTHONPATH=$APP/src TMPDIR=$ROOT/tmp PATH=/usr/local/bin:/usr/bin:/bin
ExecStart=$APP/venv/bin/python -m semechka_workhost serve --config $APP/config.json
Restart=on-failure
RestartSec=5
TimeoutStopSec=15
KillMode=mixed
UMask=0077
MemoryMax=512M
TasksMax=256

[Install]
WantedBy=default.target
EOF
chown "$ACCOUNT:$ACCOUNT" "$UNIT_DIR/semechka-workhost.service"
as_account systemctl --user daemon-reload
if as_account systemctl --user is-active --quiet semechka-workhost.service; then
  say "restarting"
  as_account systemctl --user restart semechka-workhost.service
else
  say "enabling and starting"
  as_account systemctl --user enable --now semechka-workhost.service
fi
sleep 3
as_account systemctl --user --no-pager status semechka-workhost.service | head -8
curl -s --max-time 5 --cacert "$ROOT/secrets/ca.pem" "https://192.168.20.98:$PORT/health" && echo
